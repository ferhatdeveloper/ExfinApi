"""Web RDP input.js: two-finger right click, one-finger left click, desktop keys."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INPUT_JS = ROOT / "app" / "static" / "rdp" / "input.js"
SCRIPT_CANDIDATES = (
    ROOT / "tests" / "rdp_web_input.mjs",
    Path("/Users/ferhatnas/App/SERVIQ/clients/flutter_admin/test/rdp_web_input.mjs"),
)


def test_rdp_web_input_script_exists() -> None:
    text = INPUT_JS.read_text(encoding="utf-8")
    assert "twoFinger" in text
    assert "touchcancel" in text
    assert "window.addEventListener('keydown'" in text
    assert "mouseButtonPressed(2)" in text or "clickButton(2)" in text


def test_rdp_web_gestures_and_keys() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node yok")
    script = next((path for path in SCRIPT_CANDIDATES if path.is_file()), None)
    if script is None:
        pytest.skip("rdp_web_input.mjs yok")
    result = subprocess.run(
        [node, str(script), str(INPUT_JS)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert "rdp web input ok" in result.stdout
