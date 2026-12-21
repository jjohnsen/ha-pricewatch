"""Henter FINN-varsler som Cloudflare-Workeren har tatt imot (cloudflare/email-worker).

Workeren lagrer hver e-post rått i KV. Appen lagrer varselet og sletter så e-posten fra KV. Kommer samme varsel
likevel en gang til, stopper message_id i snapshots det. E-poster som ikke kan leses, blir liggende og prøves
igjen til de utløper etter 30 dager. Innholdet logges aldri, bare nøkkelen og resultatet.
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request

import finn
from config import PricewatchError


def enabled() -> bool:
    return bool(os.environ.get("FINN_MAIL_URL") and os.environ.get("FINN_MAIL_KEY"))


def _request(path: str, method: str = "GET") -> bytes:
    req = urllib.request.Request(os.environ["FINN_MAIL_URL"].rstrip("/") + path, method=method, headers={
        "Authorization": "Bearer " + os.environ["FINN_MAIL_KEY"],
        "User-Agent": "pricewatch",   # Cloudflare kan avvise standardverdien til urllib
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise FileNotFoundError(path) from None
        hint = " (feil nøkkel, sjekk finn_mail_key)" if e.code == 401 else ""
        raise PricewatchError(f"FINN-e-post: HTTP {e.code}{hint}") from None
    except OSError as e:
        raise PricewatchError(f"FINN-e-post: {e}") from None


def _path(key: str) -> str:
    return "/mails/" + urllib.parse.quote(key, safe="")


def fetch(request=_request) -> list[tuple[str, bytes]]:
    """E-postene som ligger i KV, eldste først: [(nøkkel, rå e-post)]."""
    mails = []
    for key in sorted(json.loads(request("/mails"))):
        try:
            mails.append((key, request(_path(key))))
        except FileNotFoundError:   # nettopp slettet eller utløpt: listen i KV kan henge litt etter
            pass
    return mails


def store(con: sqlite3.Connection, mails: list[tuple[str, bytes]]) -> list[dict]:
    """Lagre varslene. En e-post som ikke kan leses, stopper ikke resten."""
    results = []
    for key, raw in mails:
        try:
            msg = finn.message_from_eml(raw)
            alert = (finn.parse_alert(msg["text"], msg["images"])
                     if finn.is_alert(msg["from"], msg["subject"]) else None)
        except Exception as e:
            results.append({"key": key, "error": str(e) if isinstance(e, finn.ParseError) else type(e).__name__})
            continue
        if alert is None:
            results.append({"key": key, "skipped": "ikke et FINN-søkevarsel"})
        else:
            new = finn.store_alert(con, msg, alert)
            results.append({"key": key, "search": alert["search_name"], "ads": len(alert["ads"]), "new": new})
    return results


def delete(results: list[dict], request=_request) -> None:
    """Slett de behandlede e-postene fra KV. De som ikke kunne leses, blir liggende."""
    for r in results:
        if "error" not in r:
            request(_path(r["key"]), "DELETE")
