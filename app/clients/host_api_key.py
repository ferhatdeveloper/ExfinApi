"""Host API_KEY yedek deposu.

WinForms anahtarı .env ve data/host_api_key.json dosyasına yazar.
API_KEY ortam değişkeni boşsa bu dosya kullanılır. Değer loglanmaz.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.config import resolve_base_dir


def host_api_key_path() -> Path:
    return resolve_base_dir() / "data" / "host_api_key.json"


def load_host_api_key() -> str:
    path = host_api_key_path()
    if not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return str(data.get("api_key") or "").strip()
