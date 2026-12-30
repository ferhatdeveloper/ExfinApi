"""Yerel Windows hesap şifrelerinin host üzerinde saklanması.

Şifre loglanmaz ve yönetim API yanıtında dönmez. RDP otomatik giriş için
yalnızca kısa ömürlü oturum izni üzerinden kullanılır.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.config import get_settings, resolve_base_dir
from app.security.crypto import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)


def store_path() -> Path:
    return resolve_base_dir() / "data" / "windows_account_secrets.json"


def _key() -> str:
    settings = get_settings()
    return (settings.credentials_encryption_key or settings.jwt_secret or "").strip()


def _read() -> dict[str, Any]:
    path = store_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(payload: dict[str, Any]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _norm(username: str) -> str:
    return (username or "").strip().split("\\")[-1].lower()


def save_windows_password(username: str, password: str) -> None:
    name = _norm(username)
    secret = password if password is not None else ""
    if not name or not secret:
        return
    data = _read()
    data[name] = encrypt_secret(secret, _key())
    _write(data)
    logger.info("windows password stored user=%s", name)


def load_windows_password(username: str) -> str:
    name = _norm(username)
    if not name:
        return ""
    raw = str(_read().get(name) or "")
    if not raw:
        return ""
    try:
        return decrypt_secret(raw, _key())
    except Exception:
        logger.warning("windows password unreadable user=%s", name)
        return ""
