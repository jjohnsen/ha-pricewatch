"""Status for FINN-annonser: sjekket mot annonsesiden på finn.no, eller satt for hånd.

Annonsesiden har dataene i window.__staticRouterHydrationData (JSON i en JS-streng). Derfra leses status
(disposed = solgt, isInactive = inaktiv, «(Reservert)» i tittelen) og litt mer som vises i rapporten:
gjeldende pris, tilstand, beskrivelse, postnummer/sted, frakt og når annonsen sist ble endret.
404 betyr at annonsen er slettet («fjernet»).

Siste handling gjelder: en ny sjekk overskriver en status satt for hånd, og omvendt.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.error
import urllib.request

STATUSES = ("aktiv", "reservert", "solgt", "inaktiv", "fjernet")
MAX_BYTES = 3_000_000
_ID = re.compile(r"^\d{1,12}$")
_DATA = re.compile(r'__staticRouterHydrationData\s*=\s*JSON\.parse\(("(?:[^"\\]|\\.)*")\)')
_RESERVED = "(Reservert)"


class CheckError(ValueError):
    """Annonsesiden kunne ikke hentes eller leses."""


def _fetch(item_id: str) -> tuple[int, str]:
    req = urllib.request.Request(f"https://www.finn.no/{item_id}", headers={"User-Agent": "pricewatch/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if not resp.url.startswith("https://www.finn.no/"):
                raise CheckError(f"uventet adresse: {resp.url}")
            return resp.status, resp.read(MAX_BYTES).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            return e.code, ""
        raise CheckError(f"FINN svarte {e.code}") from e
    except urllib.error.URLError as e:
        raise CheckError(f"fikk ikke kontakt med FINN: {e.reason}") from e


def parse_page(html: str) -> dict:
    """Annonsesiden -> {status, price, title, condition, description, location, shipping, edited}."""
    m = _DATA.search(html)
    if not m:
        raise CheckError("fant ikke annonsedataene på siden")
    try:
        loader = json.loads(json.loads(m.group(1)))["loaderData"]
        page = next(v for k, v in loader.items() if isinstance(v, dict) and "itemData" in v)
    except (ValueError, KeyError, StopIteration) as e:
        raise CheckError("annonsedataene har ukjent format") from e
    item = page["itemData"]
    meta = item.get("meta") or {}   # page["meta"] er SEO-data; status ligger i itemData.meta
    title = (item.get("title") or "").strip()
    if item.get("disposed"):
        status = "solgt"
    elif meta.get("isInactive"):
        status = "inaktiv"
    elif title.startswith(_RESERVED):
        status = "reservert"
    else:
        status = "aktiv"
    loc = item.get("location") or {}
    extras = {x.get("id"): x.get("value") for x in item.get("extras") or [] if isinstance(x, dict)}
    return {
        "status": status,
        "status_text": item.get("disposedText") if item.get("disposed") else None,
        "price": item.get("price") if isinstance(item.get("price"), (int, float)) else None,
        "title": title.removeprefix(_RESERVED).strip() or None,
        "condition": extras.get("condition"),
        "description": (item.get("description") or "").strip()[:2000] or None,
        "location": " ".join(x for x in (loc.get("postalCode"), loc.get("postalName")) if x) or None,
        "shipping": (page.get("transactableData") or {}).get("eligibleForShipping"),
        "edited": meta.get("edited"),
    }


def fetch(item_id: str, get=_fetch) -> dict:
    """Hent og les annonsesiden: {status, ...info}. Tar noen sekunder, så kall den uten databaselås."""
    if not _ID.match(item_id or ""):
        raise CheckError("ugyldig annonse-ID")
    code, html = get(item_id)
    return {"status": "fjernet"} if code in (404, 410) else parse_page(html)


def save_check(con: sqlite3.Connection, item_id: str, page: dict) -> dict:
    """Lagre resultatet av fetch. Returnerer det som er lagret."""
    info = dict(page)
    return _save(con, item_id, info.pop("status"), False, info)


def set_manual(con: sqlite3.Connection, item_id: str, status: str | None) -> dict:
    """Sett status for hånd. None fjerner statusen (men beholder info fra siste sjekk)."""
    if not _ID.match(item_id or ""):
        raise CheckError("ugyldig annonse-ID")
    if status is not None and status not in STATUSES:
        raise CheckError(f"ukjent status: {status}")
    row = con.execute("select info from finn_ads where item_id = ?", (item_id,)).fetchone()
    return _save(con, item_id, status, True, json.loads(row[0]) if row and row[0] else None)


def _save(con: sqlite3.Connection, item_id: str, status: str | None, manual: bool, info: dict | None) -> dict:
    if not con.execute("select 1 from observations where item_id = ? limit 1", (item_id,)).fetchone():
        raise CheckError("ukjent annonse")
    now = int(time.time())
    with con:
        if manual:
            con.execute("""insert into finn_ads (item_id, status, manual, status_ts) values (?, ?, 1, ?)
                           on conflict (item_id) do update set status = excluded.status, manual = 1,
                           status_ts = excluded.status_ts""", (item_id, status, now))
        else:
            con.execute("""insert into finn_ads (item_id, status, manual, status_ts, checked_at, info)
                           values (?, ?, 0, ?, ?, ?)
                           on conflict (item_id) do update set status = excluded.status, manual = 0,
                           status_ts = excluded.status_ts, checked_at = excluded.checked_at, info = excluded.info""",
                        (item_id, status, now, now, json.dumps(info or {}, ensure_ascii=False)))
    return get(con, item_id)


def get(con: sqlite3.Connection, item_id: str) -> dict:
    row = con.execute("select status, manual, status_ts, checked_at, info from finn_ads where item_id = ?",
                      (item_id,)).fetchone()
    return _row(item_id, row) if row else {"id": item_id, "status": None}


def all_(con: sqlite3.Connection) -> dict[str, dict]:
    return {r[0]: _row(r[0], r[1:]) for r in con.execute(
        "select item_id, status, manual, status_ts, checked_at, info from finn_ads")}


def _row(item_id: str, row) -> dict:
    status, manual, status_ts, checked_at, info = row
    return {"id": item_id, "status": status, "manual": bool(manual), "status_ts": status_ts,
            "checked": checked_at, "info": json.loads(info) if info else None}
