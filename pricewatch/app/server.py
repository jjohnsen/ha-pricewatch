"""Home Assistant-app: synker prisdata med jevne mellomrom og serverer rapporten via Ingress.

Leser innstillinger fra /data/options.json (skrevet av Supervisor), eller fra
PRICEWATCH_OPTIONS når den kjøres lokalt for testing.

Endepunkter (relative, så de virker bak Ingress-prefikset):
  GET  /        rapporten (eller en venteside før første sync er ferdig)
  GET  status   JSON med tidspunkt og feil fra siste kjøring
  GET  products JSON-liste med produktene i rapporten (modell, navn, status, priser, siste Prisjakt-pris)
  GET  img/<id> bildet til en FINN-annonse, hentet og lagret i /data/images første gang
  POST sync     start en sync nå, og hent FINN-varsler
  POST prisjakt JSON {model, price, name?} lagrer laveste Prisjakt-pris, eller {model, delete: ts}
                sletter et innlegg. Rapporten skrives på nytt.
  POST finn     JSON med ett FINN-varsel eller en liste (samme format som kømeldingene, se finn.py). Lagrer,
                klassifiserer og skriver rapporten på nytt. Svarer med resultat per varsel.
  POST images   JSON-liste med bildeadresser (images.finncdn.no/.../item/<id>/...) for annonser uten bilde,
                eller {"urls": [...]}.
  POST classify JSON {all?, watch?} klassifiserer FINN-annonser som venter. all: hele historikken på nytt
                (etter endret katalog). watch: bare dette søket (søkets ID).
  POST check/<id>  henter annonsesiden på finn.no og lagrer status (aktiv, reservert, solgt, inaktiv, fjernet)
                og info (pris, tilstand, beskrivelse, sted, frakt). Svarer med det som er lagret.
  POST ad/<id>  JSON {status} setter status for hånd (status null fjerner den).
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import changedetection
import classify
import finn
import finn_mail
import finn_status
import images
import openai_client
import prisjakt
import report
from config import PricewatchError, data_dir
from store import db

OPTIONS_PATH = Path(os.environ.get("PRICEWATCH_OPTIONS", "/data/options.json"))
INGRESS_IP = "172.30.32.2"
MAIL_INTERVAL = 15 * 60

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("pricewatch")


def load_options() -> dict:
    opts = json.loads(OPTIONS_PATH.read_text(encoding="utf-8")) if OPTIONS_PATH.exists() else {}
    env = {
        "CD_BASE_URL": opts.get("base_url"),
        "CD_API_KEY": opts.get("api_key"),
        "CF_ACCESS_CLIENT_ID": opts.get("cf_access_client_id"),
        "CF_ACCESS_CLIENT_SECRET": opts.get("cf_access_client_secret"),
        "OPENAI_API_KEY": opts.get("openai_api_key"),
        "OPENAI_MODEL": opts.get("openai_model"),
        "FINN_MAIL_URL": opts.get("finn_mail_url"),
        "FINN_MAIL_KEY": opts.get("finn_mail_key"),
    }
    for key, value in env.items():
        if value:
            os.environ[key] = value
    os.environ.setdefault("PRICEWATCH_DATA", "/data")
    if "PRICEWATCH_OPTIONS" not in os.environ:  # i Home Assistant: katalogen ligger i appens konfigurasjonsmappe
        os.environ.setdefault("PRICEWATCH_FINN_CONFIG", "/config/finn.json")
    return {
        "tag": opts.get("tag") or os.environ.get("PRICEWATCH_TAG") or None,
        "interval": int(opts.get("interval_minutes") or os.environ.get("PRICEWATCH_INTERVAL", 60)) * 60,
        "port": int(os.environ.get("PRICEWATCH_PORT", 8099)),
        # Lokalt (PRICEWATCH_OPTIONS satt) slipper alle til; i Home Assistant bare Ingress-proxyen
        "ingress_only": "PRICEWATCH_OPTIONS" not in os.environ,
    }


OPTS = load_options()  # setter miljøvariablene modulene leser når de kalles
REPORT = data_dir() / "report.html"
state = {"running": False, "last_ok": None, "last_run": None, "error": None, "classify_error": None,
         "mail_last_ok": None, "mail_error": None}
wake = threading.Event()
mail_wake = threading.Event()
lock = threading.Lock()


def run_once() -> None:
    with lock:
        state["running"] = True
        state["last_run"] = int(time.time())
        try:
            uuids, watches = changedetection.select_watches(OPTS["tag"], all_=not OPTS["tag"])
            changedetection.sync(uuids, watches)
            run_classify()
            report.write_report(OPTS["tag"], REPORT)
            state["last_ok"], state["error"] = int(time.time()), None
        except PricewatchError as e:
            state["error"] = str(e)
            log.error("Sync feilet: %s", e)
        except Exception as e:
            state["error"] = f"{type(e).__name__}: {e}"
            log.exception("Sync feilet")
        finally:
            state["running"] = False


def run_classify(all_: bool = False, watch: str | None = None) -> dict:
    """Klassifiser FINN-annonser som venter. En feil her stopper ikke sync, men vises i status."""
    if not openai_client.enabled():
        return {}
    con = db()
    try:
        done = classify.classify(con, all_, watch)
        state["classify_error"] = None
        if any(done.values()):
            log.info("Klassifisert: %s", done)
        return done
    except PricewatchError as e:
        state["classify_error"] = str(e)
        log.error("Klassifisering feilet: %s", e)
        return {}
    finally:
        con.close()


def loop() -> None:
    while True:
        run_once()
        wake.wait(OPTS["interval"])
        wake.clear()


def run_mail() -> None:
    """Hent nye FINN-varsler fra Cloudflare. En feil vises i status og prøves igjen neste gang."""
    try:
        mails = finn_mail.fetch()   # utenfor låsen: kan ta noen sekunder
        if mails:
            with lock:
                con = db()
                try:
                    results = finn_mail.store(con, mails)
                finally:
                    con.close()
                for r in results:
                    log.log(logging.WARNING if "error" in r else logging.INFO, "FINN-e-post: %s", r)
                if any(r.get("new") for r in results):
                    run_classify()
                    report.write_report(OPTS["tag"], REPORT)
            if OPTS["ingress_only"]:   # bare appen i Home Assistant sletter; en lokal test skal ikke ta varslene fra den
                finn_mail.delete(results)
        state["mail_last_ok"], state["mail_error"] = int(time.time()), None
    except PricewatchError as e:
        state["mail_error"] = str(e)
        log.error("%s", e)
    except Exception as e:
        state["mail_error"] = f"{type(e).__name__}: {e}"
        log.exception("Henting av FINN-e-post feilet")


def mail_loop() -> None:
    while True:
        run_mail()
        mail_wake.wait(MAIL_INTERVAL)
        mail_wake.clear()


WAITING = """<!DOCTYPE html><html lang="nb"><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<title>Prisoversikt</title><style>body{font:15px system-ui,sans-serif;padding:40px;color:#444}</style></head>
<body><h1>Prisoversikt</h1><p>{msg}</p></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self) -> bool:
        if OPTS["ingress_only"] and self.client_address[0] != INGRESS_IP:
            self._send(403, b"Kun tilgjengelig via Home Assistant Ingress", "text/plain; charset=utf-8")
            return False
        return True

    def do_GET(self) -> None:
        if not self._allowed():
            return
        path = self.path.split("?")[0].rstrip("/")
        if path.endswith("/status") or path == "status":
            con = db()
            try:
                finn_watches = classify.watches_status(con)
            finally:
                con.close()
            body = {**state, "finn": finn_watches, "finn_catalog": str(classify.catalog_path())}
            self._send(200, json.dumps(body, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        elif path.endswith("products"):
            rows = []
            for c in report.build_report_data(OPTS["tag"])["categories"]:
                if c.get("kind") == "finn":
                    continue   # Philips-produktene; FINN-søkene ligger i GET status
                for pr in c["products"]:
                    ref = pr["ref"][-1] if pr["ref"] else None
                    rows.append({"model": pr["model"], "name": pr["name"], "category": c["label"],
                                 "state": pr["state"], "price": pr["price"], "list_price": pr["list_price"],
                                 "prisjakt": ref[1] if ref else None, "prisjakt_ts": ref[0] if ref else None})
            self._send(200, json.dumps(rows, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        elif m := re.search(r"(?:^|/)img/(\d+)$", path):
            try:
                img = images.image_path(m.group(1))
            except Exception as e:   # FINN svarte ikke, eller ikke et bilde: prøv igjen neste gang
                log.warning("Bilde %s: %s", m.group(1), e)
                img = None
            if img:
                self._send(200, img.read_bytes(), "image/jpeg", "private, max-age=31536000, immutable")
            else:
                self._send(404, b"", "text/plain")
        elif REPORT.exists():
            self._send(200, REPORT.read_bytes(), "text/html; charset=utf-8")
        else:
            msg = (f"Første sync feilet: {state['error']}" if state["error"]
                   else "Henter prisdata for første gang. Siden oppdateres av seg selv.")
            self._send(200, WAITING.replace("{msg}", msg).encode(), "text/html; charset=utf-8")

    def do_POST(self) -> None:
        if not self._allowed():
            return
        path = self.path.split("?")[0].rstrip("/")
        if path.endswith("sync"):
            wake.set()
            mail_wake.set()
            self._send(202, json.dumps({"started": True}).encode(), "application/json")
        elif path.endswith("prisjakt"):
            self._prisjakt()
        elif path.endswith("classify"):
            self._classify()
        elif path.endswith("finn"):
            self._finn()
        elif path.endswith("images"):
            self._images()
        elif m := re.search(r"(?:^|/)(check|ad)/(\d+)$", path):
            self._ad_status(m.group(1), m.group(2))
        else:
            self._send(404, b"", "text/plain")

    def _prisjakt(self) -> None:
        def reply(code: int, obj: dict) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            model = str(body.get("model") or "")
            with lock:  # ikke skriv mens en sync pågår
                if body.get("delete"):
                    if not prisjakt.delete_ref_price(model, int(body["delete"])):
                        return reply(404, {"error": "Fant ikke innlegget"})
                    result = {"deleted": int(body["delete"])}
                else:
                    result = prisjakt.add_ref_price(model, body.get("price"), body.get("name"))
                report.write_report(OPTS["tag"], REPORT)
            log.info("Prisjakt %s: %s", model, result)
            reply(200, result)
        except (ValueError, TypeError) as e:
            reply(400, {"error": str(e)})
        except PricewatchError as e:
            reply(500, {"error": str(e)})

    def _finn(self) -> None:
        def reply(code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"[]")
        except ValueError as e:
            return reply(400, {"error": f"Ugyldig JSON: {e}"})
        results = []
        with lock:
            con = db()
            try:
                for msg in body if isinstance(body, list) else [body]:
                    if not finn.is_alert(msg.get("from"), msg.get("subject")):
                        results.append({"message_id": msg.get("message_id"), "error": "ikke et FINN-søkevarsel"})
                        continue
                    try:
                        alert = finn.parse_alert(msg.get("text") or "", msg.get("images") or [])
                    except finn.ParseError as e:
                        results.append({"message_id": msg.get("message_id"), "error": str(e)})
                        continue
                    new = finn.store_alert(con, msg, alert)
                    results.append({"message_id": msg.get("message_id"), "search": alert["search_name"],
                                    "ads": len(alert["ads"]), "new": new})
            finally:
                con.close()
            classified = run_classify() if any(r.get("new") for r in results) else {}
            report.write_report(OPTS["tag"], REPORT)
        log.info("FINN-varsler: %d mottatt, %d nye", len(results), sum(bool(r.get("new")) for r in results))
        reply(200, {"results": results, "classified": classified, "classify_error": state["classify_error"]})

    def _images(self) -> None:
        try:
            urls = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"[]")
            if isinstance(urls, dict):   # {"urls": [...]} (enkelte klienter kan ikke sende en liste med tekster)
                urls = urls.get("urls") or []
        except ValueError as e:
            return self._send(400, json.dumps({"error": f"Ugyldig JSON: {e}"}).encode(), "application/json")
        with lock:
            con = db()
            try:
                n = finn.fill_images(con, urls if isinstance(urls, list) else [])
            finally:
                con.close()
            if n:
                report.write_report(OPTS["tag"], REPORT)
        log.info("Bildeadresser: %d mottatt, %d annonser fikk bilde", len(urls), n)
        self._send(200, json.dumps({"received": len(urls), "filled": n}).encode(), "application/json")

    def _ad_status(self, action: str, item_id: str) -> None:
        def reply(code: int, obj: dict) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        try:
            if action == "check":
                page = finn_status.fetch(item_id)   # utenfor låsen: kan ta noen sekunder
            else:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            with lock:
                con = db()
                try:
                    result = (finn_status.save_check(con, item_id, page) if action == "check"
                              else finn_status.set_manual(con, item_id, body.get("status")))
                finally:
                    con.close()
                report.write_report(OPTS["tag"], REPORT)
        except (finn_status.CheckError, ValueError, AttributeError) as e:
            log.warning("Annonse %s (%s): %s", item_id, action, e)
            return reply(400 if action == "ad" else 502, {"error": str(e)})
        log.info("Annonse %s: %s%s", item_id, result["status"], " (for hånd)" if action == "ad" else "")
        reply(200, result)

    def _classify(self) -> None:
        def reply(code: int, obj: dict) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if not openai_client.enabled():
                return reply(400, {"error": "openai_api_key er ikke satt"})
            with lock:
                done = run_classify(bool(body.get("all")), body.get("watch"))
                report.write_report(OPTS["tag"], REPORT)
            if state["classify_error"]:
                return reply(500, {"error": state["classify_error"], "classified": done})
            reply(200, {"classified": done})
        except PricewatchError as e:
            reply(500, {"error": str(e)})

    def log_message(self, fmt, *args) -> None:  # stille tilgangslogg
        pass


def main() -> None:
    log.info("Starter. Tag: %s, intervall: %d min", OPTS["tag"] or "(alle)", OPTS["interval"] // 60)
    threading.Thread(target=loop, daemon=True).start()
    if finn_mail.enabled():
        threading.Thread(target=mail_loop, daemon=True).start()
        log.info("Henter FINN-varsler hvert %d. minutt", MAIL_INTERVAL // 60)
    ThreadingHTTPServer(("0.0.0.0", OPTS["port"]), Handler).serve_forever()


if __name__ == "__main__":
    main()
