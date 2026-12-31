"""Logo SYS lisans yenileme: kayıtlı yönetici hesabı, SYS yolu, masaüstü işi.

Şifre loglanmaz ve API yanıtına yazılmaz. GUI işi etkileşimli Windows
oturumunda çalışır; LocalSystem servis oturumu SYS penceresine tıklayamaz.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from app.clients.windows_host import (
    HostAdminError,
    is_windows,
    list_sessions,
    list_windows_services,
    restart_windows_service,
)
from app.config import get_settings, resolve_base_dir
from app.security.crypto import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_RUNNING = False
_ACL_DONE: set[str] = set()

_SYS_PREFERRED = (
    "TigerWingsSys.exe",
    "TigerWingsEntSys.exe",
    "Tiger3EntSys.exe",
    "Tiger3sys.exe",
    "TigerPlusSys.exe",
    "GoWingsSys.exe",
    "Go3sys.exe",
    "GoPlusSys.exe",
    "Start3Sys.exe",
    "StartSys.exe",
)
_SYS_SKIP = {
    "lobjects.exe",
    "lobjectsexe",
}

_SERVICE_MARKERS = (
    "logo",
    "lbs",
    "tigerwings",
    "tiger wings",
    "gowings",
    "go wings",
    "license manager",
    "lisans",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _key() -> str:
    settings = get_settings()
    return (
        settings.credentials_encryption_key
        or settings.jwt_secret
        or "exfin-dev-credentials-key"
    )


def secrets_path() -> Path:
    return resolve_base_dir() / "data" / "logo_sys_admin.json"


def state_path() -> Path:
    return resolve_base_dir() / "data" / "logo_license_state.json"


def work_dir() -> Path:
    override = (os.environ.get("EXFIN_LICENSE_WORK_DIR") or "").strip()
    if override:
        root = Path(override)
    elif is_windows():
        root = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData") / "ExfinApi" / "license"
    else:
        root = resolve_base_dir() / "data"
    root.mkdir(parents=True, exist_ok=True)
    _grant_users_modify(root)
    return root


def job_path() -> Path:
    return work_dir() / "logo_license_job.json"


def result_path() -> Path:
    return work_dir() / "logo_license_result.json"


def fallback_result_path() -> Path:
    return Path(os.environ.get("TEMP") or os.environ.get("TMP") or "/tmp") / "exfin_license_result.json"


def _grant_users_modify(path: Path) -> None:
    if not is_windows():
        return
    key = str(path)
    if key in _ACL_DONE:
        return
    try:
        subprocess.run(
            ["icacls", str(path), "/grant", "*S-1-5-32-545:(OI)(CI)M"],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=0x08000000,
        )
        _ACL_DONE.add(key)
    except Exception as exc:
        logger.debug("license work dir acl skipped: %s", type(exc).__name__)


def script_path() -> Path:
    installed = resolve_base_dir() / "scripts" / "logo_sys_license_renew.ps1"
    if installed.is_file():
        return installed
    source = Path(__file__).resolve().parents[2] / "scripts" / "logo_sys_license_renew.ps1"
    return source


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("logo license json unreadable path=%s err=%s", path.name, type(exc).__name__)
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _write_result(payload: dict[str, Any]) -> None:
    try:
        _write_json(result_path(), payload)
        return
    except OSError as exc:
        logger.warning("license result write failed: %s", type(exc).__name__)
    try:
        _write_json(fallback_result_path(), payload)
    except OSError as exc:
        logger.warning("license fallback result write failed: %s", type(exc).__name__)


def _read_result() -> dict[str, Any]:
    result = _read_json(result_path())
    if result:
        return result
    return _read_json(fallback_result_path())


def _write_progress(message: str) -> None:
    _write_result(
        {
            "ok": False,
            "status": "running",
            "message": message,
        }
    )


def load_state() -> dict[str, Any]:
    state = _read_json(state_path())
    state.setdefault("running", False)
    state.setdefault("status", "idle")
    return state


def save_state(state: dict[str, Any]) -> None:
    _write_json(state_path(), state)


def _encrypt_secrets_file(raw: dict[str, Any]) -> dict[str, Any]:
    username = str(raw.get("username") or "").strip()
    password = str(raw.get("password") or "")
    encrypted = str(raw.get("password_encrypted") or "")
    if password:
        encrypted = encrypt_secret(password, _key())
    stored = {
        "username": username,
        "password_encrypted": encrypted,
        "updated_at": str(raw.get("updated_at") or _utc_now()),
    }
    _write_json(secrets_path(), stored)
    return stored


def save_sys_admin(username: str, password: Optional[str] = None) -> dict[str, Any]:
    user = (username or "").strip()
    if not user:
        raise HostAdminError("SYS yönetici kullanıcı adı gerekli.", status_code=400)
    current = _read_json(secrets_path())
    payload = {
        "username": user,
        "password_encrypted": str(current.get("password_encrypted") or ""),
        "updated_at": _utc_now(),
    }
    if password:
        payload["password"] = password
    stored = _encrypt_secrets_file(payload)
    logger.info("logo sys admin saved username=%s has_password=%s", user, bool(stored.get("password_encrypted")))
    return public_credentials()


def _decrypt_password(raw: dict[str, Any]) -> str:
    encrypted = str(raw.get("password_encrypted") or "")
    if encrypted:
        try:
            return decrypt_secret(encrypted, _key())
        except Exception:
            logger.warning("logo sys admin decrypt failed")
            return ""
    return str(raw.get("password") or "")


def _fallback_logo_account() -> tuple[str, str]:
    settings = get_settings()
    user = (getattr(settings, "logo_object_username", "") or "").strip()
    password = getattr(settings, "logo_object_password", "") or ""
    if user and password:
        return user, password
    try:
        from app.clients.connections import ConnectionStore

        store = ConnectionStore()
        rows = store._read_local()
        default = next((r for r in rows if r.get("is_default")), rows[0] if rows else None)
        if default:
            user = str(default.get("logo_username") or default.get("username") or "").strip()
            password = store._dec(
                default.get("logo_password_encrypted")
                or default.get("password_encrypted")
                or default.get("logo_password")
            )
            if user and password:
                return user, password
    except Exception as exc:
        logger.debug("logo account fallback skipped: %s", type(exc).__name__)
    return "", ""


def load_sys_credentials() -> tuple[str, str, str]:
    raw = _read_json(secrets_path())
    if raw.get("password") and not raw.get("password_encrypted"):
        raw = _encrypt_secrets_file(raw)
    user = str(raw.get("username") or "").strip()
    password = _decrypt_password(raw)
    source = "sys_admin"
    if not user or not password:
        fb_user, fb_pass = _fallback_logo_account()
        if fb_user and fb_pass:
            return fb_user, fb_pass, "logo_account"
    return user, password, source


def public_credentials() -> dict[str, Any]:
    user, password, source = load_sys_credentials()
    raw = _read_json(secrets_path())
    return {
        "username": str(raw.get("username") or user or ""),
        "has_password": bool(password),
        "source": source if user and password else "missing",
        "updated_at": raw.get("updated_at"),
    }


def logo_install_dir() -> Optional[Path]:
    settings = get_settings()
    for raw in (
        getattr(settings, "logo_object_dll_path", "") or "",
        getattr(settings, "logo_object_exe_path", "") or "",
    ):
        text = str(raw).strip().strip('"')
        if not text:
            continue
        path = Path(text)
        folder = path.parent if path.suffix else path
        if folder.is_dir():
            return folder
    return None


def find_sys_exe(folder: Optional[Path] = None) -> Optional[Path]:
    root = folder or logo_install_dir()
    if root is None or not root.is_dir():
        return None
    names = {p.name.lower(): p for p in root.iterdir() if p.is_file()}
    for preferred in _SYS_PREFERRED:
        hit = names.get(preferred.lower())
        if hit is not None:
            return hit
    candidates = []
    for path in root.glob("*.exe"):
        low = path.name.lower()
        if low in _SYS_SKIP:
            continue
        if low.endswith("sys.exe"):
            candidates.append(path)
    candidates.sort(key=lambda p: p.name.lower())
    return candidates[0] if candidates else None


def is_license_related_service(name: str, display_name: str = "") -> bool:
    blob = f"{name} {display_name}".lower()
    if "exfin" in blob:
        return False
    return any(marker in blob for marker in _SERVICE_MARKERS)


def license_service_candidates() -> list[dict[str, Any]]:
    if not is_windows():
        return []
    try:
        rows = list_windows_services().get("services") or []
    except HostAdminError:
        return []
    out = []
    for row in rows:
        name = str(row.get("name") or "")
        display = str(row.get("display_name") or "")
        if is_license_related_service(name, display):
            out.append(
                {
                    "name": name,
                    "display_name": display,
                    "status": row.get("status"),
                }
            )
    return out


def interactive_session() -> Optional[dict[str, Any]]:
    if not is_windows():
        return None
    try:
        sessions = list_sessions().get("sessions") or []
    except HostAdminError:
        return None
    active = [
        row
        for row in sessions
        if int(row.get("session_id") or 0) > 0
        and str(row.get("username") or "").strip()
        and str(row.get("state") or "") == "Active"
    ]
    if active:
        return active[0]
    connected = [
        row
        for row in sessions
        if int(row.get("session_id") or 0) > 0 and str(row.get("username") or "").strip()
    ]
    return connected[0] if connected else None


def overview() -> dict[str, Any]:
    folder = logo_install_dir()
    sys_exe = find_sys_exe(folder)
    creds = public_credentials()
    session = interactive_session() if is_windows() else None
    session_active = bool(session and str(session.get("state") or "") == "Active")
    state = load_state()
    ready = bool(sys_exe and creds.get("has_password") and (session_active or not is_windows()))
    if is_windows() and not session_active:
        ready = False
    return {
        "ok": True,
        "windows": is_windows(),
        "ready": ready,
        "logo_dir": str(folder) if folder else "",
        "sys_exe": str(sys_exe) if sys_exe else "",
        "credentials": creds,
        "interactive_session": (
            {
                "session_id": session.get("session_id"),
                "username": session.get("username"),
                "state": session.get("state"),
            }
            if session
            else None
        ),
        "job": {
            "running": bool(state.get("running")),
            "status": state.get("status") or "idle",
            "message": state.get("message") or "",
            "started_at": state.get("started_at"),
            "finished_at": state.get("finished_at"),
            "ask_restart_services": bool(state.get("ask_restart_services")),
            "restart_candidates": state.get("restart_candidates") or [],
            "detail": state.get("detail") or "",
        },
    }


def _current_session_id() -> int:
    if not is_windows():
        return 0
    import ctypes
    from ctypes import wintypes

    sid = wintypes.DWORD(0)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
        return 0
    return int(sid.value)


def _worker_command(job_file: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--license-renew-worker", "--job", str(job_file)]
    run_py = resolve_base_dir() / "run.py"
    return [sys.executable, str(run_py), "--license-renew-worker", "--job", str(job_file)]


def _spawn_in_session(session_id: int, command: list[str]) -> None:
    import ctypes
    from ctypes import wintypes

    wtsapi = ctypes.WinDLL("wtsapi32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    userenv = ctypes.WinDLL("userenv", use_last_error=True)

    token = wintypes.HANDLE()
    wtsapi.WTSQueryUserToken.argtypes = [wintypes.ULONG, ctypes.POINTER(wintypes.HANDLE)]
    wtsapi.WTSQueryUserToken.restype = wintypes.BOOL
    if not wtsapi.WTSQueryUserToken(int(session_id), ctypes.byref(token)):
        raise HostAdminError(
            "Etkileşimli oturum jetonu alınamadı. Sunucuda açık bir Windows oturumu gerekli.",
            status_code=409,
        )

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("lpReserved", wintypes.LPWSTR),
            ("lpDesktop", wintypes.LPWSTR),
            ("lpTitle", wintypes.LPWSTR),
            ("dwX", wintypes.DWORD),
            ("dwY", wintypes.DWORD),
            ("dwXSize", wintypes.DWORD),
            ("dwYSize", wintypes.DWORD),
            ("dwXCountChars", wintypes.DWORD),
            ("dwYCountChars", wintypes.DWORD),
            ("dwFillAttribute", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("wShowWindow", wintypes.WORD),
            ("cbReserved2", wintypes.WORD),
            ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
            ("hStdInput", wintypes.HANDLE),
            ("hStdOutput", wintypes.HANDLE),
            ("hStdError", wintypes.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", wintypes.HANDLE),
            ("hThread", wintypes.HANDLE),
            ("dwProcessId", wintypes.DWORD),
            ("dwThreadId", wintypes.DWORD),
        ]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    dup = wintypes.HANDLE()
    TOKEN_ALL_ACCESS = 0xF01FF
    SecurityImpersonation = 2
    TokenPrimary = 1
    advapi.DuplicateTokenEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(SECURITY_ATTRIBUTES),
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi.DuplicateTokenEx.restype = wintypes.BOOL
    try:
        if not advapi.DuplicateTokenEx(
            token,
            TOKEN_ALL_ACCESS,
            None,
            SecurityImpersonation,
            TokenPrimary,
            ctypes.byref(dup),
        ):
            raise HostAdminError("Oturum jetonu kopyalanamadı.", status_code=500)

        env = ctypes.c_void_p()
        userenv.CreateEnvironmentBlock.argtypes = [
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.BOOL,
        ]
        userenv.CreateEnvironmentBlock.restype = wintypes.BOOL
        created_env = bool(userenv.CreateEnvironmentBlock(ctypes.byref(env), dup, False))

        si = STARTUPINFO()
        si.cb = ctypes.sizeof(STARTUPINFO)
        si.lpDesktop = "winsta0\\default"
        pi = PROCESS_INFORMATION()
        cmdline = subprocess.list2cmdline(command)
        CREATE_UNICODE_ENVIRONMENT = 0x00000400
        CREATE_NEW_CONSOLE = 0x00000010
        advapi.CreateProcessAsUserW.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCWSTR,
            wintypes.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.BOOL,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.LPCWSTR,
            ctypes.POINTER(STARTUPINFO),
            ctypes.POINTER(PROCESS_INFORMATION),
        ]
        advapi.CreateProcessAsUserW.restype = wintypes.BOOL
        buf = ctypes.create_unicode_buffer(cmdline)
        ok = advapi.CreateProcessAsUserW(
            dup,
            None,
            buf,
            None,
            None,
            False,
            CREATE_UNICODE_ENVIRONMENT | CREATE_NEW_CONSOLE,
            env if created_env else None,
            str(resolve_base_dir()),
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if created_env and env:
            userenv.DestroyEnvironmentBlock(env)
        if not ok:
            raise HostAdminError(
                f"Lisans yenileme yardımcısı oturumda başlatılamadı (Win32 {ctypes.GetLastError()}).",
                status_code=500,
            )
        kernel32.CloseHandle(pi.hThread)
        kernel32.CloseHandle(pi.hProcess)
    finally:
        kernel32.CloseHandle(token)
        if dup:
            kernel32.CloseHandle(dup)


def _run_powershell(job_file: Path) -> dict[str, Any]:
    script = script_path()
    if not script.is_file():
        raise HostAdminError("Lisans yenileme betiği bulunamadı.", status_code=500)
    cmd = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-JobPath",
        str(job_file),
    ]
    completed = subprocess.run(
        cmd,
        cwd=str(resolve_base_dir()),
        capture_output=True,
        text=True,
        timeout=180,
        creationflags=0x08000000 if is_windows() else 0,
    )
    result = _read_result()
    if result and result.get("status") in ("success", "failed"):
        return result
    err = (completed.stderr or completed.stdout or "").strip()
    return {
        "ok": False,
        "status": "failed",
        "message": "Lisans yenileme sonucu alınamadı.",
        "detail": err[:240],
    }


def _run_ui(job: dict[str, Any]) -> Optional[dict[str, Any]]:
    try:
        from app.clients.logo_license_ui import run_sys_renew, ui_available
    except Exception as exc:
        logger.info("sys ui module unavailable: %s", type(exc).__name__)
        return None
    if not ui_available():
        return None
    _write_progress("SYS masaüstü otomasyonu başladı.")
    return run_sys_renew(job, progress=_write_progress)


def run_worker(job_file: str) -> int:
    path = Path(job_file)
    job = _read_json(path)
    result: dict[str, Any]
    ui_result = None
    try:
        ui_result = _run_ui(job)
    except Exception as exc:
        logger.warning("sys ui renew crashed: %s", type(exc).__name__)
        ui_result = None
    if ui_result is not None:
        result = ui_result
    else:
        try:
            result = _run_powershell(path)
        except Exception as exc:
            result = {
                "ok": False,
                "status": "failed",
                "message": "Lisans yenileme yardımcısı çalışamadı.",
                "detail": type(exc).__name__,
            }
    result["finished_at"] = _utc_now()
    result.pop("password", None)
    _write_result(result)
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass
    return 0 if result.get("ok") else 1


def _finish_job(result: dict[str, Any]) -> None:
    global _RUNNING
    candidates = license_service_candidates() if result.get("ok") else []
    state = load_state()
    state.update(
        {
            "running": False,
            "status": "success" if result.get("ok") else "failed",
            "message": str(result.get("message") or ""),
            "detail": str(result.get("detail") or ""),
            "finished_at": result.get("finished_at") or _utc_now(),
            "ask_restart_services": bool(result.get("ok")),
            "restart_candidates": candidates,
        }
    )
    save_state(state)
    try:
        if job_path().is_file():
            job_path().unlink()
    except OSError:
        pass
    with _LOCK:
        _RUNNING = False
    logger.info(
        "logo license renew finished ok=%s ask_restart=%s",
        bool(result.get("ok")),
        bool(result.get("ok")),
    )


def _watch_result(timeout_sec: int = 210) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        result = _read_result()
        if result.get("status") == "running" and result.get("message"):
            state = load_state()
            if state.get("running"):
                state["message"] = str(result.get("message") or state.get("message") or "")
                save_state(state)
        if result.get("status") in ("success", "failed") and result.get("finished_at"):
            _finish_job(result)
            return
        time.sleep(1.0)
    _finish_job(
        {
            "ok": False,
            "status": "failed",
            "message": "Lisans yenileme zaman aşımına uğradı.",
            "finished_at": _utc_now(),
        }
    )


def start_renew() -> dict[str, Any]:
    global _RUNNING
    if not is_windows():
        raise HostAdminError(
            "Lisans yenileme yalnızca Windows API sunucusunda çalışır.",
            status_code=501,
        )
    with _LOCK:
        if _RUNNING or load_state().get("running"):
            raise HostAdminError("Lisans yenileme zaten çalışıyor.", status_code=409)
        _RUNNING = True

    try:
        folder = logo_install_dir()
        sys_exe = find_sys_exe(folder)
        if sys_exe is None:
            raise HostAdminError(
                "SYS dosyası bulunamadı. Object sekmesindeki DLL/EXE yolunu kontrol edin.",
                status_code=400,
            )
        user, password, source = load_sys_credentials()
        if not user or not password:
            raise HostAdminError(
                "SYS yönetici kullanıcı/şifre kayıtlı değil. WinForms kurulumunda girin.",
                status_code=400,
            )
        session = interactive_session()
        current = _current_session_id()
        session_active = bool(session and str(session.get("state") or "") == "Active")
        if current == 0 and not session_active:
            state_label = str((session or {}).get("state") or "yok")
            raise HostAdminError(
                "Lisans yenileme için Windows masaüstü oturumu Active olmalı. "
                f"Şu anki oturum: {state_label}. RDP ile bağlanıp tekrar deneyin.",
                status_code=409,
            )

        for stale in (result_path(), fallback_result_path()):
            try:
                if stale.is_file():
                    stale.unlink()
            except OSError:
                pass
        job = {
            "sys_exe": str(sys_exe),
            "username": user,
            "password": password,
            "result_path": str(result_path()),
            "timeout_sec": 160,
            "source": source,
        }
        _write_json(job_path(), job)
        state = {
            "running": True,
            "status": "running",
            "message": "Lisans yenileme başlatıldı.",
            "started_at": _utc_now(),
            "finished_at": None,
            "ask_restart_services": False,
            "restart_candidates": [],
            "sys_exe": str(sys_exe),
            "credential_source": source,
        }
        save_state(state)

        command = _worker_command(job_path())
        if current == 0:
            assert session is not None
            _spawn_in_session(int(session["session_id"]), command)
        else:
            subprocess.Popen(
                command,
                cwd=str(resolve_base_dir()),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        threading.Thread(target=_watch_result, daemon=True).start()
        logger.info("logo license renew started source=%s session=%s", source, current)
        return overview()
    except Exception:
        with _LOCK:
            _RUNNING = False
        try:
            if job_path().is_file():
                job_path().unlink()
        except OSError:
            pass
        state = load_state()
        state["running"] = False
        if state.get("status") == "running":
            state["status"] = "failed"
        save_state(state)
        raise


def restart_license_services() -> dict[str, Any]:
    if not is_windows():
        raise HostAdminError(
            "Servis yeniden başlatma yalnızca Windows API sunucusunda çalışır.",
            status_code=501,
        )
    candidates = license_service_candidates()
    if not candidates:
        raise HostAdminError("Yeniden başlatılacak lisans/ürün servisi bulunamadı.", status_code=404)
    restarted = []
    errors = []
    for row in candidates:
        name = str(row.get("name") or "")
        try:
            restart_windows_service(name, confirm_critical=False)
            restarted.append(name)
        except HostAdminError as exc:
            errors.append({"name": name, "error": str(exc)})
    state = load_state()
    state["ask_restart_services"] = False
    state["services_restarted_at"] = _utc_now()
    state["services_restarted"] = restarted
    save_state(state)
    logger.info("logo license services restarted count=%s errors=%s", len(restarted), len(errors))
    return {
        "ok": not errors,
        "restarted": restarted,
        "errors": errors,
        "message": (
            "Lisans/ürün servisleri yeniden başlatıldı."
            if not errors
            else "Bazı servisler yeniden başlatılamadı."
        ),
    }
