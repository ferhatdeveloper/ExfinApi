"""Host API_KEY dosya yedeği — değer loglanmaz."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.clients.host_api_key import load_host_api_key


class HostApiKeyFileTests(unittest.TestCase):
    def test_missing_file_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with patch("app.clients.host_api_key.resolve_base_dir", return_value=Path(tmp)):
                self.assertEqual(load_host_api_key(), "")

    def test_reads_api_key_from_data_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            (data / "host_api_key.json").write_text(
                json.dumps({"api_key": "file-only-key"}),
                encoding="utf-8",
            )
            with patch("app.clients.host_api_key.resolve_base_dir", return_value=Path(tmp)):
                self.assertEqual(load_host_api_key(), "file-only-key")

    def test_invalid_json_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            (data / "host_api_key.json").write_text("{broken", encoding="utf-8")
            with patch("app.clients.host_api_key.resolve_base_dir", return_value=Path(tmp)):
                self.assertEqual(load_host_api_key(), "")
