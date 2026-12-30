"""RDP koruması: varsayılan kapalı, açıkken şifre yetmez, kod ile onay."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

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

    def test_default_disabled_and_register_whitelists(self) -> None:
        from app.clients.rdp_guard import is_allowed, register_device, snapshot

        self.assertFalse(snapshot()["enabled"])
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

    def test_http_guard_flow(self) -> None:
        client = self._client()
        headers = self._admin()
        listed = client.get("/api/v1/host/rdp/guard", headers=headers)
        self.assertEqual(listed.status_code, 200)
        self.assertFalse(listed.json()["enabled"])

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

    def test_guard_requires_auth(self) -> None:
        client = self._client()
        self.assertEqual(client.get("/api/v1/host/rdp/guard").status_code, 401)
