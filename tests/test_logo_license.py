"""Logo SYS lisans yenileme: yol, kimlik, servis eşlemesi, confirm."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.logo_license import (
    find_sys_exe,
    is_license_related_service,
    overview,
    save_sys_admin,
    start_renew,
)
from app.clients.windows_host import HostAdminError
from app.config import get_settings
from app.routers.host_admin import router as host_router
from tests.test_host_admin import _jwt


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(host_router)
    return app


class LogoLicenseUnitTests(unittest.TestCase):
    def test_find_sys_prefers_wings_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LOBJECTS.dll").write_text("x", encoding="utf-8")
            (root / "Go3sys.exe").write_text("x", encoding="utf-8")
            (root / "TigerWingsSys.exe").write_text("x", encoding="utf-8")
            found = find_sys_exe(root)
            self.assertIsNotNone(found)
            self.assertEqual(found.name, "TigerWingsSys.exe")

    def test_find_sys_falls_back_to_sys_glob(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "CustomSys.exe").write_text("x", encoding="utf-8")
            found = find_sys_exe(root)
            self.assertIsNotNone(found)
            self.assertEqual(found.name, "CustomSys.exe")

    def test_license_service_markers(self) -> None:
        self.assertTrue(is_license_related_service("LBS", "Logo License Manager"))
        self.assertTrue(is_license_related_service("LogoTigerWings", "Logo Tiger Wings Server"))
        self.assertFalse(is_license_related_service("ExfinApi", "EXFIN API"))
        self.assertFalse(is_license_related_service("Spooler", "Print Spooler"))

    def test_save_credentials_never_returns_password(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secrets = Path(tmp) / "logo_sys_admin.json"
            with patch("app.clients.logo_license.secrets_path", return_value=secrets):
                saved = save_sys_admin("SYSADMIN", "secret-pass")
            self.assertEqual(saved["username"], "SYSADMIN")
            self.assertTrue(saved["has_password"])
            self.assertNotIn("password", saved)
            raw = json.loads(secrets.read_text(encoding="utf-8"))
            self.assertNotIn("password", raw)
            self.assertTrue(str(raw.get("password_encrypted") or "").startswith("enc:v1:"))
            blob = json.dumps(saved)
            self.assertNotIn("secret-pass", blob)

    def test_overview_omits_password(self) -> None:
        data = overview()
        creds = data.get("credentials") or {}
        self.assertNotIn("password", creds)
        self.assertIn("has_password", creds)
        self.assertIn("job", data)

    def test_renew_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            start_renew()
        self.assertEqual(ctx.exception.status_code, 501)


class LogoLicenseApiTests(unittest.TestCase):
    def setUp(self) -> None:
        get_settings.cache_clear()
        self.settings = get_settings()
        self.client = TestClient(_app())

    def tearDown(self) -> None:
        get_settings.cache_clear()

    def _admin_headers(self) -> dict[str, str]:
        token = _jwt(
            {
                "sub": "ADMIN",
                "role": "exfin_admin",
                "app_role": "exfin_admin",
            },
            self.settings.jwt_secret,
        )
        return {"Authorization": f"Bearer {token}"}

    def test_status_requires_auth(self) -> None:
        r = self.client.get("/api/v1/host/logo-license")
        self.assertEqual(r.status_code, 401)

    def test_renew_requires_confirm(self) -> None:
        r = self.client.post(
            "/api/v1/host/logo-license/renew",
            headers=self._admin_headers(),
            json={"confirm": False},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", (r.json().get("detail") or "").lower())

    def test_status_ok_without_password_field(self) -> None:
        r = self.client.get("/api/v1/host/logo-license", headers=self._admin_headers())
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("job", body)
        creds = body.get("credentials") or {}
        self.assertNotIn("password", creds)
        self.assertIn("has_password", creds)


if __name__ == "__main__":
    unittest.main()
