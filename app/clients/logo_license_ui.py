"""SYS lisans yenileme masaüstü otomasyonu.

Önce pencere kontrolleri kullanılır. Kontrol metin vermezse ekran
görüntüsü okunur. Şifre loglanmaz, sonuç dosyasına yazılmaz.
"""

from __future__ import annotations

import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

from app.clients.logo_license_vision import (
    classify_screen,
    click_screen,
    find_phrase_point,
    fold_text,
    looks_like_sys_login,
    phrase_in,
    read_window,
)

logger = logging.getLogger(__name__)

ProgressFn = Callable[[str], None]

_SPECIAL_KEYS = set("+^%~(){}[]")
_SUCCESS_RE = re.compile(
    r"basariyla tamamland|başarıyla tamamland|yenileme işleminiz başarı|lisans yenileme tamam",
    re.IGNORECASE,
)
_CONFIRM_RE = re.compile(
    r"lisans yenileme işlemini|lisans yenileme islemini|şimdi yapmak|simdi yapmak|"
    r"kapatacak|tekrar çalıştır|tekrar calistir",
    re.IGNORECASE,
)
_ERROR_RE = re.compile(
    r"121|baglanamadi|bağlanamadı|lisans.*(hata|error)|yenileme.*(hata|error)",
    re.IGNORECASE,
)
def ui_available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import pywinauto  # noqa: F401
    except Exception:
        return False
    return True


def escape_send_keys(text: str) -> str:
    out: list[str] = []
    for ch in text or "":
        if ch in _SPECIAL_KEYS:
            out.append("{" + ch + "}")
        elif ch == "\n":
            out.append("{ENTER}")
        else:
            out.append(ch)
    return "".join(out)


# Türkçe klavye: AltGr Windows'ta Ctrl+Alt üretir. pywinauto: ^ Ctrl, % Alt.
LICENSE_RENEW_SHORTCUT = ("y", "l", "t")
_SHORTCUT_GAP_SEC = 0.25
_SHORTCUT_SETTLE_SEC = 0.7
_POST_COMPLETE_WAIT_SEC = 1.5


def altgr_combo(letter: str) -> str:
    """AltGr+harf için Ctrl+Alt kombinasyonu üretir."""
    ch = (letter or "").strip().lower()[:1]
    if not ch:
        return ""
    if ch in _SPECIAL_KEYS:
        return "^%{" + ch + "}"
    return "^%" + ch


def license_renew_shortcut_letters() -> tuple[str, ...]:
    return LICENSE_RENEW_SHORTCUT


def license_renew_altgr_combos() -> tuple[str, ...]:
    return tuple(altgr_combo(letter) for letter in LICENSE_RENEW_SHORTCUT)


def public_result(payload: dict[str, Any]) -> dict[str, Any]:
    clean = dict(payload)
    for key in ("password", "username_password", "secret"):
        clean.pop(key, None)
    detail = str(clean.get("detail") or "")
    if detail:
        clean["detail"] = detail[:240]
    return clean


def run_sys_renew(job: dict[str, Any], progress: Optional[ProgressFn] = None) -> dict[str, Any]:
    if not ui_available():
        raise RuntimeError("pywinauto yok")

    sys_exe = Path(str(job.get("sys_exe") or ""))
    user = str(job.get("username") or "").strip()
    password = str(job.get("password") or "")
    timeout_sec = int(job.get("timeout_sec") or 160)
    if not sys_exe.is_file():
        return public_result(
            {"ok": False, "status": "failed", "message": "SYS dosyası bulunamadı."}
        )
    if not user or not password:
        return public_result(
            {
                "ok": False,
                "status": "failed",
                "message": "SYS yönetici kullanıcı veya şifre kayıtlı değil.",
            }
        )

    def note(message: str) -> None:
        logger.info("sys license ui: %s", message)
        if progress:
            progress(message)

    note("SYS penceresi aranıyor.")
    window = _find_sys_window()
    if window is None:
        note("SYS başlatılıyor.")
        _start_sys(sys_exe)
        window = _wait_sys_window(40)
    if window is None:
        return public_result(
            {
                "ok": False,
                "status": "failed",
                "message": "SYS penceresi açılmadı.",
            }
        )

    deadline = time.time() + max(60, timeout_sec)
    login_done = False
    login_attempts = 0
    renew_clicked = False
    steps: list[str] = []

    while time.time() < deadline:
        window = _find_sys_window() or window
        screen = _read_screen(window)
        kind, matched = _classify_visible(screen)
        if kind == "error":
            return _fail_renew_error(screen, matched, steps)
        if kind == "success":
            post_kind, post_matched, post_screen = _post_complete_second_altgr_t(window, screen)
            if post_kind == "error":
                return _fail_renew_error(post_screen, post_matched, steps)
            _click_dialog_ok(post_screen or screen)
            note("Lisans yenileme tamamlandı.")
            return public_result(
                {
                    "ok": True,
                    "status": "success",
                    "message": "Lisans yenileme tamamlandı.",
                    "detail": post_matched or matched,
                    "steps": steps + ["basari", "ikinci_altgr_t"],
                }
            )
        if kind == "confirm":
            _click_dialog_ok(screen)
            if "onay" not in steps:
                steps.append("onay")
                note("Lisans yenileme onayı verildi.")
            time.sleep(0.6)
            continue

        if window is None:
            time.sleep(0.4)
            continue

        if not login_done:
            if _looks_logged_in(window, screen):
                login_done = True
                steps.append("giris_gerekmedi" if login_attempts == 0 else "giris_tamam")
                note("SYS ana penceresi hazır.")
            elif login_attempts < 3 and _login_if_needed(window, user, password, screen):
                login_attempts += 1
                steps.append("giris_denendi")
                note("SYS girişi denendi.")
                time.sleep(2.0)
                continue

        if login_done and not renew_clicked:
            if _looks_login_screen(window, screen):
                login_done = False
                continue
            if _open_license_renew(window, screen):
                renew_clicked = True
                steps.append("lisans_yenileme_secildi")
                note("Lisans yenileme kısayolu veya menüsü seçildi.")
                time.sleep(0.8)
                continue

        time.sleep(0.45)

    password = ""
    titles = _window_titles()
    return public_result(
        {
            "ok": False,
            "status": "failed",
            "message": "Lisans yenileme zaman aşımına uğradı veya başarı mesajı görülmedi.",
            "detail": detail,
            "steps": steps,
            "windows": titles[:12],
        }
    )


def _start_sys(sys_exe: Path) -> None:
    subprocess.Popen(
        [str(sys_exe)],
        cwd=str(sys_exe.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _wait_sys_window(timeout_sec: float):
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        window = _find_sys_window()
        if window is not None:
            return window
        time.sleep(0.4)
    return None


def _desktop(backend: str):
    from pywinauto import Desktop

    return Desktop(backend=backend)


def _iter_windows():
    seen = set()
    for backend in ("uia", "win32"):
        try:
            windows = _desktop(backend).windows()
        except Exception:
            continue
        for window in windows:
            try:
                handle = int(window.handle)
            except Exception:
                handle = id(window)
            key = (backend, handle)
            if key in seen:
                continue
            seen.add(key)
            yield backend, window


def _window_title(window) -> str:
    try:
        return str(window.window_text() or "")
    except Exception:
        return ""


def _process_name(window) -> str:
    try:
        pid = int(window.process_id())
    except Exception:
        return ""
    try:
        import psutil  # type: ignore

        return str(psutil.Process(pid).name() or "")
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = wintypes.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return Path(buf.value).name
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return ""
    return ""


def _is_sys_window(window) -> bool:
    title = _window_title(window)
    proc = _process_name(window).lower()
    if proc.endswith("sys.exe") or proc.endswith("sys"):
        return True
    if title and re.search(r"sistem işletmen|sistem isletmen|giriş|giris", title, re.IGNORECASE):
        return True
    blob = title
    try:
        blob = _element_texts(window)
    except Exception:
        blob = title
    if looks_like_sys_login(blob):
        return True
    if _edits(window) and phrase_in(blob, ("şifre", "sifre", "giriş yap", "giris yap")):
        return True
    return False


def _find_sys_window():
    found = []
    for _backend, window in _iter_windows():
        try:
            if not window.is_visible():
                continue
        except Exception:
            pass
        if _is_sys_window(window):
            found.append(window)
    if not found:
        return None
    found.sort(key=lambda item: len(_window_title(item)), reverse=True)
    return found[0]


def _window_titles() -> list[str]:
    titles = []
    for _backend, window in _iter_windows():
        title = _window_title(window).strip()
        if title:
            titles.append(title)
    return titles


def _element_texts(window) -> str:
    parts = [_window_title(window)]
    try:
        for child in window.descendants():
            try:
                name = str(child.window_text() or "").strip()
            except Exception:
                continue
            if name:
                parts.append(name)
    except Exception:
        pass
    return " ".join(parts)


def _dialog_texts() -> list[str]:
    texts = []
    for _backend, window in _iter_windows():
        title = _window_title(window)
        blob = _element_texts(window)
        if not blob.strip():
            continue
        if _is_sys_window(window) or _looks_like_sys_text(blob) or _looks_like_sys_text(title):
            texts.append(blob)
    return texts


def _looks_like_sys_text(text: str) -> bool:
    if looks_like_sys_login(text):
        return True
    return bool(
        re.search(
            r"lisans|yenile|sistem işletmen|sistem isletmen|sys|giriş yap|giris yap",
            text or "",
            re.IGNORECASE,
        )
    )


def _edits(window) -> list[Any]:
    found = []
    for spec in ({"control_type": "Edit"}, {"class_name": "Edit"}, {"class_name": "TEdit"}):
        try:
            found = list(window.descendants(**spec))
        except Exception:
            found = []
        if found:
            return found
    return []


def _has_menu(window) -> bool:
    try:
        menu = window.menu()
        if menu is not None:
            return True
    except Exception:
        pass
    try:
        return bool(window.descendants(control_type="MenuItem"))
    except Exception:
        return False


def _window_hwnd(window) -> int:
    try:
        return int(window.handle)
    except Exception:
        return 0


def _read_screen(window) -> dict[str, Any]:
    if window is None:
        return {"ok": False, "text": "", "words": [], "left": 0, "top": 0}
    hwnd = _window_hwnd(window)
    if not hwnd:
        return {"ok": False, "text": "", "words": [], "left": 0, "top": 0}
    try:
        return read_window(hwnd)
    except Exception as exc:
        logger.info("sys screen read skipped: %s", type(exc).__name__)
        return {"ok": False, "text": "", "words": [], "left": 0, "top": 0}


def _looks_login_screen(window, screen: Optional[dict[str, Any]] = None) -> bool:
    text = str((screen or {}).get("text") or "")
    if classify_screen(text) == "login" or phrase_in(text, ("şifre", "sifre", "kullanıcı", "kullanici")):
        return True
    if _edits(window) and not _has_menu(window):
        return True
    title = _window_title(window)
    return bool(re.search(r"giriş|giris|login|şifre|sifre", title, re.IGNORECASE))


def _looks_logged_in(window, screen: Optional[dict[str, Any]] = None) -> bool:
    if _looks_login_screen(window, screen):
        return False
    if _has_menu(window):
        return True
    text = str((screen or {}).get("text") or "")
    return classify_screen(text) == "main" or phrase_in(text, ("yönetim", "yonetim", "lisans yenileme"))


def _focus(window) -> None:
    try:
        window.set_focus()
    except Exception:
        try:
            window.set_focus()
        except Exception:
            pass
    time.sleep(0.15)


def _type_text(text: str) -> None:
    from pywinauto.keyboard import send_keys

    send_keys(escape_send_keys(text), with_spaces=True, pause=0.02)


def _is_password_edit(edit) -> bool:
    try:
        return bool(edit.element_info.element.Current.IsPassword)
    except Exception:
        pass
    try:
        class_name = str(edit.element_info.class_name or "").lower()
    except Exception:
        class_name = ""
    return "password" in class_name


def _login_fields(window) -> tuple[Any, Any]:
    edits = _edits(window)
    password_edit = next((item for item in edits if _is_password_edit(item)), None)
    user_edit = None
    for item in edits:
        if item is password_edit or _is_password_edit(item):
            continue
        user_edit = item
        break
    if user_edit is None and edits:
        user_edit = edits[0]
    if password_edit is None and len(edits) >= 2:
        password_edit = edits[1] if edits[1] is not user_edit else (edits[2] if len(edits) >= 3 else None)
    return user_edit, password_edit


def _edit_length(edit) -> int:
    if edit is None:
        return 0
    for getter in ("window_text", "get_value"):
        try:
            value = getattr(edit, getter)()
        except Exception:
            continue
        if value:
            return len(str(value))
    return 0


def _login_if_needed(window, user: str, password: str, screen: Optional[dict[str, Any]] = None) -> bool:
    if _looks_logged_in(window, screen):
        return False
    login_screen = _looks_login_screen(window, screen) or (not _has_menu(window) and not _looks_logged_in(window, screen))
    if not login_screen:
        return False

    _focus(window)
    user_edit, password_edit = _login_fields(window)
    filled = False
    if user_edit is not None and password_edit is not None:
        try:
            user_edit.set_edit_text(user)
            password_edit.set_edit_text(password)
            filled = _edit_length(password_edit) > 0
        except Exception:
            filled = False
    if not filled:
        _keyboard_login(user, password, screen)

    clicked = _click_named(window, ("Giriş Yap", "Giris Yap", "Giriş", "Giris", "Tamam", "OK", "Login"))
    if not clicked:
        current = screen or _read_screen(window)
        clicked = _click_screen_phrase(current, ("Giriş Yap", "Giris Yap", "Giriş", "Giris"))
    if not clicked:
        from pywinauto.keyboard import send_keys

        send_keys("{ENTER}")
    return True


def _keyboard_login(user: str, password: str, screen: Optional[dict[str, Any]] = None) -> None:
    from pywinauto.keyboard import send_keys

    current = screen or {}
    if not _click_screen_phrase(current, ("Kullanıcı", "Kullanici")):
        send_keys("^a")
    time.sleep(0.08)
    send_keys("^a")
    _type_text(user)
    if not _click_password_field(current):
        send_keys("{TAB}")
    time.sleep(0.08)
    send_keys("^a")
    _type_text(password)
    time.sleep(0.08)


def _click_password_field(screen: dict[str, Any]) -> bool:
    point = find_phrase_point(list(screen.get("words") or []), ("Şifre", "Sifre"))
    if point is None:
        return False
    x = int(screen.get("left") or 0) + point[0] + 90
    y = int(screen.get("top") or 0) + point[1]
    return click_screen(x, y)


def _click_named(window, names: tuple[str, ...]) -> bool:
    wanted = [name.lower() for name in names]
    try:
        descendants = window.descendants()
    except Exception:
        descendants = []
    for child in descendants:
        try:
            label = str(child.window_text() or "").strip()
        except Exception:
            continue
        if not label:
            continue
        low = label.lower()
        if not any(low == item or item in low for item in wanted):
            continue
        try:
            child.click_input()
            return True
        except Exception:
            try:
                child.invoke()
                return True
            except Exception:
                continue
    return False


def _click_screen_phrase(screen: dict[str, Any], phrases: tuple[str, ...]) -> bool:
    point = find_phrase_point(list(screen.get("words") or []), phrases)
    if point is None:
        return False
    x = int(screen.get("left") or 0) + point[0]
    y = int(screen.get("top") or 0) + point[1]
    return click_screen(x, y)


def _renew_dialog_visible(screen: Optional[dict[str, Any]] = None) -> bool:
    texts = _dialog_texts()
    if screen and screen.get("text"):
        texts.append(str(screen.get("text") or ""))
    for text in texts:
        kind = classify_screen(text)
        if kind in {"confirm", "success", "error"}:
            return True
        if phrase_in(text, ("lisans yenileme",)):
            return True
    return False


def _renew_prompt_visible(screen: Optional[dict[str, Any]] = None) -> bool:
    texts = _dialog_texts()
    if screen and screen.get("text"):
        texts.append(str(screen.get("text") or ""))
    for text in texts:
        kind = classify_screen(text)
        if kind in {"confirm", "success", "error"}:
            return True
        if _CONFIRM_RE.search(text) or _SUCCESS_RE.search(text) or _ERROR_RE.search(text):
            return True
    return False


def _renew_started(screen: Optional[dict[str, Any]] = None) -> bool:
    return _renew_prompt_visible(screen) or _renew_dialog_visible(screen)


def _classify_visible(screen: Optional[dict[str, Any]] = None) -> tuple[str, str]:
    dialogs = _dialog_texts()
    screen_text = str((screen or {}).get("text") or "")
    if screen_text:
        dialogs.append(screen_text)
    kind = ""
    matched = ""
    for text in dialogs:
        kind = classify_screen(text)
        if not kind:
            if _ERROR_RE.search(text) and _looks_like_sys_text(text):
                kind = "error"
            elif _SUCCESS_RE.search(text):
                kind = "success"
            elif _CONFIRM_RE.search(text):
                kind = "confirm"
        if kind in {"error", "success", "confirm"}:
            matched = text
            break
    return kind, matched


def _fail_renew_error(
    screen: Optional[dict[str, Any]], matched: str, steps: list[str]
) -> dict[str, Any]:
    _click_dialog_ok(screen)
    return public_result(
        {
            "ok": False,
            "status": "failed",
            "message": "Lisans yenileme hata verdi.",
            "detail": matched,
            "steps": steps,
        }
    )


def _send_altgr_letter(letter: str) -> None:
    combo = altgr_combo(letter)
    if not combo:
        return
    from pywinauto.keyboard import send_keys

    send_keys(combo)


def _try_altgr_license_renew(window, screen: Optional[dict[str, Any]] = None) -> bool:
    current = screen or (_read_screen(window) if window is not None else {})
    if window is None or _looks_login_screen(window, current):
        return False
    _focus(window)
    letters = license_renew_shortcut_letters()
    for index, letter in enumerate(letters):
        _send_altgr_letter(letter)
        last = index == len(letters) - 1
        time.sleep(_SHORTCUT_SETTLE_SEC if last else _SHORTCUT_GAP_SEC)
    after = _read_screen(window)
    if _renew_started(after):
        return True
    time.sleep(_SHORTCUT_SETTLE_SEC)
    return _renew_started(_read_screen(window))


def should_send_second_altgr_t(kind: str) -> bool:
    return kind != "error"


def _post_complete_second_altgr_t(
    window, screen: Optional[dict[str, Any]] = None
) -> tuple[str, str, dict[str, Any]]:
    time.sleep(_POST_COMPLETE_WAIT_SEC)
    current_window = window
    if window is not None:
        current_window = _find_sys_window() or window
    current = _read_screen(current_window) if current_window is not None else (screen or {})
    kind, matched = _classify_visible(current)
    if not should_send_second_altgr_t(kind):
        return kind, matched, current
    if current_window is not None and not _looks_login_screen(current_window, current):
        _focus(current_window)
        _send_altgr_letter("t")
        time.sleep(0.4)
    return kind, matched, current


def _open_license_renew(window, screen: Optional[dict[str, Any]] = None) -> bool:
    _focus(window)
    if _looks_login_screen(window, screen):
        return False
    if _try_altgr_license_renew(window, screen):
        return True
    for path in (
        "Yönetim->Lisans Yenileme",
        "Yonetim->Lisans Yenileme",
        "Dosya->Lisans Yenileme",
        "Yönetim->Lisans yenileme",
    ):
        try:
            window.menu_select(path)
            time.sleep(0.5)
            if _renew_dialog_visible(_read_screen(window)):
                return True
        except Exception:
            continue
    if _click_named(window, ("Yönetim", "Yonetim")):
        time.sleep(0.35)
        if _click_named(window, ("Lisans Yenileme", "Lisans yenileme")):
            time.sleep(0.5)
            if _renew_dialog_visible(_read_screen(window)):
                return True
    current = screen or _read_screen(window)
    if _click_screen_phrase(current, ("Yönetim", "Yonetim")):
        time.sleep(0.4)
        current = _read_screen(window)
        if _click_screen_phrase(current, ("Lisans Yenileme", "Lisans yenileme")):
            time.sleep(0.6)
            if _renew_dialog_visible(_read_screen(window)):
                return True
    from pywinauto.keyboard import send_keys

    send_keys("%")
    time.sleep(0.2)
    send_keys("y")
    time.sleep(0.25)
    send_keys("l")
    time.sleep(0.7)
    return _renew_dialog_visible(_read_screen(window))


def _click_dialog_ok(screen: Optional[dict[str, Any]] = None) -> bool:
    for _backend, window in _iter_windows():
        blob = _element_texts(window)
        if not (
            _looks_like_sys_text(blob)
            or _SUCCESS_RE.search(blob)
            or _CONFIRM_RE.search(blob)
            or classify_screen(blob) in {"confirm", "success", "error"}
        ):
            continue
        if _click_named(window, ("Tamam", "OK", "Evet", "Yes", "Kapat")):
            return True
        current = _read_screen(window)
        if _click_screen_phrase(current, ("Tamam", "OK", "Evet", "Yes", "Kapat")):
            return True
        try:
            _focus(window)
            from pywinauto.keyboard import send_keys

            send_keys("{ENTER}")
            return True
        except Exception:
            continue
    if screen and _click_screen_phrase(screen, ("Tamam", "OK", "Evet", "Yes", "Kapat")):
        return True
    return False
