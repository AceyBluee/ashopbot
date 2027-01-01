"""
Private Telegram Bot DM delivery helper for completed Blox Fruits 1-of-1 accounts.

Privacy guarantees:
- Sends STRICTLY to chat_id = buyer's tg_user_id (private DM only).
- Wraps username and password in <tg-spoiler><code>...</code></tg-spoiler>.
- Escapes EVERY dynamic value with html.escape().
- NEVER logs username, password, email, or recovery notes on error.
"""

from __future__ import annotations

import datetime
import html
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from bot_copy import get_customer_lang, msg_bf_credentials_dm, normalize_lang


def build_bf_credentials_dm_html(order: dict[str, Any], credentials: dict[str, Any], lang: str = "en") -> str:
    """Builds the spoiler-protected, HTML-escaped, zero-emoji private DM payload."""
    return msg_bf_credentials_dm(order, credentials, lang=normalize_lang(lang))


async def send_bf_credentials_dm(
    bot,
    tg_user_id: int,
    order: dict[str, Any],
    credentials: dict[str, Any],
    miniapp_url: str = "",
    lang: str | None = None,
) -> bool:
    """
    Sends spoiler-protected login credentials privately to the buyer's Telegram DM.
    Never logs credentials and never raises (returns False if DM fails).
    """
    uid = int(tg_user_id or 0)
    ref_id = str(order.get("ref_id") or "")
    if bot is None or uid <= 0:
        return False

    resolved_lang = normalize_lang(lang) if lang else await get_customer_lang(uid)
    text_html = build_bf_credentials_dm_html(order, credentials, lang=resolved_lang)
    reply_markup = None
    clean_url = (miniapp_url or "").strip().rstrip("/")
    if clean_url.startswith("https://"):
        btn_lbl = "📱 အော်ဒါကြည့်ရန်" if resolved_lang == "mm" else "📱 View Order"
        reply_markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(btn_lbl, web_app=WebAppInfo(url=f"{clean_url}/orders")),
        ]])

    try:
        kwargs: dict[str, Any] = {
            "chat_id": uid,
            "text": text_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            kwargs["reply_markup"] = reply_markup
        await bot.send_message(**kwargs)
        return True
    except Exception as exc:
        # NEVER log username, password, or credentials payload
        print(f"[BF CRED DM ERR] ref_id={ref_id} user={uid}: {type(exc).__name__}")
        return False
