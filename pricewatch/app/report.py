"""Rapportdata fra databasen og HTML-rapporten (report_template.html med dataene injisert).

Kategoriene er Philips-watcher (changedetection, filtreres på tag) og FINN-søk (kind = "finn", alltid med).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import classify
import finn
import finn_status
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
            # Snapshots uten produkter (f.eks. feilside/meny) sier ingenting om tilgjengelighet: hopp over dem,
            # unntatt når siden selv sier at kategorien er tom (hits_total = 0). Da er alle produktene borte.
            snaps = [r[0] for r in con.execute(
                "select ts from snapshots where watch_uuid = ? and (n_products > 0 or hits_total = 0)"
                " order by ts", (uuid,))]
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
        categories += finn_categories(con)
    return {"generated": int(datetime.now(tz=timezone.utc).timestamp()), "categories": categories}


REST = (classify.UNKNOWN, finn.UNCLASSIFIED)   # vises som egne rader nederst
DEFAULT_MIN_PRICE = 10


def finn_categories(con: sqlite3.Connection) -> list[dict]:
    """Én kategori per FINN-søk, med én rad per modell. Prisene er prisantydninger i nye annonser.

    Gyldig observasjon: har pris og price >= min_price (katalogen, standard 10). Annonser klassifisert som
    irrelevant er utelatt. Et søk uten katalog klassifiseres ikke og får én rad med alle annonsene.
    Hver rad har annonsene sine (nyeste først) med pris, selger, sted og bilde.
    """
    catalog = classify.load_catalog()
    statuses = finn_status.all_(con)
    out = []
    for uuid, label, url, last_checked in con.execute(
            "select uuid, label, url, last_checked from watches where source = ? order by label", (finn.SOURCE,)):
        entry = classify.catalog_for(catalog, uuid, label) or {}
        min_price = entry.get("min_price", DEFAULT_MIN_PRICE)
        order = {m: i for i, m in enumerate(entry.get("models") or {})}   # katalogens rekkefølge = standard sortering
        start, end = con.execute("select min(ts), max(ts) from snapshots where watch_uuid = ?", (uuid,)).fetchone()
        ads: dict[str, dict] = {}   # item_id -> annonse
        for ts, item_id, model, price, title, image_url, extra in con.execute(
                "select ts, item_id, model, price, title, image_url, extra from observations"
                " where watch_uuid = ? and model != ? order by ts", (uuid, classify.IRRELEVANT)):
            if price is None or price < min_price:
                continue
            x = json.loads(extra or "{}")
            ad = ads.setdefault(item_id, {"id": item_id, "first": ts, "prices": []})
            ad.update(model=model, last=ts, price=price, title=title, seller=x.get("seller"),
                      location=x.get("location"), reserved=x.get("reserved"), reason=x.get("reason"),
                      image=(image_url or "").replace("http://", "https://", 1) or None)
            ad["prices"].append([ts, price])
        by_model: dict[str, list] = {}
        for ad in ads.values():
            if s := statuses.get(ad["id"]):   # status fra sjekk mot finn.no eller satt for hånd
                ad.update(status=s["status"], manual=s["manual"], status_ts=s["status_ts"],
                          checked=s["checked"], info=s["info"])
            by_model.setdefault(ad["model"], []).append(ad)
        products = []
        for model, items in by_model.items():
            items.sort(key=lambda a: a["last"], reverse=True)
            prices = [p for a in items for _, p in a["prices"]]
            products.append({
                "model": model, "rest": bool(entry) and model in REST,
                "order": order.get(model, len(order)), "n": len(items),
                "price": items[0]["price"], "median": round(median(a["price"] for a in items)),
                "min": min(prices), "max": max(prices),
                "first_seen": min(a["first"] for a in items), "last_seen": items[0]["last"],
                "ads": items,
            })
        out.append({
            "kind": "finn", "catalog": bool(entry), "uuid": uuid, "label": label, "url": url,
            "start": start or last_checked or 0, "end": max(last_checked or 0, end or 0),
            "products": products,
        })
    return out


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
