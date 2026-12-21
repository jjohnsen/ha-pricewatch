"""Klassifisering av FINN-annonser: AI-en velger modell fra katalogen til watchen.

Katalogen (finn.json) har én oppføring per lagret søk, med søkets ID eller navn som nøkkel:
    {"89786112": {"description": "...", "min_price": 50, "models": {"<modell>": "<kjennetegn>", ...}}}
Den ligger i PRICEWATCH_FINN_CONFIG (i appen /config/finn.json), ellers data_dir()/finn.json.

Bare annonser med model = 'uklassifisert' sendes til AI-en. Svaret kan bare være en modell fra katalogen,
'ukjent' eller 'irrelevant' (enum i skjemaet). Etter en endring i katalogen klassifiseres historikken på
nytt når du ber om det (all=True): annonsene settes tilbake til 'uklassifisert' og går gjennom runden.
AI-ens korte begrunnelse lagres i extra.reason.
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import finn
import openai_client
from config import PricewatchError, data_dir

UNKNOWN = "ukjent"
IRRELEVANT = "irrelevant"
BATCH = 30  # en mail har maks 30 annonser


def catalog_path() -> Path:
    return Path(os.environ.get("PRICEWATCH_FINN_CONFIG") or data_dir() / "finn.json")


def load_catalog() -> dict:
    path = catalog_path()
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise PricewatchError(f"{path} er ikke gyldig JSON: {e}") from None


def catalog_for(catalog: dict, uuid: str, label: str | None) -> dict | None:
    """Katalogen til en watch: nøkkelen er søkets ID eller navnet slik det står i mailen."""
    entry = catalog.get(uuid.removeprefix(f"{finn.SOURCE}:")) or catalog.get(label or "")
    return entry if entry and entry.get("models") else None


def _instructions(label: str, entry: dict) -> str:
    models = "\n".join(f"- {name}: {hint}" if hint else f"- {name}" for name, hint in entry["models"].items())
    return (
        f"Du klassifiserer annonser fra FINN.no-søket «{label}». {entry.get('description', '')}\n"
        "For hver annonse: velg modellen annonsen selger, ut fra tittelen. Modellene:\n"
        f"{models}\n"
        "Velg en modell bare når det som står i tittelen, passer med én og bare én modell i listen. "
        f"Svar «{UNKNOWN}» hvis annonsen gjelder et slikt produkt, men tittelen passer med flere modeller "
        "eller ikke sier hvilken. "
        f"Svar «{IRRELEVANT}» hvis annonsen gjelder noe annet (tilbehør, andre produkter, kjøpes-annonser). "
        "Svar for hver annonse i listen, med samme item_id. "
        "reason: kort begrunnelse på norsk (maks 12 ord), f.eks. hva i tittelen som avgjorde."
    )


def _schema(item_ids: list[str], models: list[str]) -> dict:
    ad = {"type": "object", "additionalProperties": False, "required": ["item_id", "model", "reason"], "properties": {
        "item_id": {"type": "string", "enum": item_ids},
        "model": {"type": "string", "enum": [*models, UNKNOWN, IRRELEVANT]},
        "reason": {"type": "string"},
    }}
    return {"type": "object", "additionalProperties": False, "required": ["ads"],
            "properties": {"ads": {"type": "array", "items": ad}}}


def classify(con: sqlite3.Connection, all_: bool = False, watch: str | None = None,
             respond=openai_client.respond_json) -> dict[str, int]:
    """Klassifiser annonsene som venter. Returnerer {watch-uuid: antall annonser klassifisert}."""
    catalog = load_catalog()
    done: dict[str, int] = {}
    watches = con.execute("select uuid, label from watches where source = ? and (? is null or uuid = ? or uuid = ?)",
                          (finn.SOURCE, watch, watch, finn.watch_uuid(watch or ""))).fetchall()
    for uuid, label in watches:
        entry = catalog_for(catalog, uuid, label)
        if not entry:
            continue  # uten katalog: annonsene står som uklassifisert
        if all_:
            with con:
                con.execute("update observations set model = ?, name = null, extra = json_remove(extra, '$.reason')"
                            " where watch_uuid = ?", (finn.UNCLASSIFIED, uuid))
        # Én rad per annonse og tittel. Med max(ts) henter SQLite de andre kolonnene fra den nyeste raden.
        ads = [row[:4] for row in con.execute(
            "select item_id, title, price, json_extract(extra, '$.seller'), max(ts) from observations"
            " where watch_uuid = ? and model = ? group by item_id, title order by item_id",
            (uuid, finn.UNCLASSIFIED))]
        done[uuid] = 0
        for i in range(0, len(ads), BATCH):
            batch = ads[i:i + BATCH]
            data = "\n".join(json.dumps({"item_id": item_id, "title": title, "price": price,
                                         "seller": "privat" if seller == "Privat" else "forhandler"},
                                        ensure_ascii=False) for item_id, title, price, seller in batch)
            answer = respond(_instructions(label, entry), data, "finn_classification",
                             _schema([a[0] for a in batch], list(entry["models"])))
            titles = {item_id: title for item_id, title, _, _ in batch}
            with con:
                for row in answer["ads"]:
                    if row["item_id"] in titles:
                        con.execute("update observations set model = ?, name = ?,"
                                    " extra = json_set(coalesce(extra, '{}'), '$.reason', ?)"
                                    " where watch_uuid = ? and item_id = ? and title = ? and model = ?",
                                    (row["model"], row["model"], row["reason"], uuid, row["item_id"],
                                     titles.pop(row["item_id"]), finn.UNCLASSIFIED))
                        done[uuid] += 1
            # Annonser AI-en ikke svarte på, står som uklassifisert til neste runde.
    return done


def watches_status(con: sqlite3.Connection) -> list[dict]:
    """FINN-watcher med søkets ID (nøkkelen i finn.json), om de har katalog, antall annonser og hvor mange som venter.

    Søk uten katalog klassifiseres ikke, så der venter ingen.
    """
    catalog = load_catalog()
    return [{"search_id": uuid.removeprefix(f"{finn.SOURCE}:"), "label": label, "ads": ads,
             "unclassified": waiting if catalog_for(catalog, uuid, label) else 0,
             "catalog": catalog_for(catalog, uuid, label) is not None,
             "last": datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last else None}
            for uuid, label, last, ads, waiting in con.execute(
                "select w.uuid, w.label, w.last_checked, count(distinct o.item_id),"
                " count(distinct case when o.model = ? then o.item_id end)"
                " from watches w left join observations o on o.watch_uuid = w.uuid"
                " where w.source = ? group by w.uuid order by w.label",
                (finn.UNCLASSIFIED, finn.SOURCE))]
