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

from config_db import MMT_TZ, parse_mmt

_WARRANTY_SHORT_LABELS: dict[str, str] = {
    "basic_24h": "24h Basic Protection (+10%)",
    "full_7d": "7-Day Full Protection (+30%)",
    "none": "No Warranty",
}


def _format_warranty_expiry_mmt(iso_str: str) -> str:
    if not (iso_str or "").strip():
        return ""
    dt = parse_mmt(iso_str)
    if dt is None:
        try:
            dt = datetime.datetime.fromisoformat(str(iso_str).replace("Z", "+00:00")).astimezone(MMT_TZ)
        except Exception:
            return ""
    return f" · Expires {dt.strftime('%b %d, %H:%M')} MMT"


def build_bf_credentials_dm_html(order: dict[str, Any], credentials: dict[str, Any]) -> str:
    """Builds the spoiler-protected, HTML-escaped private DM payload (pure function for easy testing)."""
    ref_id = html.escape(str(order.get("ref_id") or ""))
    account_title = html.escape(str(order.get("bf_title") or order.get("account_title") or order.get("bf_account_code") or "Blox Fruits Account"))
    account_code = html.escape(str(order.get("bf_account_code") or ""))

    w_tier = str(order.get("warranty_tier") or "none").strip().lower()
    w_label_raw = str(order.get("warranty_label") or _WARRANTY_SHORT_LABELS.get(w_tier, "No Warranty"))
    w_label = html.escape(w_label_raw)
    w_exp = html.escape(_format_warranty_expiry_mmt(str(order.get("warranty_expires_at") or "")))

    creds = credentials if isinstance(credentials, dict) else {}
    c_user = str(creds.get("username") or creds.get("roblox_username") or "").strip()
    c_pass = str(creds.get("password") or "").strip()
    c_email = str(creds.get("email") or "").strip()
    c_email_pass = str(creds.get("email_password") or "").strip()
    c_note = str(creds.get("note") or creds.get("notes") or creds.get("recovery_info") or creds.get("instructions") or "").strip()

    lines = [
        "<b>🍎 Blox Fruits Account Delivered</b>",
        f"• Order: <code>{ref_id}</code>",
        f"• Account: {account_title}" + (f" (<code>{account_code}</code>)" if account_code else ""),
        f"• Warranty: {w_label}{w_exp}",
        "",
        "<b>🔐 Login Details</b> (tap spoiler to reveal):",
    ]
    if c_user:
        lines.append(f"• Username: <tg-spoiler><code>{html.escape(c_user)}</code></tg-spoiler>")
    if c_pass:
        lines.append(f"• Password: <tg-spoiler><code>{html.escape(c_pass)}</code></tg-spoiler>")
    if c_email:
        lines.append(f"• Email: <tg-spoiler><code>{html.escape(c_email)}</code></tg-spoiler>")
    if c_email_pass:
        lines.append(f"• Email Pass: <tg-spoiler><code>{html.escape(c_email_pass)}</code></tg-spoiler>")
    if c_note:
        lines.append(f"• Note: {html.escape(c_note)}")
    if not c_user and not c_pass:
        raw_val = str(creds.get("raw") or "").strip()
        if raw_val:
            lines.append(f"• Details: <tg-spoiler><code>{html.escape(raw_val)}</code></tg-spoiler>")

    lines.extend([
        "",
        "<i>Change your password and add your email immediately after login. Never share these details.</i>",
    ])
    return "\n".join(lines)


async def send_bf_credentials_dm(
    bot,
    tg_user_id: int,
    order: dict[str, Any],
    credentials: dict[str, Any],
    miniapp_url: str = "",
) -> bool:
    """
    Sends spoiler-protected login credentials privately to the buyer's Telegram DM.
    Never logs credentials and never raises (returns False if DM fails).
    """
    uid = int(tg_user_id or 0)
    ref_id = str(order.get("ref_id") or "")
    if bot is None or uid <= 0:
        return False

    text_html = build_bf_credentials_dm_html(order, credentials)
    reply_markup = None
    clean_url = (miniapp_url or "").strip()
    if clean_url.startswith("https://"):
        reply_markup = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔐 Open Order in Mini App", web_app=WebAppInfo(url=clean_url)),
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
