"""Kısa ömürlü tarayıcı RDP oturum izinleri. Parola yalnızca bellekte tutulur."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Optional

_LOCK = threading.Lock()
_SESSIONS: dict[str, dict[str, Any]] = {}
TTL_SEC = 180


def _purge_locked(now: Optional[float] = None) -> None:
    ts = now if now is not None else time.time()
    dead = [token for token, row in _SESSIONS.items() if float(row["expires_at"]) <= ts]
    for token in dead:
        _SESSIONS.pop(token, None)


def create_session(
    *,
    username: str,
    mode: str,
    destination: str,
    alias: str = "",
    remoteapp_name: str = "",
    password: str = "",
) -> dict[str, Any]:
    token = secrets.token_urlsafe(32)
    now = time.time()
    row = {
        "token": token,
        "username": username,
        "mode": mode,
        "alias": alias,
        "remoteapp_name": remoteapp_name,
        "destination": destination,
        "password": password or "",
        "expires_at": now + TTL_SEC,
        "used": False,
    }
    with _LOCK:
        _purge_locked(now)
        _SESSIONS[token] = row
    return {
        "token": token,
        "expires_in": TTL_SEC,
        "username": username,
        "mode": mode,
        "alias": alias,
        "destination": destination,
    }


def peek_session(token: str) -> Optional[dict[str, Any]]:
    key = (token or "").strip()
    if not key:
        return None
    with _LOCK:
        _purge_locked()
        row = _SESSIONS.get(key)
        if row is None:
            return None
        return dict(row)


def consume_session(token: str) -> Optional[dict[str, Any]]:
    key = (token or "").strip()
    if not key:
        return None
    with _LOCK:
        _purge_locked()
        row = _SESSIONS.get(key)
        if row is None or row.get("used"):
            return None
        row["used"] = True
        return dict(row)


def reset_sessions() -> None:
    with _LOCK:
        _SESSIONS.clear()
