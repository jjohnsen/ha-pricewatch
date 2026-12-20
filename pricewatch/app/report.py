"""Rapportdata fra databasen og HTML-rapporten (report_template.html med dataene injisert)."""

from __future__ import annotations

import json
from contextlib import closing
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from config import PricewatchError
from prisjakt import ref_prices
from store import db


def _tag_uuid(con: sqlite3.Connection, tag: str | None) -> str | None:
    """Tag-navn eller uuid -> uuid, slik den er lagret ved siste sync."""
    if not tag:
        return None
    row = con.execute("select uuid from tags where uuid = ? or lower(title) = lower(?)", (tag, tag)).fetchone()
    if not row:
        raise PricewatchError(f"Fant ikke tag '{tag}' i databasen. Kjør sync først.")
    return row[0]


def build_report_data(tag: str | None) -> dict:
    with closing(db()) as con:
        tag_uuid = _tag_uuid(con, tag)
        refs = ref_prices(con)
        categories = []
        for uuid, label, url, tags, last_checked in con.execute(
                "select uuid, label, url, tags, last_checked from watches"
                " where source = 'changedetection' order by label"):
            if tag_uuid and tag_uuid not in json.loads(tags or "[]"):
                continue
            # Snapshots uten produkter (f.eks. feilside/meny) sier ingenting om tilgjengelighet: hopp over dem.
            snaps = [r[0] for r in con.execute(
                "select ts from snapshots where watch_uuid = ? and n_products > 0 order by ts", (uuid,))]
            if not snaps:
                continue
            by_model: dict[str, dict[int, tuple]] = {}
            for ts, model, name, price, list_price in con.execute(
                    "select ts, model, name, price, list_price from observations where watch_uuid = ?", (uuid,)):
                by_model.setdefault(model, {})[ts] = (name, price, list_price)

            products = []
            for model, obs in by_model.items():
                # Bare observasjoner med både pris og foreslått utsalgspris regnes som gyldige.
                # Mangler en av dem har siden typisk vist feil (f.eks. bare veil. pris), og
                # observasjonen telles som "på siden uten gyldig pris" (state u).
                obs = {ts: (o if o[1] is not None and o[2] is not None else (o[0], None, None)) for ts, o in obs.items()}
                if not any(o[1] is not None for o in obs.values()):
                    continue  # aldri sett med gyldig pris: ignorer produktet
                # Tidslinje: én rad per endring. state a = på siden med pris, u = på siden uten pris, x = ikke på siden
                timeline, prev = [], object()
                for ts in snaps:
                    o = obs.get(ts)
                    val = (o[1], o[2], "a" if o[1] is not None else "u") if o else (None, None, "x")
                    if val != prev:
                        timeline.append([ts, *val])
                        prev = val
                priced = [(ts, o) for ts, o in sorted(obs.items()) if o[1] is not None]
                prices = [o[1] for _, o in priced]
                last = priced[-1][1] if priced else (None, None, None)
                products.append({
                    "model": model,
                    "name": next((o[0] for _, o in sorted(obs.items(), reverse=True) if o[0]), None) or model,
                    "price": last[1],
                    "list_price": last[2],
                    "max": max(prices) if prices else None,
                    "min": min(prices) if prices else None,
                    "state": timeline[-1][3],
                    "first_seen": min(obs),
                    "last_seen": max(obs),
                    "timeline": timeline,
                    "ref": refs.get(model, []),   # [[ts, Prisjakt-pris, navn], ...] eldste først
                })
            categories.append({
                "uuid": uuid, "label": label, "url": url,
                "start": snaps[0], "end": max(last_checked or 0, snaps[-1]),
                "products": products,
            })
    return {"generated": int(datetime.now(tz=timezone.utc).timestamp()), "categories": categories}


def history(tag: str | None = None, uuid: str | None = None, model: str | None = None) -> list[dict]:
    """Gyldige observasjoner (pris og veil. pris) fra databasen, eldste først. Kjør sync først."""
    with closing(db()) as con:
        tag_uuid = _tag_uuid(con, tag)
        rows = []
        for w_uuid, label, tags, ts, o_model, name, price, list_price in con.execute(
                "select w.uuid, w.label, w.tags, o.ts, o.model, o.name, o.price, o.list_price"
                " from observations o join watches w on w.uuid = o.watch_uuid"
                " where w.source = 'changedetection' and o.price is not null and o.list_price is not null"
                " and (? is null or w.uuid = ?) and (? is null or lower(o.model) = lower(?))"
                " order by o.ts, w.label, o.model", (uuid, uuid, model, model)):
            if tag_uuid and tag_uuid not in json.loads(tags or "[]"):
                continue
            rows.append({
                "time": datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat(timespec="seconds"),
                "watch": label, "model": o_model, "name": name, "price": price, "list_price": list_price,
                "timestamp": ts, "uuid": w_uuid,
            })
    return rows


def only_changes(rows: list[dict]) -> list[dict]:
    """Behold første observasjon og hver prisendring per (watch, modell). rows må være sortert på tid."""
    last: dict[tuple, tuple] = {}
    out = []
    for r in rows:
        key = (r["uuid"], r["model"])
        val = (r["price"], r["list_price"])
        if last.get(key) != val:
            out.append(r)
            last[key] = val
    return out


def write_report(tag: str | None, out: Path) -> None:
    data = build_report_data(tag)
    template = Path(__file__).with_name("report_template.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    out.write_text(template.replace("/*__DATA__*/null", payload), encoding="utf-8")
    n = sum(len(c["products"]) for c in data["categories"])
    print(f"Skrev {out} ({len(data['categories'])} kategorier, {n} produkter)")
