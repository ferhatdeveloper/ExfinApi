"""LogoUserForm.xml okuma ve lisans destek e-posta taslağı.

Dosya yalnızca okunur. Vergi numarası ve adres e-postaya yazılmaz.
Seri numaraları ve SMTP sırları loglanmaz.
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote
from xml.etree.ElementTree import ParseError

from app.clients.host_backup import send_host_mail, smtp_settings_complete
from app.clients.logo_license import logo_install_dir
from app.clients.windows_host import HostAdminError

logger = logging.getLogger(__name__)

USER_FORM_NAME = "LogoUserForm.xml"
SUPPORT_TO_NAME = "Lisans Destek"
SUPPORT_TO_EMAIL = "lisans.destek@logo.com.tr"
SUPPORT_TO = f"{SUPPORT_TO_NAME} <{SUPPORT_TO_EMAIL}>"
SERIAL_FIELD_ID = "1"
COMPANY_FIELD_ID = "2"


def parse_user_form(xml_text: str) -> dict[str, Any]:
    """Her formdaki id=1 seri ve id=2 unvanı okur. Boş seriler atlanır."""
    text = (xml_text or "").strip()
    if not text:
        return {"serials": [], "company_names": []}
    try:
        root = ET.fromstring(text)
    except ParseError as exc:
        raise HostAdminError("LogoUserForm.xml okunamadı.", status_code=400) from exc

    serials: list[str] = []
    companies: list[str] = []
    seen_serials: set[str] = set()
    seen_companies: set[str] = set()

    forms = list(root.findall("form"))
    if not forms and root.tag == "form":
        forms = [root]

    for form in forms:
        serial = ""
        company = ""
        for node in form.findall("v"):
            field_id = str(node.get("id") or "").strip()
            value = str(node.get("val") or "").strip()
            if field_id == SERIAL_FIELD_ID:
                serial = value
            elif field_id == COMPANY_FIELD_ID:
                company = value
        if not serial:
            continue
        if serial not in seen_serials:
            seen_serials.add(serial)
            serials.append(serial)
        if company and company not in seen_companies:
            seen_companies.add(company)
            companies.append(company)

    return {"serials": serials, "company_names": companies}


def find_user_form_path(folder: Optional[Path] = None) -> Path:
    root = folder if folder is not None else logo_install_dir()
    if root is None:
        raise HostAdminError(
            "Logo dizin kanıtlanamadı. Object DLL/EXE yolunu kontrol edin.",
            status_code=400,
        )
    root = Path(root)
    if not root.is_dir():
        raise HostAdminError(
            "Logo dizin bulunamadı. Object DLL/EXE yolunu kontrol edin.",
            status_code=400,
        )
    direct = root / USER_FORM_NAME
    if direct.is_file():
        return direct
    matches = sorted(
        (path for path in root.rglob(USER_FORM_NAME) if path.is_file()),
        key=lambda path: (len(path.parts), str(path).lower()),
    )
    if not matches:
        raise HostAdminError(
            f"{USER_FORM_NAME} bulunamadı. Aranan dizin: {root}",
            status_code=404,
        )
    return matches[0]


def _read_user_form(path: Path) -> str:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise HostAdminError(
            f"{USER_FORM_NAME} okunamadı.",
            status_code=500,
        ) from exc
    for encoding in ("utf-8-sig", "utf-8", "cp1254", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def build_support_mail(
    serials: list[str],
    company_names: Optional[list[str]] = None,
) -> dict[str, str]:
    clean_serials = [str(item).strip() for item in serials if str(item).strip()]
    if not clean_serials:
        raise HostAdminError(
            "LogoUserForm.xml içinde lisans seri numarası bulunamadı.",
            status_code=404,
        )
    companies = [str(item).strip() for item in (company_names or []) if str(item).strip()]
    subject = "Lisans kontrolü talebi"
    if len(clean_serials) == 1:
        serial_block = f"Lisans seri numarası:\n{clean_serials[0]}"
        request_line = (
            "Aşağıda seri numarası yer alan ilgili lisansın kontrol edilmesini rica ederim."
        )
        closing = (
            "İlgili lisansın güncel durumunun tarafımıza bildirilmesini saygılarımızla rica ederiz."
        )
    else:
        serial_block = "Lisans seri numaraları:\n" + "\n".join(
            f"- {serial}" for serial in clean_serials
        )
        request_line = (
            "Aşağıda seri numaraları yer alan ilgili lisansların kontrol edilmesini rica ederim."
        )
        closing = (
            "İlgili lisansların güncel durumunun tarafımıza bildirilmesini saygılarımızla rica ederiz."
        )

    lines = [
        "Sayın Lisans Destek Yetkilileri,",
        "",
        request_line,
        "",
    ]
    if companies:
        label = "Firma unvanı" if len(companies) == 1 else "Firma unvanları"
        lines.append(f"{label}: {', '.join(companies)}")
        lines.append("")
    lines.extend([serial_block, "", closing, "", "Saygılarımızla"])
    body = "\n".join(lines)
    mailto = (
        f"mailto:{SUPPORT_TO_EMAIL}"
        f"?subject={quote(subject)}"
        f"&body={quote(body)}"
    )
    return {
        "to": SUPPORT_TO,
        "to_email": SUPPORT_TO_EMAIL,
        "to_name": SUPPORT_TO_NAME,
        "subject": subject,
        "body": body,
        "mailto": mailto,
    }


def support_mail_draft(folder: Optional[Path] = None) -> dict[str, Any]:
    root = folder if folder is not None else logo_install_dir()
    path = find_user_form_path(root)
    parsed = parse_user_form(_read_user_form(path))
    serials = list(parsed.get("serials") or [])
    companies = list(parsed.get("company_names") or [])
    if not serials:
        raise HostAdminError(
            "LogoUserForm.xml içinde lisans seri numarası bulunamadı.",
            status_code=404,
        )
    mail = build_support_mail(serials, companies)
    mail_ready = smtp_settings_complete()
    logger.info(
        "logo user form draft prepared serial_count=%s company_count=%s mail_ready=%s",
        len(serials),
        len(companies),
        mail_ready,
    )
    return {
        "ok": True,
        "path": str(path),
        "logo_dir": str(root) if root is not None else str(path.parent),
        "serials": serials,
        "company_name": companies[0] if len(companies) == 1 else "",
        "company_names": companies,
        "mail_ready": mail_ready,
        "send_mode": "smtp" if mail_ready else "composer",
        **mail,
    }


def send_support_mail(folder: Optional[Path] = None) -> dict[str, Any]:
    draft = support_mail_draft(folder)
    if not draft.get("mail_ready"):
        raise HostAdminError(
            "Sistem mail ayarları tamam değil. Varsayılan e-posta uygulaması kullanılmalı.",
            status_code=409,
        )
    sent = send_host_mail(
        recipients=[SUPPORT_TO_EMAIL],
        subject=str(draft.get("subject") or ""),
        text=str(draft.get("body") or ""),
    )
    logger.info(
        "logo license support mail sent serial_count=%s",
        len(draft.get("serials") or []),
    )
    return {
        "ok": True,
        "sent": bool(sent.get("sent")),
        "send_mode": "smtp",
        "to": SUPPORT_TO,
        "subject": draft.get("subject"),
        "serials": draft.get("serials"),
        "message": "Lisans destek e-postası sistem mail ayarları üzerinden gönderildi.",
    }
