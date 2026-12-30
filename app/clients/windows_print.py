"""Serveria sanal yazıcılar: A4 ve etiket kuyruğu, kullanıcı bazlı PDF işleri.

Uzak oturumdaki programlar bu kuyrukları normal yazıcı gibi görür.
Servis işi PDF olarak alır, Windows kullanıcısına kilitler; Serveria
istemcisi işi çekip yerelde seçilen yazıcıya basar.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from app.clients.windows_host import (
    HostAdminError,
    _run,
    account_key,
    is_windows,
    normalize_username,
)
from app.config import resolve_base_dir

logger = logging.getLogger(__name__)

PRINTER_A4 = "Serveria A4"
PRINTER_LABEL = "Serveria Etiket"
KIND_A4 = "a4"
KIND_LABEL = "label"
_KIND_BY_PRINTER = {
    PRINTER_A4.lower(): KIND_A4,
    PRINTER_LABEL.lower(): KIND_LABEL,
}
_DROP_BY_KIND = {
    KIND_A4: "a4.pdf",
    KIND_LABEL: "label.pdf",
}
_JOB_ID_RE = re.compile(r"^[a-f0-9]{16,32}$")
_PDF_MAGIC = b"%PDF"

_LOCK = threading.Lock()
_WATCH_STOP = threading.Event()
_WATCH_THREAD: Optional[threading.Thread] = None
_SEEN_JOBS: set[str] = set()
_LAST_SPOOL: dict[str, tuple[float, dict[str, str]]] = {}


def print_root() -> Path:
    path = resolve_base_dir() / "data" / "print"
    path.mkdir(parents=True, exist_ok=True)
    return path


def drop_dir() -> Path:
    path = print_root() / "drop"
    path.mkdir(parents=True, exist_ok=True)
    return path


def queue_dir() -> Path:
    path = print_root() / "queue"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _index_path() -> Path:
    return print_root() / "jobs.json"


def _load_index() -> list[dict[str, Any]]:
    path = _index_path()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [row for row in raw if isinstance(row, dict)]


def _save_index(rows: list[dict[str, Any]]) -> None:
    _index_path().write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


def _job_file(job_id: str) -> Path:
    return queue_dir() / f"{job_id}.pdf"


def _public_job(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "username": row.get("username"),
        "kind": row.get("kind"),
        "printer": row.get("printer"),
        "document": row.get("document"),
        "status": row.get("status"),
        "created_at": row.get("created_at"),
        "size": row.get("size"),
    }


def _require_windows() -> None:
    if not is_windows():
        raise HostAdminError("Sanal yazıcı yalnızca Windows sunucuda kurulur.", status_code=501)


def _ps(script: str, timeout: float = 40) -> str:
    completed = _run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        timeout=timeout,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip() or "PowerShell hata"
        raise HostAdminError(f"Yazıcı işlemi başarısız: {detail[:400]}", status_code=500)
    return completed.stdout or ""


def _printer_status_windows() -> list[dict[str, Any]]:
    script = r"""
$names = @('Serveria A4','Serveria Etiket')
$rows = @()
foreach ($name in $names) {
  $p = Get-Printer -Name $name -ErrorAction SilentlyContinue
  $rows += [pscustomobject]@{
    name = $name
    installed = [bool]$p
    port = if ($p) { [string]$p.PortName } else { '' }
    driver = if ($p) { [string]$p.DriverName } else { '' }
    status = if ($p) { [string]$p.PrinterStatus } else { 'missing' }
  }
}
$rows | ConvertTo-Json -Compress
"""
    raw = _ps(script).strip()
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    return []


def ensure_printers() -> dict[str, Any]:
    _require_windows()
    drop = str(drop_dir()).replace("'", "''")
    script = rf"""
$ErrorActionPreference = 'Stop'
$drop = '{drop}'
New-Item -ItemType Directory -Force -Path $drop | Out-Null
Start-Service -Name Spooler -ErrorAction SilentlyContinue
$driver = 'Microsoft Print To PDF'
if (-not (Get-PrinterDriver -Name $driver -ErrorAction SilentlyContinue)) {{
  Add-PrinterDriver -Name $driver
}}
function Ensure-Queue([string]$name, [string]$file) {{
  if (-not (Get-PrinterPort -Name $file -ErrorAction SilentlyContinue)) {{
    Add-PrinterPort -Name $file
  }}
  $printer = Get-Printer -Name $name -ErrorAction SilentlyContinue
  if (-not $printer) {{
    Add-Printer -Name $name -DriverName $driver -PortName $file
  }} elseif ($printer.PortName -ne $file) {{
    Set-Printer -Name $name -PortName $file
  }}
  Set-Printer -Name $name -Shared $true -ShareName $name -Comment 'Serveria sanal yazıcı' -ErrorAction SilentlyContinue
}}
Ensure-Queue 'Serveria A4' (Join-Path $drop 'a4.pdf')
Ensure-Queue 'Serveria Etiket' (Join-Path $drop 'label.pdf')
"""
    _ps(script, timeout=60)
    return print_status()


def print_status() -> dict[str, Any]:
    printers = []
    if is_windows():
        try:
            printers = _printer_status_windows()
        except HostAdminError as exc:
            return {
                "ok": False,
                "windows": True,
                "error": str(exc),
                "printers": [
                    {"name": PRINTER_A4, "kind": KIND_A4, "installed": False},
                    {"name": PRINTER_LABEL, "kind": KIND_LABEL, "installed": False},
                ],
            }
    else:
        printers = [
            {"name": PRINTER_A4, "kind": KIND_A4, "installed": False, "status": "unsupported"},
            {"name": PRINTER_LABEL, "kind": KIND_LABEL, "installed": False, "status": "unsupported"},
        ]
    for row in printers:
        name = str(row.get("name") or "")
        row["kind"] = _KIND_BY_PRINTER.get(name.lower(), KIND_A4)
    pending = [row for row in _load_index() if row.get("status") == "pending"]
    return {
        "ok": True,
        "windows": is_windows(),
        "printers": printers,
        "pending": len(pending),
    }


def enqueue_pdf(
    *,
    username: str,
    kind: str,
    pdf: bytes,
    document: str = "",
    printer: str = "",
) -> dict[str, Any]:
    try:
        user = account_key(normalize_username(username))
    except HostAdminError:
        user = "unknown"
    kind_norm = KIND_LABEL if str(kind).strip().lower() == KIND_LABEL else KIND_A4
    if not pdf.startswith(_PDF_MAGIC):
        raise HostAdminError("Yazdırma işi PDF değil.", status_code=400)
    job_id = uuid.uuid4().hex[:16]
    path = _job_file(job_id)
    path.write_bytes(pdf)
    row = {
        "id": job_id,
        "username": user,
        "kind": kind_norm,
        "printer": printer or (PRINTER_LABEL if kind_norm == KIND_LABEL else PRINTER_A4),
        "document": (document or "Yazdırma").strip()[:180],
        "status": "pending",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "size": len(pdf),
    }
    with _LOCK:
        rows = _load_index()
        rows.append(row)
        _save_index(rows)
    logger.info("print job queued id=%s user=%s kind=%s size=%s", job_id, user, kind_norm, len(pdf))
    return _public_job(row)


def list_jobs(*, username: str = "", status: str = "pending") -> dict[str, Any]:
    user = account_key(username) if username.strip() else ""
    wanted = (status or "pending").strip().lower()
    rows = []
    with _LOCK:
        for row in _load_index():
            if wanted and wanted != "all" and str(row.get("status") or "") != wanted:
                continue
            if user and account_key(str(row.get("username") or "")) != user:
                continue
            rows.append(_public_job(row))
    rows.sort(key=lambda item: str(item.get("created_at") or ""))
    return {"ok": True, "count": len(rows), "jobs": rows}


def job_pdf_path(job_id: str, *, username: str = "") -> Path:
    if not _JOB_ID_RE.match(job_id or ""):
        raise HostAdminError("Yazdırma işi bulunamadı.", status_code=404)
    user = account_key(username) if username.strip() else ""
    with _LOCK:
        for row in _load_index():
            if str(row.get("id") or "") != job_id:
                continue
            if user and account_key(str(row.get("username") or "")) != user:
                raise HostAdminError("Bu yazdırma işi başka kullanıcıya ait.", status_code=403)
            path = _job_file(job_id)
            if not path.is_file():
                raise HostAdminError("Yazdırma dosyası yok.", status_code=404)
            return path
    raise HostAdminError("Yazdırma işi bulunamadı.", status_code=404)


def ack_job(job_id: str, *, username: str = "") -> dict[str, Any]:
    if not _JOB_ID_RE.match(job_id or ""):
        raise HostAdminError("Yazdırma işi bulunamadı.", status_code=404)
    user = account_key(username) if username.strip() else ""
    with _LOCK:
        rows = _load_index()
        found = None
        kept = []
        for row in rows:
            if str(row.get("id") or "") != job_id:
                kept.append(row)
                continue
            if user and account_key(str(row.get("username") or "")) != user:
                raise HostAdminError("Bu yazdırma işi başka kullanıcıya ait.", status_code=403)
            found = row
        if found is None:
            raise HostAdminError("Yazdırma işi bulunamadı.", status_code=404)
        _save_index(kept)
    path = _job_file(job_id)
    if path.is_file():
        path.unlink()
    found["status"] = "printed"
    return {"ok": True, "job": _public_job(found)}


def _stable_pdf(path: Path) -> Optional[bytes]:
    if not path.is_file():
        return None
    try:
        size1 = path.stat().st_size
        if size1 < 8:
            return None
        time.sleep(0.35)
        size2 = path.stat().st_size
        if size1 != size2:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if not data.startswith(_PDF_MAGIC):
        return None
    return data


def _latest_spool_job(printer: str) -> dict[str, str]:
    if not is_windows():
        return {}
    safe = printer.replace("'", "''")
    script = rf"""
$jobs = @(Get-PrintJob -PrinterName '{safe}' -ErrorAction SilentlyContinue | Sort-Object Id -Descending)
if ($jobs.Count -eq 0) {{ '{{}}' ; return }}
$j = $jobs[0]
[pscustomobject]@{{
  id = [string]$j.Id
  user = [string]$j.UserName
  document = [string]$j.DocumentName
}} | ConvertTo-Json -Compress
"""
    data: dict[str, str] = {}
    try:
        raw = _ps(script, timeout=15).strip()
        parsed = json.loads(raw) if raw else {}
        if isinstance(parsed, dict):
            data = {str(k): str(v) for k, v in parsed.items() if v is not None}
    except Exception:
        data = {}
    now = time.time()
    if data.get("user") or data.get("id"):
        _LAST_SPOOL[printer] = (now, data)
        return data
    cached = _LAST_SPOOL.get(printer)
    if cached and now - cached[0] <= 20:
        return dict(cached[1])
    return {}


def remember_spool_jobs() -> None:
    if not is_windows():
        return
    for printer in (PRINTER_A4, PRINTER_LABEL):
        _latest_spool_job(printer)


def _clear_drop(path: Path) -> None:
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


def collect_drop_jobs() -> int:
    taken = 0
    remember_spool_jobs()
    for kind, filename in _DROP_BY_KIND.items():
        path = drop_dir() / filename
        pdf = _stable_pdf(path)
        if pdf is None:
            continue
        printer = PRINTER_LABEL if kind == KIND_LABEL else PRINTER_A4
        meta = _latest_spool_job(printer)
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            stamp = 0
        spool_key = f"{printer}:{meta.get('id') or ''}:{stamp}"
        if spool_key in _SEEN_JOBS:
            _clear_drop(path)
            continue
        user = str(meta.get("user") or "").strip() or "unknown"
        try:
            enqueue_pdf(
                username=user,
                kind=kind,
                pdf=pdf,
                document=str(meta.get("document") or path.name),
                printer=printer,
            )
            taken += 1
            _SEEN_JOBS.add(spool_key)
        except HostAdminError as exc:
            logger.warning("print drop skipped kind=%s err=%s", kind, exc)
        _clear_drop(path)
        if is_windows() and meta.get("id"):
            try:
                job_id = str(meta["id"]).replace("'", "")
                safe = printer.replace("'", "''")
                _ps(
                    f"Remove-PrintJob -PrinterName '{safe}' -ID {int(job_id)} -ErrorAction SilentlyContinue",
                    timeout=10,
                )
            except Exception:
                pass
    if len(_SEEN_JOBS) > 400:
        _SEEN_JOBS.clear()
    return taken


def _watch_loop() -> None:
    try:
        if is_windows():
            ensure_printers()
    except Exception as exc:
        logger.warning("print printers ensure failed: %s", exc)
    while not _WATCH_STOP.wait(1.0):
        try:
            collect_drop_jobs()
        except Exception as exc:
            logger.warning("print watch tick failed: %s", exc)


def start_print_watcher() -> None:
    global _WATCH_THREAD
    if _WATCH_THREAD and _WATCH_THREAD.is_alive():
        return
    _WATCH_STOP.clear()
    _WATCH_THREAD = threading.Thread(target=_watch_loop, name="exfin-print-watch", daemon=True)
    _WATCH_THREAD.start()
    logger.info("print watcher started")


def stop_print_watcher() -> None:
    _WATCH_STOP.set()
