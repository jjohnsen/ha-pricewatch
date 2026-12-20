"""Hent prishistorikk fra changedetection.io bak Cloudflare Access.

Autentisering skjer i to lag:
  1. Cloudflare Access  -> service token (CF-Access-Client-Id / CF-Access-Client-Secret)
  2. changedetection.io -> API-nøkkel (x-api-key), fra Settings > API

Konfigurasjon leses fra miljøvariabler eller fra en .env-fil (i gjeldende mappe eller
en mappe over skriptet). Cloudflare-variablene trengs bare når changedetection ligger bak
Cloudflare Access. Data lagres i $PRICEWATCH_DATA (standard: ./data).

Kjøres også som Home Assistant-app: se server.py.

Bruk:
  python pricewatch.py list                          # list alle watches
  python pricewatch.py snapshot <uuid> [timestamp]   # rå tekst (default: latest)
  python pricewatch.py history <uuid>                # prishistorikk per produkt
  python pricewatch.py history --tag Philips --changes   # bare prisendringer i gruppen
  python pricewatch.py history --all --model EP2331/10R1
  python pricewatch.py history --all --changes --csv priser.csv
  python pricewatch.py sync --tag Philips            # hent nye snapshots til data/pricewatch.sqlite
  python pricewatch.py report --tag Philips          # lag report.html fra databasen
  python pricewatch.py prisjakt AC4221/11R1 5307      # legg inn laveste Prisjakt-pris (uten pris: vis)
  python pricewatch.py finn import varsel.eml         # les FINN-søkevarsler (.eml, kømelding .json, tekst .txt)
  python pricewatch.py finn list                     # FINN-watcher (lagrede søk)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import finn


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


for _dir in [Path.cwd(), *Path(__file__).resolve().parents]:
    if (_dir / ".env").exists():
        load_dotenv(_dir / ".env")
        break


def base_url() -> str:
    return os.environ.get("CD_BASE_URL", "https://changedetection.jjohnsen.no").rstrip("/")


def _headers() -> dict[str, str]:
    if not os.environ.get("CD_API_KEY"):
        sys.exit("Mangler CD_API_KEY (se .env.example)")
    headers = {"x-api-key": os.environ["CD_API_KEY"], "User-Agent": "pricewatch/1.0"}
    cf_id, cf_secret = os.environ.get("CF_ACCESS_CLIENT_ID"), os.environ.get("CF_ACCESS_CLIENT_SECRET")
    if bool(cf_id) != bool(cf_secret):
        sys.exit("CF_ACCESS_CLIENT_ID og CF_ACCESS_CLIENT_SECRET må settes sammen")
    if cf_id:
        headers["CF-Access-Client-Id"] = cf_id
        headers["CF-Access-Client-Secret"] = cf_secret
    return headers


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Cloudflare Access svarer med 302 til innloggingssiden når tokenet ikke godtas.
    # Vi vil se det som en feil, ikke følge den til en HTML-side.
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def api_get(path: str, as_json: bool = True):
    req = urllib.request.Request(f"{base_url()}/api/v1{path}", headers=_headers())
    try:
        with _opener.open(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308) and "cloudflareaccess.com" in (e.headers.get("Location") or ""):
            sys.exit(
                "Cloudflare Access avviste forespørselen (redirect til innlogging).\n"
                "Sjekk at service-tokenet er riktig, og at Access-applikasjonen har en policy\n"
                "med action 'Service Auth' som inkluderer dette tokenet."
            )
        detail = e.read().decode("utf-8", errors="replace")[:500]
        sys.exit(f"HTTP {e.code} fra {path}: {detail}")
    return json.loads(body) if as_json else body


# ---------------------------------------------------------------- prisparsing

# Modellkode, f.eks. "EP2331/10R1", "AC0920/10R1", "XU2000/20R1"
_MODEL = re.compile(r"^[A-Z]{2,4}\d{3,5}/\d{2}[A-Z0-9]*$")
# Prislinje, f.eks. "2 519,60 kr", "kr 3 799,60", "Foreslått utsalgspris 6 299,00 kr"
# Linjer som ikke er produktnavn: "4.4 av 5 stjerner. 249 omtaler", "4.4", "(249)", "Renovert", "Sammenlign"
_NOT_NAME = re.compile(r"(stjerner|omtaler|^[\d.,()\s]+$|^renovert$|^sammenlign$|^\*)", re.IGNORECASE)
_PRICE_LINE = re.compile(r"^(?P<label>[^\d]*?)\s*(?:kr\s*)?(?P<num>\d[\d \u00a0.]*(?:,\d{1,2})?)\s*(?:kr|,-)?$", re.IGNORECASE)


def _to_float(raw: str) -> float | None:
    s = raw.strip().replace("\u00a0", " ").rstrip(",.-")
    if not s:
        return None
    # Norsk format: "1 299,00" / "1.299,00" -> 1299.00
    if "," in s:
        head, _, tail = s.rpartition(",")
        s = head.replace(" ", "").replace(".", "") + "." + tail
    else:
        s = s.replace(" ", "").replace(".", "")
    try:
        return float(s)
    except ValueError:
        return None


def parse_products(snapshot: str) -> list[dict]:
    """Del et snapshot av en Philips-kategoriside opp i produkter.

    Formatet er blokker av:
        <navn>
        <modellkode>
          Foreslått utsalgspris <veil. pris> kr     (mangler når varen ikke er på tilbud)
          <pris> kr
    """
    lines = [l.strip() for l in snapshot.splitlines() if l.strip()]
    products: list[dict] = []
    cur: dict | None = None
    for i, line in enumerate(lines):
        if _MODEL.match(line):
            cur = {
                "model": line,
                "name": lines[i - 1] if i > 0 and not _MODEL.match(lines[i - 1]) and not _NOT_NAME.search(lines[i - 1]) else None,
                "list_price": None,
                "price": None,
            }
            products.append(cur)
            continue
        if cur is None or cur["price"] is not None:
            continue
        m = _PRICE_LINE.match(line)
        if not m:
            continue
        value = _to_float(m.group("num"))
        if "utsalgspris" in m.group("label").lower():
            cur["list_price"] = value
        elif not m.group("label").strip():
            cur["price"] = value
    return products


# ---------------------------------------------------------------- kommandoer

def list_watches() -> dict:
    return api_get("/watch")


def resolve_tag(tag: str) -> str:
    """Tag-navn (f.eks. "Philips") eller uuid -> uuid."""
    tags = api_get("/tags")
    if tag in tags:
        return tag
    for uuid, t in tags.items():
        if (t.get("title") or "").lower() == tag.lower():
            return uuid
    sys.exit(f"Fant ikke tag '{tag}'. Tilgjengelige: {', '.join(t.get('title', '') for t in tags.values())}")


def watch_label(w: dict) -> str:
    for key in ("title", "page_title"):
        if w.get(key):
            return w[key].split(" | ")[0]
    path = urllib.parse.urlparse(w.get("url", "")).path.rstrip("/").split("/")
    # .../air-purifiers/c/AIR_PURIFIERS_SU -> "air-purifiers"
    if "c" in path and path.index("c") > 0:
        return path[path.index("c") - 1]
    return path[-1] if path else ""


def select_watches(tag: str | None = None, all_: bool = False, uuid: str | None = None) -> tuple[list[str], dict]:
    watches = list_watches()
    if tag:
        tag_uuid = resolve_tag(tag)
        return [u for u, w in watches.items() if tag_uuid in (w.get("tags") or [])], watches
    if all_:
        return list(watches), watches
    return [uuid], watches


def price_history(uuid: str, workers: int = 8) -> list[dict]:
    history = api_get(f"/watch/{uuid}/history")  # {timestamp: sti-til-snapshot}
    timestamps = sorted(history, key=int)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        texts = pool.map(lambda ts: api_get(f"/watch/{uuid}/history/{ts}", as_json=False), timestamps)
        snapshots = list(zip(timestamps, texts))
    rows = []
    for ts, text in snapshots:
        when = datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone().isoformat(timespec="seconds")
        for prod in parse_products(text):
            if prod["price"] is None or prod["list_price"] is None:
                continue  # ugyldig observasjon, se build_report_data
            rows.append({"uuid": uuid, "timestamp": int(ts), "time": when, **prod})
    return rows


def only_changes(rows: list[dict]) -> list[dict]:
    """Behold første observasjon og hver prisendring per (watch, modell)."""
    last: dict[tuple, tuple] = {}
    out = []
    for r in sorted(rows, key=lambda r: r["timestamp"]):
        key = (r["uuid"], r["model"])
        val = (r["price"], r["list_price"])
        if last.get(key) != val:
            out.append(r)
            last[key] = val
    return out


# ---------------------------------------------------------------- lagring

def data_dir() -> Path:
    return Path(os.environ.get("PRICEWATCH_DATA", "data"))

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


# Manuelt innlagte Prisjakt-priser (laveste pris for ny modell) lagres som observations-rader med
# denne watch_uuid. Den finnes aldri i watches-tabellen, så sync og rapportens kategorier ser dem ikke.
# Bare add_ref_price/delete_ref_price skriver slike rader. price = Prisjakt-pris, list_price = null.
REF_SOURCE = "prisjakt"


def db() -> sqlite3.Connection:
    data_dir().mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(data_dir() / "pricewatch.sqlite", timeout=30)
    con.executescript(SCHEMA)
    migrate(con)
    return con


def sync(uuids: list[str], watches: dict, workers: int = 8) -> None:
    con = db()
    for uuid, t in api_get("/tags").items():
        con.execute("insert or replace into tags values (?, ?)", (uuid, t.get("title")))
    # Hold gruppetilhørighet oppdatert også for watches vi ikke synker nå:
    # en watch som er flyttet ut av gruppen (eller slettet) skal forsvinne fra rapporten.
    for (uuid,) in con.execute("select uuid from watches where source = 'changedetection'").fetchall():
        con.execute("update watches set tags = ? where uuid = ?",
                    (json.dumps((watches.get(uuid) or {}).get("tags") or []), uuid))
    for uuid in uuids:
        w = watches.get(uuid, {})
        con.execute(
            "insert or replace into watches (uuid, label, url, tags, last_checked) values (?, ?, ?, ?, ?)",
            (uuid, watch_label(w), w.get("url"), json.dumps(w.get("tags") or []), w.get("last_checked")),
        )
        have = {r[0] for r in con.execute("select ts from snapshots where watch_uuid = ?", (uuid,))}
        new = sorted(int(ts) for ts in api_get(f"/watch/{uuid}/history") if int(ts) not in have)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            texts = list(pool.map(lambda ts: api_get(f"/watch/{uuid}/history/{ts}", as_json=False), new))
        for ts, text in zip(new, texts):
            products = parse_products(text)
            con.execute("insert into snapshots (watch_uuid, ts, n_products) values (?, ?, ?)",
                        (uuid, ts, len(products)))
            con.executemany(
                "insert or ignore into observations (watch_uuid, ts, model, name, price, list_price)"
                " values (?, ?, ?, ?, ?, ?)",
                [(uuid, ts, p["model"], p["name"], p["price"], p["list_price"]) for p in products],
            )
        con.commit()
        print(f"{watch_label(w):40.40}  {len(new):4d} nye snapshots  ({len(have) + len(new)} totalt)")
    con.close()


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
    out: dict[str, list] = {}
    for model, ts, price, name in con.execute(
            "select model, ts, price, name from observations where watch_uuid = ? order by ts", (REF_SOURCE,)):
        out.setdefault(model, []).append([ts, price, name])
    return out


def build_report_data(tag: str | None) -> dict:
    con = db()
    tag_uuid = None
    if tag:
        rows = con.execute("select uuid from tags where uuid = ? or lower(title) = lower(?)", (tag, tag)).fetchall()
        if not rows:
            sys.exit(f"Fant ikke tag '{tag}' i databasen. Kjør sync først.")
        tag_uuid = rows[0][0]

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
    con.close()
    return {"generated": int(datetime.now(tz=timezone.utc).timestamp()), "categories": categories}


def write_report(tag: str | None, out: Path) -> None:
    data = build_report_data(tag)
    template = Path(__file__).with_name("report_template.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    out.write_text(template.replace("/*__DATA__*/null", payload), encoding="utf-8")
    n = sum(len(c["products"]) for c in data["categories"])
    print(f"Skrev {out} ({len(data['categories'])} kategorier, {n} produkter)")


def _read_messages(path: Path) -> list[dict]:
    if path.suffix.lower() == ".eml":
        return [finn.message_from_eml(path.read_bytes())]
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        return data if isinstance(data, list) else [data]
    # Bare tekstdelen: message_id blir sjekksummen av teksten, tidspunktet blir nå
    return [{"v": 1, "from": finn.SENDER, "subject": finn.SUBJECT_PREFIX, "text": text, "images": []}]


def finn_cli(args) -> None:
    con = db()
    try:
        if args.finn_cmd == "list":
            for uuid, label, last, mails, ads in con.execute(
                    "select w.uuid, w.label, w.last_checked,"
                    " (select count(*) from snapshots s where s.watch_uuid = w.uuid),"
                    " (select count(distinct item_id) from observations o where o.watch_uuid = w.uuid)"
                    " from watches w where w.source = ? order by w.label", (finn.SOURCE,)):
                when = datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M") if last else "-"
                print(f"{uuid:22}  {label:30.30}  {mails:4d} mailer  {ads:5d} annonser  siste {when}")
            return
        for name in args.files:
            for msg in _read_messages(Path(name)):
                if not finn.is_alert(msg.get("from"), msg.get("subject")):
                    print(f"{name}: hoppet over (ikke et FINN-søkevarsel: {msg.get('from')})")
                    continue
                try:
                    alert = finn.parse_alert(msg["text"], msg.get("images") or [])
                except finn.ParseError as e:
                    print(f"{name}: kunne ikke leses: {e}")
                    continue
                new = finn.store_alert(con, msg, alert)
                note = f", {alert['skipped']} blokker hoppet over" if alert["skipped"] else ""
                print(f"{name}: {alert['search_name']} ({alert['search_id']}): {len(alert['ads'])} av "
                      f"{alert['hits_total']} treff{note}{'' if new else ' (fantes fra før)'}")
    finally:
        con.close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list watches")

    s = sub.add_parser("snapshot", help="vis rå snapshot-tekst")
    s.add_argument("uuid")
    s.add_argument("timestamp", nargs="?", default="latest")

    h = sub.add_parser("history", help="prishistorikk per produkt")
    h.add_argument("uuid", nargs="?")
    h.add_argument("--all", action="store_true", help="alle watches")
    h.add_argument("--tag", help="alle watches i en gruppe (navn eller uuid), f.eks. Philips")
    h.add_argument("--model", help="bare denne modellkoden (f.eks. EP2331/10R1)")
    h.add_argument("--changes", action="store_true", help="bare rader der prisen endret seg")
    h.add_argument("--csv", metavar="FIL", help="skriv til CSV i stedet for JSON på stdout")
    sy = sub.add_parser("sync", help="hent nye snapshots til lokal database")
    sy.add_argument("uuid", nargs="?")
    sy.add_argument("--tag", help="gruppe (navn eller uuid)")
    sy.add_argument("--all", action="store_true")

    pj = sub.add_parser("prisjakt", help="legg inn eller vis laveste Prisjakt-pris for en modell")
    pj.add_argument("model", help="modellnummer som i rapporten, f.eks. AC4221/11R1")
    pj.add_argument("pris", nargs="?", help="laveste pris for ny modell, f.eks. 5307. Uten pris: vis historikk")
    pj.add_argument("--navn", help="produktnavnet på Prisjakt (valgfritt)")
    pj.add_argument("--slett", type=int, metavar="TS", help="slett innlegget med dette tidspunktet (Unix-sekunder)")

    fn = sub.add_parser("finn", help="FINN-søkevarsler")
    fsub = fn.add_subparsers(dest="finn_cmd", required=True)
    fi = fsub.add_parser("import", help="les varsler fra .eml, kømelding (.json) eller tekstdel (.txt)")
    fi.add_argument("files", nargs="+", metavar="FIL")
    fsub.add_parser("list", help="vis FINN-watcher (lagrede søk)")

    rp = sub.add_parser("report", help="lag HTML-rapport fra lokal database")
    rp.add_argument("--tag", help="bare denne gruppen")
    rp.add_argument("-o", "--out", default="report.html")
    args = p.parse_args()

    if args.cmd == "report":
        write_report(args.tag, Path(args.out))
        return

    if args.cmd == "prisjakt":
        try:
            if args.slett:
                print("Slettet" if delete_ref_price(args.model, args.slett) else "Fant ikke innlegget")
            elif args.pris:
                r = add_ref_price(args.model, args.pris, args.navn)
                print(f"Lagret {r['model']}: {r['price']:.2f} kr ({r['ts']})")
            else:
                con = db()
                rows = ref_prices(con).get(args.model.strip().upper(), [])
                con.close()
                for ts, price, name in rows:
                    when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
                    print(f"{ts}  {when}  {price:10.2f} kr  {name or ''}")
                if not rows:
                    print("Ingen Prisjakt-priser lagt inn for", args.model)
        except ValueError as e:
            sys.exit(str(e))
        return

    if args.cmd == "finn":
        finn_cli(args)
        return

    if args.cmd == "list":
        for uuid, w in list_watches().items():
            print(f"{uuid}  {watch_label(w):40.40}  {w.get('url')}")
        return

    if args.cmd == "snapshot":
        print(api_get(f"/watch/{args.uuid}/history/{args.timestamp}", as_json=False))
        return

    if not (args.uuid or args.all or args.tag):
        p.error("oppgi <uuid>, --tag eller --all")

    uuids, watches = select_watches(args.tag, args.all, args.uuid)

    if args.cmd == "sync":
        sync(uuids, watches)
        return
    rows = []
    for uuid in uuids:
        label = watch_label(watches.get(uuid, {}))
        for r in price_history(uuid):
            r["watch"] = label
            rows.append(r)

    if args.model:
        rows = [r for r in rows if r["model"].lower() == args.model.lower()]
    if args.changes:
        rows = only_changes(rows)

    fields = ["time", "watch", "model", "name", "price", "list_price", "timestamp", "uuid"]
    rows = [{k: r[k] for k in fields} for r in rows]

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields, delimiter=";")
            writer.writeheader()
            writer.writerows(rows)
        print(f"Skrev {len(rows)} rader til {args.csv}")
    else:
        json.dump(rows, sys.stdout, indent=2, ensure_ascii=False)
        print()


if __name__ == "__main__":
    main()
