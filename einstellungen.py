# SPDX-License-Identifier: GPL-3.0-or-later
"""Einstellungen laden: config.toml aus dem Repository, darüber die optionale config.lokal.toml.

In config.lokal.toml stehen Einstellungen, die nicht ins Repository gehören, vor allem die Pfade zu
persönlichen Ordnern: Exporte, Twitter-Archive, Vault und Ziel der Nachträge. Die Datei steht in der
.gitignore. Abschnitte der lokalen Datei ergänzen die der config.toml, gleiche Schlüssel überschreiben sie,
auch in Unterabschnitten.
"""

import tomllib
from pathlib import Path

PROJEKT = Path(__file__).resolve().parent
PFLICHT = ("daten", "exporte", "vault")  # ohne diese Pfade läuft keines der Programme sinnvoll


def zusammenfuehren(basis, lokal):
    for schluessel, wert in lokal.items():
        if isinstance(wert, dict) and isinstance(basis.get(schluessel), dict):
            zusammenfuehren(basis[schluessel], wert)
        else:
            basis[schluessel] = wert
    return basis


def lade_konfiguration(projekt=PROJEKT):
    with open(projekt / "config.toml", "rb") as datei:
        konfiguration = tomllib.load(datei)
    lokal = projekt / "config.lokal.toml"
    if lokal.exists():
        with open(lokal, "rb") as datei:
            zusammenfuehren(konfiguration, tomllib.load(datei))
    fehlen = [s for s in PFLICHT if not konfiguration.get("pfade", {}).get(s)]
    if fehlen:
        raise SystemExit("In [pfade] fehlt " + ", ".join(fehlen) + ". Persönliche Pfade gehören in "
                         "config.lokal.toml neben der config.toml, siehe README.")
    return konfiguration
