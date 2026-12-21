"""changedetection.io bak Cloudflare Access: API, parsing av Philips-snapshots og sync til databasen.

Autentisering skjer i to lag:
  1. Cloudflare Access  -> service token (CF-Access-Client-Id / CF-Access-Client-Secret)
  2. changedetection.io -> API-nøkkel (x-api-key), fra Settings > API
Cloudflare-variablene trengs bare når changedetection ligger bak Cloudflare Access.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from config import PricewatchError
from store import db


def base_url() -> str:
    return os.environ.get("CD_BASE_URL", "https://changedetection.jjohnsen.no").rstrip("/")


def _headers() -> dict[str, str]:
    if not os.environ.get("CD_API_KEY"):
        raise PricewatchError("Mangler CD_API_KEY (se .env.example)")
    headers = {"x-api-key": os.environ["CD_API_KEY"], "User-Agent": "pricewatch/1.0"}
    cf_id, cf_secret = os.environ.get("CF_ACCESS_CLIENT_ID"), os.environ.get("CF_ACCESS_CLIENT_SECRET")
    if bool(cf_id) != bool(cf_secret):
        raise PricewatchError("CF_ACCESS_CLIENT_ID og CF_ACCESS_CLIENT_SECRET må settes sammen")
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
            raise PricewatchError(
                "Cloudflare Access avviste forespørselen (redirect til innlogging).\n"
                "Sjekk at service-tokenet er riktig, og at Access-applikasjonen har en policy\n"
                "med action 'Service Auth' som inkluderer dette tokenet."
            )
        detail = e.read().decode("utf-8", errors="replace")[:500]
        raise PricewatchError(f"HTTP {e.code} fra {path}: {detail}")
    return json.loads(body) if as_json else body


# ---------------------------------------------------------------- prisparsing

# Modellkode, f.eks. "EP2331/10R1", "AC0920/10R1", "XU2000/20R1"
_MODEL = re.compile(r"^[A-Z]{2,4}\d{3,5}/\d{2}[A-Z0-9]*$")
# Prislinje, f.eks. "2 519,60 kr", "kr 3 799,60", "Foreslått utsalgspris 6 299,00 kr"
# Linjer som ikke er produktnavn: "4.4 av 5 stjerner. 249 omtaler", "4.4", "(249)", "Renovert", "Sammenlign"
_NOT_NAME = re.compile(r"(stjerner|omtaler|^[\d.,()\s]+$|^renovert$|^sammenlign$|^\*)", re.IGNORECASE)
_PRICE_LINE = re.compile(r"^(?P<label>[^\d]*?)\s*(?:kr\s*)?(?P<num>\d[\d \u00a0.]*(?:,\d{1,2})?)\s*(?:kr|,-)?$", re.IGNORECASE)


# Teksten Philips viser når kategorien er tom (elementet «.no-results .sorry» i filteret i changedetection)
_EMPTY = re.compile(r"^beklager, vi fant ingen resultater", re.IGNORECASE | re.MULTILINE)


def is_empty_category(snapshot: str) -> bool:
    """Siden sier selv at den ikke har produkter. Uten teksten kan et tomt snapshot være en feilside."""
    return bool(_EMPTY.search("\n".join(l.strip() for l in snapshot.splitlines()))) and not parse_products(snapshot)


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


# ---------------------------------------------------------------- watches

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
    raise PricewatchError(f"Fant ikke tag '{tag}'. Tilgjengelige: {', '.join(t.get('title', '') for t in tags.values())}")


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


# ---------------------------------------------------------------- sync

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
            # hits_total = 0: kategorien er tom. Ellers null for changedetection.
            con.execute("insert into snapshots (watch_uuid, ts, n_products, hits_total) values (?, ?, ?, ?)",
                        (uuid, ts, len(products), 0 if is_empty_category(text) else None))
            con.executemany(
                "insert or ignore into observations (watch_uuid, ts, model, name, price, list_price)"
                " values (?, ?, ?, ?, ?, ?)",
                [(uuid, ts, p["model"], p["name"], p["price"], p["list_price"]) for p in products],
            )
        con.commit()
        print(f"{watch_label(w):40.40}  {len(new):4d} nye snapshots  ({len(have) + len(new)} totalt)")
    con.close()
