"""RemoteApp için sunucudaki çalıştırılabilir uygulamaları tarar.

Başlat menüsü kısayolları, Uninstall DisplayIcon / InstallLocation ve
Program Files benzeri kökler taranır. Her kayıt tam .exe yolunu içerir.
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Optional

from app.clients.windows_host import _require_windows, _uninstall_registry_programs

_SKIP_NAMES = {
    "unins000.exe",
    "uninstall.exe",
    "setup.exe",
    "installer.exe",
    "update.exe",
    "updater.exe",
    "vcredist_x64.exe",
    "vcredist_x86.exe",
}
_SKIP_TOKENS = (
    "unins",
    "uninstall",
    "setup",
    "installer",
    "vcredist",
    "crashpad",
    "crashhandler",
    "updatehelper",
)
_BUILTIN = (
    ("Not Defteri", r"%SystemRoot%\System32\notepad.exe"),
    ("Hesap Makinesi", r"%SystemRoot%\System32\calc.exe"),
    ("Paint", r"%SystemRoot%\System32\mspaint.exe"),
    ("WordPad", r"%ProgramFiles%\Windows NT\Accessories\wordpad.exe"),
)
_MAX_CANDIDATES = 400
_SCAN_DEPTH = 3


def exe_from_display_icon(raw: str) -> str:
    value = (raw or "").strip().strip('"')
    if not value:
        return ""
    if "," in value:
        head, tail = value.rsplit(",", 1)
        if tail.strip().lstrip("-").isdigit():
            value = head.strip().strip('"')
    if value.lower().endswith(".exe"):
        return os.path.normpath(value)
    return ""


def should_skip_exe(path: str) -> bool:
    name = os.path.basename(path or "").lower()
    if not name.endswith(".exe"):
        return True
    if name in _SKIP_NAMES:
        return True
    stem = name[:-4]
    return any(token in stem for token in _SKIP_TOKENS)


def _expand(path: str) -> str:
    return os.path.normpath(os.path.expandvars(path))


def _add(
    rows: dict[str, dict[str, Any]],
    *,
    name: str,
    path: str,
    source: str,
    version: str = "",
    publisher: str = "",
) -> None:
    exe = os.path.normpath((path or "").strip().strip('"'))
    if not exe.lower().endswith(".exe"):
        return
    if should_skip_exe(exe):
        return
    if not os.path.isfile(exe):
        return
    key = exe.lower()
    if key in rows:
        return
    display = (name or os.path.splitext(os.path.basename(exe))[0]).strip()
    rows[key] = {
        "name": display or os.path.basename(exe),
        "path": exe,
        "launch_path": exe,
        "version": version,
        "publisher": publisher,
        "source": source,
    }


def _start_menu_shortcuts() -> list[tuple[str, str, str]]:
    roots = [
        os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), r"Desktop"),
    ]
    users_root = os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Users")
    if os.path.isdir(users_root):
        try:
            for entry in os.scandir(users_root):
                if not entry.is_dir():
                    continue
                roots.append(os.path.join(entry.path, r"AppData\Roaming\Microsoft\Windows\Start Menu\Programs"))
                roots.append(os.path.join(entry.path, "Desktop"))
        except OSError:
            pass
    found: list[tuple[str, str, str]] = []
    try:
        import win32com.client  # type: ignore
    except Exception:
        return found
    shell = win32com.client.Dispatch("WScript.Shell")
    for root in roots:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            for filename in filenames:
                if not filename.lower().endswith(".lnk"):
                    continue
                lnk = os.path.join(dirpath, filename)
                try:
                    target = str(shell.CreateShortcut(lnk).TargetPath or "")
                except Exception:
                    continue
                if target.lower().endswith(".exe"):
                    source = "desktop" if "\\desktop" in dirpath.lower() else "start_menu"
                    found.append((os.path.splitext(filename)[0], target, source))
    return found


def _install_location_exe(location: str, display_name: str) -> str:
    folder = os.path.normpath((location or "").strip().strip('"'))
    if not folder or not os.path.isdir(folder):
        return ""
    preferred = os.path.join(folder, f"{display_name}.exe")
    if os.path.isfile(preferred) and not should_skip_exe(preferred):
        return preferred
    matches: list[str] = []
    try:
        for entry in os.scandir(folder):
            if entry.is_file() and entry.name.lower().endswith(".exe") and not should_skip_exe(entry.path):
                matches.append(entry.path)
    except OSError:
        return ""
    if len(matches) == 1:
        return matches[0]
    stem = "".join(ch for ch in display_name.lower() if ch.isalnum())
    for path in matches:
        base = "".join(ch for ch in os.path.splitext(os.path.basename(path))[0].lower() if ch.isalnum())
        if stem and (stem in base or base in stem):
            return path
    return matches[0] if matches else ""


def _scan_roots() -> Iterable[str]:
    extra = os.environ.get("EXFIN_REMOTEAPP_SCAN_PATHS", "")
    roots = [
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        r"C:\LOGO",
    ]
    if extra:
        roots.extend(part.strip() for part in extra.split(";") if part.strip())
    seen: set[str] = set()
    for root in roots:
        path = os.path.normpath(root)
        key = path.lower()
        if key in seen or not os.path.isdir(path):
            continue
        seen.add(key)
        yield path


def _walk_exes(root: str, depth: int) -> Iterable[str]:
    root = os.path.normpath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root)
        current_depth = 0 if rel == "." else rel.count(os.sep) + 1
        if current_depth >= depth:
            dirnames[:] = []
        dirnames[:] = [name for name in dirnames if name.lower() not in {"windowsapps", "temp", "cache"}]
        for filename in filenames:
            if filename.lower().endswith(".exe"):
                yield os.path.join(dirpath, filename)


def list_remoteapp_candidates() -> dict[str, Any]:
    _require_windows()
    rows: dict[str, dict[str, Any]] = {}

    for name, template in _BUILTIN:
        _add(rows, name=name, path=_expand(template), source="windows")

    for name, target, source in _start_menu_shortcuts():
        _add(rows, name=name, path=target, source=source)

    for program in _uninstall_registry_programs():
        display = str(program.get("name") or "")
        icon_exe = exe_from_display_icon(str(program.get("display_icon") or ""))
        launch = icon_exe or _install_location_exe(str(program.get("install_location") or ""), display)
        if launch:
            _add(
                rows,
                name=display,
                path=launch,
                source="uninstall",
                version=str(program.get("version") or ""),
                publisher=str(program.get("publisher") or ""),
            )

    scanned = 0
    for root in _scan_roots():
        for exe in _walk_exes(root, _SCAN_DEPTH):
            if scanned >= _MAX_CANDIDATES:
                break
            before = len(rows)
            _add(rows, name=os.path.splitext(os.path.basename(exe))[0], path=exe, source="scan")
            if len(rows) > before:
                scanned += 1
        if scanned >= _MAX_CANDIDATES:
            break

    apps = sorted(rows.values(), key=lambda row: (str(row.get("name") or "").lower(), str(row.get("path") or "").lower()))
    return {"ok": True, "count": len(apps), "programs": apps, "apps": apps}
