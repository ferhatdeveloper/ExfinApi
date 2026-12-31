"""SYS penceresini ekrandan okur.

UI Automation metin vermezse Windows yerleşik OCR kullanılır.
Geçici görüntü silinir; şifre loglanmaz.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

_FOLD = str.maketrans(
    {
        "ı": "i",
        "İ": "i",
        "ş": "s",
        "Ş": "s",
        "ğ": "g",
        "Ğ": "g",
        "ü": "u",
        "Ü": "u",
        "ö": "o",
        "Ö": "o",
        "ç": "c",
        "Ç": "c",
    }
)


def fold_text(text: str) -> str:
    return (text or "").translate(_FOLD).lower()


def phrase_in(text: str, phrases: tuple[str, ...]) -> bool:
    blob = fold_text(text)
    return any(fold_text(item) in blob for item in phrases if item)


def looks_like_sys_login(text: str) -> bool:
    blob = fold_text(text)
    if not blob.strip():
        return False
    has_user = "kullanici" in blob
    has_pass = "sifre" in blob
    has_login = "giris yap" in blob or "giris" in blob
    return has_user and has_pass and has_login


def classify_screen(text: str) -> str:
    blob = fold_text(text)
    if not blob.strip():
        return ""
    if any(
        token in blob
        for token in (
            "basariyla tamamland",
            "yenileme isleminiz basari",
            "lisans yenileme tamam",
        )
    ):
        return "success"
    if any(token in blob for token in ("121", "baglanamadi")) or (
        "lisans" in blob and ("hata" in blob or "error" in blob)
    ):
        return "error"
    if any(
        token in blob
        for token in (
            "lisans yenileme islemini",
            "simdi yapmak",
            "kapatacak",
            "tekrar calistir",
        )
    ):
        return "confirm"
    if looks_like_sys_login(text) or any(token in blob for token in ("sifre", "kullanici", "giris", "login")):
        return "login"
    if any(token in blob for token in ("yonetim", "lisans yenileme", "dosya")):
        return "main"
    return ""


def find_phrase_point(words: list[dict[str, Any]], phrases: tuple[str, ...]) -> Optional[tuple[int, int]]:
    if not words:
        return None
    folded_words = [fold_text(str(item.get("text") or "")) for item in words]
    for phrase in phrases:
        target = fold_text(phrase).split()
        if not target:
            continue
        span = len(target)
        for index in range(0, len(folded_words) - span + 1):
            chunk = folded_words[index : index + span]
            if chunk != target and " ".join(chunk) != " ".join(target):
                continue
            group = words[index : index + span]
            left = min(int(item.get("x") or 0) for item in group)
            top = min(int(item.get("y") or 0) for item in group)
            right = max(int(item.get("x") or 0) + int(item.get("w") or 0) for item in group)
            bottom = max(int(item.get("y") or 0) + int(item.get("h") or 0) for item in group)
            return (left + right) // 2, (top + bottom) // 2
    return None


def ocr_script_path() -> Path:
    from app.config import resolve_base_dir

    installed = resolve_base_dir() / "scripts" / "logo_sys_ocr.ps1"
    if installed.is_file():
        return installed
    return Path(__file__).resolve().parents[2] / "scripts" / "logo_sys_ocr.ps1"


def read_image(image_path: Path) -> dict[str, Any]:
    script = ocr_script_path()
    if sys.platform != "win32" or not script.is_file() or not image_path.is_file():
        return {"ok": False, "text": "", "words": []}
    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-ImagePath",
                str(image_path),
            ],
            capture_output=True,
            text=True,
            timeout=25,
            creationflags=0x08000000,
        )
    except Exception as exc:
        logger.info("sys ocr skipped: %s", type(exc).__name__)
        return {"ok": False, "text": "", "words": []}
    raw = (completed.stdout or "").strip()
    if not raw:
        return {"ok": False, "text": "", "words": []}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {"ok": False, "text": "", "words": []}
    if not isinstance(payload, dict):
        return {"ok": False, "text": "", "words": []}
    words = payload.get("words") if isinstance(payload.get("words"), list) else []
    return {
        "ok": bool(payload.get("ok")),
        "text": str(payload.get("text") or ""),
        "words": [item for item in words if isinstance(item, dict)],
    }


def capture_window(hwnd: int) -> Optional[Path]:
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    rect = RECT()
    if not user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
        return None
    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width < 40 or height < 40 or width > 4000 or height > 3000:
        return None

    hwnd_dc = user32.GetWindowDC(int(hwnd))
    if not hwnd_dc:
        return None
    mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bitmap = gdi32.CreateCompatibleBitmap(hwnd_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    printed = user32.PrintWindow(int(hwnd), mem_dc, 2)
    if not printed:
        printed = gdi32.BitBlt(mem_dc, 0, 0, width, height, hwnd_dc, 0, 0, 0x00CC0020)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 24
    header.biCompression = 0
    row = (width * 3 + 3) & ~3
    buf = ctypes.create_string_buffer(row * height)
    gdi32.GetDIBits(mem_dc, bitmap, 0, height, buf, ctypes.byref(header), 0)

    gdi32.SelectObject(mem_dc, old)
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(int(hwnd), hwnd_dc)
    if not printed:
        return None

    handle = tempfile.NamedTemporaryFile(prefix="exfin-sys-", suffix=".bmp", delete=False)
    path = Path(handle.name)
    try:
        file_size = 54 + len(buf)
        handle.write(b"BM")
        handle.write(file_size.to_bytes(4, "little"))
        handle.write((0).to_bytes(4, "little"))
        handle.write((54).to_bytes(4, "little"))
        handle.write((40).to_bytes(4, "little"))
        handle.write(width.to_bytes(4, "little", signed=True))
        handle.write((-height).to_bytes(4, "little", signed=True))
        handle.write((1).to_bytes(2, "little"))
        handle.write((24).to_bytes(2, "little"))
        handle.write((0).to_bytes(4, "little"))
        handle.write(len(buf).to_bytes(4, "little"))
        handle.write((0).to_bytes(16, "little"))
        handle.write(buf.raw)
    finally:
        handle.close()
    return path


def read_window(hwnd: int) -> dict[str, Any]:
    image = capture_window(hwnd)
    if image is None:
        return {"ok": False, "text": "", "words": [], "left": 0, "top": 0}
    try:
        payload = read_image(image)
    finally:
        try:
            image.unlink()
        except OSError:
            pass
    left, top = window_origin(hwnd)
    payload["left"] = left
    payload["top"] = top
    return payload


def window_origin(hwnd: int) -> tuple[int, int]:
    if sys.platform != "win32" or not hwnd:
        return 0, 0
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        rect = RECT()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
            return int(rect.left), int(rect.top)
    except Exception:
        return 0, 0
    return 0, 0


def click_screen(x: int, y: int) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        if not user32.SetCursorPos(int(x), int(y)):
            return False
        user32.mouse_event(0x0002, 0, 0, 0, 0)
        user32.mouse_event(0x0004, 0, 0, 0, 0)
        return True
    except Exception:
        return False
