"""RDP koruması: şifre yetmez, cihaz beyaz listede veya telefonda onaylı olmalı.

Koruma kapalıyken mevcut RDP davranışı değişmez. Açıkken:
- kayıtlı / onaylı cihaz bağlanır
- bilinmeyen istemci talebe düşer ve 6 haneli kod üretilir
- normal RDP oturumu cihaz adı ve adresinden denetlenir, onaysızsa kesilir
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

from app.config import resolve_base_dir

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_GATEWAY_UNTIL = 0.0
REQUEST_TTL_SEC = 10 * 60
GATEWAY_ALLOW_SEC = 90

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})


def guard_path() -> Path:
    override = (os.environ.get("RDP_GUARD_PATH") or "").strip()
    if override:
        return Path(override)
    return resolve_base_dir() / "data" / "rdp_guard.json"


def _empty() -> dict[str, Any]:
    return {"enabled": False, "devices": [], "requests": []}


def _read() -> dict[str, Any]:
    path = guard_path()
    if not path.is_file():
        return _empty()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("rdp guard store unreadable")
        return _empty()
    if not isinstance(raw, dict):
        return _empty()
    devices = raw.get("devices") if isinstance(raw.get("devices"), list) else []
    requests = raw.get("requests") if isinstance(raw.get("requests"), list) else []
    return {
        "enabled": raw.get("enabled") is True,
        "devices": [row for row in devices if isinstance(row, dict)],
        "requests": [row for row in requests if isinstance(row, dict)],
    }


def _write(state: dict[str, Any]) -> None:
    path = guard_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _now() -> float:
    return time.time()


def _purge(state: dict[str, Any]) -> None:
    now = _now()
    kept = []
    for row in state["requests"]:
        status = str(row.get("status") or "")
        expires = float(row.get("expires_at") or 0)
        if status == "pending" and expires and expires <= now:
            row = dict(row)
            row["status"] = "expired"
        kept.append(row)
    state["requests"] = kept[-200:]


def _norm(value: Any) -> str:
    return str(value or "").strip()


def _norm_key(value: Any) -> str:
    return _norm(value).lower()


def mark_gateway_connect() -> None:
    global _GATEWAY_UNTIL
    _GATEWAY_UNTIL = _now() + GATEWAY_ALLOW_SEC


def gateway_recently_allowed() -> bool:
    return _now() <= _GATEWAY_UNTIL


def reset_gateway_mark() -> None:
    global _GATEWAY_UNTIL
    _GATEWAY_UNTIL = 0.0


def _public_request(row: dict[str, Any]) -> dict[str, Any]:
    code = _norm(row.get("code"))
    request_id = _norm(row.get("id"))
    return {
        "id": request_id,
        "code": code,
        "status": _norm(row.get("status")) or "pending",
        "username": _norm(row.get("username")),
        "device_id": _norm(row.get("device_id")),
        "device_name": _norm(row.get("device_name")),
        "client_name": _norm(row.get("client_name")),
        "client_address": _norm(row.get("client_address")),
        "platform": _norm(row.get("platform")),
        "source": _norm(row.get("source")),
        "session_id": row.get("session_id"),
        "created_at": row.get("created_at"),
        "expires_at": row.get("expires_at"),
        "qr_text": f"serveria-rdp:{request_id}:{code}",
    }


def _public_device(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": _norm(row.get("id")),
        "name": _norm(row.get("name")),
        "client_name": _norm(row.get("client_name")),
        "platform": _norm(row.get("platform")),
        "source": _norm(row.get("source")),
        "approved_at": row.get("approved_at"),
    }


def snapshot() -> dict[str, Any]:
    with _LOCK:
        state = _read()
        _purge(state)
        _write(state)
        pending = [_public_request(row) for row in state["requests"] if row.get("status") == "pending"]
        return {
            "ok": True,
            "enabled": state["enabled"],
            "devices": [_public_device(row) for row in state["devices"]],
            "pending": pending,
            "pending_count": len(pending),
        }


def set_enabled(enabled: bool) -> dict[str, Any]:
    with _LOCK:
        state = _read()
        state["enabled"] = bool(enabled)
        _purge(state)
        _write(state)
    logger.warning("rdp guard enabled=%s", bool(enabled))
    return snapshot()


def register_device(
    *,
    device_id: str = "",
    device_name: str = "",
    client_name: str = "",
    platform: str = "",
    username: str = "",
    source: str = "app",
) -> dict[str, Any]:
    """Koruma kapalıyken cihazı beyaz listeye yazar. Açıkken yalnızca onaylı cihaz geçer."""
    device_id = _norm(device_id)
    client_name = _norm(client_name) or _norm(device_name)
    with _LOCK:
        state = _read()
        _purge(state)
        if not state["enabled"]:
            if device_id or client_name:
                if not any(_device_match(row, device_id=device_id, client_name=client_name) for row in state["devices"]):
                    state["devices"].append(
                        {
                            "id": device_id or f"rdp:{_norm_key(client_name)}",
                            "name": _norm(device_name) or client_name or device_id,
                            "client_name": client_name,
                            "platform": _norm(platform),
                            "source": _norm(source) or "register",
                            "approved_at": _now(),
                        }
                    )
            _write(state)
            return {"ok": True, "enabled": False, "allowed": True, "request": None}
        allowed = any(_device_match(row, device_id=device_id, client_name=client_name) for row in state["devices"])
        _write(state)
    if allowed:
        return {"ok": True, "enabled": True, "allowed": True, "request": None}
    return request_access(
        username=username,
        device_id=device_id,
        device_name=device_name,
        client_name=client_name,
        platform=platform,
        source=source,
    )


def _device_match(row: dict[str, Any], *, device_id: str, client_name: str) -> bool:
    if device_id and _norm_key(row.get("id")) == _norm_key(device_id):
        return True
    wanted = _norm_key(client_name)
    if not wanted:
        return False
    return wanted in {_norm_key(row.get("client_name")), _norm_key(row.get("name"))}


def is_allowed(*, device_id: str = "", client_name: str = "") -> bool:
    with _LOCK:
        state = _read()
        if not state["enabled"]:
            return True
        return any(_device_match(row, device_id=device_id, client_name=client_name) for row in state["devices"])


def _find_pending(state: dict[str, Any], *, device_id: str, client_name: str, username: str) -> Optional[dict[str, Any]]:
    for row in state["requests"]:
        if row.get("status") != "pending":
            continue
        same_device = device_id and _norm_key(row.get("device_id")) == _norm_key(device_id)
        same_client = client_name and _norm_key(row.get("client_name")) == _norm_key(client_name)
        same_user = not username or _norm_key(row.get("username")) == _norm_key(username)
        if same_user and (same_device or same_client):
            return row
    return None


def request_access(
    *,
    username: str = "",
    device_id: str = "",
    device_name: str = "",
    client_name: str = "",
    client_address: str = "",
    platform: str = "",
    source: str = "app",
    session_id: Optional[int] = None,
) -> dict[str, Any]:
    device_id = _norm(device_id)
    client_name = _norm(client_name) or _norm(device_name)
    username = _norm(username)
    with _LOCK:
        state = _read()
        _purge(state)
        if not state["enabled"] or any(
            _device_match(row, device_id=device_id, client_name=client_name) for row in state["devices"]
        ):
            _write(state)
            return {"ok": True, "enabled": state["enabled"], "allowed": True, "request": None}
        existing = _find_pending(state, device_id=device_id, client_name=client_name, username=username)
        if existing is None:
            existing = {
                "id": secrets.token_hex(8),
                "code": f"{secrets.randbelow(1000000):06d}",
                "status": "pending",
                "username": username,
                "device_id": device_id,
                "device_name": _norm(device_name) or client_name,
                "client_name": client_name,
                "client_address": _norm(client_address),
                "platform": _norm(platform),
                "source": _norm(source) or "app",
                "session_id": session_id,
                "created_at": _now(),
                "expires_at": _now() + REQUEST_TTL_SEC,
            }
            state["requests"].append(existing)
            logger.warning(
                "rdp guard request user=%s client=%s source=%s",
                username or "-",
                client_name or device_id or "-",
                source,
            )
        _write(state)
        return {
            "ok": True,
            "enabled": True,
            "allowed": False,
            "request": _public_request(existing),
        }


def request_status(request_id: str) -> dict[str, Any]:
    key = _norm(request_id)
    with _LOCK:
        state = _read()
        _purge(state)
        _write(state)
        for row in state["requests"]:
            if _norm(row.get("id")) == key:
                allowed = row.get("status") == "approved" or not state["enabled"]
                return {"ok": True, "allowed": allowed, "request": _public_request(row)}
    return {"ok": False, "allowed": False, "request": None}


def approve_request(request_id: str, *, code: str = "") -> dict[str, Any]:
    key = _norm(request_id)
    given = _norm(code)
    with _LOCK:
        state = _read()
        _purge(state)
        target = None
        for row in state["requests"]:
            if _norm(row.get("id")) == key:
                target = row
                break
        if target is None:
            raise ValueError("Onay talebi bulunamadı.")
        if target.get("status") != "pending":
            raise ValueError("Bu talep artık beklemiyor.")
        if given and given != _norm(target.get("code")):
            raise ValueError("Onay kodu hatalı.")
        target["status"] = "approved"
        target["approved_at"] = _now()
        device_id = _norm(target.get("device_id")) or f"rdp:{_norm_key(target.get('client_name')) or key}"
        client_name = _norm(target.get("client_name")) or _norm(target.get("device_name"))
        if not any(_device_match(row, device_id=device_id, client_name=client_name) for row in state["devices"]):
            state["devices"].append(
                {
                    "id": device_id,
                    "name": _norm(target.get("device_name")) or client_name or device_id,
                    "client_name": client_name,
                    "platform": _norm(target.get("platform")),
                    "source": "approval",
                    "approved_at": _now(),
                }
            )
        _write(state)
        logger.warning("rdp guard approved request=%s client=%s", key, client_name or device_id)
    return snapshot()


def deny_request(request_id: str) -> dict[str, Any]:
    key = _norm(request_id)
    with _LOCK:
        state = _read()
        _purge(state)
        found = False
        for row in state["requests"]:
            if _norm(row.get("id")) == key and row.get("status") == "pending":
                row["status"] = "denied"
                found = True
                break
        if not found:
            raise ValueError("Onay talebi bulunamadı.")
        _write(state)
    return snapshot()


def remove_device(device_id: str) -> dict[str, Any]:
    key = _norm_key(device_id)
    with _LOCK:
        state = _read()
        before = len(state["devices"])
        state["devices"] = [row for row in state["devices"] if _norm_key(row.get("id")) != key]
        if len(state["devices"]) == before:
            raise ValueError("Cihaz beyaz listede yok.")
        _write(state)
    return snapshot()


def approve_by_code(code: str) -> dict[str, Any]:
    given = _norm(code)
    if len(given) != 6 or not given.isdigit():
        raise ValueError("Onay kodu 6 haneli olmalı.")
    with _LOCK:
        state = _read()
        _purge(state)
        match = next(
            (row for row in state["requests"] if row.get("status") == "pending" and _norm(row.get("code")) == given),
            None,
        )
    if match is None:
        raise ValueError("Onay kodu bulunamadı veya süresi doldu.")
    return approve_request(str(match.get("id")), code=given)


def enforce_sessions() -> dict[str, Any]:
    """Açık korumada onaysız RDP oturumunu keser ve talep açar."""
    from app.clients.windows_host import disconnect_session, is_windows, list_sessions

    if not is_windows():
        return {"ok": True, "checked": 0, "blocked": 0}
    state = snapshot()
    if not state["enabled"]:
        return {"ok": True, "checked": 0, "blocked": 0}
    blocked = 0
    checked = 0
    try:
        sessions = list_sessions().get("sessions") or []
    except Exception as exc:
        logger.debug("rdp guard session list failed: %s", exc)
        return {"ok": False, "checked": 0, "blocked": 0}
    for session in sessions:
        if not isinstance(session, dict):
            continue
        if session.get("protected") or int(session.get("session_id") or 0) == 0:
            continue
        station = _norm(session.get("session_name")).lower()
        if "rdp" not in station:
            continue
        if _norm(session.get("state")) not in {"Active", "Connected", "Idle"}:
            continue
        checked += 1
        address = _norm(session.get("client_address"))
        client_name = _norm(session.get("client_name"))
        if address in _LOOPBACK:
            if gateway_recently_allowed():
                continue
        elif is_allowed(client_name=client_name):
            continue
        try:
            disconnect_session(int(session["session_id"]))
        except Exception as exc:
            logger.warning("rdp guard disconnect failed session=%s err=%s", session.get("session_id"), exc)
            continue
        request_access(
            username=_norm(session.get("username")),
            client_name=client_name or address or station,
            client_address=address,
            source="rdp",
            session_id=int(session.get("session_id") or 0),
            platform="rdp",
        )
        blocked += 1
    return {"ok": True, "checked": checked, "blocked": blocked}
