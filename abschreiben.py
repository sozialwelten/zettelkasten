"""Bilder der Zettel mit dem lokalen Bildmodell abschreiben oder beschreiben.

Aufruf:
  .venv/bin/python abschreiben.py --hoechstens 20     20 Bilder abschreiben und drei Beispiele zeigen
  .venv/bin/python abschreiben.py --minuten 120       zwei Stunden lang abschreiben
  .venv/bin/python abschreiben.py --stand             nur zählen, was erledigt und was offen ist

Liest DATEN/einheiten.jsonl (aus einlesen.py) und die Bilder direkt aus den Zip-Archiven.
Je Bild entsteht DATEN/abschriften/<bildname>.json mit Abschrift, Beschreibung, Modell und Dauer.
Was schon abgeschrieben ist, wird übersprungen. Ein neuer Aufruf macht dort weiter, wo der letzte aufhörte.

Reihenfolge: nach der Liste der Bereiche in config.toml ([abschrift] reihenfolge), innerhalb eines
Bereichs die ältesten zuerst. Videos und animierte Bilder werden übersprungen.

Scheitert ein Bild zweimal, meist weil das Modell bei gleichförmigem Inhalt (Tabellen, Listen, Netzpläne)
in eine Schleife gerät, folgt in einem späteren Lauf ein dritter Versuch nur mit Beschreibung und den
wichtigsten Textstellen. Scheitert auch der, bleibt das Bild ausgelassen (abschrift-fehler.json, versuche 3).

Zeitgrenze: Jede Anfrage an das Bildmodell darf höchstens [abschrift] zeitgrenze Sekunden dauern (Vorgabe 300).
Überschreitet eine Anfrage die Zeitgrenze, prüft eine kurze Probe, ob das Modell überhaupt noch antwortet.
Antwortet es nicht, endet der Lauf sofort, und das Bild zählt nicht als Fehlversuch. Antwortet es, liegt es
am Bild: Es zählt wie eine Schleife als Fehlversuch, beim dritten Versuch wird es endgültig ausgelassen.
Einen zweiten Versuch beginnt das Programm nur, wenn bis zum Ende von --minuten noch eine Zeitgrenze Platz hat.

Anhalten: Datei DATEN/stopp anlegen, dann endet der Lauf nach dem laufenden Bild.
Temperatur: Erreicht eine Grafikkarte temperatur_pause, wartet das Programm zwischen zwei Bildern,
bis alle Karten unter temperatur_weiter liegen.
Läuft gerade der Tagesbetrieb des Lesesaals, startet das Programm nicht, weil beide die Grafikkarten brauchen.
"""

import argparse
import base64
import fcntl
import io
import json
import subprocess
import sys
import time
import tomllib
import zipfile
from collections import Counter
from pathlib import Path

import requests
from PIL import Image

PROJEKT = Path(__file__).resolve().parent
LESESAAL_SPERRE = Path("/mnt/daten/lesesaal/tagesbetrieb.lock")
BILDTYPEN = ("image/jpeg", "image/png", "image/webp")

ANWEISUNG = (
    "Das Bild stammt aus einem persönlichen Zettelkasten: Screenshots, Folien, Tafelbilder, Buchseiten, "
    "Fotos.\n"
    "1. abschrift: Schreibe allen lesbaren Text auf dem Bild wörtlich ab, in der Reihenfolge, in der man "
    "ihn liest. Zeilenumbrüche und Aufzählungen beibehalten, Tabellen als Zeilen mit | zwischen den Spalten. "
    "Nichts ergänzen, nichts übersetzen, nichts verbessern. Ist ein Wort nicht sicher lesbar, schreibe, was "
    "dasteht. Steht kein Text auf dem Bild, bleibt das Feld leer.\n"
    "2. beschreibung: Ein Satz auf Deutsch, was das Bild zeigt, etwa „Folie zum Cashflow“, „Tafelbild mit "
    "einem Schema zu Kommunikation“, „Foto eines Waldwegs“."
)
BESCHREIBUNG = (
    "Das Bild stammt aus einem persönlichen Zettelkasten. Eine vollständige Abschrift ist bei diesem Bild "
    "gescheitert, weil sich Inhalte wiederholen, etwa Tabellen, Listen oder Netzpläne.\n"
    "1. abschrift: Nur die wichtigsten Textstellen wörtlich, etwa Überschrift, Titel, Beschriftungen oder "
    "einzelne Kennzahlen, höchstens fünf Zeilen. Keine Tabellen, keine Listen, nichts wiederholen.\n"
    "2. beschreibung: Drei bis fünf Sätze auf Deutsch: was das Bild zeigt, wie es aufgebaut ist und worum "
    "es inhaltlich geht."
)
OLLAMA_HAENGT = "Das Bildmodell antwortet nicht auf eine kurze Probe, Lauf beendet. Das Bild zählt nicht als Fehlversuch."
AUSZUG = "[Auszug der wichtigsten Textstellen, keine vollständige Abschrift]"
SCHEMA = {
    "type": "object",
    "properties": {"abschrift": {"type": "string"}, "beschreibung": {"type": "string"}},
    "required": ["abschrift", "beschreibung"],
}


def lade_konfiguration():
    with open(PROJEKT / "config.toml", "rb") as datei:
        return tomllib.load(datei)


def bilder_der_reihe_nach(daten, reihenfolge):
    """Alle Bilder aus den Einheiten, jedes nur einmal: [(bildname, archiv, datei, bereich, zeit)]."""
    bilder, gesehen = [], set()
    with open(daten / "einheiten.jsonl", encoding="utf-8") as f:
        for zeile in f:
            einheit = json.loads(zeile)
            for b in einheit["beitraege"]:
                for bild in b["bilder"]:
                    name = Path(bild["datei"]).name
                    if name in gesehen or bild["typ"] not in BILDTYPEN:
                        continue
                    gesehen.add(name)
                    bilder.append((name, bild.get("archiv", einheit["archiv"]), bild["datei"], einheit["bereich"], b["zeit"]))
    rang = {b: i for i, b in enumerate(reihenfolge)}
    bilder.sort(key=lambda e: (rang.get(e[3], len(rang)), e[4]))
    return bilder


def verkleinert(rohdaten, kante):
    bild = Image.open(io.BytesIO(rohdaten))
    if getattr(bild, "is_animated", False):
        return None
    bild = bild.convert("RGB")
    bild.thumbnail((kante, kante))
    puffer = io.BytesIO()
    bild.save(puffer, format="JPEG", quality=90)
    return base64.b64encode(puffer.getvalue()).decode()


class Wiederholung(RuntimeError):
    """Das Modell verfängt sich bei diesem Bild in einer Schleife; liegt am Bild, nicht an Ollama."""


def frage_bildmodell(konf, bild_b64, zeitgrenze, gegen_schleife=False, nur_beschreibung=False):
    ollama = konf["ollama"]
    optionen = {"temperature": 0}
    if gegen_schleife:
        # etwas Zufall und eine Strafe für Wiederholungen, damit das Modell aus der Schleife herausfindet
        optionen = {"temperature": 0.3, "repeat_penalty": 1.15}
    if nur_beschreibung:
        # dritter Versuch: kurze Antwort, damit gleichförmiger Inhalt keine Schleife mehr auslöst
        optionen = {"temperature": 0.2, "repeat_penalty": 1.15, "num_predict": 600}
    beginn = time.monotonic()
    antwort = requests.post(
        f"{ollama['adresse']}/api/chat",
        json={
            "model": ollama["bildmodell"],
            "messages": [{"role": "user", "content": BESCHREIBUNG if nur_beschreibung else ANWEISUNG,
                          "images": [bild_b64]}],
            "stream": False,
            "think": False,
            "format": SCHEMA,
            "options": optionen,
            "keep_alive": "10m",
        },
        timeout=(10, zeitgrenze),
    )
    if not antwort.ok:
        meldung = f"Ollama meldet {antwort.status_code}: {antwort.text[:300]}"
        if "repeat" in antwort.text or "prediction aborted" in antwort.text:
            raise Wiederholung(meldung)
        raise RuntimeError(meldung)
    inhalt = antwort.json()["message"].get("content", "")
    try:
        ergebnis = json.loads(inhalt)
    except json.JSONDecodeError:
        ergebnis = {"abschrift": inhalt, "beschreibung": ""}
    ergebnis["sekunden"] = round(time.monotonic() - beginn, 1)
    return ergebnis


def ollama_antwortet(konf):
    """Kurze Probe nach einer Zeitüberschreitung: Antwortet das Bildmodell überhaupt noch?

    Eine Zeitüberschreitung kann am Bild liegen (das Modell schreibt zu lange) oder an Ollama (der Dienst
    hängt). Beantwortet das Modell eine Anfrage mit einem einzigen Token, liegt es am Bild. Die Probe darf
    120 Sekunden dauern, falls Ollama das Modell erst wieder laden muss.
    """
    ollama = konf["ollama"]
    try:
        antwort = requests.post(
            f"{ollama['adresse']}/api/generate",
            json={"model": ollama["bildmodell"], "prompt": "ok", "stream": False, "think": False,
                  "options": {"num_predict": 1}, "keep_alive": "10m"},
            timeout=(5, 120),
        )
        return antwort.ok
    except requests.RequestException:
        return False


def hoechste_temperatur():
    try:
        ausgabe = subprocess.run(["nvidia-smi", "--query-gpu=temperature.gpu", "--format=csv,noheader"],
                                 capture_output=True, text=True, timeout=20).stdout
        return max(int(z) for z in ausgabe.split())
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def abkuehlen(einst):
    grad = hoechste_temperatur()
    if grad < einst["temperatur_pause"]:
        return
    print(f"  {grad} °C, Pause bis unter {einst['temperatur_weiter']} °C", flush=True)
    while hoechste_temperatur() >= einst["temperatur_weiter"]:
        time.sleep(15)


def main():
    parser = argparse.ArgumentParser(description="Bilder der Zettel abschreiben")
    parser.add_argument("--hoechstens", type=int, help="höchstens so viele Bilder")
    parser.add_argument("--minuten", type=float, help="höchstens so lange")
    parser.add_argument("--stand", action="store_true", help="nur zählen")
    args = parser.parse_args()

    konf = lade_konfiguration()
    einst = {"kante": 1500, "temperatur_pause": 83, "temperatur_weiter": 70, "reihenfolge": [], "zeitgrenze": 300,
             **konf.get("abschrift", {})}
    daten = Path(konf["pfade"]["daten"])
    ziel = daten / "abschriften"
    ziel.mkdir(parents=True, exist_ok=True)
    bilder = bilder_der_reihe_nach(daten, einst["reihenfolge"])
    fehler_pfad = daten / "abschrift-fehler.json"
    fehler = json.loads(fehler_pfad.read_text(encoding="utf-8")) if fehler_pfad.exists() else {}
    # Einträge zu Bildern, die inzwischen doch abgeschrieben sind, aus der Fehlerliste nehmen
    veraltet = [n for n in fehler if (ziel / f"{n}.json").exists()]
    if veraltet and not args.stand:
        for n in veraltet:
            del fehler[n]
        fehler_pfad.write_text(json.dumps(fehler, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{len(veraltet)} erledigte Einträge aus {fehler_pfad.name} entfernt")
    offen = [b for b in bilder if not (ziel / f"{b[0]}.json").exists()
             and fehler.get(b[0], {}).get("versuche", 0) < 3]
    if fehler:
        aktiv = {n: f for n, f in fehler.items() if n not in veraltet}
        print(f"Bilder mit Fehlern: {len(aktiv)}, davon nur noch Beschreibung: "
              f"{sum(1 for f in aktiv.values() if f['versuche'] == 2)}, ganz ausgelassen: "
              f"{sum(1 for f in aktiv.values() if f['versuche'] >= 3)} (Liste in {fehler_pfad})")

    stand = Counter(b[3] for b in offen)
    fertig = sum(1 for b in bilder if (ziel / f"{b[0]}.json").exists())
    print(f"{len(bilder)} Bilder, {fertig} abgeschrieben, {len(offen)} offen: "
          + ", ".join(f"{bereich} {n}" for bereich, n in stand.most_common()))
    if args.stand or not offen:
        return

    sperre = open(LESESAAL_SPERRE, "a") if LESESAAL_SPERRE.parent.exists() else None  # noqa: SIM115
    if sperre:
        try:
            fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # Exit-Code 5: Sperre belegt, der Dirigent wartet und versucht es erneut
            print("Die Sperre des Lesesaals ist belegt, die Grafikkarten sind in Gebrauch. Später noch einmal.",
                  file=sys.stderr)
            sys.exit(5)

    stoppdatei = daten / "stopp"
    stoppdatei.unlink(missing_ok=True)
    ende = time.monotonic() + args.minuten * 60 if args.minuten else None
    zeitgrenze = einst["zeitgrenze"]
    erledigt, sekunden, beispiele, hintereinander = 0, 0.0, [], 0
    archive = {}
    try:
        for name, archiv, datei, bereich, _ in offen:
            if args.hoechstens and erledigt >= args.hoechstens:
                break
            if ende and time.monotonic() > ende:
                print("Zeit erreicht.")
                break
            if stoppdatei.exists():
                print("Stoppsignal erkannt.")
                stoppdatei.unlink(missing_ok=True)
                break
            abkuehlen(einst)
            if archiv not in archive:
                archive[archiv] = zipfile.ZipFile(archiv)
            bild_b64 = verkleinert(archive[archiv].read(datei), einst["kante"])
            if bild_b64 is None:
                (ziel / f"{name}.json").write_text(json.dumps({"uebersprungen": "animiert"}), encoding="utf-8")
                continue
            if fehler.get(name, {}).get("versuche", 0) >= 2:
                # dritter Versuch: nur Beschreibung und wichtigste Textstellen, kleineres Bild
                try:
                    ergebnis = frage_bildmodell(konf, verkleinert(archive[archiv].read(datei), 1000), zeitgrenze,
                                                nur_beschreibung=True)
                except (RuntimeError, requests.RequestException) as e3:
                    print(f"  Beschreibung von {name} gescheitert: {e3}", flush=True)
                    if isinstance(e3, Wiederholung):
                        # liegt am Bild: endgültig auslassen
                        fehler[name].update(versuche=3, meldung=str(e3)[:300])
                        fehler_pfad.write_text(json.dumps(fehler, ensure_ascii=False, indent=1), encoding="utf-8")
                        continue
                    if isinstance(e3, requests.Timeout):
                        if not ollama_antwortet(konf):
                            print(OLLAMA_HAENGT, flush=True)
                            break
                        # Ollama antwortet, nur dieses Bild nicht in der Zeitgrenze: endgültig auslassen
                        fehler[name].update(versuche=3, meldung=str(e3)[:300])
                        fehler_pfad.write_text(json.dumps(fehler, ensure_ascii=False, indent=1), encoding="utf-8")
                        continue
                    # sonst vermutlich Ollama: nicht gegen das Bild zählen
                    hintereinander += 1
                    if hintereinander >= 5:
                        print("Fünf Fehler hintereinander, Lauf beendet. Läuft Ollama noch?")
                        break
                    continue
                if ergebnis["abschrift"].strip():
                    ergebnis["abschrift"] = f"{AUSZUG}\n{ergebnis['abschrift']}"
                ergebnis["verfahren"] = "beschreibung"
                del fehler[name]
                fehler_pfad.write_text(json.dumps(fehler, ensure_ascii=False, indent=1), encoding="utf-8")
            else:
                try:
                    ergebnis = frage_bildmodell(konf, bild_b64, zeitgrenze)
                except (RuntimeError, requests.RequestException) as e1:
                    # Zweiter Versuch mit kleinerem Bild, bei einer Schleife zusätzlich gegen Wiederholungen;
                    # scheitert auch der, wird das Bild vermerkt und übersprungen.
                    schleife = isinstance(e1, Wiederholung)
                    if isinstance(e1, requests.Timeout) and not ollama_antwortet(konf):
                        print(f"  Fehler bei {name}: {e1}", flush=True)
                        print(OLLAMA_HAENGT, flush=True)
                        break
                    if ende and time.monotonic() + zeitgrenze > ende:
                        print(f"  Fehler bei {name}: {e1}; für einen zweiten Versuch reicht die Zeit nicht mehr", flush=True)
                        print("Zeit erreicht.")
                        break
                    print(f"  Fehler bei {name}: {e1}; neuer Versuch mit 1000 Pixeln"
                          + (" und Wiederholungsstrafe" if schleife else ""), flush=True)
                    try:
                        ergebnis = frage_bildmodell(konf, verkleinert(archive[archiv].read(datei), 1000), zeitgrenze,
                                                    schleife)
                    except (RuntimeError, requests.RequestException) as e2:
                        print(f"  Zweiter Versuch bei {name} gescheitert: {e2}", flush=True)
                        if isinstance(e2, requests.Timeout) and not ollama_antwortet(konf):
                            # Ollama hängt: das Bild nicht als Fehlversuch vermerken
                            print(OLLAMA_HAENGT, flush=True)
                            break
                        eintrag = fehler.setdefault(name, {"versuche": 0, "datei": datei, "bereich": bereich})
                        eintrag.update(versuche=eintrag["versuche"] + 1, meldung=str(e2)[:300])
                        fehler_pfad.write_text(json.dumps(fehler, ensure_ascii=False, indent=1), encoding="utf-8")
                        if isinstance(e2, (Wiederholung, requests.Timeout)):
                            # liegt am Bild (Schleife oder Zeitüberschreitung, obwohl Ollama antwortet):
                            # nicht als Ausfall von Ollama zählen, sondern weitermachen
                            continue
                        hintereinander += 1
                        if hintereinander >= 5:
                            print("Fünf Fehler hintereinander, Lauf beendet. Läuft Ollama noch?")
                            break
                        continue
            hintereinander = 0
            ergebnis.update(modell=konf["ollama"]["bildmodell"], bereich=bereich, datei=datei)
            (ziel / f"{name}.json").write_text(json.dumps(ergebnis, ensure_ascii=False, indent=1), encoding="utf-8")
            erledigt += 1
            sekunden += ergebnis["sekunden"]
            if len(beispiele) < 3 and ergebnis["abschrift"].strip():
                beispiele.append((name, bereich, ergebnis))
            print(f"  {erledigt}: {bereich} {name} {ergebnis['sekunden']:.0f} s, "
                  f"{len(ergebnis['abschrift'])} Zeichen: {ergebnis['beschreibung'][:70]}", flush=True)
    finally:
        for z in archive.values():
            z.close()

    if erledigt:
        print(f"\n{erledigt} Bilder in {sekunden / 60:.1f} Minuten, im Mittel {sekunden / erledigt:.1f} s")
    for name, bereich, ergebnis in beispiele:
        print(f"\n=== {bereich} {name}: {ergebnis['beschreibung']}\n{ergebnis['abschrift'][:800]}")


if __name__ == "__main__":
    main()
