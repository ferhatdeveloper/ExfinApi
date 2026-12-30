"""Sanal yazıcı kuyruğu: PDF iş, kullanıcı filtresi, ack."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
import unittest
from base64 import urlsafe_b64encode
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.windows_host import HostAdminError
from app.clients.windows_print import (
    KIND_A4,
    KIND_LABEL,
    PRINTER_A4,
    PRINTER_LABEL,
    ack_job,
    collect_drop_jobs,
    drop_dir,
    enqueue_pdf,
    job_pdf_path,
    list_jobs,
    print_status,
)
from app.config import get_settings
from app.routers.host_admin import router as host_router


_MIN_PDF = b"%PDF-1.1\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _b64url(data: bytes) -> str:
    return urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _jwt(payload: dict, secret: str) -> str:
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode("utf-8"), f"{header}.{body}".encode("ascii"), hashlib.sha256).digest()
    return f"{header}.{body}.{_b64url(sig)}"



class WindowsPrintQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("EXFIN_API_HOME")
        os.environ["EXFIN_API_HOME"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("EXFIN_API_HOME", None)
        else:
            os.environ["EXFIN_API_HOME"] = self._old_home
        self._tmp.cleanup()

    def test_status_lists_two_virtual_printers(self) -> None:
        st = print_status()
        names = {row["name"] for row in st["printers"]}
        self.assertEqual(names, {PRINTER_A4, PRINTER_LABEL})
        kinds = {row["kind"] for row in st["printers"]}
        self.assertEqual(kinds, {KIND_A4, KIND_LABEL})

    def test_queue_is_per_windows_user_and_kind(self) -> None:
        a4 = enqueue_pdf(username=r"ARZEN\FERHAT", kind=KIND_A4, pdf=_MIN_PDF, document="Fatura")
        label = enqueue_pdf(username="AYSE", kind=KIND_LABEL, pdf=_MIN_PDF, document="Etiket")
        self.assertEqual(a4["username"], "ferhat")
        self.assertEqual(a4["kind"], KIND_A4)
        self.assertEqual(label["kind"], KIND_LABEL)
        mine = list_jobs(username="ferhat")
        self.assertEqual(mine["count"], 1)
        self.assertEqual(mine["jobs"][0]["id"], a4["id"])
        other = list_jobs(username="AYSE")
        self.assertEqual(other["count"], 1)
        self.assertEqual(other["jobs"][0]["document"], "Etiket")
        path = job_pdf_path(a4["id"], username="FERHAT")
        self.assertTrue(path.is_file())
        with self.assertRaises(HostAdminError) as ctx:
            job_pdf_path(a4["id"], username="AYSE")
        self.assertEqual(ctx.exception.status_code, 403)
        ack_job(a4["id"], username="ferhat")
        self.assertEqual(list_jobs(username="ferhat")["count"], 0)
        self.assertFalse(Path(path).is_file())

    def test_drop_file_becomes_queued_job(self) -> None:
        drop = drop_dir() / "a4.pdf"
        drop.write_bytes(_MIN_PDF)
        time.sleep(0.4)
        taken = collect_drop_jobs()
        self.assertEqual(taken, 1)
        jobs = list_jobs(username="", status="pending")
        self.assertEqual(jobs["count"], 1)
        self.assertEqual(jobs["jobs"][0]["kind"], KIND_A4)
        self.assertFalse(drop.is_file())

    def test_non_pdf_rejected(self) -> None:
        with self.assertRaises(HostAdminError) as ctx:
            enqueue_pdf(username="FERHAT", kind=KIND_A4, pdf=b"not-pdf")
        self.assertEqual(ctx.exception.status_code, 400)


class WindowsPrintHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        app = FastAPI()
        app.include_router(host_router)
        cls.client = TestClient(app)
        cls.settings = get_settings()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._old_home = os.environ.get("EXFIN_API_HOME")
        os.environ["EXFIN_API_HOME"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old_home is None:
            os.environ.pop("EXFIN_API_HOME", None)
        else:
            os.environ["EXFIN_API_HOME"] = self._old_home
        self._tmp.cleanup()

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

    def test_print_status_requires_auth(self) -> None:
        denied = self.client.get("/api/v1/host/print")
        self.assertEqual(denied.status_code, 401)
        ok = self.client.get("/api/v1/host/print", headers=self._admin_headers())
        self.assertEqual(ok.status_code, 200)
        body = ok.json()
        self.assertIn("printers", body)
        self.assertEqual(len(body["printers"]), 2)

    def test_ensure_is_windows_only(self) -> None:
        r = self.client.post("/api/v1/host/print/ensure", headers=self._admin_headers())
        if sys.platform != "win32":
            self.assertEqual(r.status_code, 501)
        else:
            self.assertIn(r.status_code, (200, 500))

    def test_job_download_and_ack(self) -> None:
        job = enqueue_pdf(username="FERHAT", kind=KIND_LABEL, pdf=_MIN_PDF, document="Koli")
        listed = self.client.get(
            "/api/v1/host/print/jobs?username=FERHAT",
            headers=self._admin_headers(),
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()["count"], 1)
        pdf = self.client.get(
            f"/api/v1/host/print/jobs/{job['id']}/download?username=FERHAT",
            headers=self._admin_headers(),
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        ack = self.client.post(
            f"/api/v1/host/print/jobs/{job['id']}/ack?username=FERHAT",
            headers=self._admin_headers(),
        )
        self.assertEqual(ack.status_code, 200)
        empty = self.client.get(
            "/api/v1/host/print/jobs?username=FERHAT",
            headers=self._admin_headers(),
        )
        self.assertEqual(empty.json()["count"], 0)


if __name__ == "__main__":
    unittest.main()
