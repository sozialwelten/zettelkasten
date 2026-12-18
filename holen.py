"""Neue Beiträge der Zettelkasten-Konten über die Mastodon-Schnittstelle holen und als Nachtrag ablegen.

Aufruf:
  .venv/bin/python holen.py --stand    je Konto zählen, was seit Export und Nachtrag neu ist; lädt und schreibt nichts
  .venv/bin/python holen.py --probe    Nachträge nach DATEN/holen-probe/ schreiben und mit einlesen.py prüfen
  .venv/bin/python holen.py            Nachträge nach [holen] ziel schreiben, danach einlesen.py aufrufen

Es geht um die Konten aus [bereiche], die thematischen Konten des Zettelkastens. Der Lesezugang steht in .env im
Projektordner (MASTODON_ADRESSE, ZETTEL_TOKEN), nie im Repository, und gehört zu einem dieser Konten. Beiträge, die
nur für Follower sichtbar sind, sieht er bei den anderen Konten nur, solange sein Konto ihnen folgt. Deshalb prüft
das Programm zuerst die Folgebeziehungen und bricht ab, wenn eine fehlt, statt unvollständig zu holen.

Der Nachtrag eines Kontos liegt als [holen] ziel/<konto>.zip unter dem Ordner der Exporte. Er enthält nachtrag.json
mit den Beiträgen im Format von outbox.json und die Bilder unter demselben Pfad wie im Export. Weil outbox.json
fehlt, hält exporte.py ihn nicht für einen Export. einlesen.py liest den jüngsten Export eines Kontos und hängt die
Beiträge aus dem Nachtrag an, die dort noch nicht stehen.

Neu ist ein Beitrag, wenn er nach dem jüngsten Beitrag in Export und Nachtrag entstand und seine Adresse dort noch
nicht steht. Boosts fremder Beiträge kommen nicht mit, wie im Export. Beiträge im Nachtrag, die ein neuerer Export
inzwischen enthält, fallen heraus; bleibt nichts übrig, wird der Nachtrag gelöscht. Ändert sich nichts, bleibt die
Datei unberührt, damit die Nextcloud nichts neu hochlädt. Bilder lädt das Programm ohne Zugangsdaten, weil sie auf
einem anderen Rechner liegen können. Der Token geht nur an die Instanz.

Grenzen: Direktnachrichten der anderen Konten sieht der Zugang nur, wenn sie sein Konto erwähnen. Hängt ein neuer
Beitrag an einen Thread aus dem Export an, wächst eine schon vorhandene Einheit; schreiben.py legt nur neue
Zettel an. Die Probe zählt solche Fälle unter „alte erweitert“.
"""

import argparse
import json
import mimetypes
import os
import sys
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from einlesen import OEFFENTLICH, PROJEKT, lade_konfiguration, lies_archiv, lies_datei
from exporte import lies_nachtrag, neueste_exporte

SEITE = 40


def lies_env():
    pfad = PROJEKT / ".env"
    if not pfad.exists():
        raise SystemExit(f"{pfad} fehlt: Lesezugang mit MASTODON_ADRESSE und ZETTEL_TOKEN anlegen")
    env = {}
    for zeile in pfad.read_text(encoding="utf-8").splitlines():
        if "=" in zeile and not zeile.lstrip().startswith("#"):
            schluessel, wert = zeile.split("=", 1)
            env[schluessel.strip()] = wert.strip()
    for name in ("MASTODON_ADRESSE", "ZETTEL_TOKEN"):
        if not env.get(name):
            raise SystemExit(f"{name} fehlt in {pfad}")
    return env


class Schnittstelle:
    def __init__(self, adresse, token):
        self.basis = adresse.rstrip("/")
        self.sitzung = requests.Session()
        self.sitzung.headers["Authorization"] = f"Bearer {token}"

    def get(self, pfad, **params):
        for _ in range(5):
            antwort = self.sitzung.get(f"{self.basis}{pfad}", params=params, timeout=60)
            if antwort.status_code == 429:
                time.sleep(60)
                continue
            antwort.raise_for_status()
            return antwort.json()
        raise SystemExit(f"Schnittstelle antwortet dauerhaft mit 429 (zu viele Anfragen): {pfad}")


def lade_bild(url):
    """Bild ohne Zugangsdaten laden: (Inhalt, Medientyp)."""
    for versuch in range(3):
        try:
            antwort = requests.get(url, timeout=120)
            antwort.raise_for_status()
            typ = antwort.headers.get("Content-Type", "").split(";")[0].strip()
            return antwort.content, typ or mimetypes.guess_type(url)[0] or "application/octet-stream"
        except requests.RequestException:
            if versuch == 2:
                raise
            time.sleep(5)


def pfad_im_archiv(url, medien_id):
    """Pfad wie im Export: media_attachments/files/…/original/datei; sonst ein eigener Unterordner."""
    pfad = urlparse(url).path
    if "/media_attachments/" in pfad:
        return "media_attachments/" + pfad.split("/media_attachments/", 1)[1]
    return f"media_attachments/holen/{medien_id}/{Path(pfad).name}"


def zeit(zeitpunkt):
    return datetime.fromisoformat(str(zeitpunkt).replace("Z", "+00:00"))


def iso_z(zeitpunkt):
    """Zeit im Format des Exports, etwa 2026-12-01T10:00:00Z."""
    return zeit(zeitpunkt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def objekte(eintraege):
    """{Adresse: Objekt} der Create-Aktivitäten."""
    return {e["object"]["id"]: e["object"] for e in eintraege
            if e.get("type") == "Create" and isinstance(e.get("object"), dict)}


def export_lesen(archiv):
    """Aktivitäten und Akteur eines Exports."""
    with zipfile.ZipFile(archiv) as z:
        eintraege = json.loads(z.read("outbox.json")).get("orderedItems", [])
    akteur = next((e.get("actor") for e in eintraege if e.get("type") == "Create" and e.get("actor")), "")
    return eintraege, akteur


def neue_beitraege(api, konto_id, bekannte, grenze):
    """Eigene Beiträge eines Kontos, die nach grenze entstanden und nicht bekannt sind, älteste zuerst."""
    neu, max_id = [], None
    while True:
        params = {"limit": SEITE, "exclude_reblogs": "true"}
        if max_id:
            params["max_id"] = max_id
        seite = api.get(f"/api/v1/accounts/{konto_id}/statuses", **params)
        if not seite:
            break
        fertig = False
        for s in seite:
            if s.get("reblog"):
                continue
            if grenze is not None and zeit(s["created_at"]) <= grenze:
                fertig = True
                continue
            if s["uri"] not in bekannte:
                neu.append(s)
        if fertig:
            break
        max_id = seite[-1]["id"]
    neu.sort(key=lambda s: s["created_at"])
    return neu


def als_aktivitaet(s, akteur, antwort_uri, konversation, anhaenge):
    """Ein Beitrag der Schnittstelle als Create-Aktivität im Format von outbox.json."""
    folgende = akteur + "/followers"
    erwaehnt = [m["url"] for m in s.get("mentions", [])]
    sicht = s.get("visibility")
    if sicht == "public":
        an, kopie = [OEFFENTLICH], [folgende] + erwaehnt
    elif sicht == "unlisted":
        an, kopie = [folgende], [OEFFENTLICH] + erwaehnt
    elif sicht == "private":
        an, kopie = [folgende], erwaehnt
    else:
        an, kopie = erwaehnt, []
    zeitpunkt = iso_z(s["created_at"])
    objekt = {
        "id": s["uri"], "type": "Note", "summary": s.get("spoiler_text") or None, "inReplyTo": antwort_uri,
        "published": zeitpunkt, "url": s.get("url") or s["uri"], "attributedTo": akteur,
        "to": an, "cc": kopie, "sensitive": bool(s.get("sensitive")), "conversation": konversation,
        "content": s.get("content") or "", "attachment": anhaenge,
        "tag": [{"type": "Mention", "href": m["url"], "name": "@" + m["acct"]} for m in s.get("mentions", [])]
        + [{"type": "Hashtag", "href": t.get("url", ""), "name": "#" + t["name"]} for t in s.get("tags", [])],
    }
    return {"id": s["uri"] + "/activity", "type": "Create", "actor": akteur, "published": zeitpunkt,
            "to": an, "cc": kopie, "object": objekt}


def umwandeln(api, beitraege, bekannt, akteur):
    """Neue Beiträge als Aktivitäten samt Bildern: (Aktivitäten, {Pfad im Archiv: Inhalt})."""
    uri_von_id = {s["id"]: s["uri"] for s in beitraege}
    konversation_von = {uri: obj.get("conversation") or uri for uri, obj in bekannt.items()}
    aktivitaeten, dateien = [], {}
    for s in beitraege:
        antwort_uri = None
        if s.get("in_reply_to_id"):
            antwort_uri = uri_von_id.get(s["in_reply_to_id"])
            if antwort_uri is None:
                try:
                    antwort_uri = api.get(f"/api/v1/statuses/{s['in_reply_to_id']}")["uri"]
                except requests.HTTPError:
                    antwort_uri = f"unbekannt:{s['in_reply_to_id']}"
        # Die Schnittstelle nennt die Konversation nicht. Antworten auf eigene Beiträge erben sie, Antworten auf
        # denselben fremden Beitrag teilen sich dessen Adresse, alles andere beginnt eine eigene.
        konversation = (konversation_von.get(antwort_uri) or antwort_uri) if antwort_uri else s["uri"]
        konversation_von[s["uri"]] = konversation
        anhaenge = []
        for m in s.get("media_attachments", []):
            url = m.get("url") or m.get("remote_url")
            if not url:
                continue
            pfad = pfad_im_archiv(url, m["id"])
            inhalt, typ = lade_bild(url)
            dateien[pfad] = inhalt
            anhaenge.append({"type": "Document", "mediaType": typ, "url": "/" + pfad,
                             "name": m.get("description")})
        aktivitaeten.append(als_aktivitaet(s, akteur, antwort_uri, konversation, anhaenge))
    return aktivitaeten, dateien


def dateien_von(eintraege):
    """Pfade der Anhänge, die im Archiv liegen sollen."""
    return [str(a["url"]).lstrip("/") for e in eintraege for a in (e["object"].get("attachment") or [])
            if not str(a.get("url", "")).startswith("http")]


def schreibe_nachtrag(ziel, konto, grundlage, eintraege, alt, neue_dateien):
    """Nachtrag schreiben: Bilder behaltener Beiträge aus dem alten Nachtrag, neue aus neue_dateien."""
    ziel.parent.mkdir(parents=True, exist_ok=True)
    zwischen = ziel.with_name("." + ziel.name + ".neu")  # endet nicht auf .zip, exporte.py übersieht es
    alt_zip = zipfile.ZipFile(alt) if alt else None
    try:
        with zipfile.ZipFile(zwischen, "w") as z:
            for pfad in dict.fromkeys(dateien_von(eintraege)):
                z.writestr(pfad, neue_dateien[pfad] if pfad in neue_dateien else alt_zip.read(pfad))
            kopf = {"konto": konto, "grundlage": grundlage,
                    "geholt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "orderedItems": eintraege}
            z.writestr("nachtrag.json", json.dumps(kopf, ensure_ascii=False, indent=1),
                       compress_type=zipfile.ZIP_DEFLATED)
    finally:
        if alt_zip:
            alt_zip.close()
    os.replace(zwischen, ziel)


def pruefen(export, nachtrag, bereiche, neue_uris):
    """Mit einlesen.py: Bleiben alle Einheiten des Exports erhalten, stehen alle neuen Beiträge drin,
    und lässt sich jedes Bild aus dem Nachtrag lesen?"""
    _, alt = lies_archiv(Path(export), bereiche)
    _, neu = lies_archiv(Path(export), bereiche, Path(nachtrag))
    alt_k, neu_k = {e["kennung"] for e in alt}, {e["kennung"] for e in neu}
    groesse_alt = {e["kennung"]: len(e["beitraege"]) for e in alt}
    erweitert = sum(1 for e in neu if e["kennung"] in groesse_alt and len(e["beitraege"]) != groesse_alt[e["kennung"]])
    im_neuen = {b["id"] for e in neu for b in e["beitraege"]}
    neue_einheiten = [e for e in neu if e["kennung"] not in alt_k]
    bilder = [bild for e in neu for b in e["beitraege"] for bild in b["bilder"] if "archiv" in bild]
    unlesbar = 0
    for bild in bilder:
        try:
            lies_datei(bild["archiv"], bild["datei"])
        except KeyError:
            unlesbar += 1
    arten = {}
    for e in neue_einheiten:
        arten[e["art"]] = arten.get(e["art"], 0) + 1
    return {"alt": len(alt_k), "neu": len(neu_k), "fehlende": len(alt_k - neu_k),
            "nicht_drin": sum(1 for u in neue_uris if u not in im_neuen), "neue_einheiten": len(neue_einheiten),
            "erweitert": erweitert, "arten": arten, "bilder": len(bilder), "unlesbar": unlesbar,
            "ohne_datei": sum(b["vorschauen"] for e in neu for b in e["beitraege"] if b["id"] in neue_uris)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--stand", action="store_true", help="nur zählen, nichts laden und nichts schreiben")
    ap.add_argument("--probe", action="store_true", help="nach DATEN/holen-probe/ schreiben und prüfen")
    args = ap.parse_args()

    konf = lade_konfiguration()
    konten = list(konf.get("bereiche") or {})
    wurzel = Path(konf["pfade"]["exporte"])
    ziel_ordner = Path((konf.get("holen") or {}).get("ziel", ""))
    if not konten or not ziel_ordner.is_absolute():
        raise SystemExit("[bereiche] in config.toml oder [holen] ziel in config.lokal.toml fehlt")
    if not ziel_ordner.is_relative_to(wurzel):
        raise SystemExit(f"[holen] ziel muss unter {wurzel} liegen, sonst findet einlesen.py die Nachträge nicht")
    schreib_ordner = Path(konf["pfade"]["daten"]) / "holen-probe" if args.probe else ziel_ordner

    env = lies_env()
    api = Schnittstelle(env["MASTODON_ADRESSE"], env["ZETTEL_TOKEN"])
    ich = api.get("/api/v1/accounts/verify_credentials")
    folgt = {a["acct"] for a in api.get(f"/api/v1/accounts/{ich['id']}/following", limit=80)}
    fehlt = [k for k in konten if k != ich["username"] and k not in folgt]
    if fehlt:
        raise SystemExit(f"@{ich['username']} folgt nicht: {', '.join('@' + k for k in fehlt)}. "
                         "Deren Beiträge nur für Follower wären unsichtbar, nichts geholt.")
    print(f"Zugang: @{ich['username']}, folgt allen anderen Konten")

    exporte = {}
    for p in neueste_exporte(wurzel):
        with zipfile.ZipFile(p) as z:
            exporte[json.loads(z.read("actor.json")).get("preferredUsername")] = p

    summe = 0
    for konto in konten:
        export = exporte.get(konto)
        if export is None:
            print(f"@{konto}: kein Export gefunden, übersprungen")
            continue
        export_eintraege, akteur = export_lesen(export)
        im_export = objekte(export_eintraege)

        # bisheriger Nachtrag: nur Beiträge, die der Export noch nicht enthält, bleiben
        alt = ziel_ordner / f"{konto}.zip"
        alt = alt if alt.exists() else None
        bisher, behalten = [], []
        if alt:
            gelesen = lies_nachtrag(alt)
            if gelesen is None or gelesen[0] != konto:
                raise SystemExit(f"{alt} ist kein Nachtrag von @{konto}, nichts geändert")
            bisher = gelesen[1]
            behalten = [e for e in bisher if e["object"]["id"] not in im_export]
        bekannt = {**im_export, **objekte(behalten)}
        zeiten = [zeit(o["published"]) for o in bekannt.values() if o.get("published")]
        grenze = max(zeiten) if zeiten else None

        konto_id = api.get("/api/v1/accounts/lookup", acct=konto)["id"]
        neu = neue_beitraege(api, konto_id, set(bekannt), grenze)
        summe += len(neu)
        seit = f"{grenze.astimezone():%d.%m.%Y %H:%M}" if grenze else "Beginn"
        kopf = (f"@{konto}: {len(neu)} neu seit {seit}, Bilder {sum(len(s['media_attachments']) for s in neu)}"
                + (f", im Nachtrag {len(behalten)}, vom Export überholt {len(bisher) - len(behalten)}" if alt else ""))

        if args.stand:
            print(kopf)
            continue
        if not neu:
            if args.probe or not alt:
                print(kopf)
            elif not behalten:
                alt.unlink()
                print(kopf + " -> Nachtrag gelöscht, der Export enthält alles")
            elif len(behalten) == len(bisher):
                print(kopf + " -> Nachtrag unverändert")
            else:
                schreibe_nachtrag(alt, konto, export.name, behalten, alt, {})
                print(kopf + " -> Überholtes aus dem Nachtrag entfernt")
            continue

        ziel = schreib_ordner / f"{konto}.zip"
        aktivitaeten, dateien = umwandeln(api, neu, bekannt, akteur)
        schreibe_nachtrag(ziel, konto, export.name, behalten + aktivitaeten, alt, dateien)
        print(kopf + f" -> {ziel} ({ziel.stat().st_size / 2**20:.1f} MB)")
        if args.probe:
            e = pruefen(export, ziel, konf["bereiche"], {s["uri"] for s in neu})
            gut = not (e["fehlende"] or e["nicht_drin"] or e["ohne_datei"] or e["unlesbar"])
            print(f"   Prüfung {'in Ordnung' if gut else 'FEHLER'}: Einheiten {e['alt']} -> {e['neu']}, "
                  f"neue {e['neue_einheiten']} {e['arten']}, alte fehlend {e['fehlende']}, "
                  f"alte erweitert {e['erweitert']}, Beiträge nicht drin {e['nicht_drin']}, "
                  f"Bilder aus dem Nachtrag {e['bilder']}, davon unlesbar {e['unlesbar']}, ohne Datei {e['ohne_datei']}")
    print(f"Neue Beiträge zusammen: {summe}" + ("" if args.stand else (" (Probe)" if args.probe else "")))


if __name__ == "__main__":
    sys.exit(main())
