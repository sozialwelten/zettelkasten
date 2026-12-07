"""Geschriebene Notizen in den Ordner verschieben, den schreiben.py heute wählen würde.

Aufruf:
  .venv/bin/python umordnen.py --stand     zählen, was wohin umzöge, und verwaiste Notizen suchen; ändert nichts
  .venv/bin/python umordnen.py             umziehen und DATEN/geschrieben.json nachführen

Der Ordner einer Notiz kommt aus schreiben.ablage(): Twitter nach Konto unter Twitter/, alles andere nach
Bereich. Verschoben wird innerhalb des Vaults, Inhalt und Änderungsdatum bleiben. Einzige Ausnahme: Stand der alte
Ordner als Bereich vorn in der Kopfzeile, wird dort der neue Bereich eingesetzt. Der Name folgt derselben Regel wie
beim Schreiben: Ein Datum, das nur wegen eines Gleichstands im alten Ordner angehängt war, fällt weg, wenn
der Name im Zielordner frei ist. Leer gewordene Ordner werden entfernt.

Verwaist ist eine Notiz, die im Vault liegt, aber in keinem Eintrag von geschrieben.json steht, etwa nach
einem abgebrochenen Schreiblauf. Ist sie Byte für Byte gleich einer eingetragenen Notiz, ist sie ein Doppel
und wandert nach DATEN/verwaist/ (aus dem Vault heraus, nicht gelöscht). Alle anderen bleiben, wo sie sind;
ihre Pfade stehen in DATEN/verwaist.txt. Die Ordner Zubehör, Register und Colloquium und versteckte Ordner wie
.obsidian zählen nicht; Colloquium füllt colloquium.py aus dem Haupt-Vault, nicht aus den Exporten.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
from collections import Counter
from pathlib import Path

from abschreiben import lade_konfiguration
from einlesen import ANHAENGE
from colloquium import ZIEL as COLLOQUIUM
from register import REGISTER
from schreiben import ablage, freier_pfad, speichere_register


DATUM_ZUSATZ = re.compile(r" \(\d\d\.\d\d\.\d{4}\)( \d+)?$")


def pruefsumme(pfad):
    return hashlib.sha256(pfad.read_bytes()).hexdigest()


def notizen(vault):
    for pfad in vault.rglob("*.md"):
        teile = pfad.relative_to(vault).parts
        if teile[0] in (ANHAENGE, REGISTER, COLLOQUIUM) or any(t.startswith(".") for t in teile):
            continue
        yield pfad


def kopf_nachfuehren(pfad, alter_bereich, bereich):
    """Steht der alte Ordner als Bereich vorn in der Kopfzeile, kommt der neue Bereich hinein.

    Das betrifft neu eingeordnete Notizen (einordnen.py), bei denen Ordner und Bereich übereinstimmten. Das
    Änderungsdatum bleibt das des ersten Beitrags.
    """
    if alter_bereich == bereich:
        return
    text = pfad.read_text(encoding="utf-8")
    if not text.startswith(f"{alter_bereich} · "):
        return
    zeit = pfad.stat().st_mtime
    pfad.write_text(f"{bereich} · " + text[len(alter_bereich) + 3:], encoding="utf-8")
    os.utime(pfad, (zeit, zeit))


def verwaiste(vault, register, daten, stand):
    eingetragen = set(register.values())
    waisen = [p for p in notizen(vault) if str(p.relative_to(vault)) not in eingetragen]
    if not waisen:
        return 0, 0
    # nur eingetragene Notizen derselben Größe vergleichen, das spart das Lesen von 26.000 Dateien
    groessen = {p.stat().st_size for p in waisen}
    summen = set()
    for rel in eingetragen:
        p = vault / rel
        if p.exists() and p.stat().st_size in groessen:
            summen.add(pruefsumme(p))
    doppel = [p for p in waisen if pruefsumme(p) in summen]
    andere = [p for p in waisen if p not in doppel]
    if not stand:
        for p in doppel:
            ziel = daten / "verwaist" / p.relative_to(vault)
            ziel.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(p, ziel)
    liste = daten / "verwaist.txt"
    if andere:
        liste.write_text("".join(f"{p.relative_to(vault)}\n" for p in andere), encoding="utf-8")
    elif liste.exists() and not stand:
        liste.unlink()
    return len(doppel), len(andere)


def main():
    parser = argparse.ArgumentParser(description="Geschriebene Notizen in ihren heutigen Ordner verschieben")
    parser.add_argument("--stand", action="store_true", help="nur zählen, nichts verschieben")
    args = parser.parse_args()

    konf = lade_konfiguration()
    daten = Path(konf["pfade"]["daten"])
    vault = Path(konf["pfade"]["vault"])
    register_pfad = daten / "geschrieben.json"
    register = json.loads(register_pfad.read_text(encoding="utf-8"))
    with open(daten / "einheiten.jsonl", encoding="utf-8") as f:
        einheiten = {e["kennung"]: e for e in map(json.loads, f)}

    doppel, andere = verwaiste(vault, register, daten, args.stand)
    print(f"Verwaist: {doppel} Doppel einer eingetragenen Notiz"
          + (" (bleiben bei --stand liegen)" if args.stand else f" (nach {daten / 'verwaist'})")
          + f", {andere} andere" + (f" (Liste in {daten / 'verwaist.txt'})" if andere else ""))

    umzuege, fehlen, quellen = Counter(), 0, set()
    try:
        for n, (kennung, rel) in enumerate(list(register.items()), 1):
            einheit = einheiten.get(kennung)
            alt = vault / rel
            if einheit is None or not alt.exists():
                fehlen += 1
                continue
            anreicherung = daten / "anreicherung" / f"{kennung}.json"
            bereich = einheit["bereich"]
            if anreicherung.exists():
                bereich = json.loads(anreicherung.read_text(encoding="utf-8")).get("bereich", bereich)
            ziel = ablage(einheit, bereich)
            von = str(Path(rel).parent)
            if Path(von) == Path(ziel):
                continue
            umzuege[(von, ziel)] += 1
            if args.stand:
                continue
            ordner = vault / ziel
            ordner.mkdir(parents=True, exist_ok=True)
            # ein Datum, das nur wegen eines Namensgleichstands im alten Ordner dazukam, fällt weg, wenn es geht
            neu = freier_pfad(ordner, DATUM_ZUSATZ.sub("", alt.stem), einheit["von"])
            os.rename(alt, neu)  # im selben Dateisystem: Änderungsdatum bleibt
            kopf_nachfuehren(neu, von, bereich)
            register[kennung] = str(neu.relative_to(vault))
            quellen.add(alt.parent)
            if n % 2000 == 0:
                speichere_register(register_pfad, register)
    finally:
        if not args.stand:
            speichere_register(register_pfad, register)

    for ordner in sorted(quellen, key=lambda p: len(p.parts), reverse=True):
        try:
            ordner.rmdir()  # nur wenn leer
        except OSError:
            pass
    tun = "zögen um" if args.stand else "umgezogen"
    print(f"{sum(umzuege.values())} Notizen {tun}:")
    for (von, ziel), anzahl in sorted(umzuege.items(), key=lambda x: -x[1]):
        print(f"  {von} → {ziel}: {anzahl}")
    if fehlen:
        print(f"{fehlen} Einträge ohne Datei im Vault oder ohne Einheit, übergangen")


if __name__ == "__main__":
    main()
