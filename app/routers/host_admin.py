"""Windows host yönetimi — yalnızca admin JWT / API_KEY.

Oturum listesi, bağlantı kesme, oturum kapatma, yeniden başlatma,
yerel şifre, kurulu programlar, performans, Windows servisleri,
Update, olay günlüğü, Defender, yedek ve ağ envanteri.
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
from app.clients.windows_app_scan import list_remoteapp_candidates
from app.clients.windows_icon import host_icon_png
from app.clients.windows_remoteapp import (
    list_remote_apps,
    publish_remote_app,
    rdp_status,
    unpublish_remote_app,
)
from app.clients.windows_user_files import (
    list_user_files,
    read_user_file,
    require_published_remote_apps,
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


class RestartBody(BaseModel):
    confirm: bool = Field(False, description="true olmadan yeniden başlatılmaz")
    delay_sec: int = Field(15, ge=5, le=120)


class PasswordBody(BaseModel):
    new_password: str = Field(..., min_length=1, max_length=256)
    confirm: bool = Field(False, description="true olmadan şifre değişmez")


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


@router.get("/backups")
async def get_backups(
    identity: dict = Depends(require_host_admin),
) -> dict[str, Any]:
    try:
        return _with_server(backup_status(), identity)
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
        grant = create_session(
            username=username,
            mode=mode,
            destination=str(status.get("destination") or "127.0.0.1:3389"),
            alias=alias,
            remoteapp_name=remoteapp_name,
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
