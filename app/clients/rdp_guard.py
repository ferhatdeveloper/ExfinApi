"""RDP koruması: lanly.app bağlantıları; yerel/doğrudan isteğe bağlı.

Koruma kapalıyken mevcut RDP davranışı değişmez. Açıkken:
- lanly.app HTTP (Host / X-Forwarded-Host `*.lanly.app`, veya tünel Host'u
  loopback origin'e yazdıysa CF-Ray / CF-Connecting-IP) onay ister
- native RDP, Windows'un göremediği `{kod}-rdp.lanly.app` adını taşımaz;
  aynı makinedeki cloudflared sürecinin yerel RDP portuna bağlanması sinyaldir
- skip_local_direct varsayılan açık: yerel, doğrudan, LAN RDP onay istemez
- skip_local_direct kapalıysa yerel/doğrudan da mevcut onay akışına girer
- kayıtlı / onaylı cihaz bağlanır
- bilinmeyen istemci talebe düşer ve 6 haneli kod üretilir
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Optional

from app.config import resolve_base_dir

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_GATEWAY_UNTIL = 0.0
_GATEWAY_VIA_LANLY = False
_GATEWAY_SLOTS = 0
_TAGGED_LOOPBACK: dict[int, bool] = {}
REQUEST_TTL_SEC = 10 * 60
GATEWAY_ALLOW_SEC = 90

_LOOPBACK = frozenset({"127.0.0.1", "::1", "localhost"})
_CREATE_NO_WINDOW = 0x08000000


def guard_path() -> Path:
    override = (os.environ.get("RDP_GUARD_PATH") or "").strip()
    if override:
        return Path(override)
    return resolve_base_dir() / "data" / "rdp_guard.json"


def _empty() -> dict[str, Any]:
    return {"enabled": False, "skip_local_direct": True, "devices": [], "requests": []}


def _skip_local_direct(raw: dict[str, Any]) -> bool:
    if "skip_local_direct" not in raw:
        return True
    return raw.get("skip_local_direct") is not False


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
        "skip_local_direct": _skip_local_direct(raw),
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


def _header_get(headers: Any, name: str) -> str:
    if headers is None:
        return ""
    getter = getattr(headers, "get", None)
    if getter is None and isinstance(headers, Mapping):
        getter = headers.get
    if getter is None:
        return ""
    value = getter(name)
    if value is None:
        value = getter(name.lower())
    return str(value or "").strip()


def _hostname_only(value: str) -> str:
    raw = (value or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        raw = raw.split("://", 1)[1]
    raw = raw.split("/", 1)[0]
    raw = raw.rsplit("@", 1)[-1]
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end] if end > 1 else raw
    if raw.count(":") == 1:
        raw = raw.split(":", 1)[0]
    return raw.rstrip(".")


def hostname_is_lanly(value: str) -> bool:
    host = _hostname_only(value)
    return host == "lanly.app" or host.endswith(".lanly.app")


def _host_is_loopback_origin(value: str) -> bool:
    host = _hostname_only(value)
    return (not host) or host in _LOOPBACK or host.startswith("127.")


def connection_via_lanly(*, headers: Any = None, hostname: str = "") -> bool:
    """HTTP/WS isteğinin lanly.app (Cloudflare tüneli) üzerinden gelip gelmediği."""
    candidates = (
        hostname,
        _header_get(headers, "host"),
        _header_get(headers, "x-forwarded-host"),
    )
    if any(hostname_is_lanly(item) for item in candidates):
        return True
    # Named tünel origin Host'u 127.0.0.1 yapabilir; CF başlıkları tünelde kalır.
    origin = hostname or _header_get(headers, "host")
    if _host_is_loopback_origin(origin) and (
        _header_get(headers, "cf-ray") or _header_get(headers, "cf-connecting-ip")
    ):
        return True
    return False


def request_via_lanly(request: Any) -> bool:
    hostname = ""
    url = getattr(request, "url", None)
    if url is not None:
        hostname = str(getattr(url, "hostname", "") or "")
    return connection_via_lanly(headers=getattr(request, "headers", None), hostname=hostname)


def mark_gateway_connect(*, via_lanly: bool = False) -> None:
    global _GATEWAY_UNTIL, _GATEWAY_VIA_LANLY, _GATEWAY_SLOTS
    _GATEWAY_UNTIL = _now() + GATEWAY_ALLOW_SEC
    _GATEWAY_VIA_LANLY = bool(via_lanly)
    _GATEWAY_SLOTS = 1


def gateway_recently_allowed() -> bool:
    return _now() <= _GATEWAY_UNTIL


def gateway_connect_via_lanly() -> bool:
    return gateway_recently_allowed() and _GATEWAY_VIA_LANLY


def reset_gateway_mark() -> None:
    global _GATEWAY_UNTIL, _GATEWAY_VIA_LANLY, _GATEWAY_SLOTS
    _GATEWAY_UNTIL = 0.0
    _GATEWAY_VIA_LANLY = False
    _GATEWAY_SLOTS = 0
    _TAGGED_LOOPBACK.clear()


def _is_loopback_client(address: str) -> bool:
    host = _hostname_only(address)
    if not host:
        return True
    return host in _LOOPBACK or host.startswith("127.")


def _rdp_listen_port() -> int:
    raw = (os.environ.get("EXFIN_RDP_PORT") or "").strip()
    if raw.isdigit():
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    try:
        from app.clients.windows_remoteapp import rdp_status

        port = int(rdp_status().get("port") or 3389)
        if 1 <= port <= 65535:
            return port
    except Exception:
        pass
    return 3389


def _windows_pid_image(pid: int) -> str:
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return ""
    process_query_limited = 0x1000
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(process_query_limited, False, int(pid))
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        query = kernel32.QueryFullProcessImageNameW
        query.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        query.restype = wintypes.BOOL
        if not query(handle, 0, buf, ctypes.byref(size)):
            return ""
        return str(buf.value or "")
    except Exception:
        return ""
    finally:
        try:
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def _loopback_rdp_client_images(port: int) -> Optional[list[str]]:
    """Yerel RDP portuna bağlanan süreç adları. Tarama yoksa None."""
    kwargs: dict[str, Any] = {
        "text": True,
        "timeout": 5,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    try:
        out = subprocess.check_output(["netstat", "-ano", "-p", "tcp"], **kwargs)
    except Exception as exc:
        logger.debug("rdp guard netstat failed: %s", exc)
        return None
    images: list[str] = []
    suffix = f":{int(port)}"
    for line in str(out or "").splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        remote, state, pid_s = parts[2], parts[3], parts[4]
        if state.upper() != "ESTABLISHED":
            continue
        if not (remote.endswith(suffix) or remote.endswith(f"]:{int(port)}")):
            continue
        remote_host = _hostname_only(remote)
        if remote_host not in _LOOPBACK and not remote_host.startswith("127."):
            continue
        try:
            pid = int(pid_s)
        except Exception:
            continue
        images.append(_windows_pid_image(pid).lower())
    return images


def cloudflared_connected_to_rdp() -> bool:
    """Native lanly RDP: bu makinedeki cloudflared yerel RDP portuna bağlı mı.

    Windows `{kod}-rdp.lanly.app` adını oturumda göremez. Köprü süreci görünür.
    Tarama başarısızsa lanly tarafını zayıflatmamak için True döner.
    """
    images = _loopback_rdp_client_images(_rdp_listen_port())
    if images is None:
        return True
    return any("cloudflared" in (name or "") for name in images)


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
            "skip_local_direct": state["skip_local_direct"],
            "applies_to": "lanly.app" if state["skip_local_direct"] else "all",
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


def set_skip_local_direct(skip: bool) -> dict[str, Any]:
    with _LOCK:
        state = _read()
        state["skip_local_direct"] = bool(skip)
        _purge(state)
        _write(state)
    logger.warning("rdp guard skip_local_direct=%s", bool(skip))
    return snapshot()


def local_direct_skips_guard() -> bool:
    with _LOCK:
        return bool(_read().get("skip_local_direct", True))


def register_device(
    *,
    device_id: str = "",
    device_name: str = "",
    client_name: str = "",
    platform: str = "",
    username: str = "",
    source: str = "app",
    via_lanly: bool = True,
) -> dict[str, Any]:
    """Koruma kapalıyken cihazı beyaz listeye yazar. Açıkken yalnızca lanly.app onay ister."""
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
        if not via_lanly and state.get("skip_local_direct", True):
            _write(state)
            return {"ok": True, "enabled": True, "allowed": True, "request": None}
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


def _block_session(session: dict[str, Any], *, client_name: str, address: str, station: str) -> bool:
    from app.clients.windows_host import disconnect_session

    sid = int(session.get("session_id") or 0)
    try:
        disconnect_session(sid)
    except Exception as exc:
        logger.warning("rdp guard disconnect failed session=%s err=%s", session.get("session_id"), exc)
        return False
    request_access(
        username=_norm(session.get("username")),
        client_name=client_name or address or station,
        client_address=address,
        source="rdp",
        session_id=sid,
        platform="rdp",
    )
    return True


def enforce_sessions() -> dict[str, Any]:
    """Açık korumada onaysız RDP oturumunu keser. Yerel/doğrudan atlama isteğe bağlıdır."""
    from app.clients.windows_host import is_windows, list_sessions

    if not is_windows():
        return {"ok": True, "checked": 0, "blocked": 0}
    state = snapshot()
    if not state["enabled"]:
        return {"ok": True, "checked": 0, "blocked": 0}
    skip_local = state.get("skip_local_direct") is not False
    blocked = 0
    checked = 0
    try:
        sessions = list_sessions().get("sessions") or []
    except Exception as exc:
        logger.debug("rdp guard session list failed: %s", exc)
        return {"ok": False, "checked": 0, "blocked": 0}
    live_ids: set[int] = set()
    lanly_native = cloudflared_connected_to_rdp() if skip_local else False
    global _GATEWAY_SLOTS
    for session in sessions:
        if not isinstance(session, dict):
            continue
        sid = int(session.get("session_id") or 0)
        if sid:
            live_ids.add(sid)
        if session.get("protected") or sid == 0:
            continue
        station = _norm(session.get("session_name")).lower()
        if "rdp" not in station:
            continue
        if _norm(session.get("state")) not in {"Active", "Connected", "Idle"}:
            continue
        checked += 1
        address = _norm(session.get("client_address"))
        client_name = _norm(session.get("client_name"))
        if skip_local:
            if not _is_loopback_client(address):
                continue
            tagged = _TAGGED_LOOPBACK.get(sid)
            if tagged is None and gateway_recently_allowed() and _GATEWAY_SLOTS > 0:
                tagged = _GATEWAY_VIA_LANLY
                _TAGGED_LOOPBACK[sid] = tagged
                _GATEWAY_SLOTS = max(0, _GATEWAY_SLOTS - 1)
            if tagged is False:
                continue
            if tagged is True:
                continue
            if not lanly_native:
                continue
            if is_allowed(client_name=client_name):
                continue
        else:
            if address in _LOOPBACK:
                if gateway_recently_allowed():
                    continue
            elif is_allowed(client_name=client_name):
                continue
        if _block_session(session, client_name=client_name, address=address, station=station):
            blocked += 1
    for stale in [key for key in _TAGGED_LOOPBACK if key not in live_ids]:
        _TAGGED_LOOPBACK.pop(stale, None)
    return {"ok": True, "checked": checked, "blocked": blocked}
