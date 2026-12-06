"""Einheiten eines Bereichs, meist „ungeordnet“, mit dem Sprachmodell neu einem Bereich zuordnen.

Aufruf:
  .venv/bin/python einordnen.py --stand                    zählen: wie viele warten, wie viele sind neu eingeordnet
  .venv/bin/python einordnen.py --hoechstens 20            20 Einheiten einordnen, die Verteilung zeigen
  .venv/bin/python einordnen.py --minuten 240              vier Stunden lang einordnen
  .venv/bin/python einordnen.py --aus ungeordnet           Ausgangsbereich, Vorgabe ungeordnet
  .venv/bin/python einordnen.py --aus Verein --plattform mastodon   nur Einheiten dieser Plattform

Eingeordnet werden nur Einheiten, deren Bereich das Modell gewählt hat (Bereich „offen“ beim Einlesen), nie die
fest zugeordneten Konten wie @verein. Danach zieht umordnen.py die geschriebenen Notizen in ihren neuen Ordner.

Gedacht für einen zweiten Durchgang nach der Anreicherung: Ändern sich in config.toml unter
[anreicherung.bereiche] Bereiche oder ihre Beschreibungen, ordnet dieses Programm die Einheiten aus dem
Ausgangsbereich neu ein. Das Modell bekommt
Konto, Datum, Art, Hashtags, Titel, Lesefassung und den Anfang des Textes samt Abschriften und wählt genau
einen Bereich aus der Liste, einfache Beiträge dürfen auch in die Bereiche aus [anreicherung.bereiche_beitrag].

Das Ergebnis steht in derselben Datei DATEN/anreicherung/<kennung>.json: „bereich“ bekommt den neuen Wert,
„bereich_vorher“ den alten, „eingeordnet“ das Datum. Jede Einheit wird genau einmal eingeordnet, auch wenn sie
im Ausgangsbereich bleibt. schreiben.py liest danach den neuen Bereich.

Anhalten mit DATEN/stopp, Temperaturpause und Sperre gegen den Lesesaal wie bei abschreiben.py und
anreichern.py. Ist die Sperre belegt, endet das Programm mit Exit-Code 5.
"""

import argparse
import fcntl
import json
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from abschreiben import LESESAAL_SPERRE, abkuehlen, lade_konfiguration
from anreichern import (OllamaNichtErreichbar, UnbrauchbareAntwort, bereiche_fuer, frage_modell, kopfzeilen,
                        lies_abschriften, quelltext)

WOERTER_HOECHSTENS = 400   # für die Wahl des Bereichs reicht der Anfang; kürzer heißt schneller


def anweisung(einheit, anreicherung, text, bereiche):
    tags = list(dict.fromkeys(list(einheit.get("hashtags", [])) + list(anreicherung.get("hashtags_neu", []))))
    zeilen = [
        f"Eine Einheit aus meinem Zettelkasten: Art {einheit['art']}, Konto @{einheit['konto']}, "
        f"{einheit['von'][:10]}.",
        f"Titel: {anreicherung.get('titel', '')}",
        f"Hashtags: {', '.join(tags) or 'keine'}",
    ]
    if anreicherung.get("lesefassung"):
        zeilen.append(f"Lesefassung: {anreicherung['lesefassung']}")
    zeilen += ["", " ".join(text.split(" ")[:WOERTER_HOECHSTENS]), "", "---",
               "bereich: Wähle genau einen Bereich aus dieser Liste, nach dem Thema des Textes. "
               "Im Zweifel „ungeordnet“."]
    zeilen += [f"- {name}: {beschreibung}" for name, beschreibung in bereiche.items()]
    return "\n".join(zeilen)


def schreibe(pfad, daten):
    neu = pfad.with_suffix(".json.neu")
    neu.write_text(json.dumps(daten, ensure_ascii=False, indent=1), encoding="utf-8")
    neu.replace(pfad)


def main():
    parser = argparse.ArgumentParser(description="Einheiten eines Bereichs neu einordnen")
    parser.add_argument("--aus", default="ungeordnet", help="Ausgangsbereich, Vorgabe ungeordnet")
    parser.add_argument("--hoechstens", type=int, help="höchstens so viele Einheiten")
    parser.add_argument("--minuten", type=float, help="höchstens so lange")
    parser.add_argument("--stand", action="store_true", help="nur zählen")
    parser.add_argument("--plattform", choices=["mastodon", "twitter", "karte"], help="nur Einheiten dieser Plattform")
    args = parser.parse_args()

    konf = lade_konfiguration()
    einst = {"kopfzeile_ab": 25, "temperatur_pause": 83, "temperatur_weiter": 70, **konf["anreicherung"],
             **{k: v for k, v in konf.get("abschrift", {}).items() if k.startswith("temperatur")}}
    daten = Path(konf["pfade"]["daten"])
    ordner = daten / "anreicherung"
    with open(daten / "einheiten.jsonl", encoding="utf-8") as f:
        einheiten = {e["kennung"]: e for e in map(json.loads, f)}
    offen, neu = [], Counter()
    for kennung, e in einheiten.items():
        pfad = ordner / f"{kennung}.json"
        if not pfad.exists() or e["bereich"] != "offen":
            continue  # fest zugeordnete Konten wählt kein Modell
        if args.plattform and e.get("plattform", "mastodon") != args.plattform:
            continue
        a = json.loads(pfad.read_text(encoding="utf-8"))
        if a.get("bereich_vorher") == args.aus:
            neu[a.get("bereich", "?")] += 1
        elif a.get("bereich", e["bereich"]) == args.aus:
            offen.append((e, pfad, a))
    print(f"Bereich {args.aus}: {len(offen)} warten, {sum(neu.values())} neu eingeordnet"
          + (": " + ", ".join(f"{b} {n}" for b, n in neu.most_common()) if neu else ""))
    if args.stand or not offen:
        return

    sperre = open(LESESAAL_SPERRE, "a")  # noqa: SIM115
    try:
        fcntl.flock(sperre, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Die Sperre des Lesesaals ist belegt, die Grafikkarten sind in Gebrauch. Später noch einmal.",
              file=sys.stderr)
        sys.exit(5)

    abschriften = lies_abschriften(daten / "abschriften")
    kopf = kopfzeilen(abschriften, einst["kopfzeile_ab"])
    stoppdatei = daten / "stopp"
    stoppdatei.unlink(missing_ok=True)
    ende = time.monotonic() + args.minuten * 60 if args.minuten else None
    offen.sort(key=lambda t: t[0]["von"])
    ergebnis, sekunden, fehler_hintereinander = Counter(), 0.0, 0
    for e, pfad, a in offen:
        if args.hoechstens and sum(ergebnis.values()) >= args.hoechstens:
            break
        if ende and time.monotonic() > ende:
            print("Zeit erreicht.")
            break
        if stoppdatei.exists():
            print("Stoppsignal erkannt.")
            stoppdatei.unlink(missing_ok=True)
            break
        abkuehlen(einst)
        bereiche = bereiche_fuer(e, einst)
        text, _ = quelltext(e, abschriften, kopf)
        form = {"type": "object", "properties": {"bereich": {"type": "string", "enum": list(bereiche)}},
                "required": ["bereich"]}
        try:
            antwort, dauer = frage_modell(konf, anweisung(e, a, text, bereiche), form)
        except OllamaNichtErreichbar as fehler:
            print(f"Abbruch: {fehler}", file=sys.stderr)
            sys.exit(1)
        except UnbrauchbareAntwort as fehler:
            fehler_hintereinander += 1
            print(f"  {e['kennung']}: {fehler}")
            if fehler_hintereinander >= 3:
                print("Drei Fehler hintereinander, Ende.", file=sys.stderr)
                sys.exit(1)
            continue
        fehler_hintereinander = 0
        bereich = antwort.get("bereich") if antwort.get("bereich") in bereiche else args.aus
        a.update(bereich=bereich, bereich_vorher=args.aus, eingeordnet=datetime.now().isoformat(timespec="seconds"))
        schreibe(pfad, a)
        ergebnis[bereich] += 1
        sekunden += dauer
        anzahl = sum(ergebnis.values())
        if anzahl % 100 == 0:
            print(f"  {anzahl} eingeordnet, im Schnitt {sekunden / anzahl:.1f} s", flush=True)
    anzahl = sum(ergebnis.values())
    if anzahl:
        print(f"{anzahl} eingeordnet in {sekunden / 60:.0f} min, im Schnitt {sekunden / anzahl:.1f} s: "
              + ", ".join(f"{b} {n}" for b, n in ergebnis.most_common()))


if __name__ == "__main__":
    main()
