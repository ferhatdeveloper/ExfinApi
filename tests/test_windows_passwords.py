"""Yerel Windows şifre kasası. Değer loglanmaz."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.clients.windows_passwords import load_windows_password, save_windows_password


class WindowsPasswordStoreTests(unittest.TestCase):
    def test_roundtrip_and_username_normalize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "windows_account_secrets.json"
            with patch("app.clients.windows_passwords.store_path", return_value=path):
                save_windows_password(r"SUNUCU\Ali", "Gizli-1")
                self.assertEqual(load_windows_password("Ali"), "Gizli-1")
                self.assertEqual(load_windows_password("ali"), "Gizli-1")
                self.assertEqual(load_windows_password("Ayse"), "")
                raw = path.read_text(encoding="utf-8")
                self.assertNotIn("Gizli-1", raw)


if __name__ == "__main__":
    unittest.main()
