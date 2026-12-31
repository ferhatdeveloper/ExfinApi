"""Google Drive OAuth ve yedek yükleme.

Her Windows kullanıcısının Drive hesabı ayrıdır. WinForm tarayıcıda
Google girişi açar. Token ve istemci sırrı loglanmaz.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import re

from app.clients.windows_host import HostAdminError
from app.config import get_settings, resolve_base_dir

logger = logging.getLogger(__name__)

_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

SCOPES = "openid email https://www.googleapis.com/auth/drive"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
DRIVE_FILES = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"

_LOCK = threading.Lock()
_OAUTH: dict[str, Any] = {}


def client_path() -> Path:
    return resolve_base_dir() / "data" / "google_drive_client.json"


def secret_path() -> Path:
    return resolve_base_dir() / "data" / "google_drive_secret.json"


def tokens_dir() -> Path:
    path = resolve_base_dir() / "data" / "google_drive_tokens"
    path.mkdir(parents=True, exist_ok=True)
    _migrate_legacy_token(path)
    return path


def normalize_account(raw: str) -> str:
    name = (raw or "").strip()
    if "\\" in name:
        name = name.split("\\")[-1]
    if not name or not _ACCOUNT_RE.match(name):
        raise HostAdminError("Geçerli bir Windows kullanıcısı seçin.", status_code=400)
    return name


def token_path(account: str) -> Path:
    return tokens_dir() / f"{normalize_account(account)}.json"


def _migrate_legacy_token(folder: Path) -> None:
    legacy = resolve_base_dir() / "data" / "google_drive_token.json"
    if not legacy.is_file():
        return
    target = folder / "default.json"
    try:
        if not target.is_file():
            target.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
        legacy.unlink()
    except OSError:
        logger.warning("legacy google token migrate failed")


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def load_client() -> dict[str, str]:
    stored = _read_json(client_path())
    secret = _read_json(secret_path())
    settings = get_settings()
    client_id = str(stored.get("client_id") or getattr(settings, "google_drive_client_id", "") or "").strip()
    client_secret = str(
        secret.get("client_secret") or getattr(settings, "google_drive_client_secret", "") or ""
    ).strip()
    return {"client_id": client_id, "client_secret": client_secret}


def save_client(*, client_id: str, client_secret: Optional[str] = None) -> dict[str, Any]:
    cid = (client_id or "").strip()
    if not cid:
        raise HostAdminError("Google Client ID gerekli.", status_code=400)
    _write_json(client_path(), {"client_id": cid})
    if client_secret is not None and str(client_secret).strip():
        _write_json(secret_path(), {"client_secret": str(client_secret).strip()})
    return google_status()


def load_token(account: str) -> dict[str, Any]:
    return _read_json(token_path(account))


def save_token(account: str, payload: dict[str, Any]) -> None:
    data = dict(payload)
    data["account"] = normalize_account(account)
    _write_json(token_path(account), data)


def list_google_accounts() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(tokens_dir().glob("*.json")):
        token = _read_json(path)
        account = path.stem
        connected = bool(token.get("refresh_token") or token.get("access_token"))
        if not connected:
            continue
        rows.append(
            {
                "account": account,
                "email": str(token.get("email") or ""),
                "folder_id": str(token.get("folder_id") or "root"),
                "folder_name": str(token.get("folder_name") or "Drive'ım"),
                "connected": True,
            }
        )
    return rows


def account_connected(account: str) -> bool:
    try:
        token = load_token(account)
    except HostAdminError:
        return False
    return bool(token.get("refresh_token") or token.get("access_token"))


def google_status(account: Optional[str] = None) -> dict[str, Any]:
    client = load_client()
    pending = bool(_OAUTH.get("waiting"))
    selected = ""
    token: dict[str, Any] = {}
    if account:
        selected = normalize_account(account)
        token = load_token(selected)
    accounts = list_google_accounts()
    connected = bool(token.get("refresh_token") or token.get("access_token")) if selected else bool(accounts)
    return {
        "ok": True,
        "account": selected,
        "connected": connected,
        "email": str(token.get("email") or ""),
        "folder_id": str(token.get("folder_id") or ""),
        "folder_name": str(token.get("folder_name") or ""),
        "accounts": accounts,
        "client_id": client["client_id"],
        "client_id_set": bool(client["client_id"]),
        "client_secret_set": bool(client["client_secret"]),
        "waiting": pending,
        "pending_account": str(_OAUTH.get("account") or "") if pending else "",
        "auth_url": str(_OAUTH.get("auth_url") or "") if pending else "",
    }


def disconnect_google(account: str) -> dict[str, Any]:
    path = token_path(account)
    try:
        if path.is_file():
            path.unlink()
    except OSError as exc:
        raise HostAdminError(f"Google oturumu kapatılamadı: {exc}", status_code=500) from exc
    _stop_oauth_server()
    return google_status(account)


def save_account_folder(account: str, folder_id: str, folder_name: str = "") -> dict[str, Any]:
    token = load_token(account)
    if not (token.get("refresh_token") or token.get("access_token")):
        raise HostAdminError(f"{normalize_account(account)} için Google Drive bağlı değil.", status_code=400)
    token["folder_id"] = (folder_id or "root").strip() or "root"
    token["folder_name"] = (folder_name or "").strip() or "Drive'ım"
    save_token(account, token)
    return google_status(account)


def _stop_oauth_server() -> None:
    httpd = _OAUTH.get("httpd")
    _OAUTH.clear()
    if httpd is not None:
        try:
            httpd.shutdown()
        except Exception:
            pass


def start_google_login(account: str) -> dict[str, Any]:
    account_key = normalize_account(account)
    client = load_client()
    if not client["client_id"]:
        raise HostAdminError(
            "Google Client ID yok. WinForm'a Google Cloud masaüstü OAuth Client ID yazın.",
            status_code=400,
        )
    _stop_oauth_server()
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(18)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            err = (query.get("error") or [""])[0]
            code = (query.get("code") or [""])[0]
            got_state = (query.get("state") or [""])[0]
            try:
                if err:
                    raise HostAdminError(f"Google girişi reddedildi: {err}", status_code=400)
                if got_state != state or not code:
                    raise HostAdminError("Google dönüş kodu geçersiz.", status_code=400)
                _finish_login(
                    account=account_key,
                    code=code,
                    verifier=verifier,
                    redirect_uri=redirect_uri,
                )
                body = "Google girişi tamamlandı. Bu pencereyi kapatıp WinForm'a dönebilirsiniz."
                status = 200
            except Exception as exc:
                body = f"Google girişi tamamlanamadı: {exc}"
                status = 400
                logger.warning("google oauth callback failed: %s", str(exc)[:180])
            payload = (
                "<html><body style='font-family:Segoe UI,sans-serif;padding:32px'>"
                f"<h2>EXFIN Google Drive</h2><p>{body}</p></body></html>"
            ).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            threading.Thread(target=_stop_oauth_server, daemon=True).start()

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    port = int(httpd.server_address[1])
    redirect_uri = f"http://127.0.0.1:{port}/"
    params = {
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = AUTH_URL + "?" + urlencode(params)
    thread = threading.Thread(target=httpd.serve_forever, name="exfin-google-oauth", daemon=True)
    with _LOCK:
        _OAUTH.update(
            {
                "waiting": True,
                "account": account_key,
                "httpd": httpd,
                "auth_url": auth_url,
                "redirect_uri": redirect_uri,
                "started_at": time.time(),
                "state": state,
                "verifier": verifier,
            }
        )
    thread.start()
    logger.info("google oauth started account=%s port=%s", account_key, port)
    return {
        "ok": True,
        "account": account_key,
        "auth_url": auth_url,
        "redirect_uri": redirect_uri,
        "waiting": True,
    }


def complete_google_login(*, account: str, code: str, state: str) -> dict[str, Any]:
    """Tarayıcı localhost dönüşünü API'ye ileten istemciler için.

    Kod ve token loglanmaz. WinForm yerel geri çağrısı aynı _finish_login yolunu kullanır.
    """
    account_key = normalize_account(account)
    auth_code = (code or "").strip()
    got_state = (state or "").strip()
    if not auth_code or not got_state:
        raise HostAdminError("Google dönüş kodu eksik.", status_code=400)
    with _LOCK:
        waiting = bool(_OAUTH.get("waiting"))
        expected_state = str(_OAUTH.get("state") or "")
        expected_account = str(_OAUTH.get("account") or "")
        verifier = str(_OAUTH.get("verifier") or "")
        redirect_uri = str(_OAUTH.get("redirect_uri") or "")
        started = float(_OAUTH.get("started_at") or 0)
    if not waiting or not verifier or not redirect_uri:
        raise HostAdminError(
            "Google girişi başlatılmamış. Yeniden Google ile giriş yapın.",
            status_code=400,
        )
    if started and (time.time() - started) > 600:
        _stop_oauth_server()
        raise HostAdminError("Google girişi zaman aşımına uğradı.", status_code=400)
    if expected_account != account_key or expected_state != got_state:
        raise HostAdminError("Google dönüş kodu geçersiz.", status_code=400)
    try:
        _finish_login(
            account=account_key,
            code=auth_code,
            verifier=verifier,
            redirect_uri=redirect_uri,
        )
    finally:
        _stop_oauth_server()
    return google_status(account_key)


def _finish_login(*, account: str, code: str, verifier: str, redirect_uri: str) -> None:
    client = load_client()
    data = {
        "code": code,
        "client_id": client["client_id"],
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
        "code_verifier": verifier,
    }
    if client["client_secret"]:
        data["client_secret"] = client["client_secret"]
    try:
        with httpx.Client(timeout=30) as http:
            resp = http.post(TOKEN_URL, data=data)
            payload = resp.json() if resp.content else {}
    except Exception as exc:
        raise HostAdminError(f"Google token alınamadı: {exc}", status_code=502) from exc
    if resp.status_code >= 400 or not payload.get("access_token"):
        detail = payload.get("error_description") or payload.get("error") or resp.text[:180]
        raise HostAdminError(f"Google token alınamadı: {detail}", status_code=400)
    email = _fetch_email(str(payload.get("access_token")))
    expires = datetime.now(timezone.utc) + timedelta(seconds=int(payload.get("expires_in") or 3500))
    previous = load_token(account)
    save_token(
        account,
        {
            "access_token": payload.get("access_token"),
            "refresh_token": payload.get("refresh_token") or previous.get("refresh_token"),
            "expires_at": expires.replace(microsecond=0).isoformat(),
            "email": email,
            "token_type": payload.get("token_type") or "Bearer",
            "folder_id": previous.get("folder_id") or "root",
            "folder_name": previous.get("folder_name") or "Drive'ım",
        },
    )
    logger.info("google drive connected account=%s email=%s", account, email or "-")


def _fetch_email(access_token: str) -> str:
    try:
        with httpx.Client(timeout=20) as http:
            resp = http.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
            data = resp.json() if resp.content else {}
            return str(data.get("email") or "")
    except Exception:
        return ""


def _token_expired(token: dict[str, Any]) -> bool:
    raw = str(token.get("expires_at") or "")
    if not raw:
        return True
    try:
        expires = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc) + timedelta(seconds=60)


def access_token(account: str) -> str:
    token = load_token(account)
    if token.get("access_token") and not _token_expired(token):
        return str(token["access_token"])
    refresh = str(token.get("refresh_token") or "")
    if not refresh:
        raise HostAdminError(
            f"{normalize_account(account)} için Google Drive bağlı değil. WinForm'dan Google ile giriş yapın.",
            status_code=400,
        )
    client = load_client()
    data = {
        "client_id": client["client_id"],
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    }
    if client["client_secret"]:
        data["client_secret"] = client["client_secret"]
    try:
        with httpx.Client(timeout=30) as http:
            resp = http.post(TOKEN_URL, data=data)
            payload = resp.json() if resp.content else {}
    except Exception as exc:
        raise HostAdminError(f"Google oturumu yenilenemedi: {exc}", status_code=502) from exc
    if resp.status_code >= 400 or not payload.get("access_token"):
        raise HostAdminError("Google oturumu yenilenemedi. Yeniden giriş yapın.", status_code=401)
    expires = datetime.now(timezone.utc) + timedelta(seconds=int(payload.get("expires_in") or 3500))
    token["access_token"] = payload.get("access_token")
    token["expires_at"] = expires.replace(microsecond=0).isoformat()
    save_token(account, token)
    return str(token["access_token"])


def _drive_headers(account: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {access_token(account)}"}


def list_drive_folders(account: str) -> list[dict[str, str]]:
    folders = [{"id": "root", "name": "Drive'ım"}]
    params = {
        "q": "mimeType = 'application/vnd.google-apps.folder' and trashed = false",
        "fields": "nextPageToken, files(id, name)",
        "pageSize": "100",
        "orderBy": "name",
    }
    try:
        with httpx.Client(timeout=30) as http:
            token = None
            while True:
                query = dict(params)
                if token:
                    query["pageToken"] = token
                resp = http.get(DRIVE_FILES, headers=_drive_headers(account), params=query)
                data = resp.json() if resp.content else {}
                if resp.status_code >= 400:
                    raise HostAdminError(
                        f"Drive klasörleri okunamadı: {data.get('error', {}).get('message') or resp.text[:160]}",
                        status_code=400,
                    )
                for item in data.get("files") or []:
                    fid = str(item.get("id") or "")
                    name = str(item.get("name") or "")
                    if fid and name:
                        folders.append({"id": fid, "name": name})
                token = data.get("nextPageToken")
                if not token:
                    break
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"Drive klasörleri okunamadı: {exc}", status_code=502) from exc
    return folders


def ensure_drive_folder(name: str, parent_id: str = "root", account: str = "") -> dict[str, str]:
    clean = (name or "").strip() or "EXFIN Yedek"
    query = (
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false "
        f"and name = '{clean.replace(chr(39), chr(92) + chr(39))}' "
        f"and '{parent_id}' in parents"
    )
    with httpx.Client(timeout=30) as http:
        resp = http.get(
            DRIVE_FILES,
            headers=_drive_headers(account),
            params={"q": query, "fields": "files(id, name)", "pageSize": "5"},
        )
        data = resp.json() if resp.content else {}
        files = data.get("files") or []
        if files:
            return {"id": str(files[0]["id"]), "name": str(files[0].get("name") or clean)}
        created = http.post(
            DRIVE_FILES,
            headers={**_drive_headers(account), "Content-Type": "application/json"},
            json={
                "name": clean,
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [parent_id],
            },
        )
        payload = created.json() if created.content else {}
        if created.status_code >= 400 or not payload.get("id"):
            raise HostAdminError(
                f"Drive klasörü oluşturulamadı: {payload.get('error', {}).get('message') or created.text[:160]}",
                status_code=400,
            )
        return {"id": str(payload["id"]), "name": clean}


def _upload_file(local: Path, parent_id: str, account: str) -> None:
    size = local.stat().st_size
    token = access_token(account)
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "application/zip" if local.suffix.lower() == ".zip" else "application/octet-stream",
        "X-Upload-Content-Length": str(size),
    }
    with httpx.Client(timeout=120) as http:
        init = http.post(
            DRIVE_UPLOAD,
            params={"uploadType": "resumable"},
            headers=headers,
            json={"name": local.name, "parents": [parent_id]},
        )
        if init.status_code >= 400:
            raise HostAdminError(f"Drive yükleme başlatılamadı: {local.name}", status_code=502)
        location = init.headers.get("Location")
        if not location:
            raise HostAdminError(f"Drive yükleme adresi alınamadı: {local.name}", status_code=502)
        offset = 0
        chunk_size = 8 * 1024 * 1024
        with local.open("rb") as handle:
            while offset < size:
                chunk = handle.read(chunk_size)
                end = offset + len(chunk) - 1
                put = http.put(
                    location,
                    content=chunk,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{size}",
                    },
                )
                if put.status_code not in {200, 201, 308}:
                    raise HostAdminError(f"Drive yüklemesi başarısız: {local.name}", status_code=502)
                offset += len(chunk)


def upload_backup_tree(
    work: Path,
    folder_id: str,
    keep: int,
    account: str,
    *,
    sql_only: bool = False,
) -> str:
    parent = folder_id or "root"
    stamp_folder = ensure_drive_folder(work.name, parent, account)
    for path in sorted(work.rglob("*")):
        if not path.is_file():
            continue
        if sql_only and "desktop" in path.relative_to(work).parts:
            continue
        _upload_file(path, stamp_folder["id"], account)
    _prune_drive(parent, keep, account)
    email = str(load_token(account).get("email") or account)
    return f"{account} / {email} / {stamp_folder['name']}"


def upload_user_desktop(zip_path: Path, account: str, stamp: str, keep: int) -> str:
    token = load_token(account)
    parent = str(token.get("folder_id") or "root")
    stamp_folder = ensure_drive_folder(stamp, parent, account)
    _upload_file(zip_path, stamp_folder["id"], account)
    _prune_drive(parent, keep, account)
    email = str(token.get("email") or account)
    return f"{account} / {email} / {stamp_folder['name']} / {zip_path.name}"


def list_drive_backup_files(
    account: str,
    extra_parents: Optional[list[str]] = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    token = load_token(account)
    parents: list[str] = []
    for raw in [str(token.get("folder_id") or "root"), *(extra_parents or [])]:
        parent = str(raw or "").strip() or "root"
        if parent not in parents:
            parents.append(parent)
    seen_files: set[str] = set()
    try:
        with httpx.Client(timeout=40) as http:
            for parent in parents:
                folders_q = (
                    "mimeType = 'application/vnd.google-apps.folder' and trashed = false "
                    f"and '{parent}' in parents and name contains 'EXFIN-'"
                )
                resp = http.get(
                    DRIVE_FILES,
                    headers=_drive_headers(account),
                    params={"q": folders_q, "fields": "files(id, name, modifiedTime)", "pageSize": "100"},
                )
                data = resp.json() if resp.content else {}
                if resp.status_code >= 400:
                    raise HostAdminError(
                        f"Drive yedekleri okunamadı: {data.get('error', {}).get('message') or resp.text[:160]}",
                        status_code=400,
                    )
                folders = [
                    item
                    for item in (data.get("files") or [])
                    if str(item.get("name") or "").startswith("EXFIN-")
                ]
                for folder in folders:
                    fid = str(folder.get("id") or "")
                    stamp = str(folder.get("name") or "")
                    if not fid:
                        continue
                    files_q = f"'{fid}' in parents and trashed = false"
                    listed = http.get(
                        DRIVE_FILES,
                        headers=_drive_headers(account),
                        params={
                            "q": files_q,
                            "fields": "files(id, name, size, modifiedTime, mimeType)",
                            "pageSize": "100",
                        },
                    )
                    payload = listed.json() if listed.content else {}
                    for item in payload.get("files") or []:
                        name = str(item.get("name") or "")
                        file_id = str(item.get("id") or "")
                        if not file_id or not name or file_id in seen_files:
                            continue
                        if str(item.get("mimeType") or "") == "application/vnd.google-apps.folder":
                            continue
                        seen_files.add(file_id)
                        rows.append(
                            {
                                "account": account,
                                "email": str(token.get("email") or ""),
                                "stamp": stamp,
                                "name": name,
                                "file_id": file_id,
                                "size": int(item.get("size") or 0),
                                "modified_at": str(item.get("modifiedTime") or ""),
                                "folder_name": str(token.get("folder_name") or "Drive'ım"),
                            }
                        )
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"Drive yedekleri okunamadı: {exc}", status_code=502) from exc
    return rows


def download_drive_file(account: str, file_id: str, dest: Path) -> Path:
    clean = (file_id or "").strip()
    if not clean or any(ch in clean for ch in "/\\?&#"):
        raise HostAdminError("Geçersiz Drive dosyası.", status_code=400)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with httpx.Client(timeout=180) as http:
            with http.stream(
                "GET",
                f"{DRIVE_FILES}/{clean}",
                headers=_drive_headers(account),
                params={"alt": "media"},
            ) as resp:
                if resp.status_code >= 400:
                    raise HostAdminError("Drive yedeği indirilemedi.", status_code=502)
                with dest.open("wb") as handle:
                    for chunk in resp.iter_bytes(1024 * 256):
                        handle.write(chunk)
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError(f"Drive yedeği indirilemedi: {exc}", status_code=502) from exc
    if not dest.is_file() or dest.stat().st_size <= 0:
        raise HostAdminError("Drive yedeği boş indi.", status_code=502)
    return dest


def _prune_drive(parent_id: str, keep: int, account: str) -> None:
    query = (
        "mimeType = 'application/vnd.google-apps.folder' and trashed = false "
        f"and '{parent_id}' in parents and name contains 'EXFIN-'"
    )
    try:
        with httpx.Client(timeout=30) as http:
            resp = http.get(
                DRIVE_FILES,
                headers=_drive_headers(account),
                params={"q": query, "fields": "files(id, name)", "pageSize": "100"},
            )
            files = (resp.json() if resp.content else {}).get("files") or []
            folders = sorted(
                [item for item in files if str(item.get("name") or "").startswith("EXFIN-")],
                key=lambda item: str(item.get("name") or ""),
                reverse=True,
            )
            for old in folders[max(1, keep) :]:
                fid = str(old.get("id") or "")
                if fid:
                    http.delete(f"{DRIVE_FILES}/{fid}", headers=_drive_headers(account))
    except Exception as exc:
        logger.warning("drive prune failed: %s", str(exc)[:160])
