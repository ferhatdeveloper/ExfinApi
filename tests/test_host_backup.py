"""Yedek planı, periyot ve yol güvenliği. SQL yedek Windows + MSSQL ister."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.clients.google_drive import normalize_account, pkce_pair
from unittest.mock import patch

from app.clients.host_backup import (
    decode_backup_id,
    encode_backup_id,
    is_due,
    list_host_backup_files,
    mail_recipients,
    next_run_at,
    normalize_plan,
    render_backup_mail,
    resolve_backup_download,
    zip_sql_backup,
)


class HostBackupPlanTests(unittest.TestCase):
    def test_normalize_rejects_bad_schedule_and_keeps_destinations(self) -> None:
        plan = normalize_plan(
            {
                "enabled": True,
                "include_desktop": True,
                "schedule": "every-minute",
                "daily_hour": 30,
                "keep_count": 0,
                "databases": ["LOGO", "bad;drop", "*"],
                "destinations": [
                    {"kind": "gdrive", "path": r"D:\Drive\Yedek"},
                    {"kind": "folder", "path": ""},
                    {"kind": "usb", "path": r"E:\Yedek", "enabled": False},
                ],
            }
        )
        self.assertEqual(plan["schedule"], "daily")
        self.assertEqual(plan["daily_hour"], 23)
        self.assertEqual(plan["keep_count"], 1)
        self.assertEqual(plan["databases"], ["LOGO", "*"])
        self.assertEqual(len(plan["destinations"]), 2)
        self.assertEqual(plan["destinations"][0]["kind"], "gdrive")
        self.assertEqual(plan["destinations"][1]["kind"], "folder")
        self.assertFalse(plan["destinations"][1]["enabled"])

    def test_hourly_due_after_interval(self) -> None:
        plan = normalize_plan({"enabled": True, "schedule": "hourly"})
        now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
        state = {"last_finished_at": (now - timedelta(minutes=30)).isoformat()}
        self.assertFalse(is_due(plan, state, now=now))
        state = {"last_finished_at": (now - timedelta(hours=2)).isoformat()}
        self.assertTrue(is_due(plan, state, now=now))

    def test_disabled_plan_is_not_due(self) -> None:
        plan = normalize_plan({"enabled": False, "schedule": "hourly"})
        self.assertIsNone(next_run_at(plan, {}))
        self.assertFalse(is_due(plan, {}))

    def test_mail_recipients_include_company_and_exfin(self) -> None:
        plan = normalize_plan(
            {
                "mail_enabled": True,
                "mail_to": "ops@firma.example; yedek@firma.example",
                "mail_to_exfin": "destek@exfin.example, ops@firma.example",
                "smtp_host": "smtp.example",
            }
        )
        self.assertEqual(plan["mail_to"], "ops@firma.example, yedek@firma.example")
        self.assertEqual(
            mail_recipients(plan),
            ["ops@firma.example", "yedek@firma.example", "destek@exfin.example"],
        )

    def test_backup_mail_template_has_status_and_host(self) -> None:
        plan = normalize_plan({"include_sql": True, "include_desktop": True, "schedule": "daily"})
        subject, text, html = render_backup_mail(
            ok=False,
            plan=plan,
            state={
                "last_started_at": "2026-12-30T02:00:00+00:00",
                "last_finished_at": "2026-12-30T02:10:00+00:00",
                "last_error": "hedef klasor yok",
                "last_files": [r"D:\Drive\Yedek\EXFIN-1"],
            },
        )
        self.assertIn("Yedekleme", subject)
        self.assertIn("Başarısız", text)
        self.assertIn("hedef klasor yok", html)
        self.assertIn("EXFIN API", html)

    def test_sql_backup_is_zipped_before_upload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bak = Path(tmp) / "LOGO.bak"
            bak.write_bytes(b"sql-backup-bytes")
            zipped = zip_sql_backup(bak)
            self.assertEqual(zipped.name, "LOGO.bak.zip")
            self.assertTrue(zipped.is_file())
            self.assertFalse(bak.exists())
            with zipfile.ZipFile(zipped) as zf:
                self.assertEqual(zf.namelist(), ["LOGO.bak"])
                self.assertEqual(zf.read("LOGO.bak"), b"sql-backup-bytes")

    def test_google_drive_destination_keeps_folder_id(self) -> None:
        plan = normalize_plan(
            {
                "destinations": [
                    {"kind": "gdrive", "path": "EXFIN Yedek", "folder_id": "folder123", "account": "Ali"},
                    {"kind": "gdrive", "folder_id": "root", "account": "Ayse"},
                ]
            }
        )
        self.assertEqual(plan["destinations"][0]["folder_id"], "folder123")
        self.assertEqual(plan["destinations"][0]["account"], "Ali")
        self.assertEqual(plan["destinations"][1]["path"], "Google Drive")
        self.assertEqual(plan["destinations"][1]["account"], "Ayse")

    def test_pkce_challenge_is_url_safe(self) -> None:
        verifier, challenge = pkce_pair()
        self.assertGreaterEqual(len(verifier), 43)
        self.assertNotIn("=", challenge)
        self.assertNotIn("+", challenge)

    def test_google_account_is_per_windows_user(self) -> None:
        self.assertEqual(normalize_account(r"SUNUCU\Ali"), "Ali")
        self.assertEqual(normalize_account("Ayse"), "Ayse")
        with self.assertRaises(Exception):
            normalize_account("../etc")

    def test_backup_file_id_roundtrip(self) -> None:
        payload = {"k": "local", "p": r"D:\Yedek\EXFIN-1\LOGO.bak.zip"}
        encoded = encode_backup_id(payload)
        self.assertEqual(decode_backup_id(encoded), payload)

    def test_panel_can_list_and_resolve_local_backup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stamp = Path(tmp) / "EXFIN-20261230-020000"
            stamp.mkdir()
            target = stamp / "LOGO.bak.zip"
            target.write_bytes(b"zip-bytes")
            plan = {
                "destinations": [
                    {"kind": "folder", "path": tmp, "enabled": True},
                ]
            }
            with patch("app.clients.host_backup.load_plan", return_value=plan), patch(
                "app.clients.google_drive.list_google_accounts",
                return_value=[],
            ), patch("app.clients.host_backup.staging_dir", return_value=Path(tmp) / "missing-staging"):
                listed = list_host_backup_files()
            names = [row["name"] for row in listed["files"]]
            self.assertIn("LOGO.bak.zip", names)
            file_id = next(row["id"] for row in listed["files"] if row["name"] == "LOGO.bak.zip")
            with patch("app.clients.host_backup.load_plan", return_value=plan):
                resolved = resolve_backup_download(file_id)
            self.assertEqual(Path(resolved["path"]).name, "LOGO.bak.zip")

    def test_panel_lists_staging_backup_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stamp = Path(tmp) / "EXFIN-20261230-030000"
            stamp.mkdir()
            (stamp / "sql").mkdir()
            target = stamp / "sql" / "LOGO.bak.zip"
            target.write_bytes(b"zip-bytes")
            with patch("app.clients.host_backup.load_plan", return_value={"destinations": []}), patch(
                "app.clients.google_drive.list_google_accounts",
                return_value=[],
            ), patch("app.clients.host_backup.staging_dir", return_value=Path(tmp)):
                listed = list_host_backup_files()
            names = [row["name"] for row in listed["files"]]
            self.assertIn("LOGO.bak.zip", names)
            self.assertTrue(any(str(row.get("location") or "").startswith("Sunucu") for row in listed["files"]))


if __name__ == "__main__":
    unittest.main()
