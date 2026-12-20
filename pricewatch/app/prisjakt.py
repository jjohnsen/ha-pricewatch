"""Prisjakt-priser lagt inn for hånd (laveste pris for en ny, ikke-renovert modell).

Prisene lagres som observations-rader med watch_uuid = REF_SOURCE. Den finnes aldri i watches-tabellen,
så sync og rapportens kategorier ser dem ikke. Bare add_ref_price/delete_ref_price skriver slike rader.
price = Prisjakt-pris, list_price = null.
"""

from __future__ import annotations

import re
import sqlite3
import time

from store import db

REF_SOURCE = "prisjakt"


def parse_price(text: str | float) -> float:
    """'5 307', '5307,50' eller 5307 -> 5307.0"""
    if isinstance(text, (int, float)):
        return float(text)
    try:
        return float(re.sub(r"[\s\u00a0]|kr", "", str(text), flags=re.I).replace(",", "."))
    except ValueError:
        raise ValueError(f"Ugyldig pris: {text}") from None


def add_ref_price(model: str, price: str | float, name: str | None = None, ts: int | None = None) -> dict:
    """Legg inn laveste Prisjakt-pris for en modell (for en ny, ikke-renovert enhet)."""
    model = model.strip().upper()
    value = parse_price(price)
    if not value > 0:
        raise ValueError("Prisen må være større enn 0")
    con = db()
    try:
        known = con.execute(
            "select 1 from observations o join watches w on w.uuid = o.watch_uuid"
            " where o.model = ? and w.source = 'changedetection' limit 1",
            (model,)).fetchone()
        if not known:
            raise ValueError(f"Ukjent modell: {model}")
        ts = int(ts or time.time())
        con.execute("insert or replace into observations (watch_uuid, ts, model, name, price, list_price)"
                    " values (?, ?, ?, ?, ?, null)",
                    (REF_SOURCE, ts, model, (name or "").strip() or None, value))
        con.commit()
    finally:
        con.close()
    return {"model": model, "ts": ts, "price": value}


def delete_ref_price(model: str, ts: int) -> bool:
    con = db()
    try:
        n = con.execute("delete from observations where watch_uuid = ? and model = ? and ts = ?",
                        (REF_SOURCE, model.strip().upper(), int(ts))).rowcount
        con.commit()
    finally:
        con.close()
    return n > 0


def ref_prices(con: sqlite3.Connection) -> dict[str, list]:
    """{modell: [[ts, pris, navn], ...]}, eldste først."""
    out: dict[str, list] = {}
    for model, ts, price, name in con.execute(
            "select model, ts, price, name from observations where watch_uuid = ? order by ts", (REF_SOURCE,)):
        out.setdefault(model, []).append([ts, price, name])
    return out
