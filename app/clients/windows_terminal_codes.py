"""Terminal kodu taşıma durumu.

HKCU\\Software\\LBS yolu kullanıcı bildirimi olarak durur; kayıt değeri adı
yerel kod veya belgede kanıtlanmadığı için kayıt defterine yazılmaz.
"""

from __future__ import annotations

from typing import Any

# Kullanıcının gösterdiği yol. Değer adı kanıtlanmadı.
TERMINAL_REGISTRY_HIVE = "HKEY_CURRENT_USER"
TERMINAL_REGISTRY_PATH = r"Software\LBS"

_BLOCKED_MESSAGE = (
    "Terminal kodu kopyalanmadı. HKEY_CURRENT_USER\\Software\\LBS altındaki "
    "kayıt değeri adı yerel kod veya belgede kanıtlanmadı; tahminle yazılmadı. "
    "Terminal kodlarının hedefte hazır olması için kanıtlanmış depo gerekir."
)


def terminal_copy_status() -> dict[str, Any]:
    """Yazma yok; yalnızca kanıt durumunu döner."""
    return {
        "ok": True,
        "copied": False,
        "status": "blocked",
        "registry_hive": TERMINAL_REGISTRY_HIVE,
        "registry_path": TERMINAL_REGISTRY_PATH,
        "value_name": None,
        "value_name_proven": False,
        "message": _BLOCKED_MESSAGE,
    }


def refuse_terminal_copy() -> dict[str, Any]:
    """Onaylı istek gelse bile kayıt defterine yazılmaz."""
    payload = terminal_copy_status()
    payload["ok"] = False
    return payload
