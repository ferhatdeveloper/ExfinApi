"""GoFile yükleme ve yedek paylaşım linki.

Token ve klasör parolası loglanmaz. Token yoksa misafir hesap açılır.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import string
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import httpx

from app.clients.windows_host import HostAdminError
from app.config import get_settings, resolve_base_dir

logger = logging.getLogger(__name__)

API_BASE = "https://api.gofile.io"
UPLOAD_URL = "https://upload.gofile.io/uploadfile"


def secret_path() -> Path:
    return resolve_base_dir() / "data" / "gofile_secret.json"


def links_path() -> Path:
    return resolve_base_dir() / "data" / "gofile_links.json"


def jobs_path() -> Path:
    return resolve_base_dir() / "data" / "gofile_jobs.json"


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    import json

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_token() -> str:
    stored = str(_read_json(secret_path()).get("token") or "").strip()
    if stored:
        return stored
    return str(getattr(get_settings(), "gofile_api_token", "") or "").strip()


def save_token(token: Optional[str]) -> None:
    if token is None:
        return
    text = str(token).strip()
    if not text:
        return
    data = _read_json(secret_path())
    data["token"] = text
    _write_json(secret_path(), data)


def token_set() -> bool:
    return bool(load_token())


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _ok(payload: dict[str, Any], fallback: str) -> dict[str, Any]:
    if str(payload.get("status") or "") != "ok":
        raise HostAdminError(
            f"{fallback}: {payload.get('status') or 'yanıt yok'}",
            status_code=502,
        )
    data = payload.get("data")
    return data if isinstance(data, dict) else {}


def _password_hash(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def _new_password() -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(10))


def ensure_token() -> str:
    token = load_token()
    if token:
        return token
    try:
        with httpx.Client(timeout=30) as http:
            resp = http.post(f"{API_BASE}/accounts", json={})
            payload = resp.json() if resp.content else {}
    except Exception as exc:
        raise HostAdminError(f"GoFile hesabı açılamadı: {exc}", status_code=502) from exc
    data = _ok(payload if isinstance(payload, dict) else {}, "GoFile hesabı açılamadı")
    token = str(data.get("token") or "").strip()
    if not token:
        raise HostAdminError("GoFile hesabı token döndürmedi.", status_code=502)
    save_token(token)
    logger.info("gofile guest account created")
    return token


def _account_root(token: str) -> str:
    try:
        with httpx.Client(timeout=30) as http:
            ident = http.get(f"{API_BASE}/accounts/getid", headers=_headers(token))
            ident_data = _ok(ident.json() if ident.content else {}, "GoFile hesap kimliği alınamadı")
            account_id = str(ident_data.get("id") or "")
            if not account_id:
                raise HostAdminError("GoFile hesap kimliği boş.", status_code=502)
            detail = http.get(f"{API_BASE}/accounts/{account_id}", headers=_headers(token))
            detail_data = _ok(detail.json() if detail.content else {}, "GoFile hesap bilgisi alınamadı")
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"GoFile hesabı okunamadı: {exc}", status_code=502) from exc
    root = str(detail_data.get("rootFolder") or "").strip()
    if not root:
        raise HostAdminError("GoFile kök klasörü yok.", status_code=502)
    return root


def _create_folder(token: str, parent_id: str, name: str) -> dict[str, Any]:
    try:
        with httpx.Client(timeout=30) as http:
            resp = http.post(
                f"{API_BASE}/contents/createFolder",
                headers={**_headers(token), "Content-Type": "application/json"},
                json={"parentFolderId": parent_id, "folderName": name, "public": True},
            )
            data = _ok(resp.json() if resp.content else {}, "GoFile klasörü oluşturulamadı")
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"GoFile klasörü oluşturulamadı: {exc}", status_code=502) from exc
    folder_id = str(data.get("id") or "").strip()
    if not folder_id:
        raise HostAdminError("GoFile klasör kimliği yok.", status_code=502)
    return data


def _update_folder(token: str, folder_id: str, attribute: str, value: Any) -> dict[str, Any]:
    try:
        with httpx.Client(timeout=30) as http:
            resp = http.put(
                f"{API_BASE}/contents/{folder_id}/update",
                headers={**_headers(token), "Content-Type": "application/json"},
                json={"attribute": attribute, "attributeValue": value},
            )
            return _ok(resp.json() if resp.content else {}, f"GoFile {attribute} ayarlanamadı")
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"GoFile {attribute} ayarlanamadı: {exc}", status_code=502) from exc


def _upload_file(token: str, folder_id: str, path: Path, name: str) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            with httpx.Client(timeout=1800) as http:
                resp = http.post(
                    UPLOAD_URL,
                    headers=_headers(token),
                    data={"folderId": folder_id},
                    files={"file": (name, handle, "application/octet-stream")},
                )
                data = _ok(resp.json() if resp.content else {}, "GoFile yüklemesi başarısız")
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"GoFile yüklemesi başarısız: {exc}", status_code=502) from exc
    if not str(data.get("downloadPage") or "").strip() and not str(data.get("parentFolderCode") or "").strip():
        raise HostAdminError("GoFile indirme sayfası dönmedi.", status_code=502)
    return data


def gofile_status() -> dict[str, Any]:
    token = load_token()
    info: dict[str, Any] = {
        "ok": True,
        "token_set": bool(token),
        "email": "",
        "tier": "",
    }
    if not token:
        return info
    try:
        with httpx.Client(timeout=20) as http:
            resp = http.get(f"{API_BASE}/accounts/getid", headers=_headers(token))
            data = _ok(resp.json() if resp.content else {}, "GoFile durumu okunamadı")
        info["email"] = str(data.get("email") or "")
        info["tier"] = str(data.get("tier") or "")
    except Exception as exc:
        info["ok"] = False
        info["detail"] = str(exc)[:180]
    return info


def cache_key(file_id: str, size: int, modified_at: str) -> str:
    raw = f"{file_id}|{size}|{modified_at}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_cached_link(file_id: str, size: int = 0, modified_at: str = "") -> dict[str, Any]:
    rows = _read_json(links_path())
    key = cache_key(file_id, size, modified_at) if size or modified_at else ""
    row = rows.get(key) if key else None
    if not isinstance(row, dict):
        row = rows.get(file_id)
    if not isinstance(row, dict):
        return {}
    expires = str(row.get("expires_at") or "")
    if expires:
        parsed = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        if parsed <= datetime.now(timezone.utc):
            return {}
    url = str(row.get("url") or "").strip()
    if not url:
        return {}
    return dict(row)


def save_cached_link(file_id: str, size: int, modified_at: str, row: dict[str, Any]) -> None:
    rows = _read_json(links_path())
    rows[cache_key(file_id, size, modified_at)] = row
    rows[file_id] = row
    _write_json(links_path(), rows)


def load_job(file_id: str) -> dict[str, Any]:
    row = _read_json(jobs_path()).get(file_id)
    return dict(row) if isinstance(row, dict) else {}


def save_job(file_id: str, row: dict[str, Any]) -> None:
    rows = _read_json(jobs_path())
    previous = rows.get(file_id) if isinstance(rows.get(file_id), dict) else {}
    if row.get("running") and not row.get("pid") and previous.get("pid"):
        row = {**row, "pid": previous.get("pid")}
    rows[file_id] = row
    _write_json(jobs_path(), rows)


def create_share_link(
    path: Path,
    *,
    name: str,
    stamp: str = "",
    expire_days: int = 7,
) -> dict[str, Any]:
    if not path.is_file():
        raise HostAdminError("Yedek dosyası bulunamadı.", status_code=404)
    if path.suffix.lower() != ".zip" or not str(name or path.name).lower().endswith(".zip"):
        raise HostAdminError("GoFile'a yalnızca zip dosyası yüklenir.", status_code=400)
    token = ensure_token()
    root = _account_root(token)
    folder_name = f"EXFIN-{(stamp or path.stem)[:80]}-{secrets.token_hex(3)}"
    folder = _create_folder(token, root, folder_name)
    folder_id = str(folder.get("id") or "")
    password = _new_password()
    days = max(1, min(30, int(expire_days or 7)))
    expires = datetime.now(timezone.utc) + timedelta(days=days)
    _update_folder(token, folder_id, "password", _password_hash(password))
    _update_folder(token, folder_id, "expiry", int(expires.timestamp()))
    _update_folder(
        token,
        folder_id,
        "description",
        f"EXFIN yedek: {name}",
    )
    uploaded = _upload_file(token, folder_id, path, name)
    url = str(uploaded.get("downloadPage") or "").strip()
    if not url:
        code = str(folder.get("code") or uploaded.get("parentFolderCode") or "").strip()
        if code:
            url = f"https://gofile.io/d/{code}"
    if not url:
        raise HostAdminError("GoFile paylaşım linki alınamadı.", status_code=502)
    logger.info("gofile share created name=%s folder=%s", name, folder_id)
    return {
        "ok": True,
        "url": url,
        "password": password,
        "expires_at": expires.replace(microsecond=0).isoformat(),
        "name": name,
        "size": int(path.stat().st_size),
        "folder_id": folder_id,
        "file_id": str(uploaded.get("id") or ""),
    }
