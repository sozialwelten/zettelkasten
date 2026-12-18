"""Colloquium-Zusammenfassungen in den Zettelkasten holen und die toten Links auf colloquium.ifwo.eu umbiegen.

Aufruf:
  .venv/bin/python colloquium.py               zeigen, was passieren würde; ändert nichts
  .venv/bin/python colloquium.py --schreiben   kopieren, Hashtags ergänzen, Links umbiegen

Quelle sind die Notizen „Cllqm - …“ im Haupt-Vault (Ordner „IfWO und KzU/Colloquium“, ohne „Vorfassungen“). Den Haupt-Vault
nennt die Umgebungsvariable OBSIDIAN_VAULT, sonst [pfade] haupt_vault in config.lokal.toml. Sie
kommen nach Colloquium/ im Zettelkasten, ab dann gilt die Fassung dort; die alte bleibt als Archiv liegen. Eine
Notiz, die es im Ziel schon gibt, wird nicht überschrieben.

Hashtags: Welche Hashtags jede Notiz bekommt, steht in DATEN/colloquium_tags.tsv, je Zeile der Notizname ohne
„Cllqm - “, ein Tabulator und die Hashtags. Zwei Sonderzeilen: „* alle“ gilt für jede Notiz, „* im Text“ gilt für
jede Notiz, in deren Text das Wort mindestens zweimal steht (etwa Namen von Gesprächsbeteiligten). Die Auswahl ist
von Hand getroffen; das Skript erfindet keine Hashtags. Was eine Notiz schon trägt, wird nicht doppelt gesetzt. Die
neuen Hashtags kommen an die letzte Hashtag-Zeile.

Links: Jede Adresse auf colloquium.ifwo.eu in einer Zettelkasten-Notiz wird ein Link auf die passende Notiz,
[Text](Adresse) wird [[Ziel|Text]], eine Adresse ohne https:// bleibt als Text sichtbar: [[Ziel|Adresse]]. Sprungmarken bleiben als Text: „(Stelle 2:33:52)“, „(Kommentar 4)“.
Startseite, Feeds und Barcamp-Seite zeigen auf „Cllqm - Gesamtüberblick“. Unbekannte Adressen bleiben stehen
und werden gemeldet. Das Änderungsdatum der Zettel bleibt. Jede Änderung steht in DATEN/colloquium.tsv.
"""

import argparse
import os
import re
import shutil
from collections import Counter
from pathlib import Path

from einstellungen import lade_konfiguration
from register import schubladen

UNTERORDNER = Path("IfWO und KzU") / "Colloquium"  # im Haupt-Vault
ZIEL = "Colloquium"
PRAEFIX = "Cllqm - "
GESAMT = "Gesamtüberblick"
# letzter Teil der Adresse → Notiz (ohne „Cllqm - “)
FOLGEN = {
    "mensch-maschine-kommunikation": "Mensch-Maschine-Kommunikation",
    "metaphorum-rueckschau": "Metaphorum Rückschau",
    "kybernetik-und-management": "Kybernetik und Management",
    "metaphysik": "Metaphysik",
    "wissenschaftskommunikation-und-verlage": "Wissenschaftskommunikation und Verlage",
    "transkription-wissenschaftskommunikation-und-verlage": "Wissenschaftskommunikation und Verlage",
    "parasoziale-kommunikation": "Parasoziale Kommunikation",
    "transkription-parasoziale-beobachtungsverhaeltnisse": "Parasoziale Kommunikation",
    "wissenschaft-ohne-organisationszwang": "Wissenschaft ohne Organisationszwang",
    "professionalitaetsmagie-und-massenmedien": "Professionalitätsmagie und Massenmedien",
    "transkription-professionalitaetsmagie-und-massenmedien": "Professionalitätsmagie und Massenmedien",
    "logik-der-forschung-ii-universalienproblem": "Logik der Forschung I und II",
    "logik-der-forschung-iii-konventionalismus": "Logik der Forschung III",
    "logik-der-forschung-iv-abbruch": "Logik der Forschung IV",
    "institutionalisierte-wirkmaechtigkeit": "Institutionalisierte Wirkmächtigkeit",
    "die-unterkomplexe-reflexion-des-speicherproblems": "Reflexion Speicherproblem",
    "zwischen-den-jahren": "Web und Wear",
    "parasoziale-tafelbilder": "Parasoziale Tafelbilder",
    "offene-ziele": "Offene Ziele",
    "vorbereitungen-zur-metaphorum-konferenz": "Konferenzplanung Metaphorum",
    "patternarbeit-tweetupzrh": "Patternarbeit",
    "dezentrale-produktion": "Dezentrale Produktion",
    "informationsverarbeitung": "Informationserarbeitung",
    "netz-und-netzwerk": "Netz und Netzwerk",
    "ohne-titel": "Ohne Titel",
    "psychische-systeme": "Psychische Systeme",
    "systemvertrauen-und-netzwerke": "Systemvertrauen und Netzwerke",
    "soziale-grundlagen-von-vertrauen": "Soziale Grundlagen von Vertrauen",
}
UEBERSICHT = {"", "feed", "feed/mp3", "feed/m4a", "Barcamp-Open-Science-2021.html"}
UNSICHER = {"wissenschaftskommunikation-und-verlage", "transkription-wissenschaftskommunikation-und-verlage",
            "transkription-parasoziale-beobachtungsverhaeltnisse"}
ADRESSE = re.compile(r"(?<![\w@./|\[-])(?:https?://)?(?:www\.)?colloquium\.ifwo\.eu(?:/[^\s)\]>\"]*)?")
MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://(?:www\.)?colloquium\.ifwo\.eu[^)\s]*)\)")
SCHLUSS = ".,;:!?"
IM_TEXT_MINDESTENS = 2
HASHTAG = re.compile(r"(?<![\w/#&=?.])#([^\W\d][\w/-]*)")


def ziel_von(adresse):
    """(Notizname oder None, Zusatz, unsicher) für eine Adresse."""
    pfad, _, marke = adresse.partition("#")
    pfad = re.sub(r"^(?:https?://)?(?:www\.)?colloquium\.ifwo\.eu/?", "", pfad).strip("/")
    zusatz = ""
    if marke.startswith("t="):
        zusatz = f" (Stelle {marke[2:].split('.')[0]})"
    elif marke.startswith("comment-"):
        zusatz = f" (Kommentar {marke[8:]})"
    if pfad in UEBERSICHT:
        return PRAEFIX + GESAMT, zusatz, False
    letzter = pfad.split("/")[-1]
    if letzter in FOLGEN:
        return PRAEFIX + FOLGEN[letzter], zusatz, letzter in UNSICHER
    return None, "", False


def umbiegen(text):
    """Text mit umgebogenen Links und Liste der Änderungen [(alt, neu, unsicher)]; unbekannte bleiben."""
    aenderungen = []

    def markdown(m):
        ziel, zusatz, unsicher = ziel_von(m.group(2))
        if not ziel:
            return m.group(0)
        neu = f"[[{ziel}|{m.group(1)}]]{zusatz}" if m.group(1) else f"[[{ziel}]]{zusatz}"
        aenderungen.append((m.group(0), neu, unsicher))
        return neu

    def nackt(m):
        adresse = m.group(0)
        rest = ""
        while adresse and adresse[-1] in SCHLUSS:
            adresse, rest = adresse[:-1], adresse[-1] + rest
        ziel, zusatz, unsicher = ziel_von(adresse)
        if not ziel:
            return m.group(0)
        # Adresse ohne https:// ist eine Erwähnung im Text: sichtbar lassen
        neu = f"[[{ziel}]]{zusatz}{rest}" if "://" in adresse else f"[[{ziel}|{adresse}]]{zusatz}{rest}"
        aenderungen.append((m.group(0), neu, unsicher))
        return neu

    text = MD_LINK.sub(markdown, text)
    text = ADRESSE.sub(nackt, text)
    return text, aenderungen


def zettelkasten_notizen(vault):
    """Alle Notizen des Zettelkastens außerhalb von Colloquium/."""
    return [p for ordner, pfade in schubladen(vault).items() if ordner.split("/")[0] != ZIEL for p in pfade]


def lade_auswahl(datei, namen):
    """Hashtag-Auswahl lesen: {Notiz: [Tags]}, Tags für alle, Tags bei Nennung im Text."""
    if not datei.exists():
        raise SystemExit(f"Hashtag-Auswahl fehlt: {datei}")
    je, alle, im_text = {}, [], []
    for nr, zeile in enumerate(datei.read_text(encoding="utf-8").splitlines(), 1):
        if not zeile.strip() or zeile.startswith("#"):
            continue
        name, _, tags = zeile.partition("\t")
        tags = HASHTAG.findall(tags)
        if not tags:
            raise SystemExit(f"{datei.name}, Zeile {nr}: keine Hashtags")
        if name == "* alle":
            alle += tags
        elif name == "* im Text":
            im_text += tags
        elif PRAEFIX + name in namen:
            je[PRAEFIX + name] = tags
        else:
            raise SystemExit(f"{datei.name}, Zeile {nr}: keine Notiz „{PRAEFIX + name}“")
    return je, alle, im_text


def hashtags_fuer(p, text, je, alle, im_text):
    vorhanden = {t.casefold() for t in HASHTAG.findall(text)}
    klein = text.casefold()
    kandidaten = alle + je.get(p.stem, []) + [
        t for t in im_text
        if len(re.findall(rf"(?<!\w){re.escape(t.casefold())}(?!\w)", klein)) >= IM_TEXT_MINDESTENS]
    neu = []
    for t in kandidaten:
        if t.casefold() not in vorhanden:
            vorhanden.add(t.casefold())
            neu.append(t)
    return neu


def mit_hashtags(text, neue):
    """Neue Hashtags an die letzte Hashtag-Zeile anhängen, sonst eine Zeile anfügen."""
    zeilen = text.rstrip("\n").split("\n")
    for i in range(len(zeilen) - 1, -1, -1):
        if re.match(r"^#[^\W\d]", zeilen[i]):
            zeilen[i] = zeilen[i].rstrip() + " " + " ".join("#" + t for t in neue)
            return "\n".join(zeilen) + "\n"
    return "\n".join(zeilen) + "\n\n" + " ".join("#" + t for t in neue) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Colloquium-Notizen übernehmen und Links umbiegen")
    parser.add_argument("--schreiben", action="store_true", help="wirklich schreiben")
    args = parser.parse_args()

    konf = lade_konfiguration()
    vault = Path(konf["pfade"]["vault"])
    daten = Path(konf["pfade"]["daten"])
    haupt = os.environ.get("OBSIDIAN_VAULT") or konf["pfade"].get("haupt_vault")
    if not haupt:
        raise SystemExit("Haupt-Vault unbekannt: OBSIDIAN_VAULT setzen oder [pfade] haupt_vault in config.lokal.toml")
    QUELLE = Path(haupt).expanduser() / UNTERORDNER
    notizen = sorted(QUELLE.glob(PRAEFIX + "*.md"))
    namen = {p.stem for p in notizen}
    if not notizen:
        raise SystemExit(f"Keine Notizen in {QUELLE}")
    fehlen = sorted({PRAEFIX + v for v in FOLGEN.values()} | {PRAEFIX + GESAMT})
    fehlen = [f for f in fehlen if f not in namen]
    if fehlen:
        raise SystemExit("Ziele ohne Notiz: " + ", ".join(fehlen))

    je, alle, im_text = lade_auswahl(daten / "colloquium_tags.tsv", namen)
    alle_notizen = zettelkasten_notizen(vault)
    print(f"{len(notizen)} Colloquium-Notizen, {len(je)} mit eigener Hashtag-Auswahl, "
          f"{len(alle_notizen)} Zettelkasten-Notizen durchsucht")

    # Links umbiegen (erst berechnen)
    zettel, unbekannt = {}, Counter()
    for p in alle_notizen:
        alt = p.read_text(encoding="utf-8")
        if "colloquium.ifwo.eu" not in alt:
            continue
        neu, aenderungen = umbiegen(alt)
        for a in ADRESSE.findall(neu):
            unbekannt[a] += 1
        if aenderungen:
            zettel[p] = (neu, aenderungen)
    links = sum(len(a) for _, a in zettel.values())
    unsicher = Counter(e for _, a in zettel.values() for _, e, u in a if u)
    print(f"Links: {links} in {len(zettel)} Zetteln umzubiegen, davon unsicher {sum(unsicher.values())}")
    for e, k in unsicher.most_common():
        print(f"  unsicher: {e} ({k}x)")
    for a, k in unbekannt.most_common():
        print(f"  unbekannt, bleibt stehen: {a} ({k}x)")

    # Hashtags je Notiz
    print("Neue Hashtags je Notiz:")
    plan = {}
    for p in notizen:
        plan[p] = hashtags_fuer(p, p.read_text(encoding="utf-8"), je, alle, im_text)
        print(f"  {p.stem.removeprefix(PRAEFIX)}: " + (" ".join("#" + t for t in plan[p]) or "(keine)"))

    if not args.schreiben:
        print("Nichts geschrieben. Zum Schreiben mit --schreiben aufrufen.")
        return

    ziel = vault / ZIEL
    ziel.mkdir(exist_ok=True)
    protokoll = open(daten / "colloquium.tsv", "a", encoding="utf-8")
    kopiert = 0
    for p in notizen:
        dorthin = ziel / p.name
        if dorthin.exists():
            print(f"  schon da, bleibt: {p.name}")
            continue
        shutil.copy2(p, dorthin)
        if plan[p]:
            zeit = dorthin.stat().st_mtime
            dorthin.write_text(mit_hashtags(dorthin.read_text(encoding="utf-8"), plan[p]), encoding="utf-8")
            os.utime(dorthin, (zeit, zeit))
        protokoll.write(f"kopiert\t{p}\t{dorthin}\t{' '.join(plan[p])}\n")
        kopiert += 1
    for p, (neu, aenderungen) in zettel.items():
        zeit = p.stat().st_mtime
        p.write_text(neu, encoding="utf-8")
        os.utime(p, (zeit, zeit))
        for alt, ersatz, _ in aenderungen:
            protokoll.write(f"link\t{p.relative_to(vault)}\t{alt}\t{ersatz}\n")
    protokoll.close()
    print(f"{kopiert} Notizen nach {ziel}, {links} Links in {len(zettel)} Zetteln umgebogen. "
          f"Protokoll: {daten / 'colloquium.tsv'}")


if __name__ == "__main__":
    main()
