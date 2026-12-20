"""Bildeproxy for FINN-annonser: henter annonsebildet første gang det vises og lagrer det i data_dir()/images.

Bare bildeadressen som er lagret for annonsen (fra varselet) hentes, og bare fra images.finncdn.no.
Bildene blir liggende etter at annonsen er borte hos FINN.
"""

from __future__ import annotations

import re
import threading
import urllib.request
from contextlib import closing
from pathlib import Path

from config import data_dir
from store import db

_ID = re.compile(r"^\d{1,12}$")
_ALLOWED = re.compile(r"^https?://images\.finncdn\.no/")
MAX_BYTES = 2_000_000


def _fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "pricewatch/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        if resp.headers.get_content_type() != "image/jpeg":
            raise ValueError(f"ikke et JPEG-bilde: {resp.headers.get_content_type()}")
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("bildet er for stort")
    return data


def image_path(item_id: str, fetch=_fetch) -> Path | None:
    """Stien til det lagrede bildet for annonsen, hentet første gang. None hvis annonsen ikke har bilde."""
    if not _ID.match(item_id):
        return None
    path = data_dir() / "images" / f"{item_id}.jpg"
    if path.exists():
        return path
    with closing(db()) as con:
        row = con.execute("select image_url from observations where item_id = ? and image_url is not null"
                          " order by ts desc limit 1", (item_id,)).fetchone()
    if not row or not _ALLOWED.match(row[0]):
        return None
    data = fetch(row[0].replace("http://", "https://", 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{item_id}.{threading.get_ident()}.tmp")   # to samtidige forespørsler skriver ikke over hverandre
    tmp.write_bytes(data)
    tmp.replace(path)
    return path
