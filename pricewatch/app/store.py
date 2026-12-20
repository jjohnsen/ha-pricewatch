"""SQLite-databasen: skjema, migreringer og tilkobling (data_dir()/pricewatch.sqlite)."""

from __future__ import annotations

import sqlite3

from config import data_dir

SCHEMA = """
create table if not exists tags (uuid text primary key, title text);
create table if not exists watches (
    uuid text primary key, label text, url text, tags text, last_checked integer
);
create table if not exists snapshots (
    watch_uuid text, ts integer, n_products integer, primary key (watch_uuid, ts)
);
create table if not exists observations (
    watch_uuid text, ts integer, model text, name text, price real, list_price real,
    primary key (watch_uuid, ts, model)
);
"""

# Skjemaendringer etter SCHEMA (versjon 0). Nummer = PRAGMA user_version etter steget.
MIGRATIONS: dict[int, list[str]] = {
    1: [
        # FINN-watcher (lagrede søk) ligger i samme tabell som changedetection-watcher
        "alter table watches add column source text not null default 'changedetection'",
        # En FINN-mail er et snapshot. message_id hindrer at samme mail lagres to ganger.
        "alter table snapshots add column message_id text",
        "alter table snapshots add column hits_total integer",
        "create unique index snapshots_message_id on snapshots (message_id)",
        # item_id (FINN-ID) må inn i nøkkelen: flere annonser for samme modell i samme mail
        """create table observations_v1 (
            watch_uuid text, ts integer, model text, name text, price real, list_price real,
            item_id text not null default '', title text, image_url text, extra text,
            primary key (watch_uuid, ts, model, item_id)
        )""",
        """insert into observations_v1 (watch_uuid, ts, model, name, price, list_price)
           select watch_uuid, ts, model, name, price, list_price from observations""",
        "drop table observations",
        "alter table observations_v1 rename to observations",
    ],
    2: [
        # Status per FINN-annonse (finn_status.py): sjekket mot finn.no eller satt for hånd (manual = 1).
        # info: JSON fra siste sjekk (pris, tilstand, beskrivelse, sted, frakt, endret).
        """create table finn_ads (
            item_id text primary key, status text, manual integer not null default 0,
            status_ts integer, checked_at integer, info text
        )""",
    ],
}
SCHEMA_VERSION = max(MIGRATIONS)


def migrate(con: sqlite3.Connection) -> None:
    if con.execute("pragma user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    con.execute("begin immediate")  # les versjonen på nytt med skrivelåsen, i tilfelle en annen tråd var først
    try:
        version = con.execute("pragma user_version").fetchone()[0]
        for v in sorted(MIGRATIONS):
            if v > version:
                for statement in MIGRATIONS[v]:
                    con.execute(statement)
                con.execute(f"pragma user_version = {v}")
        con.commit()
    except BaseException:
        con.rollback()
        raise


def db() -> sqlite3.Connection:
    data_dir().mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data_dir() / "pricewatch.sqlite", timeout=30)
    con.executescript(SCHEMA)
    migrate(con)
    return con
