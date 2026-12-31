"""Serveria RDP: aynı kullanıcının kopuk oturumları tekilleşir, başkasına dokunulmaz."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.rdp_session_reuse import (
    enable_single_session_per_user,
    plan_user_session_reuse,
    prepare_user_rdp_session,
    session_belongs_to_user,
)
from app.clients.windows_host import HostAdminError
from app.routers.host_admin import router as host_router
from tests.test_host_admin import _jwt
from app.config import get_settings


def _session(
    session_id: int,
    username: str,
    state: str,
    *,
    account: str = "",
    protected: bool = False,
    can_logoff: bool = True,
    state_code: int | None = None,
) -> dict:
    row = {
        "session_id": session_id,
        "username": username,
        "account": account or username,
        "state": state,
        "protected": protected,
        "can_logoff": can_logoff,
    }
    if state_code is not None:
        row["state_code"] = state_code
    return row


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(host_router)
    return app


class SessionReusePlanTests(unittest.TestCase):
    def test_keeps_oldest_disconnected_and_logs_off_extras_of_same_user(self) -> None:
        sessions = [
            _session(0, "", "Disconnected", protected=True, can_logoff=False),
            _session(2, "FERHAT", "Disconnected", state_code=4),
            _session(3, "FERHAT", "Disconnected", state_code=4),
            _session(4, "FERHAT", "Disconnected", state_code=4),
            _session(5, "AYSE", "Disconnected", state_code=4),
        ]
        plan = plan_user_session_reuse(sessions, r"HOST\FERHAT")
        self.assertEqual(plan["keep_session_id"], 2)
        self.assertTrue(plan["reuse"])
        self.assertEqual(plan["logoff_session_ids"], [3, 4])
        self.assertNotIn(5, plan["logoff_session_ids"])

    def test_keeps_active_session_and_clears_disconnected_extras(self) -> None:
        sessions = [
            _session(2, "rdpuser", "Active", state_code=0),
            _session(3, "rdpuser", "Disconnected", state_code=4),
            _session(6, "other", "Disconnected", state_code=4),
        ]
        plan = plan_user_session_reuse(sessions, "rdpuser")
        self.assertEqual(plan["keep_session_id"], 2)
        self.assertEqual(plan["logoff_session_ids"], [3])

    def test_does_not_log_off_other_users_or_active_sessions(self) -> None:
        sessions = [
            _session(2, "FERHAT", "Active", state_code=0),
            _session(3, "AYSE", "Active", state_code=0),
            _session(4, "AYSE", "Disconnected", state_code=4),
        ]
        plan = plan_user_session_reuse(sessions, "FERHAT")
        self.assertEqual(plan["keep_session_id"], 2)
        self.assertEqual(plan["logoff_session_ids"], [])
        self.assertFalse(session_belongs_to_user(sessions[1], "FERHAT"))

    def test_single_disconnected_session_is_reused(self) -> None:
        plan = plan_user_session_reuse(
            [_session(7, "FERHAT", "Disconnected", state_code=4)],
            "FERHAT",
        )
        self.assertEqual(plan["keep_session_id"], 7)
        self.assertEqual(plan["logoff_session_ids"], [])
        self.assertTrue(plan["reuse"])


class SessionReusePrepareTests(unittest.TestCase):
    def test_prepare_logs_off_only_same_user_extras(self) -> None:
        sessions = {
            "ok": True,
            "sessions": [
                _session(2, "FERHAT", "Disconnected", state_code=4),
                _session(3, "FERHAT", "Disconnected", state_code=4),
                _session(8, "AYSE", "Disconnected", state_code=4),
            ],
        }
        logged: list[int] = []

        def _logoff(session_id: int) -> dict:
            logged.append(session_id)
            return {"ok": True, "action": "logoff"}

        with patch("app.clients.rdp_session_reuse.is_windows", return_value=True), patch(
            "app.clients.rdp_session_reuse.list_sessions", return_value=sessions
        ), patch("app.clients.rdp_session_reuse.logoff_session", side_effect=_logoff), patch(
            "app.clients.rdp_session_reuse.enable_single_session_per_user",
            return_value={"applied": True, "value": 1},
        ):
            result = prepare_user_rdp_session("FERHAT")
        self.assertEqual(result["keep_session_id"], 2)
        self.assertEqual(result["logged_off"], [3])
        self.assertEqual(logged, [3])
        self.assertEqual(result["close_behavior"], "disconnect")

    def test_prepare_non_windows_raises(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            prepare_user_rdp_session("FERHAT")
        self.assertEqual(ctx.exception.status_code, 501)

    def test_single_session_helper_skips_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        result = enable_single_session_per_user()
        self.assertFalse(result["applied"])
        self.assertEqual(result["reason"], "not_windows")

    def test_reuse_module_does_not_touch_licensing(self) -> None:
        text = Path(__file__).resolve().parents[1].joinpath(
            "app", "clients", "rdp_session_reuse.py"
        ).read_text(encoding="utf-8")
        self.assertNotIn("RCM", text)
        self.assertNotIn("LicenseServers", text)
        self.assertIn("fSingleSessionPerUser", text)
        self.assertIn("_TS_POLICY", text)


class SessionReuseHttpTests(unittest.TestCase):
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

    def test_prepare_requires_auth(self) -> None:
        denied = self.client.post("/api/v1/host/rdp/prepare", json={"username": "FERHAT"})
        self.assertEqual(denied.status_code, 401)

    def test_prepare_non_windows(self) -> None:
        response = self.client.post(
            "/api/v1/host/rdp/prepare",
            headers=self._admin_headers(),
            json={"username": "FERHAT"},
        )
        if sys.platform != "win32":
            self.assertEqual(response.status_code, 501)
        else:
            self.assertIn(response.status_code, (200, 400, 403))

    def test_web_close_path_only_shuts_down_client(self) -> None:
        client_js = Path(__file__).resolve().parents[1].joinpath(
            "app", "static", "rdp", "client.js"
        ).read_text(encoding="utf-8")
        self.assertIn("current.shutdown()", client_js)
        self.assertIn("pagehide", client_js)
        self.assertIn("Windows oturumu logoff olmaz", client_js)
