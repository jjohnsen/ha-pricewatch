"""FINN-søkevarsler («Nye annonser: …» fra agent@finn.no): parser og lagring.

Et lagret søk er en watch (uuid finn:<search_id>, source 'finn'), en mail er et snapshot og en annonse
i en mail er en observasjon (item_id = FINN-ID). Modellen settes senere av klassifiseringen; til da er
den UNCLASSIFIED.

Mailene kommer som kømeldinger (schema v1, se PLAN-FINN.md) med tekstdelen og bilde-URL-ene fra
HTML-delen. message_from_eml lager samme melding fra en .eml-fil, for test og import for hånd.

Ingenting her henter noe fra finn.no. Hilsenen («Hei <navn>») og lenker med hash= lagres aldri.
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import json
import re
import sqlite3
import time
import urllib.parse
from datetime import datetime, timezone

SENDER = "agent@finn.no"
SUBJECT_PREFIX = "Nye annonser:"
SOURCE = "finn"
UNCLASSIFIED = "uklassifisert"


class ParseError(ValueError):
    """Mailen kan ikke leses som et FINN-søkevarsel. Permanent: skal ikke prøves på nytt."""


def is_alert(sender: str | None, subject: str | None) -> bool:
    return (sender or "").strip().lower() == SENDER and (subject or "").strip().startswith(SUBJECT_PREFIX)


def watch_uuid(search_id: str) -> str:
    return f"{SOURCE}:{search_id}"


def ad_url(item_id: str) -> str:
    return f"https://www.finn.no/{item_id}"


# ---------------------------------------------------------------- parser

_HEADER = re.compile(r"^Du har (?P<n>\d+) \S+ treff i søket: (?P<name>.+?)\s*$")
_DETAILS = re.compile(r"^Flere detaljer: https?://www\.finn\.no/(?P<id>\d+)(?:\?(?P<query>\S*))?$")
_SEPARATOR = re.compile(r"^-{10,}$")
_FOOTER = "Se annonsene på FINN.no"
# Linje 2: «<selger>, <sted>[ <pris> kr]». Selgeren tar alt fram til siste ", ".
_LINE2 = re.compile(r"^(?P<seller>.+), (?P<location>.+?)(?: (?P<price>\d{1,3}(?:[ \u00a0\u202f]\d{3})*) kr)?$")
_IMAGE = re.compile(r"^https?://images\.finncdn\.no/dynamic/[^/]+/item/(?P<id>\d+)/")
_RESERVED = "(Reservert) "
_SPACES = re.compile(r"[\u00a0\u202f\u2007]")


def _query_param(query: str | None, key: str) -> str | None:
    values = urllib.parse.parse_qs(query or "").get(key)
    return values[0] if values else None


def parse_alert(text: str, images: list[str] | tuple = ()) -> dict:
    """Tekstdelen av et søkevarsel -> {search_id, search_name, hits_total, ads, skipped}.

    ads: [{item_id, title, reserved, seller, is_private, location, price, image_url}], i mailens rekkefølge.
    skipped: blokker som ikke kunne leses (resten av mailen brukes likevel).
    """
    lines = [_SPACES.sub(" ", line).strip() for line in text.replace("\r\n", "\n").split("\n")]
    header_at = next((i for i, line in enumerate(lines) if _HEADER.match(line)), None)
    if header_at is None:
        raise ParseError("fant ikke «Du har N nye treff i søket: …»")
    header = _HEADER.match(lines[header_at])

    # Blokkene ligger mellom overskriften og «Se annonsene på FINN.no», skilt av linjer med bare "-"
    blocks: list[list[str]] = [[]]
    search_id = None
    for line in lines[header_at + 1:]:
        if line.startswith(_FOOTER):
            search_id = _query_param(urllib.parse.urlparse(line.split(": ", 1)[-1]).query, "alertId")
            break
        if _SEPARATOR.match(line):
            blocks.append([])
        elif line and line != ",":
            blocks[-1].append(line)

    image_by_id = {}
    for url in images or ():
        m = _IMAGE.match(url)
        if m:
            image_by_id.setdefault(m.group("id"), url)

    ads, skipped, stored_ids = [], 0, set()
    for block in (b for b in blocks if b):
        details = next((i for i, line in enumerate(block) if _DETAILS.match(line)), None)
        if details is None or details < 2:
            skipped += 1
            continue
        d = _DETAILS.match(block[details])
        m = _LINE2.match(block[details - 1])
        title = " ".join(block[:details - 1])
        if not m or not title:
            skipped += 1
            continue
        if (sid := _query_param(d.group("query"), "stored-id")):
            stored_ids.add(sid)
        reserved = title.startswith(_RESERVED)
        seller = m.group("seller").strip()
        ads.append({
            "item_id": d.group("id"),
            "title": title[len(_RESERVED):].strip() if reserved else title,
            "reserved": reserved,
            "seller": seller,
            "is_private": seller == "Privat",
            "location": m.group("location").strip(),
            "price": int(m.group("price").replace(" ", "")) if m.group("price") else None,
            "image_url": image_by_id.get(d.group("id")),
        })

    if len(stored_ids) > 1:
        raise ParseError(f"flere lagrede søk i samme mail: {sorted(stored_ids)}")
    search_id = next(iter(stored_ids), None) or search_id
    if not search_id:
        raise ParseError("fant ikke søkets ID (stored-id/alertId)")
    if not ads and int(header.group("n")) > 0:
        raise ParseError(f"ingen annonser kunne leses ({skipped} blokker)")
    return {
        "search_id": search_id,
        "search_name": header.group("name"),
        "hits_total": int(header.group("n")),
        "ads": ads,
        "skipped": skipped,
    }


# ---------------------------------------------------------------- kømeldinger og .eml

_IMG_SRC = re.compile(r"<img\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_TAGS = re.compile(r"<[^>]+>")


def image_urls(html: str, limit: int = 200) -> list[str]:
    """Alle <img src> i rekkefølge, unike, uten sporingspiksler (vert som starter med click.) og ikke-http(s)."""
    out: list[str] = []
    for src in _IMG_SRC.findall(html or ""):
        src = src.replace("&amp;", "&").strip()
        parts = urllib.parse.urlparse(src)
        if parts.scheme not in ("http", "https") or (parts.hostname or "").startswith("click."):
            continue
        if src not in out:
            out.append(src)
        if len(out) >= limit:
            break
    return out


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def message_from_eml(raw: bytes) -> dict:
    """Rå RFC 5322-mail -> kømelding (schema v1), slik Workeren lager den."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    plain = msg.get_body(preferencelist=("plain",))
    html = msg.get_body(preferencelist=("html",))
    html_text = html.get_content() if html else ""
    text = plain.get_content() if plain else _TAGS.sub(" ", html_text)
    try:
        date = email.utils.parsedate_to_datetime(msg["Date"]) if msg["Date"] else None
    except (TypeError, ValueError):
        date = None
    sender = email.utils.parseaddr(str(msg["From"] or ""))[1]
    return {
        "v": 1,
        "received_at": _iso(datetime.now(timezone.utc)),
        "from": sender,
        "subject": str(msg["Subject"] or ""),
        "date": _iso(date),
        "message_id": str(msg["Message-ID"] or "").strip() or None,
        "text": text,
        "images": image_urls(html_text),
        "truncated": False,
    }


def _ts(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


# ---------------------------------------------------------------- lagring

def store_alert(con: sqlite3.Connection, msg: dict, alert: dict) -> bool:
    """Lagre et parset varsel som snapshot + observasjoner. False hvis mailen er lagret fra før.

    Alt skrives i én transaksjon. Annonser som er sett før med samme tittel, beholder klassifiseringen sin.
    """
    message_id = msg.get("message_id") or "sha1:" + hashlib.sha1(msg["text"].encode("utf-8")).hexdigest()
    ts = _ts(msg.get("date")) or _ts(msg.get("received_at")) or int(time.time())
    uuid = watch_uuid(alert["search_id"])
    with con:
        if con.execute("select 1 from snapshots where message_id = ?", (message_id,)).fetchone():
            return False
        while con.execute("select 1 from snapshots where watch_uuid = ? and ts = ?", (uuid, ts)).fetchone():
            ts += 1  # to mailer for samme søk i samme sekund
        con.execute(
            """insert into watches (uuid, label, url, tags, last_checked, source) values (?, ?, ?, '[]', ?, ?)
               on conflict (uuid) do update set
                 label = case when excluded.last_checked >= coalesce(watches.last_checked, 0)
                              then excluded.label else watches.label end,
                 last_checked = max(coalesce(watches.last_checked, 0), excluded.last_checked)""",
            (uuid, alert["search_name"],
             f"https://www.finn.no/search/savedsearch?alertId={alert['search_id']}", ts, SOURCE))
        con.execute("insert into snapshots (watch_uuid, ts, n_products, message_id, hits_total) values (?, ?, ?, ?, ?)",
                    (uuid, ts, len(alert["ads"]), message_id, alert["hits_total"]))
        for ad in alert["ads"]:
            prev = con.execute(
                "select model, name, extra from observations where watch_uuid = ? and item_id = ? and title = ?"
                " order by ts desc limit 1", (uuid, ad["item_id"], ad["title"])).fetchone()
            model, name, cls = UNCLASSIFIED, None, {}
            if prev:
                model, name = prev[0], prev[1]
                cls = {k: v for k, v in json.loads(prev[2] or "{}").items() if k in ("cat", "conf")}
            extra = {"seller": ad["seller"], "location": ad["location"], "reserved": ad["reserved"], **cls}
            con.execute(
                "insert or ignore into observations"
                " (watch_uuid, ts, model, name, price, list_price, item_id, title, image_url, extra)"
                " values (?, ?, ?, ?, ?, null, ?, ?, ?, ?)",
                (uuid, ts, model, name, ad["price"], ad["item_id"], ad["title"], ad["image_url"],
                 json.dumps(extra, ensure_ascii=False)))
    return True
