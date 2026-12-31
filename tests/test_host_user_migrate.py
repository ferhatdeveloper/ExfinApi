"""Kullanıcı taşıma: doğrulama, parola sızıntısı yok, terminal yazması kapalı."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import time
import unittest
from base64 import urlsafe_b64encode
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.windows_host import HostAdminError
from app.clients.windows_terminal_codes import refuse_terminal_copy, terminal_copy_status
from app.clients.windows_user_migrate import (
    create_local_user,
    export_contains_secret,
    export_migration_users,
    sanitize_export_user,
    skip_reason_for,
    validate_migration_password,
)
from app.config import get_settings
from app.routers.host_admin import router as host_router


def _b64url(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt(payload: dict, secret: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode("utf-8"), f"{header}.{body}".encode("ascii"), hashlib.sha256).digest()
    return f"{header}.{body}.{_b64url(sig)}"


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(host_router)
    return app


class UserMigrateUnitTests(unittest.TestCase):
    def test_sanitize_drops_password_and_hash(self) -> None:
        row = sanitize_export_user(
            {
                "username": "ofis1",
                "display_name": "Ofis 1",
                "disabled": False,
                "admin": True,
                "password": "should-not-leak",
                "nt_hash": "abcd",
            }
        )
        self.assertEqual(row["username"], "ofis1")
        self.assertTrue(row["admin"])
        self.assertTrue(row["migratable"])
        self.assertNotIn("password", row)
        self.assertNotIn("nt_hash", row)
        self.assertFalse(export_contains_secret({"users": [row]}))

    def test_skip_guest_and_system(self) -> None:
        self.assertIsNotNone(skip_reason_for("Guest"))
        self.assertIsNotNone(skip_reason_for("SYSTEM"))
        self.assertIsNotNone(skip_reason_for("DefaultAccount"))
        self.assertIsNotNone(skip_reason_for("__VMware_Conv_SA__"))
        self.assertIsNone(skip_reason_for("ofis1"))
        self.assertIsNone(skip_reason_for("Administrator"))

    def test_export_hides_system_accounts(self) -> None:
        rows = [
            {"username": "Administrator", "display_name": "Administrator"},
            {"username": "Guest", "display_name": "Guest"},
            {"username": "DefaultAccount", "display_name": "DefaultAccount"},
            {"username": "WDAGUtilityAccount", "display_name": "WDAG"},
            {"username": "__VMware_Conv_SA__", "display_name": "VMware"},
            {"username": "FERHAT", "display_name": "FERHAT"},
        ]
        with patch("app.clients.windows_user_migrate._require_windows"), patch(
            "app.clients.windows_user_migrate._enum_migration_users", return_value=rows
        ):
            payload = export_migration_users()
        names = [row["username"] for row in payload["users"]]
        self.assertEqual(names, ["Administrator", "FERHAT"])
        self.assertEqual(payload["count"], 2)

    def test_password_validation_does_not_echo_secret(self) -> None:
        secret = "super-secret-value-xyz"
        with self.assertRaises(HostAdminError) as ctx:
            validate_migration_password("")
        self.assertNotIn(secret, str(ctx.exception))
        with self.assertRaises(HostAdminError) as ctx2:
            validate_migration_password("x" * 300)
        self.assertNotIn("x" * 20, str(ctx2.exception))
        self.assertEqual(validate_migration_password(secret), secret)

    def test_create_validates_before_windows(self) -> None:
        with self.assertRaises(HostAdminError) as ctx:
            create_local_user("Guest", "ValidPass1")
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(HostAdminError):
            create_local_user("bad;user", "ValidPass1")
        if sys.platform != "win32":
            with self.assertRaises(HostAdminError) as ctx2:
                create_local_user("ofis1", "ValidPass1")
            self.assertEqual(ctx2.exception.status_code, 501)

    def test_export_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            export_migration_users()
        self.assertEqual(ctx.exception.status_code, 501)

    def test_terminal_status_blocked_without_value_name(self) -> None:
        status = terminal_copy_status()
        self.assertFalse(status["copied"])
        self.assertEqual(status["status"], "blocked")
        self.assertIsNone(status["value_name"])
        self.assertFalse(status["value_name_proven"])
        self.assertIn("Software\\LBS", status["registry_path"] or status["message"])
        refused = refuse_terminal_copy()
        self.assertFalse(refused["ok"])
        self.assertFalse(refused["copied"])


class UserMigrateHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(_app())
        cls.settings = get_settings()

    def _admin_headers(self) -> dict[str, str]:
        token = _jwt(
            {
                "sub": "ADMIN",
                "role": "exfin_admin",
                "app_role": "tenant_admin",
                "exp": int(time.time()) + 3600,
            },
            self.settings.jwt_secret,
        )
        return {"Authorization": f"Bearer {token}"}

    def test_export_and_create_require_auth(self) -> None:
        self.assertEqual(self.client.get("/api/v1/host/users/export").status_code, 401)
        self.assertEqual(
            self.client.post(
                "/api/v1/host/users",
                json={"username": "ofis1", "password": "ValidPass1", "confirm": True},
            ).status_code,
            401,
        )
        self.assertEqual(self.client.get("/api/v1/host/migration/terminals").status_code, 401)

    def test_create_requires_confirm(self) -> None:
        secret = "NeverLogThisPass!"
        r = self.client.post(
            "/api/v1/host/users",
            headers=self._admin_headers(),
            json={"username": "ofis1", "password": secret, "confirm": False},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", (r.json().get("detail") or "").lower())
        self.assertNotIn(secret, r.text)

    def test_create_rejects_short_or_blocked_without_echo(self) -> None:
        secret = "NeverLogThisPass!"
        missing = self.client.post(
            "/api/v1/host/users",
            headers=self._admin_headers(),
            json={"username": "ofis1", "password": "", "confirm": True},
        )
        self.assertIn(missing.status_code, (400, 422))
        self.assertNotIn(secret, missing.text)
        guest = self.client.post(
            "/api/v1/host/users",
            headers=self._admin_headers(),
            json={"username": "Guest", "password": secret, "confirm": True},
        )
        self.assertEqual(guest.status_code, 403)
        self.assertNotIn(secret, guest.text)

    def test_create_windows_or_501_and_response_has_no_password(self) -> None:
        secret = "NeverLogThisPass!"
        created = {
            "ok": True,
            "action": "create",
            "created": True,
            "username": "ofis1",
            "message": "Yerel kullanıcı oluşturuldu.",
        }
        with patch("app.routers.host_admin.create_local_user", return_value=created) as mocked:
            with self.assertLogs("app.routers.host_admin", level="INFO") as captured:
                r = self.client.post(
                    "/api/v1/host/users",
                    headers=self._admin_headers(),
                    json={
                        "username": "ofis1",
                        "password": secret,
                        "display_name": "Ofis 1",
                        "disabled": False,
                        "admin": False,
                        "confirm": True,
                    },
                )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["username"], "ofis1")
        self.assertTrue(body["created"])
        self.assertNotIn("password", body)
        self.assertNotIn(secret, r.text)
        self.assertFalse(export_contains_secret(body))
        mocked.assert_called_once()
        args, kwargs = mocked.call_args
        self.assertEqual(args[0], "ofis1")
        self.assertEqual(args[1], secret)
        joined = "\n".join(captured.output)
        self.assertNotIn(secret, joined)

    def test_export_mocked_has_no_secrets(self) -> None:
        payload = {
            "ok": True,
            "count": 1,
            "users": [
                {
                    "username": "ofis1",
                    "display_name": "Ofis 1",
                    "disabled": False,
                    "admin": False,
                    "blocked": False,
                    "migratable": True,
                    "skip_reason": None,
                }
            ],
            "terminals": terminal_copy_status(),
        }
        with patch("app.routers.host_admin.export_migration_users", return_value=payload):
            r = self.client.get("/api/v1/host/users/export", headers=self._admin_headers())
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["users"][0]["username"], "ofis1")
        self.assertFalse(export_contains_secret(body))
        self.assertNotIn("password", r.text.lower())

    def test_export_unmocked_non_windows(self) -> None:
        r = self.client.get("/api/v1/host/users/export", headers=self._admin_headers())
        if sys.platform != "win32":
            self.assertEqual(r.status_code, 501)
        else:
            self.assertEqual(r.status_code, 200)
            self.assertFalse(export_contains_secret(r.json()))

    def test_terminals_blocked_and_write_refused(self) -> None:
        g = self.client.get("/api/v1/host/migration/terminals", headers=self._admin_headers())
        self.assertEqual(g.status_code, 200)
        body = g.json()
        self.assertFalse(body["copied"])
        self.assertEqual(body["status"], "blocked")
        self.assertIsNone(body["value_name"])
        denied = self.client.post(
            "/api/v1/host/migration/terminals",
            headers=self._admin_headers(),
            json={"confirm": False},
        )
        self.assertEqual(denied.status_code, 400)
        refused = self.client.post(
            "/api/v1/host/migration/terminals",
            headers=self._admin_headers(),
            json={"confirm": True},
        )
        self.assertEqual(refused.status_code, 409)
        self.assertIn("kanıtlanmadı", str(refused.json().get("detail") or ""))


if __name__ == "__main__":
    unittest.main()
