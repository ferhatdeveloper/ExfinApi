"""Serveria RDP bağlanırken aynı kullanıcının oturumunu tekilleştir.

Web/native istemci kapanınca IronRDP `session.shutdown()` RDP bağlantısını
keser; Windows oturumu logoff olmaz, Disconnected kalır. Sunucuda kullanıcı
başına birden fazla oturum açıksa sonraki bağlantı 'Select a session to
reconnect to' seçicisine düşer ve yeni kopuk oturum birikir.

Bu modül lisans kayıtlarına yazmaz.
Başka Windows kullanıcısının oturumunu kapatmaz.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.clients.windows_host import (
    HostAdminError,
    account_key,
    is_blocked_account,
    is_windows,
    list_sessions,
    logoff_session,
    normalize_username,
)

logger = logging.getLogger(__name__)

_TS = r"SYSTEM\CurrentControlSet\Control\Terminal Server"
_TS_POLICY = r"SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services"
_SINGLE_SESSION = "fSingleSessionPerUser"

_DISCONNECTED_STATES = frozenset({"disconnected", "disc", "4"})
_ACTIVE_STATES = frozenset({"active", "connected", "conn", "0", "1"})


def _state_name(session: dict[str, Any]) -> str:
    return str(session.get("state") or "").strip().lower()


def _state_code(session: dict[str, Any]) -> Optional[int]:
    raw = session.get("state_code")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def is_disconnected_session(session: dict[str, Any]) -> bool:
    code = _state_code(session)
    if code == 4:
        return True
    return _state_name(session) in _DISCONNECTED_STATES


def is_active_session(session: dict[str, Any]) -> bool:
    code = _state_code(session)
    if code in (0, 1):
        return True
    return _state_name(session) in _ACTIVE_STATES


def session_belongs_to_user(session: dict[str, Any], username: str) -> bool:
    wanted = account_key(username)
    if not wanted:
        return False
    user = account_key(str(session.get("username") or ""))
    account = account_key(str(session.get("account") or ""))
    return wanted == user or wanted == account


def _session_id(session: dict[str, Any]) -> int:
    try:
        return int(session.get("session_id") or 0)
    except (TypeError, ValueError):
        return 0


def _eligible_user_sessions(
    sessions: list[dict[str, Any]],
    username: str,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for session in sessions:
        sid = _session_id(session)
        if sid <= 0 or session.get("protected"):
            continue
        if not session_belongs_to_user(session, username):
            continue
        user = str(session.get("username") or session.get("account") or "")
        if user and is_blocked_account(user):
            continue
        rows.append(session)
    return rows


def plan_user_session_reuse(
    sessions: list[dict[str, Any]],
    username: str,
) -> dict[str, Any]:
    """Aynı kullanıcının fazla kopuk oturumlarını seç. Diğer kullanıcılara dokunma."""
    mine = _eligible_user_sessions(sessions, username)
    actives = sorted(
        (row for row in mine if is_active_session(row)),
        key=_session_id,
    )
    disconnected = sorted(
        (row for row in mine if is_disconnected_session(row)),
        key=_session_id,
    )
    keep: Optional[dict[str, Any]] = None
    extras: list[dict[str, Any]] = []
    if actives:
        keep = actives[0]
        extras = [
            row
            for row in disconnected
            if row.get("can_logoff") is not False
        ]
    elif disconnected:
        keep = disconnected[0]
        extras = [
            row
            for row in disconnected[1:]
            if row.get("can_logoff") is not False
        ]
    keep_id = _session_id(keep) if keep is not None else None
    logoff_ids = [_session_id(row) for row in extras if _session_id(row) > 0]
    return {
        "username": username,
        "keep_session_id": keep_id,
        "reuse": keep_id is not None,
        "logoff_session_ids": logoff_ids,
        "same_user_session_count": len(mine),
    }


def _reg_dword(path: str, name: str) -> Optional[int]:
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
    except OSError:
        return None
    try:
        val, _typ = winreg.QueryValueEx(key, name)
        return int(val)
    except (OSError, TypeError, ValueError):
        return None
    finally:
        winreg.CloseKey(key)


def _set_reg_dword(path: str, name: str, value: int) -> None:
    import winreg

    key = winreg.CreateKeyEx(
        winreg.HKEY_LOCAL_MACHINE,
        path,
        0,
        winreg.KEY_SET_VALUE,
    )
    try:
        winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(value))
    finally:
        winreg.CloseKey(key)


def enable_single_session_per_user() -> dict[str, Any]:
    """Kullanıcı başına tek RDS oturumu. Lisans anahtarlarına yazılmaz."""
    if not is_windows():
        return {"applied": False, "reason": "not_windows", "value": None}
    previous = _reg_dword(_TS, _SINGLE_SESSION)
    policy_previous = _reg_dword(_TS_POLICY, _SINGLE_SESSION)
    try:
        if previous != 1:
            _set_reg_dword(_TS, _SINGLE_SESSION, 1)
        if policy_previous != 1:
            _set_reg_dword(_TS_POLICY, _SINGLE_SESSION, 1)
    except OSError as exc:
        logger.warning("single session policy write failed err=%s", exc)
        return {
            "applied": False,
            "reason": "registry",
            "previous": previous,
            "policy_previous": policy_previous,
            "value": previous,
        }
    current = _reg_dword(_TS, _SINGLE_SESSION)
    return {
        "applied": current == 1,
        "previous": previous,
        "policy_previous": policy_previous,
        "value": current,
    }


def prepare_user_rdp_session(username: str) -> dict[str, Any]:
    """Serveria bağlanmadan önce: tek oturum ilkesi + aynı kullanıcının fazla kopuk oturumları."""
    if not is_windows():
        raise HostAdminError(
            "RDP oturum hazırlığı yalnızca Windows API sunucusunda çalışır.",
            status_code=501,
        )
    name = normalize_username(username)
    if is_blocked_account(name):
        raise HostAdminError("Bu hesapla RDP oturumu açılamaz.", status_code=403)
    listed = list_sessions()
    sessions = list(listed.get("sessions") or [])
    plan = plan_user_session_reuse(sessions, name)
    logged_off: list[int] = []
    failed: list[int] = []
    for sid in plan["logoff_session_ids"]:
        target = next((row for row in sessions if _session_id(row) == sid), None)
        if target is None or not session_belongs_to_user(target, name):
            continue
        if is_active_session(target):
            continue
        try:
            logoff_session(sid)
            logged_off.append(sid)
        except Exception as exc:
            failed.append(sid)
            logger.warning(
                "rdp reuse logoff failed session_id=%s user=%s err=%s",
                sid,
                account_key(name),
                exc,
            )
    policy = enable_single_session_per_user()
    logger.info(
        "rdp reuse prepare user=%s keep=%s logoff=%s single_session=%s",
        account_key(name),
        plan.get("keep_session_id"),
        logged_off,
        policy.get("value"),
    )
    return {
        "ok": True,
        "username": name,
        "keep_session_id": plan.get("keep_session_id"),
        "reuse": bool(plan.get("reuse")),
        "logged_off": logged_off,
        "logoff_failed": failed,
        "single_session": policy,
        "close_behavior": "disconnect",
    }
