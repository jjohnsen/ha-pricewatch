"""OpenAI Responses API med Structured Outputs (strict JSON-skjema), via urllib.

Nøkkelen leses fra OPENAI_API_KEY og modellen fra OPENAI_MODEL. Nøkkelen logges aldri.
store: false, så OpenAI ikke tar vare på forespørselen som et lagret svar.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from config import PricewatchError

API_URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-6-luna"  # billigste modell i OpenAI sin prisliste (desember 2026)


def enabled() -> bool:
    return bool(os.environ.get("OPENAI_API_KEY"))


def _post(body: dict) -> dict:
    req = urllib.request.Request(API_URL, data=json.dumps(body).encode(), method="POST", headers={
        "Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("error", {}).get("message", "")
        except ValueError:
            detail = ""
        raise PricewatchError(f"OpenAI svarte HTTP {e.code}: {detail[:300]}") from None
    except urllib.error.URLError as e:
        raise PricewatchError(f"Fikk ikke kontakt med OpenAI: {e.reason}") from None


def respond_json(instructions: str, data: str, name: str, schema: dict, post=_post) -> dict:
    """Ett kall der svaret må følge schema. Returnerer svaret som dict."""
    if not enabled():
        raise PricewatchError("Mangler OPENAI_API_KEY")
    response = post({
        "model": os.environ.get("OPENAI_MODEL") or DEFAULT_MODEL,
        "instructions": instructions,
        "input": data,
        "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
        "store": False,
    })
    if response.get("status") != "completed":
        raise PricewatchError(f"OpenAI-svaret er ikke fullført: {response.get('status')} "
                              f"{(response.get('incomplete_details') or {}).get('reason', '')}".strip())
    for item in response.get("output") or []:
        if item.get("type") != "message":
            continue  # f.eks. reasoning
        for part in item.get("content") or []:
            if part.get("type") == "refusal":
                raise PricewatchError(f"OpenAI avslo: {part.get('refusal')}")
            if part.get("type") == "output_text":
                return json.loads(part["text"])
    raise PricewatchError("OpenAI-svaret mangler tekst")
