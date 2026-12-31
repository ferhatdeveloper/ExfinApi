"""SQL ve isteğe bağlı masaüstü yedekleri.

SQL yedeği önce .bak alınır, zip edilir, sonra Google Drive klasörüne
ve/veya seçilen diğer klasörlere zip olarak kopyalanır. Parola ve bağlantı dizesi loglanmaz.
"""

from __future__ import annotations

import base64
import html
import json
import logging
import os
import platform
import re
import shutil
import smtplib
import ssl
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Optional

from app.clients.windows_host import HostAdminError, is_hidden_list_account
from app.config import get_settings, resolve_base_dir

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RUNNING = False

SCHEDULES = {
    "off": None,
    "hourly": timedelta(hours=1),
    "every_6_hours": timedelta(hours=6),
    "daily": timedelta(days=1),
    "weekly": timedelta(days=7),
}

_SKIP_USERS = {
    "public",
    "default",
    "default user",
    "all users",
    "defaultuser0",
    "wdagutilityaccount",
}

_DB_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_ .\-]{0,120}$")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _utc_now()).replace(microsecond=0).isoformat()


def config_path() -> Path:
    return resolve_base_dir() / "data" / "backup_plan.json"


def state_path() -> Path:
    return resolve_base_dir() / "data" / "backup_state.json"


def mail_secret_path() -> Path:
    return resolve_base_dir() / "data" / "backup_mail_secret.json"


def staging_dir() -> Path:
    path = resolve_base_dir() / "data" / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_plan() -> dict[str, Any]:
    settings = get_settings()
    databases = [settings.mssql_database] if settings.mssql_database else []
    return {
        "enabled": False,
        "include_sql": True,
        "include_desktop": False,
        "databases": databases,
        "schedule": "daily",
        "daily_hour": 2,
        "keep_count": 14,
        "destinations": [],
        "mail_enabled": False,
        "mail_on_success": True,
        "mail_on_failure": True,
        "mail_to": "",
        "mail_to_exfin": "",
        "smtp_host": "",
        "smtp_port": 587,
        "smtp_user": "",
        "smtp_from": "",
        "smtp_tls": True,
        "gofile_expire_days": 7,
    }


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


def normalize_plan(raw: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    base = default_plan()
    src = raw or {}
    schedule = str(src.get("schedule") or base["schedule"]).strip().lower()
    if schedule not in SCHEDULES:
        schedule = "daily"
    hour = src.get("daily_hour", base["daily_hour"])
    try:
        daily_hour = max(0, min(23, int(hour)))
    except (TypeError, ValueError):
        daily_hour = 2
    try:
        keep = max(1, min(90, int(src.get("keep_count", base["keep_count"]))))
    except (TypeError, ValueError):
        keep = 14
    databases: list[str] = []
    for item in src.get("databases") or base["databases"]:
        name = str(item or "").strip()
        if name == "*" or _DB_NAME.match(name):
            if name not in databases:
                databases.append(name)
    destinations: list[dict[str, Any]] = []
    for item in src.get("destinations") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "folder").strip().lower()
        if kind not in {"gdrive", "folder"}:
            kind = "folder"
        path = str(item.get("path") or "").strip()
        folder_id = str(item.get("folder_id") or "").strip()
        account = str(item.get("account") or "").strip()
        if not path and not folder_id:
            continue
        if kind == "gdrive" and folder_id and not path:
            path = "Google Drive"
        destinations.append(
            {
                "kind": kind,
                "path": path,
                "folder_id": folder_id,
                "account": account,
                "enabled": item.get("enabled") is not False,
            }
        )
    try:
        smtp_port = max(1, min(65535, int(src.get("smtp_port", base["smtp_port"]))))
    except (TypeError, ValueError):
        smtp_port = 587
    return {
        "enabled": bool(src.get("enabled", base["enabled"])),
        "include_sql": src.get("include_sql", True) is not False,
        "include_desktop": bool(src.get("include_desktop", False)),
        "databases": databases,
        "schedule": schedule,
        "daily_hour": daily_hour,
        "keep_count": keep,
        "destinations": destinations,
        "mail_enabled": bool(src.get("mail_enabled", False)),
        "mail_on_success": src.get("mail_on_success", True) is not False,
        "mail_on_failure": src.get("mail_on_failure", True) is not False,
        "mail_to": _clean_emails(src.get("mail_to")),
        "mail_to_exfin": _clean_emails(src.get("mail_to_exfin")),
        "smtp_host": str(src.get("smtp_host") or "").strip(),
        "smtp_port": smtp_port,
        "smtp_user": str(src.get("smtp_user") or "").strip(),
        "smtp_from": str(src.get("smtp_from") or "").strip(),
        "smtp_tls": src.get("smtp_tls", True) is not False,
        "smtp_password_set": bool(load_smtp_password()),
        "gofile_expire_days": _gofile_expire_days(src.get("gofile_expire_days", base["gofile_expire_days"])),
    }


def _gofile_expire_days(raw: Any) -> int:
    try:
        return max(1, min(30, int(raw)))
    except (TypeError, ValueError):
        return 7


def _clean_emails(raw: Any) -> str:
    found: list[str] = []
    for part in str(raw or "").replace(";", ",").split(","):
        email = part.strip()
        if "@" in email and "." in email.split("@")[-1] and email not in found:
            found.append(email)
    return ", ".join(found)


def load_smtp_password() -> str:
    data = _read_json(mail_secret_path())
    return str(data.get("smtp_password") or "")


def smtp_settings_complete(plan: Optional[dict[str, Any]] = None) -> bool:
    """Yedek planındaki mevcut SMTP kaydı gönderime yeter mi.

    mail_enabled yedek bildirimine aittir; lisans destek gönderimi için aranmaz.
    Şifre ve SMTP sırrı loglanmaz.
    """
    current = plan if isinstance(plan, dict) else load_plan()
    host = str(current.get("smtp_host") or "").strip()
    sender = str(current.get("smtp_from") or current.get("smtp_user") or "").strip()
    if not host or not sender:
        return False
    user = str(current.get("smtp_user") or "").strip()
    if user and not load_smtp_password():
        return False
    return True


def send_host_mail(
    *,
    recipients: list[str],
    subject: str,
    text: str,
    plan: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    current = plan if isinstance(plan, dict) else load_plan()
    if not smtp_settings_complete(current):
        raise HostAdminError("Sistem mail ayarları tamam değil.", status_code=409)
    cleaned = [str(item).strip() for item in recipients if str(item).strip()]
    if not cleaned:
        raise HostAdminError("Mail alıcısı yok.", status_code=400)
    host = str(current.get("smtp_host") or "").strip()
    sender = str(current.get("smtp_from") or current.get("smtp_user") or "").strip()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(cleaned)
    message.set_content(text)
    password = load_smtp_password()
    port = int(current.get("smtp_port") or 587)
    try:
        if current.get("smtp_tls"):
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                if current.get("smtp_user"):
                    smtp.login(str(current.get("smtp_user")), password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                if current.get("smtp_user"):
                    smtp.login(str(current.get("smtp_user")), password)
                smtp.send_message(message)
    except HostAdminError:
        raise
    except Exception as exc:
        raise HostAdminError("Mail gönderilemedi.", status_code=502) from exc
    logger.info("host mail sent recipients=%s", len(cleaned))
    return {"ok": True, "sent": True, "recipients": cleaned}


def save_smtp_password(password: Optional[str]) -> None:
    if password is None:
        return
    text = str(password)
    if not text:
        return
    _write_json(mail_secret_path(), {"smtp_password": text})


def load_plan() -> dict[str, Any]:
    stored = _read_json(config_path())
    return normalize_plan(stored or default_plan())


def save_plan(raw: dict[str, Any]) -> dict[str, Any]:
    save_smtp_password(raw.get("smtp_password") if isinstance(raw, dict) else None)
    plan = normalize_plan(raw)
    stored = dict(plan)
    stored.pop("smtp_password_set", None)
    _write_json(config_path(), stored)
    plan["smtp_password_set"] = bool(load_smtp_password())
    return plan


def load_state() -> dict[str, Any]:
    state = _read_json(state_path())
    state.setdefault("running", False)
    state.setdefault("last_ok", None)
    state.setdefault("last_error", "")
    state.setdefault("last_started_at", None)
    state.setdefault("last_finished_at", None)
    state.setdefault("last_files", [])
    state.setdefault("next_run_at", None)
    return state


def save_state(state: dict[str, Any]) -> None:
    _write_json(state_path(), state)


def suggested_drive_paths() -> list[str]:
    home = Path.home()
    candidates = [
        home / "Google Drive",
        home / "My Drive",
        home / "GoogleDrive",
        Path("G:/My Drive"),
        Path("G:/Drive'ım"),
    ]
    found: list[str] = []
    for path in candidates:
        try:
            if path.is_dir():
                found.append(str(path))
        except OSError:
            continue
    for letter in "DEFGHIJKLMNOPQRSTUVWXYZ":
        root = Path(f"{letter}:/")
        for name in ("My Drive", "Drive'ım", "Google Drive"):
            path = root / name
            try:
                if path.is_dir() and str(path) not in found:
                    found.append(str(path))
            except OSError:
                continue
    return found


def _parse_iso(value: Any) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def next_run_at(plan: dict[str, Any], state: dict[str, Any], now: Optional[datetime] = None) -> Optional[str]:
    if not plan.get("enabled") or plan.get("schedule") == "off":
        return None
    current = now or _utc_now()
    last = _parse_iso(state.get("last_finished_at") or state.get("last_started_at"))
    schedule = str(plan.get("schedule") or "daily")
    if schedule == "daily":
        hour = int(plan.get("daily_hour") or 2)
        candidate = current.replace(hour=hour, minute=0, second=0, microsecond=0)
        if last and last.date() == current.date() and last >= candidate:
            candidate = candidate + timedelta(days=1)
        elif current >= candidate and (last is None or last < candidate):
            return _iso(current)
        elif current < candidate:
            return _iso(candidate)
        return _iso(candidate)
    delta = SCHEDULES.get(schedule)
    if delta is None:
        return None
    if last is None:
        return _iso(current)
    return _iso(last + delta)


def is_due(plan: dict[str, Any], state: dict[str, Any], now: Optional[datetime] = None) -> bool:
    nxt = next_run_at(plan, state, now=now)
    if not nxt:
        return False
    due = _parse_iso(nxt)
    current = now or _utc_now()
    return bool(due and current >= due)


def _connect():
    settings = get_settings()
    if not settings.mssql_configured:
        raise HostAdminError("MSSQL bağlantısı tanımlı değil.", status_code=400)
    try:
        import pyodbc  # type: ignore
    except ImportError as exc:
        raise HostAdminError("pyodbc yüklü değil.", status_code=503) from exc
    from app.clients.odbc_driver import connect_with_driver_fallback

    try:
        conn = connect_with_driver_fallback(
            pyodbc,
            host=settings.mssql_host,
            port=int(settings.mssql_port),
            database="master",
            user=settings.mssql_user,
            password=settings.mssql_password,
            driver=settings.mssql_driver,
            encrypt=bool(settings.mssql_encrypt),
            trust=bool(settings.mssql_trust_server_certificate),
            timeout=30,
        )
    except Exception as exc:
        raise HostAdminError(f"MSSQL bağlantısı kurulamadı: {exc}", status_code=502) from exc
    conn.autocommit = True
    return conn


def list_sql_databases() -> list[str]:
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT name FROM sys.databases "
            "WHERE database_id > 4 AND state = 0 ORDER BY name"
        )
        return [str(row[0]) for row in cur.fetchall() if row and row[0]]
    except Exception as exc:
        raise HostAdminError(f"Veritabanı listesi okunamadı: {exc}", status_code=400) from exc
    finally:
        conn.close()


def _safe_db_name(name: str) -> str:
    clean = (name or "").strip()
    if clean == "*" or not _DB_NAME.match(clean):
        raise HostAdminError(f"Geçersiz veritabanı adı: {name}", status_code=400)
    return clean


def _backup_database(conn: Any, database: str, dest: Path) -> None:
    quoted = "[" + database.replace("]", "]]") + "]"
    disk = str(dest).replace("'", "''")
    statements = [
        f"BACKUP DATABASE {quoted} TO DISK = N'{disk}' WITH COPY_ONLY, INIT, COMPRESSION, STATS = 5",
        f"BACKUP DATABASE {quoted} TO DISK = N'{disk}' WITH COPY_ONLY, INIT, STATS = 5",
    ]
    last_error = ""
    cur = conn.cursor()
    for sql in statements:
        try:
            cur.execute(sql)
            while cur.nextset():
                pass
            if dest.is_file() and dest.stat().st_size > 0:
                return
        except Exception as exc:
            last_error = str(exc)
            logger.warning("sql backup retry database=%s error=%s", database, last_error[:180])
    raise HostAdminError(
        f"{database} yedeklenemedi. SQL hesabının yedekleme yetkisi ve klasör yazma izni olmalı. {last_error[:180]}",
        status_code=400,
    )


def _desktop_dirs() -> list[tuple[str, Path]]:
    root = Path(os.environ.get("SystemDrive", "C:") + r"\Users")
    rows: list[tuple[str, Path]] = []
    if not root.is_dir():
        return rows
    for child in root.iterdir():
        if not child.is_dir():
            continue
        if child.name.strip().lower() in _SKIP_USERS or is_hidden_list_account(child.name):
            continue
        desktop = child / "Desktop"
        if desktop.is_dir():
            rows.append((child.name, desktop))
    return rows


def zip_sql_backup(bak: Path) -> Path:
    """SQL .bak dosyasını zip yapar ve ham .bak dosyasını kaldırır."""
    if not bak.is_file() or bak.stat().st_size <= 0:
        raise HostAdminError(f"SQL yedek dosyası oluşmadı: {bak.name}", status_code=500)
    zip_path = bak.with_name(bak.name + ".zip")
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(bak, arcname=bak.name)
    except OSError as exc:
        raise HostAdminError(f"SQL yedeği ziplenemedi: {bak.name} ({exc})", status_code=500) from exc
    if not zip_path.is_file() or zip_path.stat().st_size <= 0:
        raise HostAdminError(f"SQL zip dosyası oluşmadı: {zip_path.name}", status_code=500)
    try:
        bak.unlink()
    except OSError as exc:
        raise HostAdminError(f"Ham SQL yedeği silinemedi: {bak.name} ({exc})", status_code=500) from exc
    return zip_path


def _zip_desktop(user: str, desktop: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in desktop.rglob("*"):
            if not path.is_file():
                continue
            try:
                zf.write(path, arcname=str(Path(user) / path.relative_to(desktop)))
            except OSError:
                continue


def _copy_tree(src: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for path in src.rglob("*"):
        target = dest / path.relative_to(src)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif path.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)


def _prune(destination: Path, keep: int) -> None:
    if not destination.is_dir():
        return
    folders = sorted(
        [p for p in destination.iterdir() if p.is_dir() and p.name.startswith("EXFIN-")],
        key=lambda p: p.name,
        reverse=True,
    )
    for old in folders[keep:]:
        shutil.rmtree(old, ignore_errors=True)


def run_backup(*, manual: bool = False, keep_local: bool = False, sql_only: bool = False) -> dict[str, Any]:
    global _RUNNING
    plan = load_plan()
    include_sql = True if sql_only else plan.get("include_sql")
    include_desktop = False if sql_only else plan.get("include_desktop")
    work: Optional[Path] = None
    kept_local = False
    try:
        if not include_sql and not include_desktop:
            raise HostAdminError("SQL veya masaüstü yedeğinden en az biri seçilmeli.", status_code=400)
        destinations = [d for d in plan.get("destinations") or [] if d.get("enabled")]
        from app.clients.google_drive import account_connected, list_google_accounts

        connected_accounts = list_google_accounts()
        if include_sql and not destinations and not keep_local:
            raise HostAdminError("SQL yedeği için en az bir hedef gerekli: Google Drive veya klasör.", status_code=400)
        if include_desktop and not destinations and not connected_accounts:
            raise HostAdminError(
                "Masaüstü yedeği için klasör hedefi veya her kullanıcının kendi Google Drive girişi gerekli.",
                status_code=400,
            )
        if not include_sql and not destinations and not connected_accounts:
            raise HostAdminError("En az bir yedek hedefi gerekli: Google Drive veya klasör.", status_code=400)
        for dest in destinations:
            if dest.get("kind") == "gdrive" and dest.get("folder_id"):
                account = str(dest.get("account") or "").strip()
                if not account or not account_connected(account):
                    raise HostAdminError(
                        f"{account or 'Seçilen kullanıcı'} için Google Drive bağlı değil. WinForm'dan o kullanıcının Google girişini yapın.",
                        status_code=400,
                    )
    except HostAdminError as exc:
        state = load_state()
        state.update(
            {
                "running": False,
                "queued": False,
                "last_ok": False,
                "last_error": str(exc)[:400],
                "last_finished_at": _iso(),
            }
        )
        save_state(state)
        notify_backup_mail(ok=False, plan=plan, state=state)
        raise

    with _LOCK:
        if _RUNNING:
            raise HostAdminError("Yedekleme zaten çalışıyor.", status_code=409)
        _RUNNING = True

    started = _utc_now()
    stamp = started.strftime("%Y%m%d-%H%M%S")
    work = staging_dir() / f"EXFIN-{stamp}"
    state = load_state()
    state.update(
        {
            "running": True,
            "last_started_at": _iso(started),
            "last_error": "",
            "manual": manual,
        }
    )
    save_state(state)
    files: list[str] = []
    try:
        work.mkdir(parents=True, exist_ok=True)
        if include_sql:
            sql_dir = work / "sql"
            sql_dir.mkdir(parents=True, exist_ok=True)
            selected = list(plan.get("databases") or [])
            if not selected or selected == ["*"]:
                selected = list_sql_databases()
            elif "*" in selected:
                selected = list_sql_databases()
            if not selected:
                raise HostAdminError("Yedeklenecek SQL veritabanı yok.", status_code=400)
            conn = _connect()
            try:
                for name in selected:
                    db = _safe_db_name(name)
                    bak = sql_dir / f"{db}.bak"
                    _backup_database(conn, db, bak)
                    zipped = zip_sql_backup(bak)
                    files.append(str(zipped))
            finally:
                conn.close()
        if include_desktop:
            desk_dir = work / "desktop"
            desk_dir.mkdir(parents=True, exist_ok=True)
            desks = _desktop_dirs()
            if not desks:
                raise HostAdminError("Yedeklenecek masaüstü klasörü bulunamadı.", status_code=400)
            for user, desktop in desks:
                target = desk_dir / f"{user}-Desktop.zip"
                _zip_desktop(user, desktop, target)
                files.append(str(target))

        copied: list[str] = []
        keep = int(plan.get("keep_count") or 14)
        for dest in destinations:
            folder_id = str(dest.get("folder_id") or "").strip()
            if dest.get("kind") == "gdrive" and folder_id:
                from app.clients.google_drive import upload_backup_tree

                copied.append(
                    upload_backup_tree(
                        work,
                        folder_id,
                        keep,
                        str(dest.get("account") or ""),
                        sql_only=True,
                    )
                )
                continue
            root = Path(str(dest["path"]))
            try:
                root.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise HostAdminError(f"Hedef klasör açılamadı: {root} ({exc})", status_code=400) from exc
            target = root / work.name
            _copy_tree(work, target)
            _prune(root, keep)
            copied.append(str(target))

        if keep_local:
            copied.append(str(work))
            kept_local = True

        if include_desktop:
            from app.clients.google_drive import account_connected, upload_user_desktop

            desk_dir = work / "desktop"
            if desk_dir.is_dir():
                for zip_path in sorted(desk_dir.glob("*-Desktop.zip")):
                    user = zip_path.name[: -len("-Desktop.zip")]
                    if not account_connected(user):
                        continue
                    copied.append(upload_user_desktop(zip_path, user, work.name, keep))

        finished = _utc_now()
        state = load_state()
        state.update(
            {
                "running": False,
                "last_ok": True,
                "last_error": "",
                "last_finished_at": _iso(finished),
                "last_files": copied,
                "last_stamp": f"EXFIN-{stamp}",
                "next_run_at": next_run_at(plan, {"last_finished_at": _iso(finished)}),
            }
        )
        save_state(state)
        logger.info("host backup ok files=%s destinations=%s", len(files), len(copied))
        notify_backup_mail(ok=True, plan=plan, state=state)
        return {
            "ok": True,
            "running": False,
            "stamp": stamp,
            "files": files,
            "destinations": copied,
            "finished_at": state["last_finished_at"],
        }
    except Exception as exc:
        state = load_state()
        state.update(
            {
                "running": False,
                "last_ok": False,
                "last_error": str(exc)[:400],
                "last_finished_at": _iso(),
            }
        )
        save_state(state)
        notify_backup_mail(ok=False, plan=plan, state=state)
        logger.warning("host backup failed: %s", str(exc)[:240])
        if isinstance(exc, HostAdminError):
            raise
        raise HostAdminError(f"Yedekleme başarısız: {exc}", status_code=500) from exc
    finally:
        with _LOCK:
            _RUNNING = False
        if kept_local:
            _prune(staging_dir(), int(plan.get("keep_count") or 14))
        elif work is not None:
            shutil.rmtree(work, ignore_errors=True)


def _rabbit_backup_status() -> dict[str, Any]:
    try:
        from app.rabbitmq import get_rabbitmq_client

        client = get_rabbitmq_client()
        queue = (getattr(client.settings, "rabbitmq_backup_queue", "") or "").strip() or "exfin.host.backup"
        reachable = client.ping() if client.configured else False
        consumers = client.consumer_count(queue) if reachable else 0
        return {
            "configured": client.configured,
            "reachable": reachable,
            "queue": queue,
            "consumers": consumers,
            "mode": "rabbitmq" if reachable and consumers > 0 else "local",
        }
    except Exception as exc:
        logger.warning("backup rabbit status failed: %s", str(exc)[:160])
        return {
            "configured": False,
            "reachable": False,
            "queue": "exfin.host.backup",
            "consumers": 0,
            "mode": "local",
        }


def start_backup_async(
    *,
    manual: bool = False,
    keep_local: bool = False,
    sql_only: bool = False,
) -> dict[str, Any]:
    with _LOCK:
        if _RUNNING or load_state().get("running"):
            raise HostAdminError("Yedekleme zaten çalışıyor.", status_code=409)

    queued = False
    queue_info: dict[str, Any] = {}
    try:
        from app.rabbitmq import get_rabbitmq_client

        queue_info = get_rabbitmq_client().enqueue_host_backup(
            manual=manual,
            keep_local=keep_local,
            sql_only=sql_only,
        )
        queued = bool(queue_info.get("queued"))
    except Exception as exc:
        logger.warning("backup rabbit enqueue failed: %s", str(exc)[:160])
        queued = False

    state = load_state()
    state.update(
        {
            "running": True,
            "queued": queued,
            "queue_backend": "rabbitmq" if queued else "local",
            "job_id": queue_info.get("job_id"),
            "manual": manual,
            "last_started_at": _iso(),
            "last_error": "",
        }
    )
    save_state(state)

    if queued:
        logger.info("host backup queued job_id=%s", queue_info.get("job_id"))
        return {
            "ok": True,
            "running": True,
            "queued": True,
            "queue_backend": "rabbitmq",
            "job_id": queue_info.get("job_id"),
            "started_at": state["last_started_at"],
            "message": queue_info.get("message"),
        }

    def _worker() -> None:
        try:
            run_backup(manual=manual, keep_local=keep_local, sql_only=sql_only)
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name="exfin-backup", daemon=True)
    thread.start()
    return {
        "ok": True,
        "running": True,
        "queued": False,
        "queue_backend": "local",
        "started_at": state["last_started_at"],
        "message": queue_info.get("message") or "Yedekleme yerel iş parçacığında başladı",
    }


def backup_overview() -> dict[str, Any]:
    plan = load_plan()
    state = load_state()
    databases: list[str] = []
    db_error = ""
    try:
        databases = list_sql_databases()
    except HostAdminError as exc:
        db_error = str(exc)
    state["next_run_at"] = next_run_at(plan, state)
    return {
        "ok": True,
        "plan": plan,
        "state": state,
        "databases": databases,
        "database_error": db_error,
        "suggested_gdrive_paths": suggested_drive_paths(),
        "schedules": list(SCHEDULES.keys()),
        "rabbitmq": _rabbit_backup_status(),
        "google": _google_overview(),
        "gofile": _gofile_overview(),
        "windows_users": _backup_windows_users(),
        "files": list_host_backup_files().get("files") or [],
    }


def _gofile_overview() -> dict[str, Any]:
    try:
        from app.clients.gofile import gofile_status

        return gofile_status()
    except Exception as exc:
        logger.warning("gofile status failed: %s", str(exc)[:160])
        return {"ok": False, "token_set": False}


def _google_overview() -> dict[str, Any]:
    try:
        from app.clients.google_drive import google_status

        return google_status()
    except Exception as exc:
        logger.warning("google drive status failed: %s", str(exc)[:160])
        return {"ok": False, "connected": False, "email": "", "accounts": []}


def _backup_windows_users() -> list[str]:
    names: list[str] = []
    try:
        from app.clients.windows_host import list_local_users

        for row in list_local_users().get("users") or []:
            name = str((row or {}).get("username") or "").strip()
            if name and name not in names and not is_hidden_list_account(name):
                names.append(name)
    except Exception:
        pass
    if not names:
        for user, _desktop in _desktop_dirs():
            if user not in names and not is_hidden_list_account(user):
                names.append(user)
    return names


def mail_recipients(plan: dict[str, Any]) -> list[str]:
    found: list[str] = []
    for raw in (plan.get("mail_to"), plan.get("mail_to_exfin")):
        for part in str(raw or "").split(","):
            email = part.strip()
            if email and email not in found:
                found.append(email)
    return found


def render_backup_mail(*, ok: bool, plan: dict[str, Any], state: dict[str, Any]) -> tuple[str, str, str]:
    host = platform.node() or "Windows"
    status = "Başarılı" if ok else "Başarısız"
    color = "#15803d" if ok else "#b91c1c"
    destinations = state.get("last_files") or []
    dest_html = "".join(f"<li>{html.escape(str(item))}</li>" for item in destinations) or "<li>—</li>"
    error = html.escape(str(state.get("last_error") or "—"))
    subject = f"[EXFIN] Yedekleme {status.lower()} — {host}"
    text = (
        f"Sunucu: {host}\n"
        f"Durum: {status}\n"
        f"Başlangıç: {state.get('last_started_at') or '—'}\n"
        f"Bitiş: {state.get('last_finished_at') or '—'}\n"
        f"SQL: {'evet (zip)' if plan.get('include_sql') else 'hayır'}\n"
        f"Masaüstü: {'evet' if plan.get('include_desktop') else 'hayır'}\n"
        f"Hata: {state.get('last_error') or '—'}\n"
    )
    body = f"""
    <div style="font-family:Segoe UI,Arial,sans-serif;background:#f5f7fa;padding:24px">
      <div style="max-width:640px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden">
        <div style="background:#1e40af;color:#ffffff;padding:18px 22px">
          <div style="font-size:13px;letter-spacing:.04em">EXFIN API</div>
          <div style="font-size:22px;font-weight:700;margin-top:4px">Yedekleme durumu</div>
        </div>
        <div style="padding:22px">
          <div style="display:inline-block;background:{color};color:#fff;border-radius:999px;padding:4px 12px;font-size:13px">{status}</div>
          <table style="width:100%;border-collapse:collapse;margin-top:16px;font-size:14px;color:#1e293b">
            <tr><td style="padding:6px 0;color:#64748b">Sunucu</td><td>{html.escape(host)}</td></tr>
            <tr><td style="padding:6px 0;color:#64748b">Başlangıç</td><td>{html.escape(str(state.get('last_started_at') or '—'))}</td></tr>
            <tr><td style="padding:6px 0;color:#64748b">Bitiş</td><td>{html.escape(str(state.get('last_finished_at') or '—'))}</td></tr>
            <tr><td style="padding:6px 0;color:#64748b">SQL yedeği</td><td>{'Evet, zip olarak yüklendi' if plan.get('include_sql') else 'Hayır'}</td></tr>
            <tr><td style="padding:6px 0;color:#64748b">Masaüstü yedeği</td><td>{'Evet' if plan.get('include_desktop') else 'Hayır'}</td></tr>
            <tr><td style="padding:6px 0;color:#64748b">Periyot</td><td>{html.escape(str(plan.get('schedule') or '—'))}</td></tr>
          </table>
          <div style="margin-top:16px;font-weight:600">Hedefler</div>
          <ul style="margin:8px 0 0 18px;color:#334155">{dest_html}</ul>
          <div style="margin-top:16px;font-weight:600">Hata</div>
          <div style="margin-top:6px;color:#334155">{error}</div>
        </div>
      </div>
    </div>
    """
    return subject, text, body


def send_backup_mail(*, ok: bool, plan: dict[str, Any], state: dict[str, Any], force: bool = False) -> dict[str, Any]:
    if not force and not plan.get("mail_enabled"):
        return {"ok": True, "sent": False, "detail": "Mail bildirimi kapalı"}
    if not force:
        if ok and not plan.get("mail_on_success"):
            return {"ok": True, "sent": False, "detail": "Başarı maili kapalı"}
        if not ok and not plan.get("mail_on_failure"):
            return {"ok": True, "sent": False, "detail": "Hata maili kapalı"}
    recipients = mail_recipients(plan)
    if not recipients:
        raise HostAdminError("Mail alıcısı yok. Firma veya EXFIN adresi girin.", status_code=400)
    host = str(plan.get("smtp_host") or "").strip()
    if not host:
        raise HostAdminError("SMTP sunucusu tanımlı değil.", status_code=400)
    sender = str(plan.get("smtp_from") or plan.get("smtp_user") or "").strip()
    if not sender:
        raise HostAdminError("Gönderen e-posta adresi tanımlı değil.", status_code=400)
    subject, text, body = render_backup_mail(ok=ok, plan=plan, state=state)
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    message.set_content(text)
    message.add_alternative(body, subtype="html")
    password = load_smtp_password()
    port = int(plan.get("smtp_port") or 587)
    try:
        if plan.get("smtp_tls"):
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.ehlo()
                smtp.starttls(context=ssl.create_default_context())
                smtp.ehlo()
                if plan.get("smtp_user"):
                    smtp.login(str(plan.get("smtp_user")), password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                if plan.get("smtp_user"):
                    smtp.login(str(plan.get("smtp_user")), password)
                smtp.send_message(message)
    except Exception as exc:
        raise HostAdminError(f"Yedekleme maili gönderilemedi: {exc}", status_code=502) from exc
    logger.info("backup mail sent recipients=%s ok=%s", len(recipients), ok)
    return {"ok": True, "sent": True, "recipients": recipients}


def notify_backup_mail(*, ok: bool, plan: dict[str, Any], state: dict[str, Any]) -> None:
    try:
        result = send_backup_mail(ok=ok, plan=plan, state=state)
        state = load_state()
        state["last_mail_ok"] = bool(result.get("sent"))
        state["last_mail_error"] = "" if result.get("sent") else str(result.get("detail") or "")
        save_state(state)
    except Exception as exc:
        state = load_state()
        state["last_mail_ok"] = False
        state["last_mail_error"] = str(exc)[:240]
        save_state(state)
        logger.warning("backup mail failed: %s", str(exc)[:200])


def tick_scheduled_backup() -> None:
    plan = load_plan()
    state = load_state()
    if state.get("running"):
        return
    if not is_due(plan, state):
        state["next_run_at"] = next_run_at(plan, state)
        save_state(state)
        return
    try:
        start_backup_async(manual=False)
    except HostAdminError as exc:
        logger.warning("scheduled backup skipped: %s", exc)


def encode_backup_id(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_backup_id(file_id: str) -> dict[str, Any]:
    text = (file_id or "").strip()
    if not text:
        raise HostAdminError("Yedek kimliği gerekli.", status_code=400)
    pad = "=" * (-len(text) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(text + pad).decode("utf-8"))
    except Exception as exc:
        raise HostAdminError("Yedek kimliği geçersiz.", status_code=400) from exc
    if not isinstance(data, dict):
        raise HostAdminError("Yedek kimliği geçersiz.", status_code=400)
    return data


def _allowed_backup_roots() -> list[Path]:
    roots = [staging_dir().resolve()]
    for dest in load_plan().get("destinations") or []:
        if dest.get("kind") == "gdrive" and dest.get("folder_id"):
            continue
        path = str(dest.get("path") or "").strip()
        if not path:
            continue
        try:
            roots.append(Path(path).resolve())
        except OSError:
            continue
    return roots


def _is_under_root(path: Path, roots: list[Path]) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for root in roots:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _stamp_of(path: Path) -> str:
    for part in path.parts:
        if part.startswith("EXFIN-"):
            return part
    return ""


def _append_local_backup_files(
    root: Path,
    *,
    files: list[dict[str, Any]],
    seen: set[str],
    errors: list[str],
    location_label: str,
) -> None:
    if not root.is_dir():
        return
    try:
        for folder in sorted(root.iterdir(), reverse=True):
            if not folder.is_dir() or not folder.name.startswith("EXFIN-"):
                continue
            for path in folder.rglob("*"):
                if not path.is_file():
                    continue
                if path.suffix.lower() == ".bak":
                    continue
                key = str(path.resolve())
                if key in seen:
                    continue
                seen.add(key)
                stat = path.stat()
                files.append(
                    {
                        "id": encode_backup_id({"k": "local", "p": key}),
                        "name": path.name,
                        "stamp": folder.name,
                        "source": "folder",
                        "account": "",
                        "location": f"{location_label} / {path.name}" if location_label else str(path),
                        "size": int(stat.st_size),
                        "modified_at": datetime.fromtimestamp(stat.st_mtime, timezone.utc)
                        .replace(microsecond=0)
                        .isoformat(),
                    }
                )
    except OSError as exc:
        errors.append(f"{root}: {exc}")


def list_host_backup_files() -> dict[str, Any]:
    files: list[dict[str, Any]] = []
    errors: list[str] = []
    roots = _allowed_backup_roots()
    seen: set[str] = set()
    plan = load_plan()
    _append_local_backup_files(
        staging_dir(),
        files=files,
        seen=seen,
        errors=errors,
        location_label="Sunucu",
    )
    drive_parents: dict[str, list[str]] = {}
    for dest in plan.get("destinations") or []:
        if dest.get("kind") == "gdrive" and dest.get("folder_id"):
            account = str(dest.get("account") or "").strip()
            folder_id = str(dest.get("folder_id") or "").strip()
            if account and folder_id:
                drive_parents.setdefault(account, [])
                if folder_id not in drive_parents[account]:
                    drive_parents[account].append(folder_id)
            continue
        root = Path(str(dest.get("path") or ""))
        _append_local_backup_files(
            root,
            files=files,
            seen=seen,
            errors=errors,
            location_label=str(root),
        )
    try:
        from app.clients.google_drive import list_drive_backup_files, list_google_accounts

        accounts = {str(acc.get("account") or "") for acc in list_google_accounts()}
        accounts.update(drive_parents)
        for account in sorted(a for a in accounts if a):
            try:
                for item in list_drive_backup_files(account, drive_parents.get(account)):
                    files.append(
                        {
                            "id": encode_backup_id(
                                {
                                    "k": "gdrive",
                                    "a": account,
                                    "f": item.get("file_id"),
                                    "n": item.get("name"),
                                }
                            ),
                            "name": item.get("name"),
                            "stamp": item.get("stamp"),
                            "source": "gdrive",
                            "account": account,
                            "location": f"{account} / {item.get('email') or ''} / {item.get('folder_name') or ''}".strip(" /"),
                            "size": int(item.get("size") or 0),
                            "modified_at": item.get("modified_at") or "",
                        }
                    )
            except HostAdminError as exc:
                errors.append(f"{account}: {exc}")
    except Exception as exc:
        errors.append(str(exc)[:180])
    files.sort(key=lambda row: str(row.get("stamp") or ""), reverse=True)
    try:
        from app.clients.gofile import load_cached_link

        for row in files:
            cached = load_cached_link(
                str(row.get("id") or ""),
                int(row.get("size") or 0),
                str(row.get("modified_at") or ""),
            )
            if cached.get("url"):
                row["share_url"] = cached.get("url")
                row["share_expires_at"] = cached.get("expires_at")
    except Exception:
        pass
    return {"ok": True, "count": len(files), "files": files, "errors": errors, "roots": [str(r) for r in roots]}


def resolve_backup_download(file_id: str) -> dict[str, Any]:
    payload = decode_backup_id(file_id)
    kind = str(payload.get("k") or "")
    if kind == "local":
        path = Path(str(payload.get("p") or ""))
        if not path.is_file():
            raise HostAdminError("Yedek dosyası bulunamadı.", status_code=404)
        if not _is_under_root(path, _allowed_backup_roots()):
            raise HostAdminError("Bu yedek dosyasına erişilemez.", status_code=403)
        if not _stamp_of(path):
            raise HostAdminError("Bu yedek dosyasına erişilemez.", status_code=403)
        return {"path": str(path.resolve()), "name": path.name, "source": "folder"}
    if kind == "gdrive":
        from app.clients.google_drive import download_drive_file

        account = str(payload.get("a") or "")
        drive_id = str(payload.get("f") or "")
        name = str(payload.get("n") or "yedek.zip")
        cache = staging_dir() / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", name) or "yedek.zip"
        dest = cache / f"{account}-{drive_id[:24]}-{safe_name}"
        if not dest.is_file() or dest.stat().st_size <= 0:
            download_drive_file(account, drive_id, dest)
        return {"path": str(dest), "name": name, "source": "gdrive", "account": account}
    raise HostAdminError("Yedek kaynağı geçersiz.", status_code=400)


_LINK_LOCK = threading.Lock()
_LINK_RUNNING: set[str] = set()


def gofile_link_status(file_id: str) -> dict[str, Any]:
    from app.clients.gofile import load_cached_link, load_job

    file_id = (file_id or "").strip()
    if not file_id:
        raise HostAdminError("Yedek kimliği gerekli.", status_code=400)
    job = load_job(file_id)
    cached = load_cached_link(file_id)
    if job.get("running"):
        return {
            "ok": True,
            "running": True,
            "file_id": file_id,
            "message": job.get("message") or "GoFile yüklemesi sürüyor",
        }
    if cached.get("url"):
        return {
            "ok": True,
            "running": False,
            "file_id": file_id,
            "url": cached.get("url"),
            "password": cached.get("password") or "",
            "expires_at": cached.get("expires_at") or "",
            "name": cached.get("name") or "",
        }
    if job.get("error"):
        raise HostAdminError(str(job.get("error")), status_code=int(job.get("status_code") or 502))
    return {"ok": True, "running": False, "file_id": file_id, "url": ""}


def ensure_zip_for_gofile(path: Path, name: str = "") -> tuple[Path, str]:
    """GoFile'a ham .bak veya ziplenmemiş dosya gitmesin. Gerekirse mevcut zip_sql_backup kullanılır."""
    target = Path(path)
    label = str(name or target.name)
    if target.suffix.lower() == ".zip" and label.lower().endswith(".zip"):
        return target, target.name if not label.lower().endswith(".zip") else label
    if target.suffix.lower() == ".bak" or label.lower().endswith(".bak"):
        zipped = zip_sql_backup(target)
        return zipped, zipped.name
    raise HostAdminError("GoFile'a yalnızca zip dosyası yüklenir.", status_code=400)


def run_gofile_link(file_id: str) -> dict[str, Any]:
    from app.clients.gofile import create_share_link, save_cached_link, save_job

    info = resolve_backup_download(file_id)
    path, upload_name = ensure_zip_for_gofile(Path(str(info["path"])), str(info.get("name") or ""))
    listed = None
    try:
        for row in list_host_backup_files().get("files") or []:
            if str(row.get("id") or "") == file_id:
                listed = row
                break
    except Exception:
        listed = None
    size = int((listed or {}).get("size") or path.stat().st_size)
    modified_at = str((listed or {}).get("modified_at") or "")
    stamp = str((listed or {}).get("stamp") or _stamp_of(path))
    save_job(file_id, {"running": True, "message": "GoFile yüklemesi sürüyor", "error": ""})
    try:
        share = create_share_link(
            path,
            name=upload_name,
            stamp=stamp,
            expire_days=int(load_plan().get("gofile_expire_days") or 7),
        )
        row = {
            "url": share["url"],
            "password": share["password"],
            "expires_at": share["expires_at"],
            "name": share["name"],
            "size": size,
            "modified_at": modified_at,
        }
        save_cached_link(file_id, size, modified_at, row)
        save_job(file_id, {"running": False, "error": "", **row})
        return {"ok": True, "running": False, "file_id": file_id, **row}
    except Exception as exc:
        status = exc.status_code if isinstance(exc, HostAdminError) else 502
        save_job(
            file_id,
            {
                "running": False,
                "error": str(exc)[:400],
                "status_code": status,
            },
        )
        if isinstance(exc, HostAdminError):
            raise
        raise HostAdminError(f"GoFile linki oluşturulamadı: {exc}", status_code=502) from exc
    finally:
        with _LINK_LOCK:
            _LINK_RUNNING.discard(file_id)


def start_gofile_link_async(file_id: str) -> dict[str, Any]:
    from app.clients.gofile import load_cached_link, save_job

    file_id = (file_id or "").strip()
    if not file_id:
        raise HostAdminError("Yedek kimliği gerekli.", status_code=400)
    cached = load_cached_link(file_id)
    if cached.get("url"):
        return {
            "ok": True,
            "running": False,
            "file_id": file_id,
            "url": cached.get("url"),
            "password": cached.get("password") or "",
            "expires_at": cached.get("expires_at") or "",
            "name": cached.get("name") or "",
            "cached": True,
        }
    with _LINK_LOCK:
        if file_id in _LINK_RUNNING:
            return {
                "ok": True,
                "running": True,
                "file_id": file_id,
                "message": "GoFile yüklemesi zaten sürüyor",
            }
        _LINK_RUNNING.add(file_id)

    queued = False
    queue_info: dict[str, Any] = {}
    try:
        from app.rabbitmq import get_rabbitmq_client

        queue_info = get_rabbitmq_client().enqueue_host_job(
            {"type": "gofile_link", "file_id": file_id}
        )
        queued = bool(queue_info.get("queued"))
    except Exception as exc:
        logger.warning("gofile rabbit enqueue failed: %s", str(exc)[:160])
        queued = False

    save_job(
        file_id,
        {
            "running": True,
            "queued": queued,
            "message": "GoFile yüklemesi kuyruğa alındı" if queued else "GoFile yüklemesi başladı",
            "error": "",
        },
    )
    if queued:
        with _LINK_LOCK:
            _LINK_RUNNING.discard(file_id)
        return {
            "ok": True,
            "running": True,
            "queued": True,
            "file_id": file_id,
            "job_id": queue_info.get("job_id"),
            "message": queue_info.get("message") or "GoFile yüklemesi kuyruğa alındı",
        }

    def _worker() -> None:
        try:
            run_gofile_link(file_id)
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name="exfin-gofile-link", daemon=True)
    thread.start()
    return {
        "ok": True,
        "running": True,
        "queued": False,
        "file_id": file_id,
        "message": "GoFile yüklemesi başladı",
    }


_NOW_LINK_LOCK = threading.Lock()
_NOW_LINK_RUNNING = False


def now_link_state_path() -> Path:
    return resolve_base_dir() / "data" / "backup_now_link.json"


def _save_now_link(row: dict[str, Any]) -> None:
    _write_json(now_link_state_path(), row)


def backup_now_link_status() -> dict[str, Any]:
    row = _read_json(now_link_state_path())
    if not row:
        return {
            "ok": True,
            "running": False,
            "phase": "",
            "url": "",
            "message": "Anlık yedek işi yok",
        }
    payload = {
        "ok": True,
        "running": bool(row.get("running")),
        "phase": str(row.get("phase") or ""),
        "message": str(row.get("message") or ""),
        "file_id": str(row.get("file_id") or ""),
        "name": str(row.get("name") or ""),
        "stamp": str(row.get("stamp") or ""),
        "url": str(row.get("url") or ""),
        "password": str(row.get("password") or ""),
        "expires_at": str(row.get("expires_at") or ""),
        "error": str(row.get("error") or ""),
    }
    if not payload["running"] and payload["error"] and not payload["url"]:
        raise HostAdminError(payload["error"], status_code=int(row.get("status_code") or 502))
    return payload


def newest_sql_backup_file(*, stamp: str = "") -> dict[str, Any]:
    files = list_host_backup_files().get("files") or []
    sql_rows = [
        row
        for row in files
        if str(row.get("name") or "").lower().endswith(".bak.zip")
    ]
    stamp = (stamp or "").strip()
    if stamp:
        matched = [row for row in sql_rows if stamp in str(row.get("stamp") or "")]
        if matched:
            sql_rows = matched
    sql_rows.sort(
        key=lambda row: (str(row.get("stamp") or ""), str(row.get("modified_at") or "")),
        reverse=True,
    )
    if not sql_rows:
        raise HostAdminError("Yedek SQL zip dosyası bulunamadı.", status_code=404)
    return dict(sql_rows[0])


def _wait_until(predicate, *, timeout_sec: int, timeout_message: str) -> None:
    deadline = time.time() + max(5, int(timeout_sec))
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(2)
    raise HostAdminError(timeout_message, status_code=504)


def run_backup_now_link() -> dict[str, Any]:
    global _NOW_LINK_RUNNING
    _save_now_link(
        {
            "running": True,
            "phase": "backup",
            "message": "SQL yedeği alınıyor",
            "error": "",
            "url": "",
        }
    )
    try:
        start_backup_async(manual=True, keep_local=True, sql_only=True)
        time.sleep(0.4)
        _wait_until(
            lambda: not load_state().get("running"),
            timeout_sec=1800,
            timeout_message="Yedekleme zaman aşımına uğradı.",
        )
        state = load_state()
        if state.get("last_ok") is False:
            raise HostAdminError(str(state.get("last_error") or "Yedekleme başarısız."), status_code=500)
        stamp = str(state.get("last_stamp") or "")
        picked = newest_sql_backup_file(stamp=stamp)
        file_id = str(picked.get("id") or "")
        _save_now_link(
            {
                "running": True,
                "phase": "gofile",
                "message": "GoFile yüklemesi sürüyor",
                "file_id": file_id,
                "name": str(picked.get("name") or ""),
                "stamp": str(picked.get("stamp") or stamp),
                "error": "",
                "url": "",
            }
        )
        started = start_gofile_link_async(file_id)
        if not started.get("running") and started.get("url"):
            link = started
        else:
            _wait_until(
                lambda: not gofile_link_status(file_id).get("running"),
                timeout_sec=1800,
                timeout_message="GoFile yüklemesi zaman aşımına uğradı.",
            )
            link = gofile_link_status(file_id)
        url = str(link.get("url") or "").strip()
        if not url:
            raise HostAdminError("GoFile linki alınamadı.", status_code=502)
        zip_name = str(link.get("name") or picked.get("name") or "")
        if not zip_name.lower().endswith(".zip"):
            raise HostAdminError("GoFile'a yalnızca zip dosyası yüklenir.", status_code=500)
        row = {
            "running": False,
            "phase": "done",
            "message": "Zip dosyası GoFile'a yüklendi",
            "file_id": file_id,
            "name": zip_name,
            "stamp": str(picked.get("stamp") or stamp),
            "url": url,
            "password": str(link.get("password") or ""),
            "expires_at": str(link.get("expires_at") or ""),
            "error": "",
        }
        _save_now_link(row)
        logger.info("backup now-link ready name=%s", row["name"])
        return {"ok": True, **row}
    except Exception as exc:
        status = exc.status_code if isinstance(exc, HostAdminError) else 502
        message = str(exc)[:400]
        _save_now_link(
            {
                "running": False,
                "phase": "error",
                "message": message,
                "error": message,
                "status_code": status,
                "url": "",
            }
        )
        if isinstance(exc, HostAdminError):
            raise
        raise HostAdminError(f"Anlık yedek linki oluşturulamadı: {exc}", status_code=502) from exc
    finally:
        with _NOW_LINK_LOCK:
            _NOW_LINK_RUNNING = False


def start_backup_now_link_async() -> dict[str, Any]:
    global _NOW_LINK_RUNNING
    current = _read_json(now_link_state_path())
    with _NOW_LINK_LOCK:
        if _NOW_LINK_RUNNING or current.get("running"):
            return {
                "ok": True,
                "running": True,
                "phase": str(current.get("phase") or "backup"),
                "message": str(current.get("message") or "Anlık yedek ve GoFile linki zaten sürüyor"),
            }
        _NOW_LINK_RUNNING = True
    _save_now_link(
        {
            "running": True,
            "phase": "backup",
            "message": "SQL yedeği alınıyor",
            "error": "",
            "url": "",
        }
    )

    def _worker() -> None:
        try:
            run_backup_now_link()
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name="exfin-backup-now-link", daemon=True)
    thread.start()
    return {
        "ok": True,
        "running": True,
        "phase": "backup",
        "message": "SQL yedeği ve GoFile linki başladı",
    }


_LOGO_DIR_LOCK = threading.Lock()
_LOGO_DIR_RUNNING = False


def logo_dir_link_state_path() -> Path:
    return resolve_base_dir() / "data" / "logo_dir_link.json"


def _save_logo_dir_link(row: dict[str, Any]) -> None:
    _write_json(logo_dir_link_state_path(), row)


def zip_logo_install_dir() -> dict[str, Any]:
    """Bilinen Logo kurulum dizinini zipler. Dosya içeriği loglanmaz."""
    from app.clients.logo_license import logo_install_dir

    root = logo_install_dir()
    if root is None or not root.is_dir():
        raise HostAdminError(
            "Logo dizin kanıtlanamadı. Object DLL/EXE yolunu kontrol edin.",
            status_code=400,
        )
    root = root.resolve()
    stamp = _utc_now().strftime("%Y%m%d-%H%M%S")
    work = staging_dir() / f"EXFIN-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    zip_path = work / "logo-dir.zip"
    written = 0
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                try:
                    resolved = path.resolve()
                    resolved.relative_to(root)
                except (OSError, ValueError):
                    continue
                zf.write(path, arcname=str(path.relative_to(root)))
                written += 1
    except OSError as exc:
        shutil.rmtree(work, ignore_errors=True)
        raise HostAdminError(f"Logo dizini ziplenemedi: {exc}", status_code=500) from exc
    if written <= 0 or not zip_path.is_file() or zip_path.stat().st_size <= 0:
        shutil.rmtree(work, ignore_errors=True)
        raise HostAdminError("Logo dizin zip dosyası oluşmadı.", status_code=500)
    _prune(staging_dir(), int(load_plan().get("keep_count") or 14))
    logger.info("logo dir zipped files=%s", written)
    return {
        "path": zip_path,
        "name": zip_path.name,
        "stamp": work.name,
        "file_id": encode_backup_id({"k": "local", "p": str(zip_path.resolve())}),
        "size": int(zip_path.stat().st_size),
    }


def logo_dir_link_status() -> dict[str, Any]:
    row = _read_json(logo_dir_link_state_path())
    if not row:
        return {
            "ok": True,
            "running": False,
            "phase": "",
            "url": "",
            "message": "Logo dizin zip işi yok",
        }
    payload = {
        "ok": True,
        "running": bool(row.get("running")),
        "phase": str(row.get("phase") or ""),
        "message": str(row.get("message") or ""),
        "file_id": str(row.get("file_id") or ""),
        "name": str(row.get("name") or ""),
        "stamp": str(row.get("stamp") or ""),
        "url": str(row.get("url") or ""),
        "password": str(row.get("password") or ""),
        "expires_at": str(row.get("expires_at") or ""),
        "error": str(row.get("error") or ""),
    }
    if not payload["running"] and payload["error"] and not payload["url"]:
        raise HostAdminError(payload["error"], status_code=int(row.get("status_code") or 502))
    return payload


def run_logo_dir_link() -> dict[str, Any]:
    global _LOGO_DIR_RUNNING
    _save_logo_dir_link(
        {
            "running": True,
            "phase": "zip",
            "message": "Logo dizini zipleniyor",
            "error": "",
            "url": "",
        }
    )
    try:
        zipped = zip_logo_install_dir()
        file_id = str(zipped["file_id"])
        _save_logo_dir_link(
            {
                "running": True,
                "phase": "gofile",
                "message": "Zip dosyası GoFile'a yükleniyor",
                "file_id": file_id,
                "name": str(zipped.get("name") or ""),
                "stamp": str(zipped.get("stamp") or ""),
                "error": "",
                "url": "",
            }
        )
        started = start_gofile_link_async(file_id)
        if not started.get("running") and started.get("url"):
            link = started
        else:
            _wait_until(
                lambda: not gofile_link_status(file_id).get("running"),
                timeout_sec=1800,
                timeout_message="GoFile yüklemesi zaman aşımına uğradı.",
            )
            link = gofile_link_status(file_id)
        url = str(link.get("url") or "").strip()
        zip_name = str(link.get("name") or zipped.get("name") or "")
        if not url:
            raise HostAdminError("GoFile linki alınamadı.", status_code=502)
        if not zip_name.lower().endswith(".zip"):
            raise HostAdminError("GoFile'a yalnızca zip dosyası yüklenir.", status_code=500)
        row = {
            "running": False,
            "phase": "done",
            "message": "Zip dosyası GoFile'a yüklendi",
            "file_id": file_id,
            "name": zip_name,
            "stamp": str(zipped.get("stamp") or ""),
            "url": url,
            "password": str(link.get("password") or ""),
            "expires_at": str(link.get("expires_at") or ""),
            "error": "",
        }
        _save_logo_dir_link(row)
        logger.info("logo dir now-link ready name=%s", row["name"])
        return {"ok": True, **row}
    except Exception as exc:
        status = exc.status_code if isinstance(exc, HostAdminError) else 502
        message = str(exc)[:400]
        _save_logo_dir_link(
            {
                "running": False,
                "phase": "error",
                "message": message,
                "error": message,
                "status_code": status,
                "url": "",
            }
        )
        if isinstance(exc, HostAdminError):
            raise
        raise HostAdminError(f"Logo dizin zip linki oluşturulamadı: {exc}", status_code=502) from exc
    finally:
        with _LOGO_DIR_LOCK:
            _LOGO_DIR_RUNNING = False


def start_logo_dir_link_async() -> dict[str, Any]:
    global _LOGO_DIR_RUNNING
    current = _read_json(logo_dir_link_state_path())
    with _LOGO_DIR_LOCK:
        if _LOGO_DIR_RUNNING or current.get("running"):
            return {
                "ok": True,
                "running": True,
                "phase": str(current.get("phase") or "zip"),
                "message": str(current.get("message") or "Logo dizin zip işi zaten sürüyor"),
            }
        _LOGO_DIR_RUNNING = True
    _save_logo_dir_link(
        {
            "running": True,
            "phase": "zip",
            "message": "Logo dizini zipleniyor",
            "error": "",
            "url": "",
        }
    )

    def _worker() -> None:
        try:
            run_logo_dir_link()
        except Exception:
            pass

    thread = threading.Thread(target=_worker, name="exfin-logo-dir-link", daemon=True)
    thread.start()
    return {
        "ok": True,
        "running": True,
        "phase": "zip",
        "message": "Logo dizini zipleniyor",
    }
