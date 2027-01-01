"""
Centralized Apple-minimalist customer-facing copy & keyboard builders for AShop Myanmar.

Design rules (locked with owner):
- Synced to buyer's chosen language (`en` default, `mm` for Clean Modern Standard Burmese).
- ZERO emojis inside message body text. Clean icons allowed ONLY on inline buttons.
- ZERO personal Telegram handles (`@aceyredd`) — 100% of Support routes to in-app Live Support Chat.
- Every dynamic field is escaped with `html.escape()`.
"""

from __future__ import annotations

import datetime
import html
from typing import Any

import aiosqlite
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from config_db import DB_PATH, MMT_TZ, parse_mmt

_WARRANTY_LABELS_EN = {
    "basic_24h": "24-hour Basic Protection",
    "full_7d": "7-day Full Protection",
    "none": "No Warranty",
}
_WARRANTY_LABELS_MM = {
    "basic_24h": "၂၄ နာရီ အခြေခံ အာမခံ",
    "full_7d": "၇ ရက် အပြည့်အဝ အာမခံ",
    "none": "အာမခံ မပါဝင်ပါ",
}


def normalize_lang(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    return "mm" if val in ("mm", "my", "burmese") else "en"


async def get_customer_lang(uid: int) -> str:
    """Returns 'en' (default) or 'mm' for a Telegram/App user ID."""
    target = int(uid or 0)
    if target <= 0:
        return "en"
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            row = await (
                await db.execute("SELECT lang FROM user_settings WHERE user_id = ? LIMIT 1", (target,))
            ).fetchone()
            if row and row[0]:
                return normalize_lang(row[0])
            # Fallback if web user linked a Telegram account
            l_row = await (
                await db.execute("SELECT COALESCE(linked_tg_id, 0) FROM customers WHERE tg_user_id = ? LIMIT 1", (target,))
            ).fetchone()
            if l_row and int(l_row[0] or 0) > 0:
                row2 = await (
                    await db.execute("SELECT lang FROM user_settings WHERE user_id = ? LIMIT 1", (int(l_row[0]),))
                ).fetchone()
                if row2 and row2[0]:
                    return normalize_lang(row2[0])
    except Exception:
        pass
    return "en"


def _clean_webapp_url(base_url: str, path: str = "") -> str:
    clean = str(base_url or "").strip().rstrip("/")
    if not clean.startswith("https://"):
        return ""
    if not path:
        return clean
    suffix = path if path.startswith("/") else f"/{path}"
    return f"{clean}{suffix}"


def build_webapp_button(label: str, base_url: str, path: str = "") -> InlineKeyboardButton | None:
    url = _clean_webapp_url(base_url, path)
    if not url:
        return None
    return InlineKeyboardButton(label, web_app=WebAppInfo(url=url))


def kb_open_app_with_lang(miniapp_url: str, lang: str = "en", context_tag: str = "start") -> InlineKeyboardMarkup | None:
    lg = normalize_lang(lang)
    is_mm = lg == "mm"
    rows: list[list[InlineKeyboardButton]] = []
    open_btn = build_webapp_button("🛒 AShop ဖွင့်ရန်" if is_mm else "🛒 Open AShop", miniapp_url)
    if open_btn is not None:
        rows.append([open_btn])
    opp = "en" if is_mm else "mm"
    toggle_lbl = "🌐 English" if is_mm else "🌐 မြန်မာ"
    rows.append([InlineKeyboardButton(toggle_lbl, callback_data=f"onboard_lang:{opp}:{context_tag}")])
    return InlineKeyboardMarkup(rows) if rows else None


def kb_view_order(miniapp_url: str, lang: str = "en", path: str = "/orders", label_override: str | None = None) -> InlineKeyboardMarkup | None:
    is_mm = normalize_lang(lang) == "mm"
    lbl = label_override or ("📱 အော်ဒါကြည့်ရန်" if is_mm else "📱 View Order")
    btn = build_webapp_button(lbl, miniapp_url, path)
    return InlineKeyboardMarkup([[btn]]) if btn is not None else None


def kb_contact_support(miniapp_url: str, lang: str = "en") -> InlineKeyboardMarkup | None:
    is_mm = normalize_lang(lang) == "mm"
    lbl = "💬 အကူအညီရယူရန်" if is_mm else "💬 Contact Support"
    btn = build_webapp_button(lbl, miniapp_url, "/inbox")
    return InlineKeyboardMarkup([[btn]]) if btn is not None else None


def kb_view_order_and_rate(miniapp_url: str, lang: str = "en") -> InlineKeyboardMarkup | None:
    is_mm = normalize_lang(lang) == "mm"
    lbl = "⭐ ဘောက်ချာကြည့်ပြီး အမှတ်ပေးရန်" if is_mm else "⭐ View Receipt & Rate"
    btn = build_webapp_button(lbl, miniapp_url, "/orders")
    return InlineKeyboardMarkup([[btn]]) if btn is not None else None


# ==========================================
# CUSTOMER-FACING MESSAGES (ZERO EMOJIS IN BODY)
# ==========================================
def msg_start_welcome(lang: str = "en") -> str:
    if normalize_lang(lang) == "mm":
        return (
            "<b>AShop မှ ကြိုဆိုပါသည်။</b>\n"
            "ကုန်ပစ္စည်းများ ကြည့်ရှုဝယ်ယူရန်နှင့် အော်ဒါအခြေအနေ စစ်ဆေးရန် အောက်ပါခလုတ်မှတစ်ဆင့် အက်ပ်ကို ဖွင့်ပါ။"
        )
    return (
        "<b>Welcome to AShop.</b>\n"
        "Open the app below to browse products, place orders, and track delivery."
    )


def msg_unrecognized_dm(lang: str = "en") -> str:
    if normalize_lang(lang) == "mm":
        return (
            "<b>ပေးပို့သော စာသားကို နားမလည်ပါ။</b>\n"
            "အော်ဒါတင်ခြင်း၊ ငွေပေးချေခြင်းနှင့် အကူအညီတောင်းခံခြင်းအားလုံးကို AShop အက်ပ်အတွင်းတွင် ဆောင်ရွက်နိုင်ပါသည်။ "
            "ဆက်လက်လုပ်ဆောင်ရန် အောက်ပါခလုတ်မှတစ်ဆင့် အက်ပ်ကို ဖွင့်ပါ။"
        )
    return (
        "<b>We didn't catch that.</b>\n"
        "All orders, payments, and support are handled inside the AShop app. Open the app below to continue."
    )


def msg_order_received(lang: str, checkout_id: str, total_mmk: int, wallet_used_mmk: int = 0) -> str:
    cid = html.escape(str(checkout_id or ""))
    if normalize_lang(lang) == "mm":
        pay_line = f"• ပေးချေမှု: <b>{total_mmk:,} MMK</b>"
        if wallet_used_mmk > 0:
            pay_line += f" (Wallet {wallet_used_mmk:,} MMK ပါဝင်)"
        return (
            "<b>အော်ဒါ လက်ခံရရှိပါသည်။</b>\n\n"
            f"• မှာယူမှုအမှတ်: <code>{cid}</code>\n"
            f"{pay_line}\n\n"
            "ငွေလွှဲပြေစာကို စစ်ဆေးနေပါသည်။ အတည်ပြုပြီးသည်နှင့် အကြောင်းကြားပေးပါမည်။"
        )
    pay_line = f"• Payment: <b>{total_mmk:,} MMK</b>"
    if wallet_used_mmk > 0:
        pay_line += f" (incl. {wallet_used_mmk:,} MMK from Wallet)"
    return (
        "<b>Order received.</b>\n\n"
        f"• Checkout: <code>{cid}</code>\n"
        f"{pay_line}\n\n"
        "We are verifying your payment receipt and will notify you as soon as it is confirmed."
    )


def msg_topup_received(lang: str, topup_id: str, amount_mmk: int) -> str:
    tid = html.escape(str(topup_id or ""))
    if normalize_lang(lang) == "mm":
        return (
            "<b>Wallet ငွေဖြည့်တောင်းဆိုမှု လက်ခံရရှိပါသည်။</b>\n\n"
            f"• အမှတ်စဉ်: <code>{tid}</code>\n"
            f"• ပမာဏ: <b>{amount_mmk:,} MMK</b>\n\n"
            "ငွေလွှဲပြေစာကို စစ်ဆေးနေပါသည်။ အတည်ပြုပြီးသည်နှင့် Wallet ထဲသို့ ထည့်သွင်းပေးပါမည်။"
        )
    return (
        "<b>Top-up request received.</b>\n\n"
        f"• Reference: <code>{tid}</code>\n"
        f"• Amount: <b>{amount_mmk:,} MMK</b>\n\n"
        "We are verifying your receipt and will credit your AShop Wallet shortly."
    )


def msg_payment_approved(
    lang: str,
    checkout_id: str,
    order_refs: list[str],
    quoted_mmk: int,
    wallet_used_mmk: int,
    is_pure_wallet: bool,
    change_mmk: int = 0,
) -> str:
    cid = html.escape(str(checkout_id or ""))
    refs_str = ", ".join(f"<code>{html.escape(r)}</code>" for r in order_refs)
    if normalize_lang(lang) == "mm":
        if is_pure_wallet:
            hdr = "<b>အော်ဒါ အတည်ပြုပြီးပါပြီ။</b>"
            amt = f"• AShop Wallet: <code>{wallet_used_mmk:,} MMK</code>"
        elif wallet_used_mmk > 0:
            hdr = "<b>ငွေပေးချေမှု အတည်ပြုပြီးပါပြီ။</b>"
            amt = (
                f"• KBZPay: <code>{quoted_mmk:,} MMK</code>\n"
                f"• AShop Wallet: <code>{wallet_used_mmk:,} MMK</code>"
            )
        else:
            hdr = "<b>ငွေပေးချေမှု အတည်ပြုပြီးပါပြီ။</b>"
            amt = f"• ပေးချေငွေ: <code>{quoted_mmk:,} MMK</code>"
        ch_line = f"\n• ပိုငွေပြန်အမ်း (Wallet): <code>+{change_mmk:,} MMK</code>" if change_mmk > 0 else ""
        return (
            f"{hdr}\n\n"
            f"• မှာယူမှုအမှတ်: <code>{cid}</code>\n"
            f"• အော်ဒါအမှတ်: {refs_str}\n"
            f"{amt}{ch_line}\n\n"
            "သင့်အော်ဒါကို ဆောင်ရွက်နေပါသည်။ ပြီးစီးသည်နှင့် အကြောင်းကြားပေးပါမည်။"
        )
    if is_pure_wallet:
        hdr = "<b>Order confirmed.</b>"
        amt = f"• Paid via AShop Wallet: <code>{wallet_used_mmk:,} MMK</code>"
    elif wallet_used_mmk > 0:
        hdr = "<b>Payment confirmed.</b>"
        amt = (
            f"• KBZPay: <code>{quoted_mmk:,} MMK</code>\n"
            f"• AShop Wallet: <code>{wallet_used_mmk:,} MMK</code>"
        )
    else:
        hdr = "<b>Payment confirmed.</b>"
        amt = f"• Total paid: <code>{quoted_mmk:,} MMK</code>"
    ch_line = f"\n• Change credited to Wallet: <code>+{change_mmk:,} MMK</code>" if change_mmk > 0 else ""
    return (
        f"{hdr}\n\n"
        f"• Checkout: <code>{cid}</code>\n"
        f"• Order(s): {refs_str}\n"
        f"{amt}{ch_line}\n\n"
        "Your order is now being processed. We will notify you as soon as delivery completes."
    )


def msg_reupload_requested(lang: str, checkout_id: str, is_dm_order: bool = False) -> str:
    cid = html.escape(str(checkout_id or ""))
    if normalize_lang(lang) == "mm":
        hint = (
            "ပိုမိုကြည်လင်သော KBZPay ပြေစာကို ဤနေရာသို့ ပြန်လည်ပေးပို့ပေးပါ။"
            if is_dm_order
            else "ပိုမိုကြည်လင်သော KBZPay ပြေစာကို အက်ပ်အတွင်း အော်ဒါစာမျက်နှာတွင် ပြန်လည်တင်ပေးပါ။"
        )
        return (
            "<b>ပြေစာအသစ် ပြန်လည်တင်ပေးရန် လိုအပ်ပါသည်။</b>\n\n"
            f"• မှာယူမှုအမှတ်: <code>{cid}</code>\n\n"
            f"ယခင်တင်ထားသော ပြေစာကို စစ်ဆေး၍မရပါ။ {hint}"
        )
    hint = (
        "Please reply directly with a clearer KBZPay receipt screenshot."
        if is_dm_order
        else "Open your order in the AShop app to upload a clearer or additional KBZPay receipt."
    )
    return (
        "<b>Additional receipt required.</b>\n\n"
        f"• Checkout: <code>{cid}</code>\n\n"
        f"We could not verify your previous screenshot. {hint}"
    )


def msg_checkout_rejected(lang: str, checkout_id: str, reason: str) -> str:
    cid = html.escape(str(checkout_id or ""))
    rsn = html.escape(str(reason or "Payment could not be verified"))
    if normalize_lang(lang) == "mm":
        return (
            "<b>အော်ဒါကို အတည်မပြုနိုင်ပါ။</b>\n\n"
            f"• မှာယူမှုအမှတ်: <code>{cid}</code>\n"
            f"• အကြောင်းရင်း: {rsn}\n\n"
            "မေးမြန်းလိုပါက အောက်ပါခလုတ်မှတစ်ဆင့် အက်ပ်အတွင်း အကူအညီဌာနသို့ ဆက်သွယ်နိုင်ပါသည်။"
        )
    return (
        "<b>Order not approved.</b>\n\n"
        f"• Checkout: <code>{cid}</code>\n"
        f"• Reason: {rsn}\n\n"
        "If this looks incorrect, tap Contact Support below to reach our team inside the app."
    )


def msg_partial_delivery(lang: str, ref_id: str, delivered: int, total: int, remaining: int) -> str:
    ref = html.escape(str(ref_id or ""))
    if normalize_lang(lang) == "mm":
        return (
            "<b>အော်ဒါ တစ်စိတ်တစ်ပိုင်း ပို့ဆောင်ပြီးပါပြီ။</b>\n\n"
            f"• အော်ဒါအမှတ်: <code>{ref}</code>\n"
            f"• ပို့ဆောင်ပြီး: <b>{delivered:,} / {total:,} R$</b>\n"
            f"• ကျန်ရှိနေသေးသည်: <b>{remaining:,} R$</b>\n\n"
            "Roblox Plus တွင် တစ်ရက်လျှင် 500 R$ နှင့် တစ်လလျှင် 1,000 R$ လက်ခံနိုင်မှု ကန့်သတ်ချက်ရှိပါသည်။ "
            "ကန့်သတ်ချက် ပြန်လည်ဖွင့်ချိန်တွင် ကျန် Robux ကို ဆက်လက်ပို့ဆောင်ပေးပါမည်။"
        )
    return (
        "<b>Partially delivered.</b>\n\n"
        f"• Order: <code>{ref}</code>\n"
        f"• Delivered: <b>{delivered:,} / {total:,} R$</b>\n"
        f"• Remaining: <b>{remaining:,} R$</b>\n\n"
        "Roblox Plus accounts have a 500 R$/day and 1,000 R$/month receiving limit. "
        "The remaining amount will continue once your limit resets."
    )


def msg_partial_closed(
    lang: str,
    ref_id: str,
    delivered: int,
    remaining: int,
    refund_mmk: int,
    credit_to_wallet: bool,
    new_wallet_bal: int | None = None,
) -> str:
    ref = html.escape(str(ref_id or ""))
    if normalize_lang(lang) == "mm":
        if credit_to_wallet and refund_mmk > 0:
            bal_ln = f"\n• Wallet လက်ကျန်: <b>{new_wallet_bal:,} MMK</b>" if new_wallet_bal is not None else ""
            return (
                "<b>အော်ဒါ ပိတ်သိမ်းပြီး Wallet သို့ ပြန်အမ်းပြီးပါပြီ။</b>\n\n"
                f"• အော်ဒါအမှတ်: <code>{ref}</code>\n"
                f"• ပို့ဆောင်ပြီး: <b>{delivered:,} R$</b>\n"
                f"• ပြန်အမ်းငွေ: <b>+{refund_mmk:,} MMK</b> ({remaining:,} R$){bal_ln}"
            )
        if refund_mmk == 0:
            return (
                "<b>အော်ဒါ ပိတ်သိမ်းပြီးပါပြီ။</b>\n\n"
                f"• အော်ဒါအမှတ်: <code>{ref}</code>\n"
                f"• ပို့ဆောင်ပြီး: <b>{delivered:,} R$</b>"
            )
        return (
            "<b>အော်ဒါ ပိတ်သိမ်းပြီး ငွေပြန်အမ်းပြီးပါပြီ။</b>\n\n"
            f"• အော်ဒါအမှတ်: <code>{ref}</code>\n"
            f"• ပို့ဆောင်ပြီး: <b>{delivered:,} R$</b>\n"
            f"• ပြန်အမ်းငွေ: <b>{refund_mmk:,} MMK</b> ({remaining:,} R$)"
        )
    if credit_to_wallet and refund_mmk > 0:
        bal_ln = f"\n• New Wallet balance: <b>{new_wallet_bal:,} MMK</b>" if new_wallet_bal is not None else ""
        return (
            "<b>Order closed and refunded to Wallet.</b>\n\n"
            f"• Order: <code>{ref}</code>\n"
            f"• Delivered: <b>{delivered:,} R$</b>\n"
            f"• Refunded: <b>+{refund_mmk:,} MMK</b> ({remaining:,} R$){bal_ln}"
        )
    if refund_mmk == 0:
        return (
            "<b>Order closed.</b>\n\n"
            f"• Order: <code>{ref}</code>\n"
            f"• Delivered: <b>{delivered:,} R$</b>"
        )
    return (
        "<b>Order closed and refunded.</b>\n\n"
        f"• Order: <code>{ref}</code>\n"
        f"• Delivered: <b>{delivered:,} R$</b>\n"
        f"• Refunded: <b>{refund_mmk:,} MMK</b> ({remaining:,} R$)"
    )


def msg_partial_refund_unlocked(lang: str, ref_id: str, remaining: int, refund_mmk: int) -> str:
    ref = html.escape(str(ref_id or ""))
    if normalize_lang(lang) == "mm":
        return (
            "<b>Wallet ပြန်အမ်းရန် ရွေးချယ်မှု ဖွင့်ပေးပြီးပါပြီ။</b>\n\n"
            f"• အော်ဒါအမှတ်: <code>{ref}</code>\n"
            f"• ကျန်ရှိနေသော ပမာဏ: <b>{remaining:,} R$</b>\n"
            f"• ပြန်အမ်းနိုင်သည့် ပမာဏ: <b>+{refund_mmk:,} MMK</b>\n\n"
            "Roblox limit ပြန်ဖွင့်ရန် မစောင့်လိုပါက အက်ပ်ထဲတွင် အော်ဒါကို ဖွင့်ပြီး AShop Wallet သို့ ချက်ချင်းပြန်အမ်းနိုင်ပါသည်။"
        )
    return (
        "<b>Self-refund is now available.</b>\n\n"
        f"• Order: <code>{ref}</code>\n"
        f"• Remaining: <b>{remaining:,} R$</b>\n"
        f"• Refund amount: <b>+{refund_mmk:,} MMK</b>\n\n"
        "If you prefer not to wait for your Roblox limit reset, open this order in the AShop app to refund the remainder directly to your Wallet."
    )


def msg_order_completed_app(lang: str, ref_id: str, item_label: str) -> str:
    ref = html.escape(str(ref_id or ""))
    item = html.escape(str(item_label or "Order"))
    if normalize_lang(lang) == "mm":
        return (
            "<b>အော်ဒါ ပို့ဆောင်ပြီးပါပြီ။</b>\n\n"
            f"• အော်ဒါအမှတ်: <code>{ref}</code>\n"
            f"• ပစ္စည်း: {item}\n\n"
            "ဘောက်ချာကို ကြည့်ရှုရန်နှင့် ဝန်ဆောင်မှုအပေါ် အမှတ်ပေးရန် အောက်ပါခလုတ်ကို နှိပ်ပါ။"
        )
    return (
        "<b>Order delivered.</b>\n\n"
        f"• Order: <code>{ref}</code>\n"
        f"• Item: {item}\n\n"
        "Open the app below to view your receipt and rate your experience."
    )


def msg_topup_approved(lang: str, topup_id: str, credited_mmk: int, new_bal: int, requested_mmk: int | None = None) -> str:
    tid = html.escape(str(topup_id or ""))
    adjusted = requested_mmk is not None and requested_mmk != credited_mmk
    if normalize_lang(lang) == "mm":
        adj_ln = (
            f"\n• မှတ်ချက်: တောင်းဆိုထားသော {requested_mmk:,} MMK မှ လက်ခံရရှိသည့် ပမာဏအတိုင်း ပြင်ဆင်အတည်ပြုပါသည်။"
            if adjusted
            else ""
        )
        return (
            "<b>AShop Wallet ငွေဖြည့်ပြီးပါပြီ။</b>\n\n"
            f"• အမှတ်စဉ်: <code>{tid}</code>\n"
            f"• ထည့်သွင်းငွေ: <b>+{credited_mmk:,} MMK</b>\n"
            f"• လက်ကျန်ငွေ: <b>{new_bal:,} MMK</b>{adj_ln}"
        )
    adj_ln = (
        f"\n• Note: Adjusted from {requested_mmk:,} MMK requested to match the amount received."
        if adjusted
        else ""
    )
    return (
        "<b>AShop Wallet topped up.</b>\n\n"
        f"• Reference: <code>{tid}</code>\n"
        f"• Credited: <b>+{credited_mmk:,} MMK</b>\n"
        f"• New balance: <b>{new_bal:,} MMK</b>{adj_ln}"
    )


def msg_topup_rejected(lang: str, topup_id: str, reason: str) -> str:
    tid = html.escape(str(topup_id or ""))
    rsn = html.escape(str(reason or "Payment could not be verified"))
    if normalize_lang(lang) == "mm":
        return (
            "<b>Wallet ငွေဖြည့်တောင်းဆိုမှုကို အတည်မပြုနိုင်ပါ။</b>\n\n"
            f"• အမှတ်စဉ်: <code>{tid}</code>\n"
            f"• အကြောင်းရင်း: {rsn}\n\n"
            "မေးမြန်းလိုပါက အောက်ပါခလုတ်မှတစ်ဆင့် အက်ပ်အတွင်း အကူအညီဌာနသို့ ဆက်သွယ်နိုင်ပါသည်။"
        )
    return (
        "<b>Top-up not approved.</b>\n\n"
        f"• Reference: <code>{tid}</code>\n"
        f"• Reason: {rsn}\n\n"
        "If this looks incorrect, tap Contact Support below to reach our team inside the app."
    )


def msg_giftcard_delivered_caption(lang: str, ref_id: str, label: str) -> str:
    ref = html.escape(str(ref_id or ""))
    lbl = html.escape(str(label or "Roblox Gift Card [Global]"))
    if normalize_lang(lang) == "mm":
        return f"<b>Gift Card ပို့ဆောင်ပြီးပါပြီ</b>\n• အော်ဒါအမှတ်: <code>{ref}</code>\n• {lbl}"
    return f"<b>Gift Card delivered</b>\n• Order: <code>{ref}</code>\n• {lbl}"


def msg_giftcard_pin_reminder(lang: str, robux_amount: int) -> str:
    amt = f"{int(robux_amount or 1000):,}"
    if normalize_lang(lang) == "mm":
        return (
            "roblox.com/redeem တွင် Code ကို ထည့်သွင်းပါ။\n"
            f"Global Code ဖြစ်သောကြောင့် {amt} Robux သည် အကောင့်ထဲသို့ တိုက်ရိုက်ဝင်ရောက်ပါမည်။"
        )
    return (
        "Redeem at roblox.com/redeem.\n"
        f"This Global code adds {amt} Robux directly to your balance in any region."
    )


def _format_warranty_expiry(iso_str: str) -> str:
    if not (iso_str or "").strip():
        return ""
    dt = parse_mmt(iso_str)
    if dt is None:
        try:
            dt = datetime.datetime.fromisoformat(str(iso_str).replace("Z", "+00:00")).astimezone(MMT_TZ)
        except Exception:
            return ""
    return f" (expires {dt.strftime('%b %d, %H:%M')} MMT)"


def msg_bf_credentials_dm(order: dict[str, Any], credentials: dict[str, Any], lang: str = "en") -> str:
    """Spoiler-protected, HTML-escaped, zero-emoji-body Blox Fruits credentials DM."""
    lg = normalize_lang(lang)
    is_mm = lg == "mm"
    ref_id = html.escape(str(order.get("ref_id") or ""))
    account_title = html.escape(str(order.get("bf_title") or order.get("account_title") or order.get("bf_account_code") or "Blox Fruits Account"))
    account_code = html.escape(str(order.get("bf_account_code") or ""))

    w_tier = str(order.get("warranty_tier") or "none").strip().lower()
    w_map = _WARRANTY_LABELS_MM if is_mm else _WARRANTY_LABELS_EN
    w_label = html.escape(str(order.get("warranty_label") or w_map.get(w_tier, w_map["none"])))
    w_exp = html.escape(_format_warranty_expiry(str(order.get("warranty_expires_at") or "")))

    creds = credentials if isinstance(credentials, dict) else {}
    c_user = str(creds.get("username") or creds.get("roblox_username") or "").strip()
    c_pass = str(creds.get("password") or "").strip()
    c_email = str(creds.get("email") or "").strip()
    c_email_pass = str(creds.get("email_password") or "").strip()
    c_note = str(creds.get("note") or creds.get("notes") or creds.get("recovery_info") or creds.get("instructions") or "").strip()

    if is_mm:
        lines = [
            "<b>Blox Fruits အကောင့် ပို့ဆောင်ပြီးပါပြီ။</b>",
            f"• အော်ဒါအမှတ်: <code>{ref_id}</code>",
            f"• အကောင့်: {account_title}" + (f" (<code>{account_code}</code>)" if account_code else ""),
            f"• အာမခံ: {w_label}{w_exp}",
            "",
            "<b>အကောင့်ဝင်ရောက်ရန် အချက်အလက်များ</b> (ကြည့်ရှုရန် နှိပ်ပါ):",
        ]
    else:
        lines = [
            "<b>Blox Fruits account delivered.</b>",
            f"• Order: <code>{ref_id}</code>",
            f"• Account: {account_title}" + (f" (<code>{account_code}</code>)" if account_code else ""),
            f"• Warranty: {w_label}{w_exp}",
            "",
            "<b>Login details</b> (tap to reveal):",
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

    if is_mm:
        lines.extend([
            "",
            "<i>ဝင်ရောက်ပြီးပါက Password ပြောင်းလဲ၍ သင့် Email ကို ချက်ချင်းထည့်သွင်းပါ။ ဤအချက်အလက်များကို အခြားသူများအား မမျှဝေပါနှင့်။</i>",
        ])
    else:
        lines.extend([
            "",
            "<i>Change your password and add your email immediately after signing in. Never share these credentials.</i>",
        ])
    return "\n".join(lines)
