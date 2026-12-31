"""Windows RemoteApp yayını ve RDP durumu.

Workgroup / RDS olmayan kutularda TSAppAllowList kaydı kullanılır.
İstemci RemoteApp .rdp dosyası veya tarayıcı masaüstü oturumu ile bağlanır.
"""

from __future__ import annotations

import logging
import os
import re
import time
import urllib.request
from typing import Any, Optional

from app.clients.windows_host import HostAdminError, _require_windows, is_windows

logger = logging.getLogger(__name__)

_ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_ALLOWLIST = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Terminal Server\TSAppAllowList"
_APPS = _ALLOWLIST + r"\Applications"
_TS = r"SYSTEM\CurrentControlSet\Control\Terminal Server"
_RDP_TCP = r"SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp"
_TS_POLICY = r"SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services"
_LICENSE_SERVERS = r"SYSTEM\CurrentControlSet\Services\TermService\Parameters\LicenseServers"
_LICENSING_CORE = r"SYSTEM\CurrentControlSet\Control\Terminal Server\RCM\Licensing Core"


def normalize_alias(raw: str) -> str:
    alias = (raw or "").strip()
    if alias.startswith("||"):
        alias = alias[2:]
    if not _ALIAS_RE.match(alias):
        raise HostAdminError(
            "RemoteApp takma adı harf veya rakamla başlamalı; yalnızca harf, rakam, nokta, alt çizgi ve tire kullanılabilir.",
            status_code=400,
        )
    return alias


def alias_from_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "", (name or "").replace(" ", ""))
    if not cleaned:
        cleaned = "RemoteApp"
    if cleaned[0].isdigit():
        cleaned = "App" + cleaned
    return normalize_alias(cleaned[:64])


def _validate_exe_path(path: str) -> str:
    value = (path or "").strip().strip('"')
    if not value:
        raise HostAdminError("RemoteApp program yolu gerekli", status_code=400)
    if ".." in value.replace("/", "\\").split("\\"):
        raise HostAdminError("Program yolu göreli olamaz", status_code=400)
    if not os.path.isabs(value):
        raise HostAdminError("Program yolu mutlak olmalı", status_code=400)
    if not value.lower().endswith(".exe"):
        raise HostAdminError("RemoteApp yalnızca .exe programları yayınlar", status_code=400)
    if not os.path.isfile(value):
        raise HostAdminError(f"Program bulunamadı: {value}", status_code=400)
    return value


def _reg_dword(path: str, name: str, default: Optional[int] = None) -> Optional[int]:
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
        try:
            val, _typ = winreg.QueryValueEx(key, name)
            return int(val)
        finally:
            winreg.CloseKey(key)
    except OSError:
        return default


def split_license_servers(raw: str) -> list[str]:
    names: list[str] = []
    for part in re.split(r"[,;\s]+", raw or ""):
        name = part.strip().strip("\\")
        if name and name not in names:
            names.append(name)
    return names


def licensing_mode_label(code: Optional[int]) -> Optional[str]:
    if code is None:
        return None
    return {
        2: "Aygıt başına",
        4: "Kullanıcı başına",
        5: "Kullanıcı başına",
    }.get(int(code))


def _reg_sz_path(path: str, name: str, default: str = "") -> str:
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path)
        try:
            return _reg_sz(key, name, default)
        finally:
            winreg.CloseKey(key)
    except OSError:
        return default


def _license_server_names() -> list[str]:
    import winreg

    names = split_license_servers(_reg_sz_path(_TS_POLICY, "LicenseServers"))
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _LICENSE_SERVERS)
    except OSError:
        return names
    try:
        index = 0
        while True:
            try:
                sub = winreg.EnumKey(key, index)
            except OSError:
                break
            index += 1
            name = str(sub or "").strip()
            if name and name not in names:
                names.append(name)
    finally:
        winreg.CloseKey(key)
    return names


def _rdp_service_snapshot() -> dict[str, Any]:
    try:
        from app.clients.windows_host import _query_one_service

        row = _query_one_service("TermService") or {}
    except Exception as exc:
        logger.warning("rdp service status failed: %s", type(exc).__name__)
        row = {}
    return {
        "name": "TermService",
        "display_name": row.get("display_name") or "Remote Desktop Services",
        "status": row.get("status") or "unknown",
    }


def _rdp_license_snapshot() -> dict[str, Any]:
    mode = _reg_dword(_TS_POLICY, "LicensingMode", None)
    if mode is None:
        mode = _reg_dword(_LICENSING_CORE, "LicensingMode", None)
    servers = _license_server_names()
    return {
        "mode": mode,
        "mode_label": licensing_mode_label(mode),
        "servers": servers,
        "configured": bool(servers),
    }


def _reg_sz(key: Any, name: str, default: str = "") -> str:
    import winreg

    try:
        val, _typ = winreg.QueryValueEx(key, name)
        return str(val or default)
    except OSError:
        return default


_PUBLIC_IP_CACHE: dict[str, Any] = {"ip": None, "at": 0.0}


def public_ipv4() -> str | None:
    now = time.time()
    cached = _PUBLIC_IP_CACHE.get("ip")
    cached_at = float(_PUBLIC_IP_CACHE.get("at") or 0)
    if cached and now - cached_at < 300:
        return str(cached)
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ExfinApi"})
            with urllib.request.urlopen(req, timeout=4) as resp:
                ip = (resp.read() or b"").decode("utf-8", "ignore").strip()
            if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ip):
                _PUBLIC_IP_CACHE["ip"] = ip
                _PUBLIC_IP_CACHE["at"] = now
                return ip
        except Exception:
            continue
    return str(cached) if cached else None


def rdp_status() -> dict[str, Any]:
    public_port_raw = (os.environ.get("EXFIN_RDP_PUBLIC_PORT") or "").strip()
    public_port = int(public_port_raw) if public_port_raw.isdigit() else None
    if public_port is not None and not (1 <= public_port <= 65535):
        public_port = None
    public_ip = public_ipv4()
    if not is_windows():
        return {
            "ok": False,
            "windows": False,
            "enabled": False,
            "port": 3389,
            "public_port": public_port,
            "public_ip": public_ip,
            "nla": None,
            "error": "RDP durumu yalnızca Windows API sunucusunda okunur",
        }
    deny = _reg_dword(_TS, "fDenyTSConnections", 1)
    port = _reg_dword(_RDP_TCP, "PortNumber", 3389) or 3389
    nla = _reg_dword(_RDP_TCP, "UserAuthentication", None)
    enabled = deny == 0
    connect_port = int(public_port or port)
    return {
        "ok": True,
        "windows": True,
        "enabled": enabled,
        "deny_connections": deny,
        "port": int(port),
        "public_port": public_port,
        "public_ip": public_ip,
        "nla": None if nla is None else bool(nla),
        "destination": f"127.0.0.1:{int(port)}",
        "connect": None if not public_ip else f"{public_ip}:{connect_port}",
        "service": _rdp_service_snapshot(),
        "license": _rdp_license_snapshot(),
    }


def list_remote_apps() -> dict[str, Any]:
    _require_windows()
    import winreg

    apps: list[dict[str, Any]] = []
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _APPS)
    except OSError:
        root = None
    if root is not None:
        try:
            index = 0
            while True:
                try:
                    alias = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    key = winreg.OpenKey(root, alias)
                except OSError:
                    continue
                try:
                    apps.append(
                        {
                            "alias": alias,
                            "name": _reg_sz(key, "Name", alias),
                            "path": _reg_sz(key, "Path"),
                            "command_line": _reg_sz(key, "RequiredCommandLine"),
                            "icon_path": _reg_sz(key, "IconPath"),
                            "show_in_portal": bool(_reg_dword_key(key, "ShowInTSWA", 1)),
                            "remote_program": f"||{alias}",
                        }
                    )
                finally:
                    winreg.CloseKey(key)
        finally:
            winreg.CloseKey(root)
    apps.sort(key=lambda row: str(row.get("name") or "").lower())
    disabled = _reg_dword(_ALLOWLIST, "fDisabledAllowList", 1)
    status = rdp_status()
    return {
        "ok": True,
        "count": len(apps),
        "apps": apps,
        "allow_list_enforced": disabled == 0,
        "rdp": status,
    }


def _reg_dword_key(key: Any, name: str, default: int = 0) -> int:
    import winreg

    try:
        val, _typ = winreg.QueryValueEx(key, name)
        return int(val)
    except OSError:
        return default


def publish_remote_app(
    *,
    name: str,
    path: str,
    alias: str = "",
    command_line: str = "",
) -> dict[str, Any]:
    _require_windows()
    import winreg

    display = (name or "").strip()
    if not display:
        raise HostAdminError("RemoteApp adı gerekli", status_code=400)
    exe = _validate_exe_path(path)
    app_alias = normalize_alias(alias) if (alias or "").strip() else alias_from_name(display)
    cmdline = (command_line or "").strip()

    allow = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, _ALLOWLIST, 0, winreg.KEY_SET_VALUE)
    try:
        winreg.SetValueEx(allow, "fDisabledAllowList", 0, winreg.REG_DWORD, 0)
    finally:
        winreg.CloseKey(allow)

    key = winreg.CreateKeyEx(
        winreg.HKEY_LOCAL_MACHINE,
        _APPS + "\\" + app_alias,
        0,
        winreg.KEY_SET_VALUE,
    )
    try:
        winreg.SetValueEx(key, "Name", 0, winreg.REG_SZ, display)
        winreg.SetValueEx(key, "Path", 0, winreg.REG_SZ, exe)
        winreg.SetValueEx(key, "VPath", 0, winreg.REG_SZ, exe)
        winreg.SetValueEx(key, "IconPath", 0, winreg.REG_SZ, exe)
        winreg.SetValueEx(key, "IconIndex", 0, winreg.REG_DWORD, 0)
        winreg.SetValueEx(key, "ShowInTSWA", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "CommandLineSetting", 0, winreg.REG_DWORD, 1 if cmdline else 0)
        winreg.SetValueEx(key, "RequiredCommandLine", 0, winreg.REG_SZ, cmdline)
    finally:
        winreg.CloseKey(key)

    logger.warning("remoteapp published alias=%s path=%s", app_alias, exe)
    listed = list_remote_apps()
    match = next((row for row in listed["apps"] if row["alias"] == app_alias), None)
    return {"ok": True, "action": "publish", "app": match, "rdp": listed["rdp"]}


def unpublish_remote_app(alias: str) -> dict[str, Any]:
    _require_windows()
    import winreg

    app_alias = normalize_alias(alias)
    try:
        winreg.DeleteKey(winreg.HKEY_LOCAL_MACHINE, _APPS + "\\" + app_alias)
    except FileNotFoundError as exc:
        raise HostAdminError(f"RemoteApp bulunamadı: {app_alias}", status_code=404) from exc
    except OSError as exc:
        raise HostAdminError(f"RemoteApp silinemedi: {app_alias}", status_code=400) from exc
    logger.warning("remoteapp unpublished alias=%s", app_alias)
    return {"ok": True, "action": "unpublish", "alias": app_alias}
