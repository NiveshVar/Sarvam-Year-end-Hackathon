"""Localized WhatsApp wa.me link builders (no Business API, SMS, or calls)."""

from __future__ import annotations

import re
from urllib.parse import quote

from backend.app.config import get_config
from backend.app.i18n import translate


def _phone_digits(phone: str) -> str:
    return re.sub(r"\D+", "", phone)


def build_wa_me_url(phone: str, message: str) -> str:
    digits = _phone_digits(phone)
    return f"https://wa.me/{digits}?text={quote(message, safe='')}"


def cover_request_url(token: str) -> str:
    return f"{get_config().public_base_url}/w/cover/{token}"


def portal_url(token: str) -> str:
    return f"{get_config().public_base_url}/w/shift/{token}"


def build_cover_whatsapp_link(
    phone: str,
    worker_name: str,
    lang: str,
    shift_date: str,
    shift_id: str,
    to_machine_id: str,
    from_machine_id: str | None,
    token: str,
) -> dict[str, str]:
    shift_label = translate(lang, f"shifts.{shift_id}")
    to_machine = translate(lang, f"machines.{to_machine_id}")
    link = cover_request_url(token)

    if from_machine_id:
        from_machine = translate(lang, f"machines.{from_machine_id}")
        text = translate(
            lang,
            "whatsapp.swap_request",
            name=worker_name,
            date=shift_date,
            shift=shift_label,
            from_machine=from_machine,
            to_machine=to_machine,
            link=link,
        )
    else:
        text = translate(
            lang,
            "whatsapp.direct_request",
            name=worker_name,
            date=shift_date,
            shift=shift_label,
            machine=to_machine,
            link=link,
        )
    return {"url": build_wa_me_url(phone, text), "text": text, "link": link}


def build_cancellation_whatsapp_link(
    phone: str,
    worker_name: str,
    lang: str,
    shift_date: str,
    shift_id: str,
    cancelled_reason: str | None,
    token: str,
) -> dict[str, str]:
    shift_label = translate(lang, f"shifts.{shift_id}")
    reason_key = f"cancellation_reasons.{cancelled_reason or 'superseded'}"
    reason_text = translate(lang, reason_key)
    link = cover_request_url(token)
    text = translate(
        lang,
        "whatsapp.request_cancelled",
        name=worker_name,
        date=shift_date,
        shift=shift_label,
        reason=reason_text,
        link=link,
    )
    return {"url": build_wa_me_url(phone, text), "text": text, "link": link}


def build_portal_whatsapp_link(
    phone: str,
    worker_name: str,
    lang: str,
    token: str,
) -> dict[str, str]:
    link = portal_url(token)
    text = translate(lang, "whatsapp.portal_link", name=worker_name, link=link)
    return {"url": build_wa_me_url(phone, text), "text": text, "link": link}
