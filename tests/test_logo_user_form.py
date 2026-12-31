"""LogoUserForm.xml seri okuma ve lisans destek e-posta taslağı."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.host_backup import smtp_settings_complete
from app.clients.logo_user_form import (
    SUPPORT_TO,
    SUPPORT_TO_EMAIL,
    build_support_mail,
    find_user_form_path,
    parse_user_form,
    send_support_mail,
    support_mail_draft,
)
from app.clients.windows_host import HostAdminError
from app.config import get_settings
from app.routers.host_admin import router as host_router
from tests.test_host_admin import _jwt

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<values>
	<form uid="6">
	</form>
	<form uid="3">
		<v id="1" val="038EI6P5D5FFE6594AYTFCSP33"/>
		<v id="2" val="SOFTWORLD COMPANY"/>
		<v id="3" val="7503642727"/>
		<v id="4" val="ITALIAN CITY 1 NO :165 ERBIL IRAQ"/>
		<v id="5" val="IRAK"/>
		<v id="6" val="ERBİL"/>
		<v id="7" val=""/>
		<v id="8" val="INT9106217711"/>
		<v id="9" val="YURTDIŞI"/>
		<v id="10" val=""/>
	</form>
</values>
"""


class LogoUserFormParseTests(unittest.TestCase):
    def test_sample_shape_reads_serial_and_skips_empty_form(self) -> None:
        parsed = parse_user_form(SAMPLE_XML)
        self.assertEqual(parsed["serials"], ["038EI6P5D5FFE6594AYTFCSP33"])
        self.assertEqual(parsed["company_names"], ["SOFTWORLD COMPANY"])

    def test_empty_serial_is_skipped(self) -> None:
        xml = """<values>
          <form uid="3"><v id="1" val=""/><v id="2" val="ACME"/></form>
          <form uid="3"><v id="1" val="AAA111"/><v id="2" val="ACME"/></form>
        </values>"""
        parsed = parse_user_form(xml)
        self.assertEqual(parsed["serials"], ["AAA111"])

    def test_all_form_serials_are_collected(self) -> None:
        xml = """<values>
          <form uid="3"><v id="1" val="SERI-1"/><v id="2" val="FIRMA A"/></form>
          <form uid="3"><v id="1" val="SERI-2"/><v id="2" val="FIRMA B"/></form>
        </values>"""
        parsed = parse_user_form(xml)
        self.assertEqual(parsed["serials"], ["SERI-1", "SERI-2"])
        self.assertEqual(parsed["company_names"], ["FIRMA A", "FIRMA B"])

    def test_draft_omits_tax_and_address(self) -> None:
        parsed = parse_user_form(SAMPLE_XML)
        mail = build_support_mail(parsed["serials"], parsed["company_names"])
        self.assertEqual(mail["to"], SUPPORT_TO)
        self.assertEqual(mail["to_email"], SUPPORT_TO_EMAIL)
        self.assertIn("038EI6P5D5FFE6594AYTFCSP33", mail["body"])
        self.assertIn("SOFTWORLD COMPANY", mail["body"])
        self.assertIn("kontrol edilmesini rica ederim", mail["body"])
        self.assertNotIn("7503642727", mail["body"])
        self.assertNotIn("ITALIAN CITY", mail["body"])
        self.assertNotIn("ERBİL", mail["body"])
        self.assertTrue(mail["mailto"].startswith(f"mailto:{SUPPORT_TO_EMAIL}"))

    def test_no_serial_does_not_build_mail(self) -> None:
        with self.assertRaises(HostAdminError) as ctx:
            build_support_mail([], ["ACME"])
        self.assertEqual(ctx.exception.status_code, 404)

    def test_finds_file_under_known_logo_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            nested = root / "alt"
            nested.mkdir()
            target = nested / "LogoUserForm.xml"
            target.write_text(SAMPLE_XML, encoding="utf-8")
            found = find_user_form_path(root)
            self.assertEqual(found, target)

    def test_missing_file_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(HostAdminError) as ctx:
                find_user_form_path(Path(tmp))
            self.assertEqual(ctx.exception.status_code, 404)

    def test_support_mail_draft_from_sample_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LogoUserForm.xml").write_text(SAMPLE_XML, encoding="utf-8")
            draft = support_mail_draft(root)
            self.assertTrue(draft["ok"])
            self.assertEqual(draft["serials"], ["038EI6P5D5FFE6594AYTFCSP33"])
            self.assertEqual(draft["company_name"], "SOFTWORLD COMPANY")
            self.assertIn(draft["send_mode"], {"smtp", "composer"})
            self.assertEqual(draft["mail_ready"], draft["send_mode"] == "smtp")
            self.assertIn("LogoUserForm.xml", draft["path"])

    def test_smtp_ready_requires_host_sender_and_password_when_user_set(self) -> None:
        self.assertFalse(smtp_settings_complete({"smtp_host": "", "smtp_from": "a@b.c"}))
        self.assertFalse(smtp_settings_complete({"smtp_host": "smtp.example", "smtp_from": ""}))
        self.assertTrue(
            smtp_settings_complete(
                {"smtp_host": "smtp.example", "smtp_from": "noreply@firma.example", "smtp_user": ""}
            )
        )
        with patch("app.clients.host_backup.load_smtp_password", return_value=""):
            self.assertFalse(
                smtp_settings_complete(
                    {
                        "smtp_host": "smtp.example",
                        "smtp_from": "noreply@firma.example",
                        "smtp_user": "mailer",
                    }
                )
            )
        with patch("app.clients.host_backup.load_smtp_password", return_value="secret"):
            self.assertTrue(
                smtp_settings_complete(
                    {
                        "smtp_host": "smtp.example",
                        "smtp_from": "noreply@firma.example",
                        "smtp_user": "mailer",
                    }
                )
            )

    def test_send_uses_configured_smtp_without_real_delivery(self) -> None:
        plan = {
            "smtp_host": "smtp.example",
            "smtp_port": 587,
            "smtp_from": "noreply@firma.example",
            "smtp_user": "mailer",
            "smtp_tls": True,
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LogoUserForm.xml").write_text(SAMPLE_XML, encoding="utf-8")
            with patch("app.clients.logo_user_form.smtp_settings_complete", return_value=True), patch(
                "app.clients.host_backup.load_plan", return_value=plan
            ), patch("app.clients.host_backup.load_smtp_password", return_value="secret"), patch(
                "app.clients.host_backup.smtplib.SMTP"
            ) as smtp_cls:
                smtp = smtp_cls.return_value.__enter__.return_value
                result = send_support_mail(root)
        self.assertTrue(result["ok"])
        self.assertTrue(result["sent"])
        self.assertEqual(result["send_mode"], "smtp")
        smtp_cls.assert_called_once_with("smtp.example", 587, timeout=30)
        smtp.send_message.assert_called_once()
        message = smtp.send_message.call_args[0][0]
        self.assertEqual(message["To"], SUPPORT_TO_EMAIL)
        self.assertIn("038EI6P5D5FFE6594AYTFCSP33", message.get_content())

    def test_send_refuses_when_mail_settings_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LogoUserForm.xml").write_text(SAMPLE_XML, encoding="utf-8")
            with patch("app.clients.logo_user_form.smtp_settings_complete", return_value=False):
                with self.assertRaises(HostAdminError) as ctx:
                    send_support_mail(root)
        self.assertEqual(ctx.exception.status_code, 409)


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(host_router)
    return app


class LogoUserFormApiTests(unittest.TestCase):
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

    def test_support_mail_requires_auth(self) -> None:
        r = self.client.get("/api/v1/host/logo-license/support-mail")
        self.assertEqual(r.status_code, 401)

    def test_support_mail_draft_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "LogoUserForm.xml").write_text(SAMPLE_XML, encoding="utf-8")
            with patch("app.clients.logo_user_form.logo_install_dir", return_value=root):
                r = self.client.get(
                    "/api/v1/host/logo-license/support-mail",
                    headers=self._admin_headers(),
                )
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["serials"], ["038EI6P5D5FFE6594AYTFCSP33"])
        self.assertEqual(body["to"], SUPPORT_TO)
        self.assertIn("kontrol edilmesini rica ederim", body["body"])
        self.assertNotIn("7503642727", body["body"])
        self.assertIn("mail_ready", body)
        self.assertIn(body.get("send_mode"), {"smtp", "composer"})

    def test_support_mail_send_requires_confirm(self) -> None:
        r = self.client.post(
            "/api/v1/host/logo-license/support-mail",
            headers=self._admin_headers(),
            json={"confirm": False},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("confirm", (r.json().get("detail") or "").lower())


if __name__ == "__main__":
    unittest.main()
