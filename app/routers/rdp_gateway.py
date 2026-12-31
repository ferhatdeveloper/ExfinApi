"""Tarayıcı RDP sayfası ve RDCleanPath WebSocket ağ geçidi.

Yönetim API'sinden ayrıdır. Kısa ömürlü izin jetonu gerekir.
Parola URL'de, jeton sorgu dizesinde ve günlükte yer almaz.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse

from app.clients.rdp_cleanpath import (
    RdCleanPathError,
    build_rdcleanpath_error,
    build_rdcleanpath_response,
    parse_destination,
    parse_rdcleanpath_request,
    perform_rdp_handshake,
)
from app.clients.rdp_sessions import consume_session, peek_session

logger = logging.getLogger(__name__)

router = APIRouter(tags=["rdp-gateway"])

_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
_STATIC_FILES = {
    "client.js": "text/javascript; charset=utf-8",
    "input.js": "text/javascript; charset=utf-8",
    "brand/serveria-app-icon.png": "image/png",
    "vendor/rdp_client.js": "text/javascript; charset=utf-8",
    "vendor/rdp_client_bg.wasm": "application/wasm",
    "vendor/IRONRDP-WASM-LICENSE": "text/plain; charset=utf-8",
}


def rdp_static_dir() -> Path:
    if getattr(sys, "frozen", False):
        meipass = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        for candidate in (
            meipass / "app" / "static" / "rdp",
            meipass / "static" / "rdp",
        ):
            if candidate.is_dir():
                return candidate
    return Path(__file__).resolve().parent.parent / "static" / "rdp"


def _bearer(authorization: Optional[str]) -> str:
    raw = (authorization or "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


@router.get("/rdp/bootstrap")
async def rdp_bootstrap(authorization: Optional[str] = Header(default=None)) -> dict:
    token = _bearer(authorization)
    grant = peek_session(token)
    if grant is None:
        raise HTTPException(status_code=401, detail="Oturum izni geçersiz veya süresi dolmuş")
    password = str(grant.get("password") or "")
    return {
        "ok": True,
        "username": grant["username"],
        "mode": grant["mode"],
        "alias": grant.get("alias") or "",
        "remoteapp_name": grant.get("remoteapp_name") or "",
        "destination": grant["destination"],
        "expires_at": grant["expires_at"],
        "auto_login": bool(password),
        "password": password,
    }


@router.get("/rdp/", response_class=HTMLResponse)
@router.get("/rdp", response_class=HTMLResponse)
async def rdp_page() -> HTMLResponse:
    index = rdp_static_dir() / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=500, detail="Web RDP sayfası bulunamadı")
    return HTMLResponse(index.read_text(encoding="utf-8"))


@router.get("/rdp/{asset_path:path}")
async def rdp_asset(asset_path: str) -> FileResponse:
    key = asset_path.lstrip("/")
    media = _STATIC_FILES.get(key)
    if media is None:
        raise HTTPException(status_code=404, detail="not found")
    path = rdp_static_dir() / key
    if not path.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type=media)


@router.websocket("/rdp/ws")
async def rdp_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    tls_sock = None
    try:
        first = await websocket.receive_bytes()
        request = parse_rdcleanpath_request(first)
        grant = consume_session(str(request.get("proxy_auth") or ""))
        if grant is None:
            await websocket.send_bytes(build_rdcleanpath_error(1, 401))
            await websocket.close()
            return
        from app.clients.rdp_guard import mark_gateway_connect, request_via_lanly

        mark_gateway_connect(via_lanly=request_via_lanly(websocket))
        host, port = parse_destination(str(grant["destination"]))
        if host not in _LOOPBACK:
            await websocket.send_bytes(build_rdcleanpath_error(1, 403))
            await websocket.close()
            return
        x224 = request["x224_connection_request"]
        if not isinstance(x224, (bytes, bytearray)):
            raise RdCleanPathError("X.224 isteği geçersiz")
        x224_response, chain, tls_sock = await asyncio.to_thread(
            perform_rdp_handshake,
            host,
            port,
            bytes(x224),
        )
        await websocket.send_bytes(
            build_rdcleanpath_response(f"{host}:{port}", x224_response, chain)
        )
        await _relay(websocket, tls_sock)
    except WebSocketDisconnect:
        return
    except Exception as exc:
        logger.warning("rdp gateway failed: %s", exc)
        try:
            await websocket.send_bytes(build_rdcleanpath_error(1, 502))
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
    finally:
        if tls_sock is not None:
            try:
                tls_sock.close()
            except Exception:
                pass


async def _relay(websocket: WebSocket, tls_sock) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()

    async def tls_to_ws() -> None:
        try:
            while not stop.is_set():
                data = await loop.run_in_executor(None, tls_sock.recv, 65536)
                if not data:
                    break
                await websocket.send_bytes(data)
        except Exception:
            pass
        finally:
            stop.set()

    async def ws_to_tls() -> None:
        try:
            while not stop.is_set():
                message = await websocket.receive()
                if message.get("type") == "websocket.disconnect":
                    break
                payload = message.get("bytes")
                if payload is None and message.get("text") is not None:
                    payload = str(message.get("text")).encode("utf-8")
                if payload:
                    await loop.run_in_executor(None, tls_sock.sendall, payload)
        except Exception:
            pass
        finally:
            stop.set()

    tasks = [asyncio.create_task(tls_to_ws()), asyncio.create_task(ws_to_tls())]
    await stop.wait()
    for task in tasks:
        task.cancel()
    try:
        tls_sock.shutdown(2)
    except Exception:
        pass
