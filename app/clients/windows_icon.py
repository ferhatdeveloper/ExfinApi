"""Uygulama ikonunu PNG olarak çıkarır. Yol yalnızca host üzerindeki .exe / .ico içindir."""

from __future__ import annotations

import os
import struct
import zlib
from typing import Optional

from app.clients.windows_host import HostAdminError, is_windows


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def png_rgba(width: int, height: int, rgba: bytes) -> bytes:
    raw = b"".join(b"\x00" + rgba[y * width * 4 : (y + 1) * width * 4] for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def fallback_png(label: str) -> bytes:
    size = 64
    seed = sum(ord(ch) for ch in (label or "app"))
    color = (
        40 + seed % 160,
        70 + (seed * 3) % 140,
        120 + (seed * 7) % 100,
        255,
    )
    pixels = bytearray()
    for y in range(size):
        for x in range(size):
            edge = x < 3 or y < 3 or x >= size - 3 or y >= size - 3
            pixels.extend((255, 255, 255, 255) if edge else color)
    return png_rgba(size, size, bytes(pixels))


def _safe_icon_source(raw: str) -> str:
    path = os.path.normpath((raw or "").strip().strip('"'))
    if not path or ".." in path.split(os.sep):
        raise HostAdminError("Geçersiz ikon yolu", status_code=400)
    lower = path.lower()
    if not (lower.endswith(".exe") or lower.endswith(".ico") or lower.endswith(".dll")):
        raise HostAdminError("İkon yalnızca exe, dll veya ico için alınır", status_code=400)
    return path


def _windows_icon_png(path: str) -> Optional[bytes]:
    try:
        import win32con
        import win32gui
        import win32ui
    except Exception:
        return None
    large, small = win32gui.ExtractIconEx(path, 0)
    handles = list(large or []) + list(small or [])
    if not handles:
        return None
    hicon = handles[0]
    size = 64
    try:
        screen = win32gui.GetDC(0)
        src = win32ui.CreateDCFromHandle(screen)
        mem = src.CreateCompatibleDC()
        bmp = win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(src, size, size)
        mem.SelectObject(bmp)
        mem.FillSolidRect((0, 0, size, size), 0xFFFFFF)
        win32gui.DrawIconEx(mem.GetSafeHdc(), 0, 0, hicon, size, size, 0, None, win32con.DI_NORMAL)
        bits = bmp.GetBitmapBits(True)
        rgba = bytearray()
        for i in range(0, len(bits), 4):
            b, g, r, a = bits[i], bits[i + 1], bits[i + 2], bits[i + 3]
            rgba.extend((r, g, b, 255 if a == 0 else a))
        return png_rgba(size, size, bytes(rgba))
    except Exception:
        return None
    finally:
        for handle in handles:
            try:
                win32gui.DestroyIcon(handle)
            except Exception:
                pass


def host_icon_png(path: str) -> bytes:
    source = _safe_icon_source(path)
    if is_windows() and os.path.isfile(source):
        extracted = _windows_icon_png(source)
        if extracted:
            return extracted
    return fallback_png(os.path.basename(source))
