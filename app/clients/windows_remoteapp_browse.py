"""RemoteApp seçici için salt okunur klasör listesi.

Program Files, Program Files (x86), kullanıcı masaüstleri ve ek tarama
kökleri altındaki klasörler ile .exe dosyaları listelenir. Yol bu köklerin
dışına çıkamaz. Dosya yazılmaz, silinmez.
"""

from __future__ import annotations

import os
from typing import Any, Iterable, Optional

from app.clients.windows_host import HostAdminError, _require_windows

_MAX_ENTRIES = 400
_MAX_PATH = 512
_SKIP_DIR_NAMES = {
    "$recycle.bin",
    "system volume information",
    "windowsapps",
}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _is_within(path: str, root: str) -> bool:
    path_n = _norm(path)
    root_n = _norm(root)
    if path_n == root_n:
        return True
    sep = os.sep
    prefix = root_n.rstrip("\\/") + sep
    return path_n.startswith(prefix)


def _reject_raw_path(raw: str) -> str:
    value = (raw or "").strip().strip('"')
    if len(value) > _MAX_PATH:
        raise HostAdminError("Klasör yolu çok uzun", status_code=400)
    if ".." in value.replace("/", os.sep).replace("\\", os.sep).split(os.sep):
        raise HostAdminError("Klasör yolu göreli olamaz", status_code=400)
    if value.startswith("\\\\") or value.startswith("//"):
        raise HostAdminError("Ağ yolu listelenemez", status_code=400)
    return value


def browse_roots() -> list[dict[str, str]]:
    extra = os.environ.get("EXFIN_REMOTEAPP_SCAN_PATHS", "")
    candidates: list[tuple[str, str]] = [
        ("Program Files", os.environ.get("ProgramFiles", r"C:\Program Files")),
        ("Program Files (x86)", os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        ("Masaüstü (ortak)", os.path.join(os.environ.get("PUBLIC", r"C:\Users\Public"), "Desktop")),
        ("LOGO", r"C:\LOGO"),
        ("Uygulamalar", r"C:\Apps"),
    ]
    if extra:
        for part in extra.split(";"):
            item = part.strip()
            if item:
                candidates.append((os.path.basename(item.rstrip("\\/")) or item, item))
    users_root = os.path.join(os.environ.get("SystemDrive", "C:") + os.sep, "Users")
    if os.path.isdir(users_root):
        try:
            for entry in os.scandir(users_root):
                if not entry.is_dir(follow_symlinks=False):
                    continue
                name = entry.name
                if name.lower() in {"public", "default", "default user", "all users"}:
                    continue
                candidates.append((f"Masaüstü ({name})", os.path.join(entry.path, "Desktop")))
        except OSError:
            pass
    roots: list[dict[str, str]] = []
    seen: set[str] = set()
    for label, raw in candidates:
        path = os.path.normpath(raw)
        key = _norm(path)
        if key in seen or not os.path.isdir(path):
            continue
        seen.add(key)
        roots.append({"name": label, "path": path, "kind": "dir"})
    return roots


def _allowed_roots(roots: Optional[Iterable[str]] = None) -> list[str]:
    if roots is not None:
        return [os.path.normpath(item) for item in roots if item]
    return [row["path"] for row in browse_roots()]


def _matching_root(path: str, roots: list[str]) -> Optional[str]:
    resolved = os.path.realpath(path)
    for root in roots:
        root_real = os.path.realpath(root) if os.path.exists(root) else os.path.normpath(root)
        if _is_within(resolved, root_real) or _is_within(os.path.normpath(path), root):
            return root
    return None


def _parent_for(path: str, root: str) -> str:
    current = os.path.normpath(path)
    root_n = os.path.normpath(root)
    if _norm(current) == _norm(root_n):
        return ""
    parent = os.path.dirname(current)
    if not parent or _norm(parent) == _norm(current):
        return ""
    if not _is_within(parent, root_n) and _norm(parent) != _norm(root_n):
        return ""
    return parent


def list_remoteapp_browse(
    path: str = "",
    *,
    roots: Optional[Iterable[str]] = None,
    require_windows: bool = True,
) -> dict[str, Any]:
    if require_windows:
        _require_windows()
    allowed = _allowed_roots(roots)
    raw = _reject_raw_path(path)
    if not raw:
        entries = [
            {"name": row["name"], "path": row["path"], "kind": "dir"}
            for row in (
                browse_roots()
                if roots is None
                else [{"name": os.path.basename(item.rstrip("\\/")) or item, "path": os.path.normpath(item), "kind": "dir"} for item in allowed if os.path.isdir(item)]
            )
        ]
        return {
            "ok": True,
            "path": "",
            "parent": None,
            "root_list": True,
            "count": len(entries),
            "entries": entries,
        }

    if not os.path.isabs(raw):
        raise HostAdminError("Klasör yolu mutlak olmalı", status_code=400)

    target = os.path.normpath(raw)
    root = _matching_root(target, allowed)
    if root is None:
        raise HostAdminError("Bu klasör RemoteApp tarayıcısında açılamaz", status_code=403)
    if not os.path.exists(target):
        raise HostAdminError("Klasör bulunamadı", status_code=404)
    if not os.path.isdir(target):
        raise HostAdminError("Yol bir klasör değil", status_code=400)

    resolved = os.path.realpath(target)
    root_real = os.path.realpath(root) if os.path.exists(root) else os.path.normpath(root)
    if not _is_within(resolved, root_real):
        raise HostAdminError("Klasör yolu izin verilen kökün dışında", status_code=403)

    entries: list[dict[str, str]] = []
    try:
        children = list(os.scandir(target))
    except PermissionError as exc:
        raise HostAdminError("Klasör okunamadı", status_code=403) from exc
    except OSError as exc:
        raise HostAdminError("Klasör listelenemedi", status_code=400) from exc

    dirs: list[dict[str, str]] = []
    exes: list[dict[str, str]] = []
    for child in children:
        name = child.name
        if name in {".", ".."}:
            continue
        try:
            is_dir = child.is_dir(follow_symlinks=False)
            is_file = child.is_file(follow_symlinks=False)
        except OSError:
            continue
        child_path = os.path.normpath(child.path)
        if is_dir:
            if name.lower() in _SKIP_DIR_NAMES or name.startswith("."):
                continue
            child_real = os.path.realpath(child_path)
            if not _is_within(child_real, root_real) and not _is_within(child_path, root):
                continue
            dirs.append({"name": name, "path": child_path, "kind": "dir"})
        elif is_file and name.lower().endswith(".exe"):
            exes.append({"name": name, "path": child_path, "kind": "exe"})

    dirs.sort(key=lambda row: row["name"].lower())
    exes.sort(key=lambda row: row["name"].lower())
    entries = (dirs + exes)[:_MAX_ENTRIES]
    parent = _parent_for(target, root)
    return {
        "ok": True,
        "path": target,
        "parent": parent,
        "root": os.path.normpath(root),
        "root_list": False,
        "count": len(entries),
        "entries": entries,
    }
