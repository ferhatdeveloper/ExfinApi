"""RDP koruması: varsayılan kapalı; açıkken lanly.app onay ister.

skip_local_direct varsayılan açık: yerel/doğrudan RDP onay istemez.
Kapalıyken yerel/doğrudan da mevcut onay akışına girer.
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import get_settings
from app.routers.host_admin import router as host_router
from tests.test_host_admin import _jwt


class RdpGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("RDP_GUARD_PATH")
        os.environ["RDP_GUARD_PATH"] = str(Path(self._tmp.name) / "rdp_guard.json")
        from app.clients import rdp_guard

        rdp_guard.reset_gateway_mark()

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("RDP_GUARD_PATH", None)
        else:
            os.environ["RDP_GUARD_PATH"] = self._old
        self._tmp.cleanup()

    def _client(self) -> TestClient:
        app = FastAPI()
        app.include_router(host_router)
        return TestClient(app)

    def _admin(self) -> dict[str, str]:
        token = _jwt(
            {
                "sub": "ADMIN",
                "role": "exfin_admin",
                "app_role": "tenant_admin",
                "exp": int(time.time()) + 3600,
            },
            get_settings().jwt_secret,
        )
        return {"Authorization": f"Bearer {token}"}

    def _lanly(self) -> dict[str, str]:
        headers = self._admin()
        headers["Host"] = "arzen.lanly.app"
        headers["X-Forwarded-Host"] = "arzen.lanly.app"
        return headers

    def test_default_disabled_and_register_whitelists(self) -> None:
        from app.clients.rdp_guard import is_allowed, register_device, snapshot

        snap = snapshot()
        self.assertFalse(snap["enabled"])
        self.assertTrue(snap["skip_local_direct"])
        self.assertTrue(is_allowed(device_id="phone-1", client_name="Pixel"))
        out = register_device(device_id="phone-1", device_name="Telefon", client_name="Pixel", platform="android")
        self.assertTrue(out["allowed"])
        snap = snapshot()
        self.assertEqual(len(snap["devices"]), 1)
        self.assertEqual(snap["devices"][0]["id"], "phone-1")

    def test_enabled_blocks_unknown_until_code_approved(self) -> None:
        from app.clients.rdp_guard import approve_by_code, is_allowed, register_device, set_enabled

        register_device(device_id="known", client_name="MacBook", device_name="Mac")
        set_enabled(True)
        self.assertTrue(is_allowed(device_id="known"))
        blocked = register_device(device_id="stranger", client_name="OtherPC", username="Administrator")
        self.assertFalse(blocked["allowed"])
        code = blocked["request"]["code"]
        self.assertEqual(len(code), 6)
        self.assertTrue(str(blocked["request"]["qr_text"]).startswith("serveria-rdp:"))
        self.assertFalse(is_allowed(device_id="stranger", client_name="OtherPC"))
        approve_by_code(code)
        self.assertTrue(is_allowed(device_id="stranger", client_name="OtherPC"))

    def test_lanly_headers_detected(self) -> None:
        from app.clients.rdp_guard import connection_via_lanly, hostname_is_lanly

        self.assertTrue(hostname_is_lanly("arzen.lanly.app"))
        self.assertTrue(hostname_is_lanly("arzen-rdp.lanly.app:443"))
        self.assertFalse(hostname_is_lanly("192.168.1.10"))
        self.assertFalse(hostname_is_lanly("testserver"))
        self.assertTrue(connection_via_lanly(headers={"host": "arzen.lanly.app"}))
        self.assertTrue(connection_via_lanly(headers={"x-forwarded-host": "arzen.lanly.app"}))
        self.assertTrue(
            connection_via_lanly(headers={"host": "127.0.0.1:8000", "cf-ray": "abc123"}, hostname="127.0.0.1")
        )
        self.assertFalse(connection_via_lanly(headers={"host": "192.168.1.10:8000"}))
        self.assertFalse(connection_via_lanly(headers={"host": "testserver"}))

    def test_skip_local_direct_allows_non_lanly_register(self) -> None:
        from app.clients.rdp_guard import register_device, set_enabled, snapshot

        set_enabled(True)
        self.assertTrue(snapshot()["skip_local_direct"])
        out = register_device(device_id="lan-pc", client_name="LANPC", via_lanly=False)
        self.assertTrue(out["allowed"])
        blocked = register_device(device_id="remote", client_name="RemotePC", via_lanly=True)
        self.assertFalse(blocked["allowed"])

    def test_skip_local_direct_off_challenges_non_lanly(self) -> None:
        from app.clients.rdp_guard import register_device, set_enabled, set_skip_local_direct

        set_enabled(True)
        set_skip_local_direct(False)
        out = register_device(device_id="lan-pc", client_name="LANPC", via_lanly=False)
        self.assertFalse(out["allowed"])
        lanly = register_device(device_id="remote", client_name="RemotePC", via_lanly=True)
        self.assertFalse(lanly["allowed"])

    def test_http_guard_flow(self) -> None:
        client = self._client()
        headers = self._lanly()
        listed = client.get("/api/v1/host/rdp/guard", headers=headers)
        self.assertEqual(listed.status_code, 200)
        self.assertFalse(listed.json()["enabled"])
        self.assertTrue(listed.json()["skip_local_direct"])

        denied = client.post("/api/v1/host/rdp/guard/enable", headers=headers, json={"enabled": True})
        self.assertEqual(denied.status_code, 400)

        enabled = client.post(
            "/api/v1/host/rdp/guard/enable",
            headers=headers,
            json={"enabled": True, "confirm": True},
        )
        self.assertEqual(enabled.status_code, 200)
        self.assertTrue(enabled.json()["enabled"])

        pending = client.post(
            "/api/v1/host/rdp/guard/register",
            headers=headers,
            json={"device_id": "phone-9", "device_name": "Saha", "client_name": "A065", "platform": "android"},
        )
        self.assertEqual(pending.status_code, 200)
        body = pending.json()
        self.assertFalse(body["allowed"])
        request_id = body["request"]["id"]
        code = body["request"]["code"]

        status = client.get(f"/api/v1/host/rdp/guard/requests/{request_id}", headers=headers)
        self.assertEqual(status.status_code, 200)
        self.assertFalse(status.json()["allowed"])

        approved = client.post(
            "/api/v1/host/rdp/guard/approve-code",
            headers=headers,
            json={"code": code, "confirm": True},
        )
        self.assertEqual(approved.status_code, 200)
        again = client.post(
            "/api/v1/host/rdp/guard/register",
            headers=headers,
            json={"device_id": "phone-9", "client_name": "A065"},
        )
        self.assertTrue(again.json()["allowed"])

    def test_http_non_lanly_skips_challenge_by_default(self) -> None:
        client = self._client()
        headers = self._admin()
        enabled = client.post(
            "/api/v1/host/rdp/guard/enable",
            headers=headers,
            json={"enabled": True, "confirm": True},
        )
        self.assertEqual(enabled.status_code, 200)
        local = client.post(
            "/api/v1/host/rdp/guard/register",
            headers=headers,
            json={"device_id": "lan-1", "client_name": "LANPC"},
        )
        self.assertEqual(local.status_code, 200)
        self.assertTrue(local.json()["allowed"])
        lanly = client.post(
            "/api/v1/host/rdp/guard/register",
            headers=self._lanly(),
            json={"device_id": "wan-1", "client_name": "WANPC"},
        )
        self.assertFalse(lanly.json()["allowed"])

    def test_http_settings_skip_off_challenges_local(self) -> None:
        client = self._client()
        headers = self._admin()
        client.post(
            "/api/v1/host/rdp/guard/enable",
            headers=headers,
            json={"enabled": True, "confirm": True},
        )
        denied = client.post(
            "/api/v1/host/rdp/guard/settings",
            headers=headers,
            json={"skip_local_direct": False},
        )
        self.assertEqual(denied.status_code, 400)
        saved = client.post(
            "/api/v1/host/rdp/guard/settings",
            headers=headers,
            json={"skip_local_direct": False, "confirm": True},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertFalse(saved.json()["skip_local_direct"])
        listed = client.get("/api/v1/host/rdp/guard", headers=headers)
        self.assertFalse(listed.json()["skip_local_direct"])
        local = client.post(
            "/api/v1/host/rdp/guard/register",
            headers=headers,
            json={"device_id": "lan-2", "client_name": "LANPC2"},
        )
        self.assertFalse(local.json()["allowed"])

    def test_guard_requires_auth(self) -> None:
        client = self._client()
        self.assertEqual(client.get("/api/v1/host/rdp/guard").status_code, 401)
        self.assertEqual(
            client.post("/api/v1/host/rdp/guard/settings", json={"skip_local_direct": False, "confirm": True}).status_code,
            401,
        )

    def _rdp_session(self, *, session_id: int, address: str, client_name: str) -> dict:
        return {
            "session_id": session_id,
            "username": "Administrator",
            "session_name": "RDP-Tcp#1",
            "client_name": client_name,
            "client_address": address,
            "state": "Active",
            "protected": False,
        }

    def test_enforce_skips_lan_when_option_on(self) -> None:
        from app.clients.rdp_guard import enforce_sessions, set_enabled

        set_enabled(True)
        sessions = {"sessions": [self._rdp_session(session_id=3, address="10.0.0.8", client_name="LANPC")]}
        with (
            patch("app.clients.windows_host.is_windows", return_value=True),
            patch("app.clients.windows_host.list_sessions", return_value=sessions),
            patch("app.clients.windows_host.disconnect_session") as disconnect,
            patch("app.clients.rdp_guard.cloudflared_connected_to_rdp", return_value=False),
        ):
            out = enforce_sessions()
        self.assertEqual(out["blocked"], 0)
        disconnect.assert_not_called()

    def test_enforce_blocks_lanly_native_when_option_on(self) -> None:
        from app.clients.rdp_guard import enforce_sessions, set_enabled, snapshot

        set_enabled(True)
        sessions = {"sessions": [self._rdp_session(session_id=4, address="127.0.0.1", client_name="RemotePC")]}
        with (
            patch("app.clients.windows_host.is_windows", return_value=True),
            patch("app.clients.windows_host.list_sessions", return_value=sessions),
            patch("app.clients.windows_host.disconnect_session") as disconnect,
            patch("app.clients.rdp_guard.cloudflared_connected_to_rdp", return_value=True),
        ):
            out = enforce_sessions()
        self.assertEqual(out["blocked"], 1)
        disconnect.assert_called_once_with(4)
        self.assertEqual(snapshot()["pending_count"], 1)

    def test_enforce_blocks_lan_when_option_off(self) -> None:
        from app.clients.rdp_guard import enforce_sessions, set_enabled, set_skip_local_direct

        set_enabled(True)
        set_skip_local_direct(False)
        sessions = {"sessions": [self._rdp_session(session_id=5, address="10.0.0.8", client_name="LANPC")]}
        with (
            patch("app.clients.windows_host.is_windows", return_value=True),
            patch("app.clients.windows_host.list_sessions", return_value=sessions),
            patch("app.clients.windows_host.disconnect_session") as disconnect,
        ):
            out = enforce_sessions()
        self.assertEqual(out["blocked"], 1)
        disconnect.assert_called_once_with(5)

    def test_enforce_lanly_still_blocked_when_option_off(self) -> None:
        from app.clients.rdp_guard import enforce_sessions, set_enabled, set_skip_local_direct

        set_enabled(True)
        set_skip_local_direct(False)
        sessions = {"sessions": [self._rdp_session(session_id=6, address="127.0.0.1", client_name="RemotePC")]}
        with (
            patch("app.clients.windows_host.is_windows", return_value=True),
            patch("app.clients.windows_host.list_sessions", return_value=sessions),
            patch("app.clients.windows_host.disconnect_session") as disconnect,
        ):
            out = enforce_sessions()
        self.assertEqual(out["blocked"], 1)
        disconnect.assert_called_once_with(6)
