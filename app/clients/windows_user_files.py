"""Kullanıcı masaüstü / belge klasörlerini listeleme ve indirme.

RemoteApp oturumu masaüstünü göstermez. Dosya almak için profil klasörleri
açılır. Yol kullanıcı profili dışına çıkamaz. Parola okunmaz.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Optional

from app.clients.windows_host import (
    HostAdminError,
    _require_windows,
    is_blocked_account,
    is_windows,
    normalize_username,
)

_FOLDERS = {
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "public_desktop": None,
}
_PREVIEW_EXT = {
    ".txt",
    ".log",
    ".csv",
    ".json",
    ".xml",
    ".ini",
    ".rdp",
    ".md",
    ".cfg",
    ".conf",
    ".bat",
    ".cmd",
    ".ps1",
    ".html",
    ".css",
    ".js",
    ".yml",
    ".yaml",
}
_MAX_DOWNLOAD = 50 * 1024 * 1024
_MAX_PREVIEW = 256 * 1024
_MAX_ENTRIES = 400


def sanitize_relpath(raw: str) -> str:
    value = (raw or "").replace("/", "\\").strip().strip("\\")
    if not value:
        return ""
    parts = []
    for part in value.split("\\"):
        if part in {"", "."}:
            continue
        if part == ".." or ":" in part:
            raise HostAdminError("Geçersiz dosya yolu", status_code=400)
        parts.append(part)
    return "\\".join(parts)


def _profile_dir(username: str) -> Path:
    name = normalize_username(username)
    if is_blocked_account(name):
        raise HostAdminError("Bu hesabın dosyaları açılamaz", status_code=403)
    short = name.split("\\")[-1]
    users_root = Path(os.environ.get("SystemDrive", "C:") + r"\Users")
    candidates = [
        users_root / short,
        users_root / f"{short}.{os.environ.get('USERDOMAIN', '')}".rstrip("."),
    ]
    for path in candidates:
        if path.is_dir():
            return path
    # Profil klasörü henüz oluşmamış olabilir; yine de beklenen yolu dön.
    return users_root / short


def folder_root(username: str, folder: str) -> Path:
    key = (folder or "desktop").strip().lower()
    if key not in _FOLDERS:
        raise HostAdminError("Klasör desktop, documents, downloads veya public_desktop olmalı", status_code=400)
    if key == "public_desktop":
        return Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop"
    leaf = _FOLDERS[key]
    return _profile_dir(username) / str(leaf)


def resolve_under(root: Path, relpath: str) -> Path:
    rel = sanitize_relpath(relpath)
    target = (root / rel.replace("\\", os.sep)).resolve() if rel else root.resolve()
    root_resolved = root.resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise HostAdminError("Dosya yolu izin verilen klasörün dışında", status_code=400) from exc
    return target


def list_user_files(
    username: str,
    *,
    folder: str = "desktop",
    relpath: str = "",
) -> dict[str, Any]:
    _require_windows()
    root = folder_root(username, folder)
    current = resolve_under(root, relpath)
    if not current.exists():
        raise HostAdminError("Klasör bulunamadı", status_code=404)
    if not current.is_dir():
        raise HostAdminError("Yol bir klasör değil", status_code=400)
    entries: list[dict[str, Any]] = []
    try:
        children = sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except PermissionError as exc:
        raise HostAdminError("Klasör okunamadı", status_code=403) from exc
    for child in children[:_MAX_ENTRIES]:
        is_dir = child.is_dir()
        ext = "" if is_dir else child.suffix.lower()
        size = 0
        if not is_dir:
            try:
                size = int(child.stat().st_size)
            except OSError:
                size = 0
        rel = str(child.relative_to(root.resolve())).replace("/", "\\")
        entries.append(
            {
                "name": child.name,
                "relpath": rel,
                "kind": "dir" if is_dir else "file",
                "extension": ext,
                "size": size,
                "previewable": (not is_dir) and ext in _PREVIEW_EXT and size <= _MAX_PREVIEW,
            }
        )
    parent = ""
    if current.resolve() != root.resolve():
        parent = str(current.resolve().parent.relative_to(root.resolve())).replace("/", "\\")
        if parent == ".":
            parent = ""
    return {
        "ok": True,
        "username": normalize_username(username),
        "folder": (folder or "desktop").strip().lower(),
        "root": str(root),
        "relpath": sanitize_relpath(relpath),
        "parent": parent,
        "count": len(entries),
        "entries": entries,
    }


def read_user_file(
    username: str,
    *,
    folder: str,
    relpath: str,
    preview: bool = False,
) -> dict[str, Any]:
    _require_windows()
    if not sanitize_relpath(relpath):
        raise HostAdminError("Dosya yolu gerekli", status_code=400)
    root = folder_root(username, folder)
    target = resolve_under(root, relpath)
    if not target.is_file():
        raise HostAdminError("Dosya bulunamadı", status_code=404)
    size = int(target.stat().st_size)
    ext = target.suffix.lower()
    if preview:
        if ext not in _PREVIEW_EXT:
            raise HostAdminError("Bu dosya türü önizlenemez", status_code=400)
        if size > _MAX_PREVIEW:
            raise HostAdminError("Önizleme için dosya çok büyük", status_code=400)
        text = target.read_text(encoding="utf-8", errors="replace")
        return {
            "ok": True,
            "name": target.name,
            "relpath": sanitize_relpath(relpath),
            "size": size,
            "extension": ext,
            "content": text,
        }
    if size > _MAX_DOWNLOAD:
        raise HostAdminError("Dosya 50 MB sınırını aşıyor", status_code=400)
    return {
        "ok": True,
        "name": target.name,
        "path": str(target),
        "size": size,
        "extension": ext,
        "content_type": "application/octet-stream",
    }


def require_published_remote_apps() -> None:
    from app.clients.windows_remoteapp import list_remote_apps

    if not is_windows():
        _require_windows()
    listed = list_remote_apps()
    if int(listed.get("count") or 0) <= 0:
        raise HostAdminError(
            "Masaüstü dosyaları için önce en az bir RemoteApp yayınlanmalı.",
            status_code=409,
        )
