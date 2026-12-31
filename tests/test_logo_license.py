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
    _finish_job,
    find_sys_exe,
    is_license_related_service,
    load_state,
    overview,
    save_sys_admin,
    start_renew,
    work_dir,
)
from app.clients.logo_license_ui import (
    altgr_combo,
    escape_send_keys,
    license_renew_altgr_combos,
    license_renew_shortcut_letters,
    public_result,
    should_send_second_altgr_t,
)
from app.clients.logo_license_vision import classify_screen, find_phrase_point, fold_text, looks_like_sys_login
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

    def test_escape_send_keys_keeps_password_literals(self) -> None:
        self.assertEqual(escape_send_keys("a+b^c"), "a{+}b{^}c")
        self.assertEqual(escape_send_keys("plain"), "plain")

    def test_altgr_combo_uses_ctrl_alt(self) -> None:
        self.assertEqual(altgr_combo("Y"), "^%y")
        self.assertEqual(altgr_combo("l"), "^%l")
        self.assertEqual(altgr_combo("T"), "^%t")
        self.assertEqual(altgr_combo(""), "")
        self.assertNotEqual(altgr_combo("y"), "%y")
        self.assertNotEqual(altgr_combo("y"), "y")

    def test_license_renew_shortcut_order_and_altgr(self) -> None:
        self.assertEqual(license_renew_shortcut_letters(), ("y", "l", "t"))
        self.assertEqual(license_renew_altgr_combos(), ("^%y", "^%l", "^%t"))
        for combo in license_renew_altgr_combos():
            self.assertTrue(combo.startswith("^%"))
            self.assertFalse(combo.startswith("%") and not combo.startswith("^%"))

    def test_try_altgr_sends_y_then_l_then_t(self) -> None:
        from app.clients import logo_license_ui as ui

        letters: list[str] = []
        window = object()
        with patch.object(ui, "_focus"), patch.object(
            ui, "_looks_login_screen", return_value=False
        ), patch.object(ui, "_send_altgr_letter", side_effect=letters.append), patch.object(
            ui.time, "sleep"
        ), patch.object(ui, "_read_screen", return_value={"text": ""}), patch.object(
            ui, "_renew_started", return_value=True
        ):
            self.assertTrue(ui._try_altgr_license_renew(window))
        self.assertEqual(letters, ["y", "l", "t"])

    def test_send_altgr_letter_uses_ctrl_alt_combo(self) -> None:
        import types

        from app.clients import logo_license_ui as ui

        sent: list[str] = []
        fake_keyboard = types.SimpleNamespace(send_keys=sent.append)
        fake_pywinauto = types.ModuleType("pywinauto")
        fake_pywinauto.keyboard = fake_keyboard
        with patch.dict(
            sys.modules,
            {"pywinauto": fake_pywinauto, "pywinauto.keyboard": fake_keyboard},
        ):
            ui._send_altgr_letter("y")
            ui._send_altgr_letter("l")
            ui._send_altgr_letter("t")
        self.assertEqual(sent, ["^%y", "^%l", "^%t"])

    def test_open_license_renew_tries_altgr_before_menu(self) -> None:
        from app.clients import logo_license_ui as ui

        window = unittest.mock.Mock()
        with patch.object(ui, "_focus"), patch.object(
            ui, "_looks_login_screen", return_value=False
        ), patch.object(ui, "_try_altgr_license_renew", return_value=True) as shortcut:
            self.assertTrue(ui._open_license_renew(window, {}))
        shortcut.assert_called_once_with(window, {})
        window.menu_select.assert_not_called()

    def test_open_license_renew_falls_back_when_shortcut_fails(self) -> None:
        from app.clients import logo_license_ui as ui

        window = unittest.mock.Mock()
        window.menu_select.return_value = None
        with patch.object(ui, "_focus"), patch.object(
            ui, "_looks_login_screen", return_value=False
        ), patch.object(ui, "_try_altgr_license_renew", return_value=False), patch.object(
            ui.time, "sleep"
        ), patch.object(
            ui, "_read_screen", return_value={"text": "lisans yenileme işlemini şimdi yapmak"}
        ), patch.object(ui, "_renew_dialog_visible", return_value=True):
            self.assertTrue(ui._open_license_renew(window, {}))
        window.menu_select.assert_called()

    def test_powershell_altgr_shortcut_then_fallback(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts" / "logo_sys_license_renew.ps1"
        text = script.read_text(encoding="utf-8")
        self.assertIn('return ("^%" + $ch)', text)
        self.assertIn('$letters = @("y", "l", "t")', text)
        y_at = text.find("Send-LicenseRenewShortcut")
        menu_at = text.find('Invoke-Named $win @("Yönetim"')
        self.assertGreater(y_at, 0)
        self.assertGreater(menu_at, 0)
        self.assertLess(y_at, menu_at)
        self.assertIn("Yönetim", text)
        self.assertIn("Lisans Yenileme", text)

    def test_login_screen_skips_altgr_shortcut(self) -> None:
        from app.clients import logo_license_ui as ui

        letters: list[str] = []
        window = object()
        with patch.object(ui, "_looks_login_screen", return_value=True), patch.object(
            ui, "_send_altgr_letter", side_effect=letters.append
        ):
            self.assertFalse(ui._try_altgr_license_renew(window, {"text": "Kullanıcı Şifre"}))
            self.assertFalse(ui._open_license_renew(window, {"text": "Kullanıcı Şifre"}))
        self.assertEqual(letters, [])

    def test_second_altgr_t_skipped_on_error(self) -> None:
        self.assertTrue(should_send_second_altgr_t("success"))
        self.assertTrue(should_send_second_altgr_t(""))
        self.assertFalse(should_send_second_altgr_t("error"))

        from app.clients import logo_license_ui as ui

        sent: list[str] = []
        window = object()
        with patch.object(ui.time, "sleep"), patch.object(
            ui, "_find_sys_window", return_value=window
        ), patch.object(ui, "_read_screen", return_value={"text": "lisans hata 121"}), patch.object(
            ui, "_classify_visible", return_value=("error", "lisans hata 121")
        ), patch.object(ui, "_send_altgr_letter", side_effect=sent.append):
            kind, matched, _screen = ui._post_complete_second_altgr_t(window, {})
        self.assertEqual(kind, "error")
        self.assertEqual(matched, "lisans hata 121")
        self.assertEqual(sent, [])

    def test_second_altgr_t_sent_when_no_error(self) -> None:
        from app.clients import logo_license_ui as ui

        sent: list[str] = []
        window = object()
        with patch.object(ui.time, "sleep"), patch.object(
            ui, "_find_sys_window", return_value=window
        ), patch.object(ui, "_read_screen", return_value={"text": "başarıyla tamamlandı"}), patch.object(
            ui, "_classify_visible", return_value=("success", "başarıyla tamamlandı")
        ), patch.object(ui, "_looks_login_screen", return_value=False), patch.object(
            ui, "_focus"
        ), patch.object(ui, "_send_altgr_letter", side_effect=sent.append):
            kind, _matched, _screen = ui._post_complete_second_altgr_t(window, {})
        self.assertEqual(kind, "success")
        self.assertEqual(sent, ["t"])

    def test_powershell_second_altgr_t_after_success(self) -> None:
        script = Path(__file__).resolve().parents[1] / "scripts" / "logo_sys_license_renew.ps1"
        text = script.read_text(encoding="utf-8")
        success_at = text.find("if ($successSeen)")
        wait_at = text.find("Start-Sleep -Milliseconds 1500", success_at)
        error_at = text.find("$errTxt = Find-RenewErrorText", success_at)
        second_t = text.find('Send-AltGrLetter "t"', success_at)
        self.assertGreater(success_at, 0)
        self.assertGreater(wait_at, success_at)
        self.assertGreater(error_at, wait_at)
        self.assertGreater(second_t, error_at)
        self.assertIn("Test-LoginScreen", text)
        self.assertIn("^%", text)

    def test_screen_text_classifies_renew_dialogs(self) -> None:
        self.assertEqual(fold_text("Şifre"), "sifre")
        self.assertEqual(
            classify_screen("Lisans yenileme işleminiz başarıyla tamamlandı."),
            "success",
        )
        self.assertEqual(
            classify_screen("Lisans yenileme islemini simdi yapmak istiyor musunuz?"),
            "confirm",
        )
        self.assertEqual(classify_screen("Kullanıcı  Şifre  Giriş"), "login")
        self.assertTrue(looks_like_sys_login("Kullanıcı  Şifre  Dil  Giriş Yap  Vazgeç"))
        self.assertFalse(looks_like_sys_login("Yönetim  Lisans Yenileme"))
        self.assertEqual(classify_screen("Yönetim  Lisans Yenileme"), "main")

    def test_ocr_words_find_menu_phrase(self) -> None:
        point = find_phrase_point(
            [
                {"text": "Dosya", "x": 10, "y": 8, "w": 40, "h": 16},
                {"text": "Yönetim", "x": 60, "y": 8, "w": 54, "h": 16},
                {"text": "Lisans", "x": 70, "y": 40, "w": 42, "h": 16},
                {"text": "Yenileme", "x": 116, "y": 40, "w": 60, "h": 16},
            ],
            ("Lisans Yenileme",),
        )
        self.assertEqual(point, (123, 48))

    def test_public_result_strips_password(self) -> None:
        cleaned = public_result(
            {
                "ok": False,
                "status": "failed",
                "password": "secret-pass",
                "detail": "x" * 300,
            }
        )
        self.assertNotIn("password", cleaned)
        self.assertNotIn("secret-pass", json.dumps(cleaned))
        self.assertEqual(len(cleaned["detail"]), 240)

    def test_work_dir_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict("os.environ", {"EXFIN_LICENSE_WORK_DIR": tmp}):
                self.assertEqual(work_dir(), Path(tmp))

    def test_renew_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            start_renew()
        self.assertEqual(ctx.exception.status_code, 501)

    def test_finish_job_asks_restart_only_after_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "logo_license_state.json"
            job_file = Path(tmp) / "logo_license_job.json"
            with patch.dict("os.environ", {"EXFIN_LICENSE_WORK_DIR": tmp}), patch(
                "app.clients.logo_license.state_path",
                return_value=state_file,
            ), patch(
                "app.clients.logo_license.job_path",
                return_value=job_file,
            ), patch(
                "app.clients.logo_license.license_service_candidates",
                return_value=[{"name": "LBS", "display_name": "Logo License Manager"}],
            ), patch("app.clients.logo_license.restart_windows_service") as restart:
                _finish_job({"ok": True, "message": "Lisans yenileme tamamlandı."})
                success = load_state()
                self.assertTrue(success.get("ask_restart_services"))
                self.assertEqual(success.get("status"), "success")
                restart.assert_not_called()

                _finish_job({"ok": False, "message": "Lisans yenileme hata verdi."})
                failed = load_state()
                self.assertFalse(failed.get("ask_restart_services"))
                self.assertEqual(failed.get("status"), "failed")
                self.assertEqual(failed.get("restart_candidates") or [], [])
                restart.assert_not_called()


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
