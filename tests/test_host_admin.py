"""Host admin: Mac/Linux 501, auth zorunlu, confirm bayrağı, servis koruması."""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import time
import unittest
from base64 import urlsafe_b64encode
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.windows_host import (
    HostAdminError,
    is_api_self_service,
    is_blocked_account,
    is_hidden_list_account,
    is_critical_os_service,
    list_local_users,
    list_sessions,
    list_windows_services,
    normalize_service_name,
    normalize_username,
    performance_snapshot,
    restart_server,
    restart_windows_service,
    set_local_password,
    status,
    _network_bps,
)
from app.config import get_settings
from app.middleware.host_admin import identity_is_host_admin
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


class HostAdminUnitTests(unittest.TestCase):
    def test_status_reports_platform(self) -> None:
        st = status()
        self.assertIn("windows", st)
        self.assertEqual(st["windows"], sys.platform == "win32")
        if sys.platform != "win32":
            self.assertFalse(st["ok"])
            self.assertIn("Windows", st.get("error") or "")

    def test_non_windows_sessions_raise(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            list_sessions()
        self.assertEqual(ctx.exception.status_code, 501)

    def test_non_windows_restart_and_password(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            restart_server(delay_sec=10)
        self.assertEqual(ctx.exception.status_code, 501)
        with self.assertRaises(HostAdminError) as ctx2:
            set_local_password("Administrator", "not-logged")
        self.assertEqual(ctx2.exception.status_code, 501)

    def test_non_windows_services_raise(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            list_windows_services()
        self.assertEqual(ctx.exception.status_code, 501)
        with self.assertRaises(HostAdminError) as ctx2:
            restart_windows_service("ExfinApiWorker")
        self.assertEqual(ctx2.exception.status_code, 501)

    def test_non_windows_performance_raise(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            performance_snapshot(top=0)
        self.assertEqual(ctx.exception.status_code, 501)

    def test_network_bps_from_adapter_delta(self) -> None:
        payload = {
            "rx1": 1000,
            "tx1": 2000,
            "rx2": 1250,
            "tx2": 2100,
            "elapsed_sec": 0.25,
        }
        fake = SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
        with patch("app.clients.windows_host._run", return_value=fake):
            net_in, net_out = _network_bps(sample_sec=0.18)
        self.assertEqual(net_in, int(250 * 8 / 0.25))
        self.assertEqual(net_out, int(100 * 8 / 0.25))

    def test_network_bps_failure_returns_zero(self) -> None:
        fake = SimpleNamespace(returncode=1, stdout="", stderr="Get-NetAdapterStatistics failed")
        with patch("app.clients.windows_host._run", return_value=fake):
            self.assertEqual(_network_bps(), (0, 0))
        with patch("app.clients.windows_host._run", side_effect=OSError("powershell missing")):
            self.assertEqual(_network_bps(), (0, 0))

    def test_username_and_blocked(self) -> None:
        self.assertEqual(normalize_username("Administrator"), "Administrator")
        self.assertTrue(is_blocked_account("SYSTEM"))
        self.assertTrue(is_blocked_account(r"NT AUTHORITY\SYSTEM"))
        with self.assertRaises(HostAdminError):
            normalize_username("bad;user")

    def test_hidden_list_accounts(self) -> None:
        hidden = [
            "Guest",
            "DefaultAccount",
            "WDAGUtilityAccount",
            "__VMware_Conv_SA__",
            "defaultuser0",
            "defaultuser100000",
            r"HOST\Guest",
        ]
        for name in hidden:
            self.assertTrue(is_hidden_list_account(name), name)
        for name in ("Administrator", "BAGDAD", "FERHAT", "MEPA", "SERKAN", "VELI"):
            self.assertFalse(is_hidden_list_account(name), name)

    def test_list_local_users_hides_system_accounts(self) -> None:
        rows = [
            {"username": "Administrator", "blocked": False},
            {"username": "Guest", "blocked": False},
            {"username": "DefaultAccount", "blocked": False},
            {"username": "WDAGUtilityAccount", "blocked": False},
            {"username": "__VMware_Conv_SA__", "blocked": False},
            {"username": "FERHAT", "blocked": False},
        ]
        with patch("app.clients.windows_host._require_windows"), patch(
            "app.clients.windows_host._net_user_enum", return_value=rows
        ):
            payload = list_local_users()
        names = [row["username"] for row in payload["users"]]
        self.assertEqual(names, ["Administrator", "FERHAT"])
        self.assertEqual(payload["count"], 2)

    def test_service_names_and_flags(self) -> None:
        self.assertEqual(normalize_service_name("ExfinApi"), "ExfinApi")
        self.assertEqual(
            normalize_service_name("SQL Server (MSSQLSERVER)"),
            "SQL Server (MSSQLSERVER)",
        )
        with self.assertRaises(HostAdminError):
            normalize_service_name("bad;svc")
        self.assertTrue(is_api_self_service("ExfinApi"))
        self.assertTrue(is_api_self_service("ExfinInsightApi"))
        self.assertFalse(is_api_self_service("ExfinApiWorker"))
        self.assertFalse(is_critical_os_service("ExfinCloudflared"))
        self.assertTrue(is_critical_os_service("RpcSs"))

    def test_admin_identity(self) -> None:
        self.assertTrue(identity_is_host_admin({"role": "exfin_admin", "sub": "x"}))
        self.assertTrue(identity_is_host_admin({"sub": "ADMIN", "role": "exfin_user"}))
        self.assertFalse(identity_is_host_admin({"role": "exfin_user", "sub": "AYSE"}))


class HostAdminHttpTests(unittest.TestCase):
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

    def test_status_requires_auth_even_if_auth_required_false(self) -> None:
        r = self.client.get("/api/v1/host/status")
        self.assertEqual(r.status_code, 401)

    def test_user_jwt_forbidden(self) -> None:
        token = _jwt(
            {
                "sub": "AYSE",
                "role": "exfin_user",
                "app_role": "user",
                "exp": int(time.time()) + 3600,
            },
            self.settings.jwt_secret,
        )
        r = self.client.get(
            "/api/v1/host/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r.status_code, 403)

    def test_admin_jwt_status_ok_or_non_windows(self) -> None:
        r = self.client.get("/api/v1/host/status", headers=self._admin_headers())
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("windows", body)
        self.assertIn("server", body)
        self.assertIn("hostname", body["server"])
        self.assertIn("tenant_code", body["server"])
        self.assertIn("server_id", body["server"])
        self.assertEqual(body["server"].get("host_admin_base"), "/api/v1/host")
        if sys.platform != "win32":
            s = self.client.get("/api/v1/host/sessions", headers=self._admin_headers())
            self.assertEqual(s.status_code, 501)
            svc = self.client.get("/api/v1/host/services", headers=self._admin_headers())
            self.assertEqual(svc.status_code, 501)

    def test_restart_requires_confirm(self) -> None:
        r = self.client.post(
            "/api/v1/host/restart",
            headers=self._admin_headers(),
            json={"confirm": False, "delay_sec": 15},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", (r.json().get("detail") or "").lower())

    def test_service_restart_requires_confirm(self) -> None:
        r = self.client.post(
            "/api/v1/host/services/ExfinApiWorker/restart",
            headers=self._admin_headers(),
            json={"confirm": False},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", (r.json().get("detail") or "").lower())

    def test_critical_service_requires_extra_confirm(self) -> None:
        r = self.client.post(
            "/api/v1/host/services/RpcSs/restart",
            headers=self._admin_headers(),
            json={"confirm": True, "confirm_critical": False},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm_critical", (r.json().get("detail") or "").lower())

    def test_services_unauthenticated(self) -> None:
        r = self.client.get("/api/v1/host/services")
        self.assertEqual(r.status_code, 401)

    def test_inventory_requires_auth_and_windows(self) -> None:
        for path in (
            "/api/v1/host/updates",
            "/api/v1/host/events",
            "/api/v1/host/antivirus",
            "/api/v1/host/backups",
            "/api/v1/host/network",
        ):
            denied = self.client.get(path)
            self.assertEqual(denied.status_code, 401, path)
            authed = self.client.get(path, headers=self._admin_headers())
            if sys.platform != "win32":
                self.assertEqual(authed.status_code, 501, path)
            else:
                self.assertIn(authed.status_code, (200, 400, 403), path)

    def test_performance_json_includes_network_bps(self) -> None:
        snap = {
            "ok": True,
            "hostname": "lab-host",
            "uptime_sec": 12,
            "cpu_percent": 1.5,
            "memory": {"percent": 10},
            "disks": [],
            "top_processes": [],
            "net_in_bps": 8000,
            "net_out_bps": 1600,
        }
        with patch("app.routers.host_admin.performance_snapshot", return_value=snap):
            r = self.client.get("/api/v1/host/performance", headers=self._admin_headers())
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("net_in_bps", body)
        self.assertIn("net_out_bps", body)
        self.assertEqual(body["net_in_bps"], 8000)
        self.assertEqual(body["net_out_bps"], 1600)
        self.assertIsInstance(body["net_in_bps"], int)
        self.assertIsInstance(body["net_out_bps"], int)

    def test_performance_requires_windows_when_unmocked(self) -> None:
        r = self.client.get("/api/v1/host/performance", headers=self._admin_headers())
        if sys.platform != "win32":
            self.assertEqual(r.status_code, 501)
        else:
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertIn("net_in_bps", body)
            self.assertIn("net_out_bps", body)
            self.assertIsInstance(body["net_in_bps"], int)
            self.assertIsInstance(body["net_out_bps"], int)


if __name__ == "__main__":
    unittest.main()
