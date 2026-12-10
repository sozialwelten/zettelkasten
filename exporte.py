"""Mastodon-Exporte finden, egal wie sie heißen oder liegen.

Durchsucht einen Ordner samt Unterordnern nach Zip-Dateien mit outbox.json und actor.json.
Das Konto steht in actor.json, der Zeitpunkt des Exports im Zeitstempel von outbox.json
innerhalb der Zip. Je Konto gilt der jüngste Export.

Ein Nachtrag (siehe holen.py) ist eine Zip mit nachtrag.json statt outbox.json. Er enthält Beiträge, die nach
dem jüngsten Export entstanden sind, und gilt deshalb nicht als Export.
"""

import json
import zipfile
from datetime import datetime
from pathlib import Path


def lies_kopf(pfad):
    """(konto, zeitpunkt) eines Mastodon-Exports oder None, wenn die Zip keiner ist."""
    try:
        with zipfile.ZipFile(pfad) as z:
            try:
                outbox = z.getinfo("outbox.json")
                actor = json.loads(z.read("actor.json"))
            except KeyError:
                return None
    except (zipfile.BadZipFile, OSError):
        return None
    konto = actor.get("preferredUsername") or pfad.stem
    return konto, datetime(*outbox.date_time)


def neueste_exporte(wurzel):
    """Je Konto der jüngste Export unter wurzel, sortiert nach Konto: [Path, ...]."""
    wurzel = Path(wurzel)
    if wurzel.is_file():
        return [wurzel]
    bester = {}
    for pfad in sorted(wurzel.rglob("*.zip")):
        kopf = lies_kopf(pfad)
        if kopf is None:
            continue
        konto, zeitpunkt = kopf
        if konto not in bester or zeitpunkt > bester[konto][0]:
            bester[konto] = (zeitpunkt, pfad)
    return [bester[k][1] for k in sorted(bester)]


def lies_nachtrag(pfad):
    """(konto, Aktivitäten, Dateinamen) eines Nachtrags oder None, wenn die Zip keiner ist."""
    try:
        with zipfile.ZipFile(pfad) as z:
            try:
                daten = json.loads(z.read("nachtrag.json"))
            except KeyError:
                return None
            return daten.get("konto") or Path(pfad).stem, daten.get("orderedItems", []), set(z.namelist())
    except (zipfile.BadZipFile, OSError):
        return None


def nachtraege(wurzel):
    """Je Konto der jüngste Nachtrag unter wurzel: {konto: Path}."""
    wurzel = Path(wurzel)
    if wurzel.is_file():
        return {}
    bester = {}
    for pfad in sorted(wurzel.rglob("*.zip")):
        try:
            with zipfile.ZipFile(pfad) as z:
                kopf = z.getinfo("nachtrag.json")
                konto = json.loads(z.read("nachtrag.json")).get("konto") or pfad.stem
        except (KeyError, zipfile.BadZipFile, OSError):
            continue
        zeitpunkt = datetime(*kopf.date_time)
        if konto not in bester or zeitpunkt > bester[konto][0]:
            bester[konto] = (zeitpunkt, pfad)
    return {k: v[1] for k, v in bester.items()}
