"""Konfigurasjon fra miljøvariabler og .env.

.env leses fra gjeldende mappe eller en mappe over skriptet, første gang modulen importeres.
Variabler som allerede er satt (f.eks. av server.py fra appens options), overskrives ikke.
"""

from __future__ import annotations

import os
from pathlib import Path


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


class PricewatchError(RuntimeError):
    """Feil med en melding som kan vises som den er (CLI: avslutter, server: lagres i status)."""


def data_dir() -> Path:
    return Path(os.environ.get("PRICEWATCH_DATA", "data"))
