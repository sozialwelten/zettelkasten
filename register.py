"""Je Schublade des Zettelkasten-Vaults eine Registernotiz mit Hashtags, dazu eine Übersicht.

Aufruf:
  .venv/bin/python register.py

Gelesen wird der Vault selbst, also die Hashtags, wie sie jetzt in den Notizen stehen, eigene und vom Modell
ergänzte, auch nach Änderungen in Obsidian. Eine Schublade ist ein Ordner mit Notizen, etwa Soziologie,
Soziologie/Kartei oder Twitter/adloquii. Geschrieben wird nur in den Ordner Register/; seine Notizen sind
Wegweiser, keine Zettel, und werden bei jedem Aufruf ganz neu geschrieben.

Je Register:
  kennzeichnende Hashtags: in dieser Schublade deutlich häufiger als im ganzen Vault (mindestens doppelt so
  häufig und in mindestens drei Notizen), geordnet nach Gewicht
  häufigste Hashtags: nach Zahl der Notizen, ohne die schon genannten
  bei historischen Quellen (Twitter) zusätzlich Zahl der Notizen und Zeitraum nach dem Änderungsdatum der
  Notizen, das schreiben.py auf den ersten Beitrag setzt
Ein Hashtag zählt einmal je Notiz. Schreibweisen, die sich nur in Groß- und Kleinschreibung unterscheiden,
gelten als ein Hashtag; angezeigt wird die häufigste.
"""

import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from abschreiben import lade_konfiguration
from einlesen import ANHAENGE

REGISTER = "Register"
HISTORISCH = ("Twitter",)            # oberste Ordner, deren Register Zahl und Zeitraum zeigen
KENNZEICHNEND_HOECHSTENS = 40
HAEUFIG_HOECHSTENS = 40
MINDESTENS_NOTIZEN = 3
MINDESTENS_FAKTOR = 2.0
# wie Obsidian: kein reiner Zahlen-Tag, nicht mitten in einem Wort oder Link (etwa seite.html#abschnitt)
HASHTAG = re.compile(r"(?<![\w/#&=?.])#([^\W\d][\w/-]*)")


def schubladen(vault):
    """{Ordner relativ zum Vault: [Pfade der Notizen]} ohne Zubehör, Register und versteckte Ordner."""
    je = defaultdict(list)
    for pfad in vault.rglob("*.md"):
        teile = pfad.relative_to(vault).parts
        if len(teile) < 2 or teile[0] in (ANHAENGE, REGISTER) or any(t.startswith(".") for t in teile):
            continue
        je[str(pfad.parent.relative_to(vault))].append(pfad)
    return je


def tags_von(pfad, schreibweisen):
    gefunden = set()
    for tag in HASHTAG.findall(pfad.read_text(encoding="utf-8", errors="replace")):
        tag = tag.rstrip("/-_")
        schreibweisen[tag.casefold()][tag] += 1
        gefunden.add(tag.casefold())
    return gefunden


def registername(ordner):
    return f"{REGISTER} " + ordner.replace("/", " ")


def main():
    konf = lade_konfiguration()
    vault = Path(konf["pfade"]["vault"])
    je = schubladen(vault)
    schreibweisen = defaultdict(Counter)
    tags = {ordner: [tags_von(p, schreibweisen) for p in pfade] for ordner, pfade in je.items()}
    gesamt = Counter(t for liste in tags.values() for menge in liste for t in menge)
    alle = sum(len(liste) for liste in tags.values())
    anzeige = {t: s.most_common(1)[0][0] for t, s in schreibweisen.items()}

    ziel = vault / REGISTER
    ziel.mkdir(exist_ok=True)
    heute = f"{datetime.now():%d.%m.%Y}"
    uebersicht = []
    for ordner in sorted(je):
        hier = Counter(t for menge in tags[ordner] for t in menge)
        n = len(tags[ordner])
        gewicht = {}
        for t, k in hier.items():
            faktor = (k / n) / (gesamt[t] / alle)
            if k >= MINDESTENS_NOTIZEN and faktor >= MINDESTENS_FAKTOR:
                gewicht[t] = k * math.log(faktor)
        kennzeichnend = sorted(gewicht, key=lambda t: -gewicht[t])[:KENNZEICHNEND_HOECHSTENS]
        haeufig = [t for t, _ in hier.most_common() if t not in kennzeichnend][:HAEUFIG_HOECHSTENS]

        kopf = [REGISTER, ordner, f"erstellt {heute}"]
        historisch = ordner.split("/")[0] in HISTORISCH
        if historisch:
            daten = sorted(datetime.fromtimestamp(p.stat().st_mtime) for p in je[ordner])
            zeitraum = f"{daten[0]:%m.%Y} bis {daten[-1]:%m.%Y}"
            kopf += [f"{n} Notizen", zeitraum]
        zeilen = [" · ".join(kopf), ""]
        if kennzeichnend:
            zeilen += ["**Kennzeichnend**", "", " ".join("#" + anzeige[t] for t in kennzeichnend), ""]
        if haeufig:
            zeilen += ["**Häufig**", "", " ".join("#" + anzeige[t] for t in haeufig), ""]
        if not kennzeichnend and not haeufig:
            zeilen += ["Keine Hashtags.", ""]
        zeilen.append("Zurück zur Übersicht: [[Register]]")
        (ziel / f"{registername(ordner)}.md").write_text("\n".join(zeilen) + "\n", encoding="utf-8")
        eintrag = f"- [[{registername(ordner)}]]"
        if historisch:
            eintrag += f" · {n} Notizen, {zeitraum}"
        uebersicht.append(eintrag)
        print(f"{registername(ordner)}: {len(kennzeichnend)} kennzeichnend, {len(haeufig)} häufig")

    text = [f"{REGISTER} · erstellt {heute}", "",
            "Je Schublade die kennzeichnenden und die häufigsten Hashtags. Die Register sind Wegweiser, keine "
            "Zettel; register.py schreibt sie bei jedem Aufruf neu.", ""] + uebersicht
    (ziel / f"{REGISTER}.md").write_text("\n".join(text) + "\n", encoding="utf-8")
    print(f"{len(je) + 1} Notizen nach {ziel}")


if __name__ == "__main__":
    main()
