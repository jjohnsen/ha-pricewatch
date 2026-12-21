"""Pricewatch: kommandolinje for prishistorikk fra changedetection.io, Prisjakt og FINN.

Konfigurasjon leses fra miljøvariabler eller fra en .env-fil (i gjeldende mappe eller
en mappe over skriptet), se config.py. Data lagres i $PRICEWATCH_DATA (standard: ./data).

Moduler: changedetection.py (API, parsing, sync), store.py (database), prisjakt.py,
report.py (rapport), finn.py (FINN-søkevarsler). Kjøres også som Home Assistant-app: se server.py.

Bruk:
  python pricewatch.py list                          # list alle watches
  python pricewatch.py snapshot <uuid> [timestamp]   # rå tekst (default: latest)
  python pricewatch.py sync --tag Philips            # hent nye snapshots til data/pricewatch.sqlite
  python pricewatch.py history --tag Philips --changes   # prisendringer i gruppen (fra databasen)
  python pricewatch.py history --model EP2331/10R1
  python pricewatch.py history --changes --csv priser.csv
  python pricewatch.py report --tag Philips          # lag report.html fra databasen
  python pricewatch.py prisjakt AC4221/11R1 5307      # legg inn laveste Prisjakt-pris (uten pris: vis)
  python pricewatch.py finn import varsel.eml         # les FINN-søkevarsler (.eml, kømelding .json, tekst .txt)
  python pricewatch.py finn fetch                    # hent varsler fra Cloudflare-Workeren
  python pricewatch.py finn list                     # FINN-watcher (lagrede søk)
  python pricewatch.py finn classify [--all]         # klassifiser annonser med OpenAI (katalog i finn.json)
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

import classify
import finn
import finn_mail
from changedetection import api_get, list_watches, select_watches, sync, watch_label
from config import PricewatchError
from prisjakt import add_ref_price, delete_ref_price, ref_prices
from report import history, only_changes, write_report
from store import db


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
            print(f"Katalog: {classify.catalog_path()}")
            for w in classify.watches_status(con):
                print(f"{w['search_id']:12}  {w['label']:30.30}  {w['ads']:5d} annonser  {w['unclassified']:5d} venter"
                      f"  {'katalog' if w['catalog'] else 'uten katalog'}  siste {w['last'] or '-'}")
            return
        if args.finn_cmd == "classify":
            for uuid, n in classify.classify(con, args.all, args.watch).items():
                print(f"{uuid}: {n} annonser klassifisert")
            for model, n in con.execute(
                    "select model, count(distinct item_id) from observations o join watches w on w.uuid = o.watch_uuid"
                    " where w.source = ? and (? is null or w.uuid in (?, ?)) group by model order by 2 desc",
                    (finn.SOURCE, args.watch, args.watch, finn.watch_uuid(args.watch or ""))):
                print(f"  {n:4d}  {model}")
            return
        if args.finn_cmd == "fetch":
            if not finn_mail.enabled():
                raise PricewatchError("FINN_MAIL_URL og FINN_MAIL_KEY må være satt")
            results = finn_mail.store(con, finn_mail.fetch())   # sletter ikke: det gjør bare appen
            for r in results:
                print(json.dumps(r, ensure_ascii=False))
            print(f"{len(results)} e-poster, {sum(bool(r.get('new')) for r in results)} nye varsler")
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

    h = sub.add_parser("history", help="prishistorikk per produkt fra databasen (kjør sync først)")
    h.add_argument("uuid", nargs="?", help="bare denne watchen (standard: alle)")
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
    fsub.add_parser("fetch", help="hent varsler fra Cloudflare-Workeren (krever FINN_MAIL_URL og FINN_MAIL_KEY)")
    fsub.add_parser("list", help="vis FINN-watcher (lagrede søk) og om de har katalog")
    fc = fsub.add_parser("classify", help="klassifiser annonser som venter (krever OPENAI_API_KEY og finn.json)")
    fc.add_argument("--watch", metavar="ID", help="bare dette søket (søkets ID)")
    fc.add_argument("--all", action="store_true", help="klassifiser hele historikken på nytt (etter endret katalog)")

    rp = sub.add_parser("report", help="lag HTML-rapport fra lokal database")
    rp.add_argument("--tag", help="bare denne gruppen")
    rp.add_argument("-o", "--out", default="report.html")
    args = p.parse_args()
    try:
        run(p, args)
    except (PricewatchError, ValueError) as e:
        sys.exit(str(e))


def run(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.cmd == "report":
        write_report(args.tag, Path(args.out))
        return

    if args.cmd == "prisjakt":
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

    if args.cmd == "sync":
        if not (args.uuid or args.all or args.tag):
            p.error("oppgi <uuid>, --tag eller --all")
        sync(*select_watches(args.tag, args.all, args.uuid))
        return

    rows = history(args.tag, args.uuid, args.model)
    if args.changes:
        rows = only_changes(rows)
    fields = ["time", "watch", "model", "name", "price", "list_price", "timestamp", "uuid"]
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
