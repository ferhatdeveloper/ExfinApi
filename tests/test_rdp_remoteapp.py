"""RemoteApp, tarayıcı RDP izni ve RDCleanPath paketleri."""

from __future__ import annotations

import os
import sys
import time
import unittest

import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.clients.rdp_cleanpath import (
    build_rdcleanpath_request,
    build_rdcleanpath_response,
    parse_destination,
    parse_rdcleanpath_request,
)
from app.clients.rdp_sessions import consume_session, create_session, peek_session, reset_sessions
from app.clients.windows_host import HostAdminError
from app.clients.windows_remoteapp import (
    alias_from_name,
    licensing_mode_label,
    list_remote_apps,
    normalize_alias,
    split_license_servers,
)
from app.clients.windows_app_scan import exe_from_display_icon, list_remoteapp_candidates, should_skip_exe
from app.clients.windows_remoteapp_browse import list_remoteapp_browse
from app.clients.windows_user_files import resolve_under, sanitize_relpath
from app.routers.host_admin import router as host_router
from app.routers.rdp_gateway import router as rdp_router
from tests.test_host_admin import _jwt
from app.config import get_settings


def _app() -> FastAPI:
    app = FastAPI()
    app.include_router(host_router)
    app.include_router(rdp_router)
    return app


class RdCleanPathTests(unittest.TestCase):
    def test_request_roundtrip(self) -> None:
        raw = build_rdcleanpath_request(
            destination="127.0.0.1:3389",
            x224_connection_request=b"\x03\x00\x00\x13cookie",
            proxy_auth="grant-token",
        )
        parsed = parse_rdcleanpath_request(raw)
        self.assertEqual(parsed["destination"], "127.0.0.1:3389")
        self.assertEqual(parsed["proxy_auth"], "grant-token")
        self.assertEqual(parsed["x224_connection_request"], b"\x03\x00\x00\x13cookie")

    def test_response_contains_cert(self) -> None:
        pdu = build_rdcleanpath_response("127.0.0.1:3389", b"\x03\x00\x00\x08", [b"cert"])
        self.assertTrue(pdu.startswith(b"\x30"))
        self.assertIn(b"127.0.0.1:3389", pdu)
        self.assertIn(b"cert", pdu)

    def test_destination_parse(self) -> None:
        self.assertEqual(parse_destination("127.0.0.1:3389"), ("127.0.0.1", 3389))
        self.assertEqual(parse_destination("[::1]:3390"), ("::1", 3390))


class SessionGrantTests(unittest.TestCase):
    def setUp(self) -> None:
        reset_sessions()

    def test_consume_once(self) -> None:
        grant = create_session(
            username="rdpuser",
            mode="desktop",
            destination="127.0.0.1:3389",
        )
        self.assertIsNotNone(peek_session(grant["token"]))
        first = consume_session(grant["token"])
        self.assertIsNotNone(first)
        self.assertIsNone(consume_session(grant["token"]))


class RemoteAppHostTests(unittest.TestCase):
    def test_alias_rules(self) -> None:
        self.assertEqual(normalize_alias("||Notepad"), "Notepad")
        self.assertEqual(alias_from_name("Microsoft Edge"), "MicrosoftEdge")
        with self.assertRaises(HostAdminError):
            normalize_alias("bad alias")

    def test_non_windows_list_raises(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        with self.assertRaises(HostAdminError) as ctx:
            list_remote_apps()
        self.assertEqual(ctx.exception.status_code, 501)
        with self.assertRaises(HostAdminError) as scan_ctx:
            list_remoteapp_candidates()
        self.assertEqual(scan_ctx.exception.status_code, 501)
        with self.assertRaises(HostAdminError) as browse_ctx:
            list_remoteapp_browse()
        self.assertEqual(browse_ctx.exception.status_code, 501)

    def test_browse_lists_folders_and_exes_inside_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "Suite"
            app_dir.mkdir()
            exe = app_dir / "Suite.exe"
            exe.write_bytes(b"MZ")
            (app_dir / "readme.txt").write_text("skip", encoding="utf-8")
            roots = [tmp]
            top = list_remoteapp_browse("", roots=roots, require_windows=False)
            self.assertTrue(top["root_list"])
            self.assertEqual(top["entries"][0]["path"], os.path.normpath(tmp))
            listed = list_remoteapp_browse(tmp, roots=roots, require_windows=False)
            names = {row["name"]: row["kind"] for row in listed["entries"]}
            self.assertEqual(names.get("Suite"), "dir")
            self.assertNotIn("readme.txt", names)
            nested = list_remoteapp_browse(str(app_dir), roots=roots, require_windows=False)
            nested_names = {row["name"]: row["kind"] for row in nested["entries"]}
            self.assertEqual(nested_names.get("Suite.exe"), "exe")
            self.assertEqual(os.path.normpath(nested["parent"]), os.path.normpath(tmp))

    def test_browse_rejects_path_outside_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(HostAdminError) as traversal:
                list_remoteapp_browse(os.path.join(tmp, ".."), roots=[tmp], require_windows=False)
            self.assertEqual(traversal.exception.status_code, 400)
            outside = str(Path(tmp).resolve().parent)
            with self.assertRaises(HostAdminError) as denied:
                list_remoteapp_browse(outside, roots=[tmp], require_windows=False)
            self.assertEqual(denied.exception.status_code, 403)


class RemoteAppHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(_app())
        cls.settings = get_settings()

    def setUp(self) -> None:
        reset_sessions()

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

    def test_remoteapp_requires_auth(self) -> None:
        self.assertEqual(self.client.get("/api/v1/host/remoteapp").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/host/remoteapp/candidates").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/host/remoteapp/browse").status_code, 401)
        self.assertEqual(self.client.get("/api/v1/host/remoteapp/icon", params={"path": r"C:\Windows\System32\notepad.exe"}).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/host/rdp").status_code, 401)

    def test_remoteapp_non_windows(self) -> None:
        headers = self._admin_headers()
        listed = self.client.get("/api/v1/host/remoteapp", headers=headers)
        candidates = self.client.get("/api/v1/host/remoteapp/candidates", headers=headers)
        browse = self.client.get("/api/v1/host/remoteapp/browse", headers=headers)
        rdp = self.client.get("/api/v1/host/rdp", headers=headers)
        session = self.client.post(
            "/api/v1/host/rdp/sessions",
            headers=headers,
            json={"username": "rdpuser", "mode": "desktop"},
        )
        if sys.platform != "win32":
            self.assertEqual(listed.status_code, 501)
            self.assertEqual(candidates.status_code, 501)
            self.assertEqual(browse.status_code, 501)
            self.assertEqual(rdp.status_code, 501)
            self.assertEqual(session.status_code, 501)
        else:
            self.assertIn(listed.status_code, (200, 400, 403))
            self.assertIn(rdp.status_code, (200, 400, 403))

    def test_remoteapp_icon_png(self) -> None:
        r = self.client.get(
            "/api/v1/host/remoteapp/icon",
            headers=self._admin_headers(),
            params={"path": r"C:\Windows\System32\notepad.exe"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers.get("content-type"), "image/png")
        self.assertTrue(r.content.startswith(b"\x89PNG"))
        bad = self.client.get(
            "/api/v1/host/remoteapp/icon",
            headers=self._admin_headers(),
            params={"path": r"C:\Windows\System32\notepad.txt"},
        )
        self.assertEqual(bad.status_code, 400)

    def test_unpublish_requires_confirm(self) -> None:
        r = self.client.delete(
            "/api/v1/host/remoteapp/Notepad",
            headers=self._admin_headers(),
        )
        self.assertEqual(r.status_code, 400)

    def test_publish_requires_confirm(self) -> None:
        r = self.client.post(
            "/api/v1/host/remoteapp",
            headers=self._admin_headers(),
            json={"name": "Notepad", "path": r"C:\Windows\System32\notepad.exe", "confirm": False},
        )
        self.assertEqual(r.status_code, 400)

    def test_rdp_page_and_bootstrap(self) -> None:
        page = self.client.get("/rdp/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("Serveria", page.text)
        self.assertIn("Oturum açın", page.text)
        wasm = self.client.get("/rdp/vendor/rdp_client_bg.wasm")
        self.assertEqual(wasm.status_code, 200)
        denied = self.client.get("/rdp/bootstrap")
        self.assertEqual(denied.status_code, 401)
        grant = create_session(username="rdpuser", mode="desktop", destination="127.0.0.1:3389")
        ok = self.client.get("/rdp/bootstrap", headers={"Authorization": f"Bearer {grant['token']}"})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["username"], "rdpuser")
        self.assertFalse(ok.json().get("auto_login"))
        self.assertEqual(ok.json().get("password") or "", "")
        saved = create_session(
            username="rdpuser",
            mode="desktop",
            destination="127.0.0.1:3389",
            password="stored-secret",
        )
        auto = self.client.get("/rdp/bootstrap", headers={"Authorization": f"Bearer {saved['token']}"})
        self.assertEqual(auto.status_code, 200)
        self.assertTrue(auto.json().get("auto_login"))
        self.assertEqual(auto.json().get("password"), "stored-secret")

    def test_user_files_require_auth(self) -> None:
        self.assertEqual(self.client.get("/api/v1/host/users/rdpuser/files").status_code, 401)
        self.assertEqual(
            self.client.get("/api/v1/host/users/rdpuser/files/preview?path=siparis.txt").status_code,
            401,
        )
        self.assertEqual(
            self.client.get("/api/v1/host/users/rdpuser/files/download?path=siparis.txt").status_code,
            401,
        )

    def test_user_files_non_windows(self) -> None:
        if sys.platform == "win32":
            self.skipTest("Windows host")
        headers = self._admin_headers()
        listed = self.client.get("/api/v1/host/users/rdpuser/files", headers=headers)
        preview = self.client.get(
            "/api/v1/host/users/rdpuser/files/preview?path=siparis.txt",
            headers=headers,
        )
        download = self.client.get(
            "/api/v1/host/users/rdpuser/files/download?path=siparis.txt",
            headers=headers,
        )
        self.assertEqual(listed.status_code, 501)
        self.assertEqual(preview.status_code, 501)
        self.assertEqual(download.status_code, 501)


class AppScanHelperTests(unittest.TestCase):
    def test_display_icon_to_exe(self) -> None:
        self.assertEqual(
            exe_from_display_icon(r'"C:\Program Files\App\app.exe",0'),
            r"C:\Program Files\App\app.exe",
        )
        self.assertEqual(
            exe_from_display_icon(r"C:\Windows\System32\notepad.exe"),
            r"C:\Windows\System32\notepad.exe",
        )
        self.assertEqual(exe_from_display_icon(r"C:\Program Files\App\app.ico"), "")

    def test_skip_setup_helpers(self) -> None:
        self.assertTrue(should_skip_exe(r"C:\Program Files\App\unins000.exe"))
        self.assertTrue(should_skip_exe(r"C:\Program Files\App\setup.exe"))
        self.assertFalse(should_skip_exe(r"C:\Windows\System32\notepad.exe"))


class RdpLicenseReadTests(unittest.TestCase):
    def test_split_license_servers(self) -> None:
        self.assertEqual(
            split_license_servers("rds1.local, rds2.local;rds1.local"),
            ["rds1.local", "rds2.local"],
        )
        self.assertEqual(split_license_servers(""), [])

    def test_licensing_mode_label(self) -> None:
        self.assertEqual(licensing_mode_label(4), "Kullanıcı başına")
        self.assertEqual(licensing_mode_label(2), "Aygıt başına")
        self.assertIsNone(licensing_mode_label(None))


class UserFilePathTests(unittest.TestCase):
    def test_sanitize_rejects_escape(self) -> None:
        self.assertEqual(sanitize_relpath("arsiv/eski.csv"), "arsiv\\eski.csv")
        with self.assertRaises(HostAdminError) as ctx:
            sanitize_relpath("..\\secret.txt")
        self.assertEqual(ctx.exception.status_code, 400)
        with self.assertRaises(HostAdminError):
            sanitize_relpath("C:\\Windows\\notepad.exe")

    def test_resolve_stays_inside_folder(self) -> None:
        root = Path(tempfile.mkdtemp())
        nested = root / "arsiv"
        nested.mkdir()
        target = nested / "eski.csv"
        target.write_text("kod,adet\n", encoding="utf-8")
        self.assertEqual(resolve_under(root, "arsiv\\eski.csv"), target.resolve())
        with self.assertRaises(HostAdminError) as ctx:
            resolve_under(root, "..\\outside.txt")
        self.assertEqual(ctx.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
