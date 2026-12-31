"""Windows kullanıcı taşıma: dışa aktarma ve eksik hesap oluşturma.

Parola Windows özetinden okunmaz. Oluşturma isteğindeki parola loglanmaz
ve yanıtta dönülmez.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.clients.windows_host import (
    HostAdminError,
    _require_windows,
    _win_err,
    is_blocked_account,
    is_hidden_list_account,
    normalize_username,
)
from app.clients.windows_terminal_codes import terminal_copy_status

logger = logging.getLogger(__name__)

UF_ACCOUNTDISABLE = 0x0002
UF_NORMAL_ACCOUNT = 0x0200
USER_PRIV_USER = 1

# Taşınmayan yerleşik hesaplar (SYSTEM ayrıca blocked).
_SKIP_MIGRATE = frozenset(
    {
        "guest",
        "defaultaccount",
        "wdagutilityaccount",
        "defaultuser0",
    }
)

_EXPORT_KEYS = (
    "username",
    "display_name",
    "disabled",
    "admin",
    "blocked",
    "migratable",
    "skip_reason",
)


def local_username(raw: str) -> str:
    return normalize_username(raw).split("\\")[-1]


def validate_migration_password(password: Optional[str]) -> str:
    pwd = password if password is not None else ""
    if len(pwd) < 1 or len(pwd) > 256:
        raise HostAdminError("Yeni şifre 1–256 karakter olmalı.")
    if "\x00" in pwd:
        raise HostAdminError("Yeni şifre geçersiz karakter içeriyor.")
    return pwd


def skip_reason_for(username: str) -> Optional[str]:
    name = (username or "").strip()
    if not name:
        return "Geçersiz kullanıcı adı."
    if is_blocked_account(name):
        return "Sistem / servis hesabı taşınmaz."
    if is_hidden_list_account(name) or name.split("\\")[-1].lower() in _SKIP_MIGRATE:
        return "Yerleşik konuk veya varsayılan hesap taşınmaz."
    return None


def sanitize_export_user(row: dict[str, Any]) -> dict[str, Any]:
    """Dışa aktarma satırından parola ve özet alanlarını düşürür."""
    username = str(row.get("username") or "").strip()
    reason = skip_reason_for(username)
    display = str(row.get("display_name") or username).strip() or username
    return {
        "username": username,
        "display_name": display,
        "disabled": bool(row.get("disabled")),
        "admin": bool(row.get("admin")),
        "blocked": bool(row.get("blocked")) or is_blocked_account(username),
        "migratable": reason is None,
        "skip_reason": reason,
    }


_SECRET_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "new_password",
        "hash",
        "nt_hash",
        "lm_hash",
        "secret",
        "ciphertext",
    }
)


def export_contains_secret(payload: Any) -> bool:
    if isinstance(payload, dict):
        for key, value in payload.items():
            if str(key).lower() in _SECRET_KEYS:
                return True
            if export_contains_secret(value):
                return True
        return False
    if isinstance(payload, list):
        return any(export_contains_secret(item) for item in payload)
    return False


def export_migration_users() -> dict[str, Any]:
    _require_windows()
    users = [
        _public_export_row(sanitize_export_user(row))
        for row in _enum_migration_users()
        if not is_hidden_list_account(str(row.get("username") or ""))
    ]
    users.sort(key=lambda u: str(u.get("username") or "").lower())
    return {
        "ok": True,
        "count": len(users),
        "users": users,
        "terminals": terminal_copy_status(),
    }


def create_local_user(
    username: str,
    password: str,
    *,
    display_name: Optional[str] = None,
    disabled: bool = False,
    admin: bool = False,
) -> dict[str, Any]:
    """Eksik yerel hesabı oluşturur. Parola loglanmaz / yanıtta dönülmez."""
    name = local_username(username)
    reason = skip_reason_for(name)
    if reason:
        raise HostAdminError(reason, status_code=403)
    pwd = validate_migration_password(password)
    _require_windows()
    created = False
    existed = _user_exists(name)
    if existed:
        logger.info("host user already exists user=%s", name)
        return {
            "ok": True,
            "action": "exists",
            "created": False,
            "username": name,
            "message": "Yerel kullanıcı zaten var.",
        }
    _net_user_add(name, pwd, display_name=(display_name or name).strip() or name)
    created = True
    if disabled:
        _net_user_set_disabled(name, True)
    if admin:
        _add_to_administrators(name)
    apply_password_if_present(name, pwd)
    pwd = ""
    logger.info("host user created user=%s admin=%s disabled=%s", name, bool(admin), bool(disabled))
    return {
        "ok": True,
        "action": "create",
        "created": created,
        "username": name,
        "message": "Yerel kullanıcı oluşturuldu.",
    }


def apply_password_if_present(username: str, password: str) -> None:
    """Oluşturma sonrası hedefte kayıtlı parolayı host kasasına yazar."""
    name = local_username(username)
    pwd = validate_migration_password(password)
    try:
        from app.clients.windows_passwords import save_windows_password

        save_windows_password(name, pwd)
    except Exception as exc:
        logger.warning("windows password store failed user=%s error=%s", name, type(exc).__name__)
    finally:
        pwd = ""


def _public_export_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in _EXPORT_KEYS}


def _enum_migration_users() -> list[dict[str, Any]]:
    import ctypes
    from ctypes import wintypes

    netapi = ctypes.WinDLL("netapi32", use_last_error=True)

    class USER_INFO_0(ctypes.Structure):
        _fields_ = [("usri0_name", wintypes.LPWSTR)]

    buf = ctypes.c_void_p()
    read = wintypes.DWORD(0)
    total = wintypes.DWORD(0)
    resume = wintypes.DWORD(0)
    netapi.NetUserEnum.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    netapi.NetUserEnum.restype = wintypes.DWORD
    status_n = netapi.NetUserEnum(
        None,
        0,
        2,
        ctypes.byref(buf),
        0xFFFFFFFF,
        ctypes.byref(read),
        ctypes.byref(total),
        ctypes.byref(resume),
    )
    if status_n != 0:
        raise _win_err("Yerel kullanıcı listesi alınamadı", int(status_n))
    users: list[dict[str, Any]] = []
    try:
        arr = ctypes.cast(buf, ctypes.POINTER(USER_INFO_0))
        for i in range(int(read.value)):
            name = arr[i].usri0_name or ""
            if not name:
                continue
            detail = _user_detail(name)
            users.append(detail)
    finally:
        if buf:
            netapi.NetApiBufferFree(buf)
    return users


def _user_detail(username: str) -> dict[str, Any]:
    import ctypes
    from ctypes import wintypes

    netapi = ctypes.WinDLL("netapi32", use_last_error=True)

    class USER_INFO_2(ctypes.Structure):
        _fields_ = [
            ("usri2_name", wintypes.LPWSTR),
            ("usri2_password", wintypes.LPWSTR),
            ("usri2_password_age", wintypes.DWORD),
            ("usri2_priv", wintypes.DWORD),
            ("usri2_home_dir", wintypes.LPWSTR),
            ("usri2_comment", wintypes.LPWSTR),
            ("usri2_flags", wintypes.DWORD),
            ("usri2_script_path", wintypes.LPWSTR),
            ("usri2_auth_flags", wintypes.DWORD),
            ("usri2_full_name", wintypes.LPWSTR),
            ("usri2_usr_comment", wintypes.LPWSTR),
            ("usri2_parms", wintypes.LPWSTR),
            ("usri2_workstations", wintypes.LPWSTR),
            ("usri2_last_logon", wintypes.DWORD),
            ("usri2_last_logoff", wintypes.DWORD),
            ("usri2_acct_expires", wintypes.DWORD),
            ("usri2_max_storage", wintypes.DWORD),
            ("usri2_units_per_week", wintypes.DWORD),
            ("usri2_logon_hours", ctypes.c_void_p),
            ("usri2_bad_pw_count", wintypes.DWORD),
            ("usri2_num_logons", wintypes.DWORD),
            ("usri2_logon_server", wintypes.LPWSTR),
            ("usri2_country_code", wintypes.DWORD),
            ("usri2_code_page", wintypes.DWORD),
        ]

    buf = ctypes.c_void_p()
    netapi.NetUserGetInfo.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    netapi.NetUserGetInfo.restype = wintypes.DWORD
    status_n = netapi.NetUserGetInfo(None, username, 2, ctypes.byref(buf))
    display = username
    disabled = False
    if status_n == 0 and buf:
        try:
            info = ctypes.cast(buf, ctypes.POINTER(USER_INFO_2)).contents
            # usri2_password okunmaz / saklanmaz
            display = (info.usri2_full_name or info.usri2_comment or username) or username
            disabled = bool(int(info.usri2_flags) & UF_ACCOUNTDISABLE)
        finally:
            netapi.NetApiBufferFree(buf)
    return {
        "username": username,
        "display_name": display,
        "disabled": disabled,
        "admin": _user_is_admin(username),
        "blocked": is_blocked_account(username),
    }


def _user_exists(username: str) -> bool:
    import ctypes
    from ctypes import wintypes

    netapi = ctypes.WinDLL("netapi32", use_last_error=True)
    buf = ctypes.c_void_p()
    netapi.NetUserGetInfo.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    netapi.NetUserGetInfo.restype = wintypes.DWORD
    status_n = netapi.NetUserGetInfo(None, username, 0, ctypes.byref(buf))
    if buf:
        netapi.NetApiBufferFree(buf)
    if status_n == 0:
        return True
    if int(status_n) == 2221:
        return False
    raise _win_err("Yerel kullanıcı sorgulanamadı", int(status_n))


def _net_user_add(username: str, password: str, *, display_name: str) -> None:
    import ctypes
    from ctypes import wintypes

    netapi = ctypes.WinDLL("netapi32", use_last_error=True)

    class USER_INFO_1(ctypes.Structure):
        _fields_ = [
            ("usri1_name", wintypes.LPWSTR),
            ("usri1_password", wintypes.LPWSTR),
            ("usri1_password_age", wintypes.DWORD),
            ("usri1_priv", wintypes.DWORD),
            ("usri1_home_dir", wintypes.LPWSTR),
            ("usri1_comment", wintypes.LPWSTR),
            ("usri1_flags", wintypes.DWORD),
            ("usri1_script_path", wintypes.LPWSTR),
        ]

    info = USER_INFO_1()
    info.usri1_name = username
    info.usri1_password = password
    info.usri1_password_age = 0
    info.usri1_priv = USER_PRIV_USER
    info.usri1_home_dir = None
    info.usri1_comment = display_name[:256]
    info.usri1_flags = UF_NORMAL_ACCOUNT | 0x0001  # UF_SCRIPT
    info.usri1_script_path = None
    parm_err = wintypes.DWORD(0)
    netapi.NetUserAdd.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
    ]
    netapi.NetUserAdd.restype = wintypes.DWORD
    status_n = netapi.NetUserAdd(None, 1, ctypes.byref(info), ctypes.byref(parm_err))
    info.usri1_password = None
    if status_n != 0:
        code = int(status_n)
        if code == 2224:
            raise HostAdminError(f"Yerel kullanıcı zaten var: {username}", status_code=409)
        if code == 2245:
            raise HostAdminError("Şifre Windows parola politikasına uymuyor.", status_code=400)
        raise _win_err("Yerel kullanıcı oluşturulamadı", code)


def _net_user_set_disabled(username: str, disabled: bool) -> None:
    import ctypes
    from ctypes import wintypes

    netapi = ctypes.WinDLL("netapi32", use_last_error=True)

    class USER_INFO_1008(ctypes.Structure):
        _fields_ = [("usri1008_flags", wintypes.DWORD)]

    buf = ctypes.c_void_p()
    netapi.NetUserGetInfo.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    netapi.NetUserGetInfo.restype = wintypes.DWORD
    status_n = netapi.NetUserGetInfo(None, username, 1008, ctypes.byref(buf))
    flags = UF_NORMAL_ACCOUNT
    if status_n == 0 and buf:
        try:
            flags = int(ctypes.cast(buf, ctypes.POINTER(USER_INFO_1008)).contents.usri1008_flags)
        finally:
            netapi.NetApiBufferFree(buf)
    if disabled:
        flags |= UF_ACCOUNTDISABLE
    else:
        flags &= ~UF_ACCOUNTDISABLE
    info = USER_INFO_1008()
    info.usri1008_flags = flags
    parm_err = wintypes.DWORD(0)
    netapi.NetUserSetInfo.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
    ]
    netapi.NetUserSetInfo.restype = wintypes.DWORD
    status_n = netapi.NetUserSetInfo(None, username, 1008, ctypes.byref(info), ctypes.byref(parm_err))
    if status_n != 0:
        raise _win_err("Kullanıcı durumu güncellenemedi", int(status_n))


def _administrators_group_name() -> str:
    import ctypes
    from ctypes import wintypes

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    sid = ctypes.create_string_buffer(68)
    sid_size = wintypes.DWORD(68)
    # WinBuiltinAdministratorsSid = 26
    if not advapi.CreateWellKnownSid(26, None, sid, ctypes.byref(sid_size)):
        return "Administrators"
    name = ctypes.create_unicode_buffer(256)
    domain = ctypes.create_unicode_buffer(256)
    name_len = wintypes.DWORD(256)
    domain_len = wintypes.DWORD(256)
    use = wintypes.DWORD(0)
    if not advapi.LookupAccountSidW(
        None, sid, name, ctypes.byref(name_len), domain, ctypes.byref(domain_len), ctypes.byref(use)
    ):
        return "Administrators"
    return name.value or "Administrators"


def _add_to_administrators(username: str) -> None:
    import ctypes
    from ctypes import wintypes

    netapi = ctypes.WinDLL("netapi32", use_last_error=True)

    class LOCALGROUP_MEMBERS_INFO_3(ctypes.Structure):
        _fields_ = [("lgrmi3_domainandname", wintypes.LPWSTR)]

    member = LOCALGROUP_MEMBERS_INFO_3()
    member.lgrmi3_domainandname = username
    netapi.NetLocalGroupAddMembers.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    netapi.NetLocalGroupAddMembers.restype = wintypes.DWORD
    status_n = netapi.NetLocalGroupAddMembers(
        None, _administrators_group_name(), 3, ctypes.byref(member), 1
    )
    if status_n not in (0, 1378):  # 1378 = already member
        raise _win_err("Yönetici grubuna eklenemedi", int(status_n))


def _user_is_admin(username: str) -> bool:
    import ctypes
    from ctypes import wintypes

    if username.lower() == "administrator":
        return True
    netapi = ctypes.WinDLL("netapi32", use_last_error=True)

    class LOCALGROUP_USERS_INFO_0(ctypes.Structure):
        _fields_ = [("lgrui0_name", wintypes.LPWSTR)]

    buf = ctypes.c_void_p()
    read = wintypes.DWORD(0)
    total = wintypes.DWORD(0)
    netapi.NetUserGetLocalGroups.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    netapi.NetUserGetLocalGroups.restype = wintypes.DWORD
    status_n = netapi.NetUserGetLocalGroups(
        None,
        username,
        0,
        0,
        ctypes.byref(buf),
        0xFFFFFFFF,
        ctypes.byref(read),
        ctypes.byref(total),
    )
    if status_n != 0:
        return False
    admin_name = _administrators_group_name().lower()
    found = False
    try:
        arr = ctypes.cast(buf, ctypes.POINTER(LOCALGROUP_USERS_INFO_0))
        for i in range(int(read.value)):
            group = (arr[i].lgrui0_name or "").lower()
            if group == admin_name or group == "administrators":
                found = True
                break
    finally:
        if buf:
            netapi.NetApiBufferFree(buf)
    return found
