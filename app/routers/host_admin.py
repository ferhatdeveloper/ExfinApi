"""Windows host yönetimi — yalnızca admin JWT / API_KEY.

Oturum listesi, bağlantı kesme, oturum kapatma, yeniden başlatma,
yerel şifre, kurulu programlar, performans, Windows servisleri,
Update, olay günlüğü, Defender, yedek ve ağ envanteri,
kullanıcı taşıma dışa aktarma ve eksik hesap oluşturma.
Yıkıcı işlemler confirm=true ister. Parola loglanmaz.
"""

from __future__ import annotations

import logging
import os
import platform
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.config import get_settings

from app.clients.rdp_sessions import create_session
from app.clients.windows_host import (
    HostAdminError,
    disconnect_session,
    is_api_self_service,
    is_blocked_account,
    is_critical_os_service,
    is_windows,
    list_installed_programs,
    list_local_users,
    list_sessions,
    list_windows_services,
    logoff_session,
    normalize_username,
    performance_snapshot,
    restart_server,
    restart_windows_service,
    schedule_api_self_service_action,
    set_local_password,
    start_windows_service,
    status as host_status,
    stop_windows_service,
)
from app.clients.windows_user_migrate import (
    create_local_user,
    export_migration_users,
    local_username,
    skip_reason_for,
    validate_migration_password,
)
from app.clients.windows_terminal_codes import refuse_terminal_copy, terminal_copy_status
from app.clients.windows_app_scan import list_remoteapp_candidates
from app.clients.windows_icon import host_icon_png
from app.clients.windows_remoteapp import (
    list_remote_apps,
    publish_remote_app,
    rdp_status,
    unpublish_remote_app,
)
from app.clients.windows_remoteapp_browse import list_remoteapp_browse
from app.clients.windows_print import (
    ack_job as ack_print_job,
    ensure_printers,
    job_pdf_path,
    list_jobs as list_print_jobs,
    print_status,
)
from app.clients.windows_user_files import (
    list_user_files,
    read_user_file,
    require_published_remote_apps,
)
from app.clients.host_backup import (
    backup_overview,
    list_host_backup_files,
    load_plan,
    load_state,
    resolve_backup_download,
    save_plan,
    send_backup_mail,
    send_backup_share_mail,
    start_backup_async,
    start_gofile_link_async,
    gofile_link_status,
    start_backup_now_link_async,
    backup_now_link_status,
    start_logo_dir_link_async,
    logo_dir_link_status,
)
from app.clients.gofile import gofile_status, save_token
from app.clients.logo_license import (
    overview as logo_license_overview,
    restart_license_services,
    save_sys_admin,
    start_renew as start_logo_license_renew,
)
from app.clients.logo_user_form import (
    send_support_mail as send_logo_license_support_mail,
    support_mail_draft as logo_license_support_mail,
)
from app.clients.google_drive import (
    complete_google_login,
    disconnect_google,
    ensure_drive_folder,
    google_status,
    list_drive_folders,
    save_account_folder,
    save_client,
    start_google_login,
)
from app.clients.windows_inventory import (
    antivirus_status,
    backup_status,
    network_inventory,
    windows_events,
    windows_update_status,
)
from app.middleware.host_admin import require_host_admin

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/host", tags=["host-admin"])


class ConfirmBody(BaseModel):
    confirm: bool = Field(False, description="Yıkıcı işlem için true zorunlu")


class BackupConfirmBody(ConfirmBody):
    databases: list[str] = Field(default_factory=list)


class LogoSysAdminBody(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: Optional[str] = Field(None, max_length=256)


class BackupDestination(BaseModel):
    kind: str = Field("folder", description="gdrive veya folder")
    path: str = Field("", max_length=500)
    folder_id: str = Field("", max_length=200)
    account: str = Field("", max_length=64)
    enabled: bool = True


class BackupPlanBody(BaseModel):
    enabled: bool = False
    include_sql: bool = True
    include_desktop: bool = False
    databases: list[str] = Field(default_factory=list)
    schedule: str = Field("daily", description="off, hourly, every_6_hours, daily, weekly")
    daily_hour: int = Field(2, ge=0, le=23)
    keep_count: int = Field(14, ge=1, le=90)
    destinations: list[BackupDestination] = Field(default_factory=list)
    mail_enabled: bool = False
    mail_on_success: bool = True
    mail_on_failure: bool = True
    mail_to: str = ""
    mail_to_exfin: str = ""
    smtp_host: str = ""
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_user: str = ""
    smtp_from: str = ""
    smtp_tls: bool = True
    smtp_password: Optional[str] = None
    gofile_expire_days: int = Field(7, ge=1, le=30)


class GofileTokenBody(BaseModel):
    token: Optional[str] = Field(None, max_length=4000)


class BackupLinkBody(BaseModel):
    id: str = Field(..., min_length=4, max_length=2000)


class BackupShareMailBody(BaseModel):
    confirm: bool = Field(False, description="Mail gönderimi için true zorunlu")
    url: str = Field(..., min_length=8, max_length=2000)
    password: str = Field("", max_length=200)
    name: str = Field("", max_length=200)


class GoogleClientBody(BaseModel):
    client_id: str = Field(..., min_length=8, max_length=300)
    client_secret: Optional[str] = None


class GoogleFolderBody(BaseModel):
    name: str = Field("EXFIN Yedek", min_length=1, max_length=120)
    parent_id: str = Field("root", max_length=200)
    account: str = Field(..., min_length=1, max_length=64)
    folder_id: str = Field("", max_length=200)


class GoogleAccountBody(BaseModel):
    account: str = Field(..., min_length=1, max_length=64)


class RestartBody(BaseModel):
    confirm: bool = Field(False, description="true olmadan yeniden başlatılmaz")
    delay_sec: int = Field(15, ge=5, le=120)


class PasswordBody(BaseModel):
    new_password: str = Field(..., min_length=1, max_length=256)
    confirm: bool = Field(False, description="true olmadan şifre değişmez")


class CreateUserBody(BaseModel):
    username: str = Field(..., min_length=1, max_length=80)
    password: str = Field(..., min_length=1)
    display_name: Optional[str] = Field(None, max_length=256)
    disabled: bool = False
    admin: bool = False
    confirm: bool = Field(False, description="true olmadan kullanıcı oluşmaz")


class TerminalCopyBody(BaseModel):
    confirm: bool = Field(False, description="Yazma denemesi için true")


class ServiceActionBody(BaseModel):
    confirm: bool = Field(False, description="stop/restart için true zorunlu")
    confirm_critical: bool = Field(
        False, description="Kritik OS servisi için ek onay"
    )
    delay_sec: int = Field(3, ge=2, le=30)


class RemoteAppBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=128)
    path: str = Field(..., min_length=3, max_length=512)
    alias: str = Field("", max_length=64)
    command_line: str = Field("", max_length=512)
    confirm: bool = Field(False, description="Yayın için true zorunlu")


class RemoteAppDeleteBody(BaseModel):
    confirm: bool = Field(False, description="Kaldırmak için true zorunlu")


class BrowserRdpBody(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    mode: str = Field("desktop", description="desktop veya remoteapp")
    alias: str = Field("", max_length=64)
    password: Optional[str] = Field(None, max_length=256)
    device_id: str = Field("", max_length=80)
    device_name: str = Field("", max_length=120)
    client_name: str = Field("", max_length=120)
    platform: str = Field("", max_length=40)


class RdpPrepareBody(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)


class RdpGuardDeviceBody(BaseModel):
    device_id: str = Field("", max_length=80)
    device_name: str = Field("", max_length=120)
    client_name: str = Field("", max_length=120)
    platform: str = Field("", max_length=40)
    username: str = Field("", max_length=64)


class RdpGuardEnableBody(BaseModel):
    enabled: bool
    confirm: bool = False


class RdpGuardSettingsBody(BaseModel):
    skip_local_direct: bool
    confirm: bool = False


class RdpGuardApproveBody(BaseModel):
    code: str = Field("", max_length=12)
    confirm: bool = False


def _server_identity(actor: Optional[str] = None) -> dict[str, Any]:
    """Çoklu sunucu istemcisi için sabit kimlik. Mobil uygulama bu sözleşmeyi kullanır."""
    settings = get_settings()
    public = (
        os.environ.get("PUBLIC_API_URL")
        or os.environ.get("EXFIN_PUBLIC_API_URL")
        or ""
    ).strip().rstrip("/")
    tenant = (getattr(settings, "tenant_code", "") or "").strip()
    host = platform.node() or ""
    out: dict[str, Any] = {
        "server_id": (tenant or host or "local").strip().lower(),
        "hostname": host,
        "tenant_code": tenant,
        "tenant_name": (getattr(settings, "tenant_name", "") or "").strip(),
        "api_port": int(getattr(settings, "api_port", 8000) or 8000),
        "public_api_url": public,
        "host_admin_base": "/api/v1/host",
    }
    if actor:
        out["actor"] = actor
    return out


def _with_server(payload: dict[str, Any], identity: Optional[dict] = None) -> dict[str, Any]:
    out = dict(payload)
    actor = None
    if identity:
        actor = str(identity.get("sub") or "") or None
    out["server"] = _server_identity(actor)
    return out


def _raise_host(exc: HostAdminError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _need_confirm(body: ConfirmBody, action: str) -> None:
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail=f"{action} için istek gövdesinde confirm=true gerekli.",
        )


@router.get("/status")
async def get_host_status(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    out = host_status()
    out["actor"] = identity.get("sub")
    return _with_server(out, identity)


@router.get("/sessions")
async def get_sessions(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(list_sessions(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/sessions/{session_id}/disconnect")
async def post_disconnect(
    session_id: int,
    body: ConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Oturum kesme")
    try:
        result = disconnect_session(session_id)
        logger.info(
            "host_admin disconnect session_id=%s actor=%s",
            session_id,
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/sessions/{session_id}/logoff")
async def post_logoff(
    session_id: int,
    body: ConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Oturum kapatma")
    try:
        result = logoff_session(session_id)
        logger.info(
            "host_admin logoff session_id=%s actor=%s",
            session_id,
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/restart")
async def post_restart(
    body: RestartBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Yeniden başlatma için istek gövdesinde confirm=true gerekli.",
        )
    try:
        result = restart_server(delay_sec=body.delay_sec)
        logger.warning(
            "host_admin restart delay_sec=%s actor=%s",
            body.delay_sec,
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/users")
async def get_local_users(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(list_local_users(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/users/export")
async def get_migration_users(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(export_migration_users(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/users")
async def post_create_user(
    body: CreateUserBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Kullanıcı oluşturmak için istek gövdesinde confirm=true gerekli.",
        )
    try:
        name = local_username(body.username)
        reason = skip_reason_for(name)
        if reason:
            raise HostAdminError(reason, status_code=403)
        validate_migration_password(body.password)
        result = create_local_user(
            name,
            body.password,
            display_name=body.display_name,
            disabled=body.disabled,
            admin=body.admin,
        )
        logger.info(
            "host_admin create user=%s created=%s actor=%s",
            result.get("username"),
            result.get("created"),
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/migration/terminals")
async def get_terminal_copy_status(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    return _with_server(terminal_copy_status(), identity)


@router.post("/migration/terminals")
async def post_terminal_copy(
    body: TerminalCopyBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Terminal kodu işlemi için istek gövdesinde confirm=true gerekli.",
        )
    payload = refuse_terminal_copy()
    logger.info("host_admin terminal copy blocked actor=%s", identity.get("sub"))
    raise HTTPException(status_code=409, detail=payload.get("message"))


@router.post("/users/{username}/password")
async def post_password(
    body: PasswordBody,
    username: str = Path(..., min_length=1, max_length=80),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(
            status_code=400,
            detail="Şifre değişimi için istek gövdesinde confirm=true gerekli.",
        )
    try:
        result = set_local_password(username, body.new_password)
        logger.info(
            "host_admin password user=%s actor=%s",
            result.get("username"),
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/programs")
async def get_programs(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(list_installed_programs(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/performance")
async def get_performance(
    top: Optional[int] = Query(12, ge=0, le=50),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(performance_snapshot(top=int(top or 0)), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/updates")
async def get_windows_updates(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(windows_update_status(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/events")
async def get_windows_events(
    limit: Optional[int] = Query(80, ge=1, le=200),
    log: Optional[str] = Query(
        None, description="Virgülle: System,Application. Security ayrıca istenmelidir."
    ),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    logs = [part.strip() for part in (log or "").split(",") if part.strip()]
    try:
        return _with_server(
            windows_events(limit=int(limit or 80), logs=logs or None),
            identity,
        )
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/antivirus")
async def get_antivirus(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(antivirus_status(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/logo-license")
async def get_logo_license(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(logo_license_overview(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/logo-license/support-mail")
async def get_logo_license_support_mail(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        draft = logo_license_support_mail()
        logger.info(
            "host_admin logo license support mail draft actor=%s serial_count=%s",
            identity.get("sub"),
            len(draft.get("serials") or []),
        )
        return _with_server(draft, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/logo-license/support-mail")
async def post_logo_license_support_mail(
    body: ConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Lisans destek e-postası")
    try:
        result = send_logo_license_support_mail()
        logger.info(
            "host_admin logo license support mail sent actor=%s serial_count=%s",
            identity.get("sub"),
            len(result.get("serials") or []),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.put("/logo-license/credentials")
async def put_logo_license_credentials(
    body: LogoSysAdminBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        saved = save_sys_admin(body.username, body.password)
        logger.info(
            "host_admin logo sys credentials saved actor=%s has_password=%s",
            identity.get("sub"),
            saved.get("has_password"),
        )
        return _with_server({"ok": True, "credentials": saved}, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/logo-license/renew")
async def post_logo_license_renew(
    body: ConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Lisans yenileme")
    try:
        result = start_logo_license_renew()
        logger.warning("host_admin logo license renew actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/logo-license/restart-services")
async def post_logo_license_restart_services(
    body: ConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Lisans servislerini yeniden başlatma")
    try:
        result = restart_license_services()
        logger.warning(
            "host_admin logo license services restart actor=%s count=%s",
            identity.get("sub"),
            len(result.get("restarted") or []),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backups")
async def get_backups(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        payload = backup_status()
    except HostAdminError:
        payload = {
            "ok": True,
            "product_name": None,
            "detail": "Windows Server Backup özeti okunamadı.",
            "jobs": [],
        }
    try:
        overview = backup_overview()
        payload["plan"] = overview.get("plan")
        payload["state"] = overview.get("state")
        payload["host_backup"] = True
    except Exception:
        payload["host_backup"] = False
    try:
        payload["files"] = list_host_backup_files().get("files") or []
    except Exception:
        payload["files"] = []
    return _with_server(payload, identity)


@router.get("/backup/files")
async def get_backup_files(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(list_host_backup_files(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/files/download")
async def get_backup_file_download(
    id: str = Query(..., min_length=4, max_length=2000),
    identity: dict = Depends(require_host_admin),
) -> FileResponse:
    try:
        info = resolve_backup_download(id)
        logger.info(
            "host_admin backup download name=%s source=%s actor=%s",
            info.get("name"),
            info.get("source"),
            identity.get("sub"),
        )
        return FileResponse(
            info["path"],
            filename=str(info["name"]),
            media_type="application/octet-stream",
        )
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/files/link")
async def post_backup_file_link(
    body: BackupLinkBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        result = start_gofile_link_async(body.id)
        logger.info(
            "host_admin backup gofile link running=%s actor=%s",
            result.get("running"),
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/files/link")
async def get_backup_file_link(
    id: str = Query(..., min_length=4, max_length=2000),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(gofile_link_status(id), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/gofile")
async def get_backup_gofile(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    return _with_server(gofile_status(), identity)


@router.put("/backup/gofile")
async def put_backup_gofile(
    body: GofileTokenBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    save_token(body.token)
    logger.info("host_admin gofile token saved actor=%s", identity.get("sub"))
    return _with_server(gofile_status(), identity)


@router.get("/backup/plan")
async def get_backup_plan(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    return _with_server(backup_overview(), identity)


@router.put("/backup/plan")
async def put_backup_plan(
    body: BackupPlanBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    plan = save_plan(body.model_dump())
    logger.info(
        "host_admin backup plan saved enabled=%s schedule=%s actor=%s",
        plan.get("enabled"),
        plan.get("schedule"),
        identity.get("sub"),
    )
    return _with_server({"ok": True, "plan": plan}, identity)


@router.post("/backup/run")
async def post_backup_run(
    body: BackupConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Yedekleme")
    try:
        databases = [str(item).strip() for item in body.databases if str(item).strip()]
        result = start_backup_async(manual=True, databases=databases or None)
        logger.warning("host_admin backup run actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/now-link")
async def post_backup_now_link(
    body: BackupConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Anlık yedek ve GoFile linki")
    try:
        databases = [str(item).strip() for item in body.databases if str(item).strip()]
        result = start_backup_now_link_async(databases=databases or None)
        logger.warning("host_admin backup now-link actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/now-link")
async def get_backup_now_link(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(backup_now_link_status(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/logo-dir-link")
async def post_backup_logo_dir_link(
    body: ConfirmBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Logo dizin zip ve GoFile linki")
    try:
        result = start_logo_dir_link_async()
        logger.warning("host_admin logo dir zip link actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/logo-dir-link")
async def get_backup_logo_dir_link(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(logo_dir_link_status(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/share-mail")
async def post_backup_share_mail(
    body: BackupShareMailBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "Yedek linki maili")
    try:
        result = send_backup_share_mail(url=body.url, password=body.password, name=body.name)
        logger.info("host_admin backup share mail actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/mail/test")
async def post_backup_mail_test(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        plan = load_plan()
        state = load_state()
        result = send_backup_mail(
            ok=state.get("last_ok") is not False,
            plan=plan,
            state=state,
            force=True,
        )
        logger.info("host_admin backup mail test actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/google")
async def get_backup_google(
    account: Optional[str] = Query(None),
    code: Optional[str] = Query(None, max_length=2000),
    state: Optional[str] = Query(None, max_length=200),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        if (code or "").strip():
            if not (account or "").strip():
                raise HostAdminError("Windows kullanıcısı gerekli.", status_code=400)
            result = complete_google_login(
                account=account or "",
                code=code or "",
                state=state or "",
            )
            logger.info(
                "host_admin google login completed account=%s actor=%s",
                account,
                identity.get("sub"),
            )
            return _with_server(result, identity)
        return _with_server(google_status(account), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.put("/backup/google/client")
async def put_backup_google_client(
    body: GoogleClientBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        result = save_client(client_id=body.client_id, client_secret=body.client_secret)
        logger.info("host_admin google client saved actor=%s", identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/google/start")
async def post_backup_google_start(
    body: GoogleAccountBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        result = start_google_login(body.account)
        logger.info("host_admin google login start account=%s actor=%s", body.account, identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/google/disconnect")
async def post_backup_google_disconnect(
    body: GoogleAccountBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        result = disconnect_google(body.account)
        logger.info("host_admin google disconnect account=%s actor=%s", body.account, identity.get("sub"))
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/backup/google/folders")
async def get_backup_google_folders(
    account: str = Query(..., min_length=1),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server({"ok": True, "account": account, "folders": list_drive_folders(account)}, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/backup/google/folder")
async def post_backup_google_folder(
    body: GoogleFolderBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        if body.folder_id:
            status = save_account_folder(body.account, body.folder_id, body.name)
            return _with_server({"ok": True, "folder": {"id": body.folder_id, "name": body.name}, "google": status}, identity)
        folder = ensure_drive_folder(body.name, body.parent_id or "root", body.account)
        save_account_folder(body.account, folder["id"], folder["name"])
        return _with_server({"ok": True, "folder": folder}, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/network")
async def get_network(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(network_inventory(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/services")
async def get_services(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(list_windows_services(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise
    except Exception as e:
        logger.exception("host_admin services list failed")
        raise HTTPException(
            status_code=500,
            detail=f"Windows servis listesi alınamadı ({type(e).__name__}).",
        ) from e


def _service_mutate_guards(name: str, body: ServiceActionBody, action: str) -> None:
    if action in ("stop", "restart") and not body.confirm:
        raise HTTPException(
            status_code=400,
            detail=f"Servis {action} için istek gövdesinde confirm=true gerekli.",
        )
    if action in ("stop", "restart") and is_critical_os_service(name) and not body.confirm_critical:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Kritik OS servisi '{name}' için confirm_critical=true gerekli."
            ),
        )


@router.post("/services/{service_name}/start")
async def post_service_start(
    service_name: str = Path(..., min_length=1, max_length=256),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        result = start_windows_service(service_name)
        logger.info(
            "host_admin service start name=%s actor=%s",
            service_name,
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/services/{service_name}/stop")
async def post_service_stop(
    body: ServiceActionBody,
    service_name: str = Path(..., min_length=1, max_length=256),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _service_mutate_guards(service_name, body, "stop")
    try:
        if is_api_self_service(service_name):
            result = schedule_api_self_service_action(
                service_name, "stop", delay_sec=body.delay_sec
            )
        else:
            result = stop_windows_service(
                service_name, confirm_critical=body.confirm_critical
            )
        logger.warning(
            "host_admin service stop name=%s actor=%s scheduled=%s",
            service_name,
            identity.get("sub"),
            bool(result.get("scheduled")),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/services/{service_name}/restart")
async def post_service_restart(
    body: ServiceActionBody,
    service_name: str = Path(..., min_length=1, max_length=256),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _service_mutate_guards(service_name, body, "restart")
    try:
        if is_api_self_service(service_name):
            result = schedule_api_self_service_action(
                service_name, "restart", delay_sec=body.delay_sec
            )
        else:
            result = restart_windows_service(
                service_name, confirm_critical=body.confirm_critical
            )
        logger.warning(
            "host_admin service restart name=%s actor=%s scheduled=%s",
            service_name,
            identity.get("sub"),
            bool(result.get("scheduled")),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


def _public_base(request: Request) -> str:
    public = (
        os.environ.get("PUBLIC_API_URL")
        or os.environ.get("EXFIN_PUBLIC_API_URL")
        or ""
    ).strip().rstrip("/")
    if public:
        return public
    return str(request.base_url).rstrip("/")


@router.get("/rdp")
async def get_rdp_status(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    if not is_windows():
        raise HTTPException(
            status_code=501,
            detail="RDP durumu yalnızca Windows API sunucusunda okunur.",
        )
    return _with_server(rdp_status(), identity)


@router.get("/remoteapp/candidates")
async def get_remoteapp_candidates(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(list_remoteapp_candidates(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/remoteapp/browse")
async def get_remoteapp_browse(
    identity: dict = Depends(require_host_admin),
    path: str = Query("", max_length=512),
) -> dict[str, Any]:
    try:
        return _with_server(list_remoteapp_browse(path), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/remoteapp/icon")
async def get_remoteapp_icon(
    identity: dict = Depends(require_host_admin),
    path: str = Query(..., min_length=3, max_length=512),
) -> Response:
    try:
        payload = host_icon_png(path)
    except HostAdminError as e:
        _raise_host(e)
        raise
    return Response(content=payload, media_type="image/png")


@router.get("/remoteapp")
async def get_remote_apps(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(list_remote_apps(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/remoteapp")
async def post_remote_app(
    body: RemoteAppBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "RemoteApp yayınlama")
    try:
        result = publish_remote_app(
            name=body.name,
            path=body.path,
            alias=body.alias,
            command_line=body.command_line,
        )
        logger.warning(
            "host_admin remoteapp publish alias=%s actor=%s",
            (result.get("app") or {}).get("alias"),
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.delete("/remoteapp/{alias}")
async def delete_remote_app(
    alias: str = Path(..., min_length=1, max_length=64),
    confirm: bool = Query(False),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not confirm:
        raise HTTPException(
            status_code=400,
            detail="RemoteApp kaldırma için confirm=true gerekli.",
        )
    try:
        result = unpublish_remote_app(alias)
        logger.warning(
            "host_admin remoteapp unpublish alias=%s actor=%s",
            alias,
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/rdp/prepare")
async def post_rdp_prepare(
    body: RdpPrepareBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not is_windows():
        raise HTTPException(
            status_code=501,
            detail="RDP oturum hazırlığı yalnızca Windows API sunucusunda çalışır.",
        )
    try:
        username = normalize_username(body.username)
        if is_blocked_account(username):
            raise HostAdminError("Bu hesapla RDP oturumu açılamaz.", status_code=403)
        from app.clients.rdp_session_reuse import prepare_user_rdp_session

        result = prepare_user_rdp_session(username)
        logger.info(
            "host_admin rdp prepare user=%s keep=%s actor=%s",
            username,
            result.get("keep_session_id"),
            identity.get("sub"),
        )
        return _with_server(result, identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/rdp/sessions")
async def post_browser_rdp_session(
    body: BrowserRdpBody,
    request: Request,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not is_windows():
        raise HTTPException(
            status_code=501,
            detail="Tarayıcı RDP yalnızca Windows API sunucusunda açılır.",
        )
    try:
        username = normalize_username(body.username)
        if is_blocked_account(username):
            raise HostAdminError("Bu hesapla RDP oturumu açılamaz.", status_code=403)
        mode = (body.mode or "desktop").strip().lower()
        if mode not in {"desktop", "remoteapp"}:
            raise HostAdminError("mode desktop veya remoteapp olmalı.", status_code=400)
        status = rdp_status()
        if not status.get("enabled"):
            raise HostAdminError("Bu sunucuda Remote Desktop kapalı.", status_code=400)
        alias = ""
        remoteapp_name = ""
        if mode == "remoteapp":
            listed = list_remote_apps()
            alias = (body.alias or "").strip().lstrip("|")
            match = next(
                (row for row in listed.get("apps") or [] if row.get("alias") == alias),
                None,
            )
            if match is None:
                raise HostAdminError(f"RemoteApp bulunamadı: {alias}", status_code=404)
            remoteapp_name = str(match.get("name") or alias)
        from app.clients.rdp_guard import register_device, request_via_lanly

        access = register_device(
            device_id=body.device_id,
            device_name=body.device_name,
            client_name=body.client_name or body.device_name,
            platform=body.platform,
            username=username,
            source="app",
            via_lanly=request_via_lanly(request),
        )
        if not access.get("allowed"):
            raise HTTPException(
                status_code=403,
                detail={
                    "message": "RDP için cihaz onayı gerekli. Telefondan veya sunucudan onaylayın.",
                    "code": "rdp_guard_required",
                    "request": access.get("request"),
                },
            )
        password = (body.password or "").strip()
        from app.clients.windows_passwords import load_windows_password, save_windows_password

        if password:
            try:
                save_windows_password(username, password)
            except Exception:
                pass
        else:
            password = load_windows_password(username)
        try:
            from app.clients.rdp_session_reuse import prepare_user_rdp_session

            prepare_user_rdp_session(username)
        except Exception as exc:
            logger.warning("rdp session reuse prepare failed user=%s err=%s", username, exc)
        grant = create_session(
            username=username,
            mode=mode,
            destination=str(status.get("destination") or "127.0.0.1:3389"),
            alias=alias,
            remoteapp_name=remoteapp_name,
            password=password,
        )
        base = _public_base(request)
        logger.info(
            "host_admin browser rdp grant user=%s mode=%s actor=%s",
            username,
            mode,
            identity.get("sub"),
        )
        return _with_server(
            {
                "ok": True,
                "expires_in": grant["expires_in"],
                "username": username,
                "mode": mode,
                "alias": alias,
                "connect_url": f"{base}/rdp/",
                "token": grant["token"],
            },
            identity,
        )
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/users/{username}/files")
async def get_user_files(
    username: str = Path(..., min_length=1, max_length=64),
    folder: str = Query("desktop"),
    path: str = Query(""),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        require_published_remote_apps()
        return _with_server(list_user_files(username, folder=folder, relpath=path), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/users/{username}/files/preview")
async def get_user_file_preview(
    username: str = Path(..., min_length=1, max_length=64),
    folder: str = Query("desktop"),
    path: str = Query(..., min_length=1),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        require_published_remote_apps()
        return _with_server(
            read_user_file(username, folder=folder, relpath=path, preview=True),
            identity,
        )
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/users/{username}/files/download")
async def get_user_file_download(
    username: str = Path(..., min_length=1, max_length=64),
    folder: str = Query("desktop"),
    path: str = Query(..., min_length=1),
    identity: dict = Depends(require_host_admin),
) -> FileResponse:
    try:
        require_published_remote_apps()
        info = read_user_file(username, folder=folder, relpath=path, preview=False)
        logger.info(
            "host_admin file download user=%s folder=%s actor=%s",
            username,
            folder,
            identity.get("sub"),
        )
        return FileResponse(
            info["path"],
            filename=str(info["name"]),
            media_type="application/octet-stream",
        )
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/print")
async def get_print_status(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(print_status(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/print/ensure")
async def post_print_ensure(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    try:
        return _with_server(ensure_printers(), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/print/jobs")
async def get_print_jobs(
    username: str = Query(""),
    status: str = Query("pending"),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(list_print_jobs(username=username, status=status), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.get("/print/jobs/{job_id}/download")
async def get_print_job_download(
    job_id: str = Path(..., min_length=8, max_length=32),
    username: str = Query(""),
    identity: dict = Depends(require_host_admin),
) -> FileResponse:
    try:
        path = job_pdf_path(job_id, username=username)
        logger.info("host_admin print download job=%s actor=%s", job_id, identity.get("sub"))
        return FileResponse(path, filename=f"{job_id}.pdf", media_type="application/pdf")
    except HostAdminError as e:
        _raise_host(e)
        raise


@router.post("/print/jobs/{job_id}/ack")
async def post_print_job_ack(
    job_id: str = Path(..., min_length=8, max_length=32),
    username: str = Query(""),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(ack_print_job(job_id, username=username), identity)
    except HostAdminError as e:
        _raise_host(e)
        raise


def _guard_error(exc: ValueError) -> None:
    raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/rdp/guard")
async def get_rdp_guard(identity: dict = Depends(require_host_admin)) -> dict[str, Any]:
    from app.clients.rdp_guard import snapshot

    return _with_server(snapshot(), identity)


@router.post("/rdp/guard/enable")
async def post_rdp_guard_enable(
    body: RdpGuardEnableBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="RDP korumasını değiştirmek için confirm=true gerekli.")
    from app.clients.rdp_guard import set_enabled

    logger.warning("host_admin rdp guard enabled=%s actor=%s", body.enabled, identity.get("sub"))
    return _with_server(set_enabled(body.enabled), identity)


@router.post("/rdp/guard/settings")
async def post_rdp_guard_settings(
    body: RdpGuardSettingsBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="RDP koruma ayarını değiştirmek için confirm=true gerekli.")
    from app.clients.rdp_guard import set_skip_local_direct

    logger.warning(
        "host_admin rdp guard skip_local_direct=%s actor=%s",
        body.skip_local_direct,
        identity.get("sub"),
    )
    return _with_server(set_skip_local_direct(body.skip_local_direct), identity)


@router.post("/rdp/guard/register")
async def post_rdp_guard_register(
    body: RdpGuardDeviceBody,
    request: Request,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    from app.clients.rdp_guard import register_device, request_via_lanly

    result = register_device(
        device_id=body.device_id,
        device_name=body.device_name,
        client_name=body.client_name or body.device_name,
        platform=body.platform,
        username=body.username,
        source="app",
        via_lanly=request_via_lanly(request),
    )
    return _with_server(result, identity)


@router.get("/rdp/guard/requests/{request_id}")
async def get_rdp_guard_request(
    request_id: str = Path(..., min_length=4, max_length=64),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    from app.clients.rdp_guard import request_status

    return _with_server(request_status(request_id), identity)


@router.post("/rdp/guard/requests/{request_id}/approve")
async def post_rdp_guard_approve(
    body: RdpGuardApproveBody,
    request_id: str = Path(..., min_length=4, max_length=64),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Onay için confirm=true gerekli.")
    from app.clients.rdp_guard import approve_request

    try:
        result = approve_request(request_id, code=body.code)
    except ValueError as exc:
        _guard_error(exc)
        raise
    logger.warning("host_admin rdp guard approve id=%s actor=%s", request_id, identity.get("sub"))
    return _with_server(result, identity)


@router.post("/rdp/guard/requests/{request_id}/deny")
async def post_rdp_guard_deny(
    body: ConfirmBody,
    request_id: str = Path(..., min_length=4, max_length=64),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    _need_confirm(body, "RDP talebini reddetme")
    from app.clients.rdp_guard import deny_request

    try:
        result = deny_request(request_id)
    except ValueError as exc:
        _guard_error(exc)
        raise
    logger.warning("host_admin rdp guard deny id=%s actor=%s", request_id, identity.get("sub"))
    return _with_server(result, identity)


@router.post("/rdp/guard/approve-code")
async def post_rdp_guard_approve_code(
    body: RdpGuardApproveBody,
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Kod onayı için confirm=true gerekli.")
    from app.clients.rdp_guard import approve_by_code

    try:
        result = approve_by_code(body.code)
    except ValueError as exc:
        _guard_error(exc)
        raise
    logger.warning("host_admin rdp guard approve-code actor=%s", identity.get("sub"))
    return _with_server(result, identity)


@router.delete("/rdp/guard/devices/{device_id}")
async def delete_rdp_guard_device(
    device_id: str = Path(..., min_length=1, max_length=80),
    confirm: bool = Query(False),
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    if not confirm:
        raise HTTPException(status_code=400, detail="Cihazı listeden çıkarmak için confirm=true gerekli.")
    from app.clients.rdp_guard import remove_device

    try:
        result = remove_device(device_id)
    except ValueError as exc:
        _guard_error(exc)
        raise
    logger.warning("host_admin rdp guard remove device actor=%s", identity.get("sub"))
    return _with_server(result, identity)
