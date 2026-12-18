"""
Telegram Business DM Self-Help Auto-Order Engine (@aceyredd DMs).
Clean state machine reusing Mini App checkout/receipt tables, QR+OCR cross-check,
and atomic Admin approval flows while keeping regular DM customers untouched via /testuser.
"""

from __future__ import annotations

import datetime
import html
import json
import random
import re
from typing import Any

import aiosqlite
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.ext import ContextTypes

from config_db import (
    ADMIN_USER_ID,
    DB_PATH,
    DEFAULT_PLUS_GUIDE,
    MMT_TZ,
    calculate_robux_price,
    get_config,
    get_dm_selfhelp_mode,
    get_dm_test_users,
    get_method_rates,
    get_ops_chat_id,
    get_partner_name,
    is_admin,
    is_feature_enabled,
    pause_dm_session,
    render_custom_emojis,
    set_config,
    set_dm_test_users,
)
from kpay_ocr import (
    check_duplicate_receipt_hash,
    check_duplicate_txn_id,
    verify_kpay_receipt_cross_check_async,
)
from miniapp_api import (
    _MAX_RECEIPT_BYTES,
    _build_verification_summary,
    _lookup_roblox_user_live,
    _send_ops_approval_card,
    _upload_receipt_to_telegram_storage,
    _validate_and_clean_receipt_image,
)

_RBLX_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
_DM_MAX_ITEMS = 5
_DM_MAX_RECEIPTS = 4
_DM_CHECKOUT_TTL_MIN = 30
_WELCOME_COOLDOWN_HOURS = 12
_ADMIN_PAUSE_MINUTES = 30

_IMAGE_KEY_MAP = {
    "plus": ("dm_img_plus", "Roblox Plus Transfer"),
    "group": ("dm_img_group", "Group Payout"),
    "gp": ("dm_img_group", "Group Payout"),
    "giftcard": ("dm_img_giftcard", "$10 Gift Card"),
    "gc": ("dm_img_giftcard", "$10 Gift Card"),
    "guide": ("dm_img_guide", "Buy Guide"),
    "welcome": ("dm_img_welcome", "Welcome / Menu"),
}

# ==============================================================================
# CENTRALIZED PLACEHOLDER COPY (Burmese/English — easy to edit in one place)
# ==============================================================================
DM_COPY = {
    "welcome": (
        "မင်္ဂလာပါ <b>{shop_name}</b> မှ ကြိုဆိုပါတယ် 👋\n\n"
        "Robux ကို အလိုအလျောက် စိတ်ချမြန်ဆန်စွာ ဝယ်ယူရန် <code>/start</code> လို့ ရိုက်ပို့နိုင်သလို "
        "အောက်က ခလုတ်ကို နှိပ်ပြီး Menu ဖွင့်နိုင်ပါတယ်ဗျ 👇"
    ),
    "main_menu": (
        "🛍️ <b>{shop_name} — Robux Self-Help Menu</b>\n\n"
        "ကြည့်ရှုဝယ်ယူလိုသော ဝန်ဆောင်မှုကို ရွေးချယ်ပေးပါဗျ 👇"
    ),
    "add_more_picker": (
        "➕ <b>နောက်ထပ် Account / Item ထပ်ထည့်မည်</b>\n\n"
        "ထပ်ထည့်လိုသော Service ကို ရွေးချယ်ပေးပါဗျ 👇"
    ),
    "btn_open_menu": "🛍️ Open Menu",
    "btn_plus": "⚡ Robux Plus ဈေးနှုန်း",
    "btn_group": "👥 Group Payout ဈေးနှုန်း",
    "btn_giftcard": "🎁 $10 Gift Card",
    "btn_guide": "📖 ဝယ်ယူနည်း (Guide)",
    "btn_buy_now": "🛒 ဝယ်ယူမည် (Buy Now)",
    "btn_out_of_stock": "🔴 လောလောဆယ် Out of Stock ဖြစ်နေပါသည်",
    "btn_back_home": "◀️ Main Menu",
    "btn_back": "◀️ Back",
    "btn_cancel": "❌ Cancel",
    "btn_custom_amount": "✏️ စိတ်ကြိုက်ပမာဏ ရိုက်ထည့်မည်",
    "btn_confirm_kpay": "✅ Confirm & Get KPay",
    "btn_add_account": "➕ Add Another Account",
    "btn_remove_last": "🗑️ Remove Last",
    "btn_submit_order": "✅ Confirm & Submit Order",
    "btn_add_receipt": "➕ Add Another Receipt",
    "btn_replace_receipt": "🔄 Replace Last Receipt",
    "btn_talk_admin": "💬 Admin နှင့် စကားပြောရန်",
    "ask_custom_amount": (
        "✏️ <b>{method_label}</b> အတွက် ဝယ်ယူလိုသော Robux ပမာဏ (<code>50 - 20,000 R$</code>) ကို "
        "ဂဏန်းသက်သက် ရိုက်ပို့ပေးပါဗျ (ဥပမာ: <code>250</code>) 👇"
    ),
    "bad_custom_amount": (
        "⚠️ <code>50</code> မှ <code>20,000</code> R$ အတွင်း ဂဏန်းသက်သက် ရိုက်ပို့ပေးပါဗျ (ဥပမာ: <code>250</code>)။"
    ),
    "ask_roblox_username": (
        "🎮 <b>{method_label} — {amount:,} R$ ({price:,} Ks)</b>\n\n"
        "Robux ထည့်ပေးရမည့် <b>Roblox Username</b> ကို ရိုက်ပို့ပေးပါဗျ 👇"
    ),
    "bad_roblox_username": (
        "⚠️ Roblox Username မှားယွင်းနေပါတယ် (စာလုံး/ဂဏန်း/<code>_</code> ၃ လုံးမှ ၂၀ လုံးအတွင်း ဖြစ်ရပါမည်)။ "
        "ပြန်လည်ရိုက်ပို့ပေးပါဗျ 👇"
    ),
    "roblox_not_found": (
        "❌ <code>{username}</code> အမည်ဖြင့် Roblox Account ရှာမတွေ့ပါ။ "
        "Username မှန်ကန်စွာ စစ်ဆေးပြီး ပြန်ရိုက်ပို့ပေးပါဗျ 👇"
    ),
    "ask_receipt_hint": (
        "🧾 ငွေလွှဲပြေစာ (Screenshot) ပုံကို ပို့ပေးပါဗျ။\n"
        "<i>(အခက်အခဲရှိပါက အောက်က Admin ခလုတ်ကို နှိပ်နိုင်ပါတယ်)</i>"
    ),
    "human_paused": (
        "💬 Admin ထံ အကြောင်းကြားပေးထားပါပြီဗျ။ ခဏနေ Admin ကိုယ်တိုင် လာဖြေပေးပါမယ် 🙏"
    ),
    "cancelled": "✅ လက်ရှိ Order ကို ဖျက်သိမ်းလိုက်ပါပြီဗျ။ ပြန်လည်ဝယ်ယူလိုပါက <code>/start</code> နှိပ်နိုင်ပါတယ်။",
    "expired": "⏳ KPay ငွေပေးချေချိန် ၃၀ မိနစ် ကျော်လွန်သွားပါပြီဗျ။ <code>/start</code> နှိပ်ပြီး အသစ်ပြန်စပေးပါ 🙏",
    "submitted": (
        "✅ <b>Order တင်သွင်းပြီးပါပြီ! ({checkout_id})</b>\n\n"
        "• စုစုပေါင်း: <code>{quoted:,} MMK</code>\n"
        "• ပို့ထားသောပြေစာ: <b>{slip_count}</b> စောင်\n\n"
        "Admin မှ ပြေစာစစ်ဆေးပြီးသည်နှင့် ချက်ချင်း အတည်ပြုပေးပါမယ်ဗျ 🙏"
    ),
}


# ==============================================================================
# BUSINESS CONNECTION SEND / EDIT HELPERS
# ==============================================================================
async def _send_dm(
    bot,
    chat_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    b_conn_id: str = "",
):
    kw: dict[str, Any] = {
        "chat_id": int(chat_id),
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        kw["reply_markup"] = reply_markup
    if b_conn_id:
        kw["business_connection_id"] = b_conn_id
    return await bot.send_message(**kw)


async def _send_dm_photo(
    bot,
    chat_id: int,
    photo_id: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    b_conn_id: str = "",
):
    kw: dict[str, Any] = {
        "chat_id": int(chat_id),
        "photo": photo_id,
        "caption": caption[:1000],
        "parse_mode": "HTML",
    }
    if reply_markup is not None:
        kw["reply_markup"] = reply_markup
    if b_conn_id:
        kw["business_connection_id"] = b_conn_id
    return await bot.send_photo(**kw)


async def _clear_msg_markup(bot, msg: Message | None, b_conn_id: str = "") -> None:
    if not msg:
        return
    try:
        kw: dict[str, Any] = {"chat_id": msg.chat_id, "message_id": msg.message_id, "reply_markup": None}
        if b_conn_id:
            kw["business_connection_id"] = b_conn_id
        await bot.edit_message_reply_markup(**kw)
    except Exception:
        pass


# ==============================================================================
# SESSION PERSISTENCE HELPERS (dm_sessions)
# ==============================================================================
async def _get_session(tg_user_id: int) -> dict[str, Any]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT tg_user_id, COALESCE(business_connection_id, ''), COALESCE(state, 'IDLE'),
                   COALESCE(draft_json, '{}'), COALESCE(last_welcome_at, ''), COALESCE(paused_until, ''),
                   active_menu_msg_id, updated_at
            FROM dm_sessions WHERE tg_user_id = ?
            """,
            (int(tg_user_id),),
        )
        row = await cur.fetchone()
    if not row:
        return {
            "tg_user_id": int(tg_user_id),
            "business_connection_id": "",
            "state": "IDLE",
            "draft": {},
            "last_welcome_at": "",
            "paused_until": "",
            "active_menu_msg_id": None,
            "updated_at": "",
        }
    try:
        draft = json.loads(row[3] or "{}")
        if not isinstance(draft, dict):
            draft = {}
    except Exception:
        draft = {}
    return {
        "tg_user_id": int(row[0]),
        "business_connection_id": row[1] or "",
        "state": row[2] or "IDLE",
        "draft": draft,
        "last_welcome_at": row[4] or "",
        "paused_until": row[5] or "",
        "active_menu_msg_id": row[6],
        "updated_at": row[7] or "",
    }


async def _save_session(
    tg_user_id: int,
    *,
    b_conn_id: str | None = None,
    state: str | None = None,
    draft: dict[str, Any] | None = None,
    last_welcome_at: str | None = None,
    paused_until: str | None = None,
    active_menu_msg_id: int | None = None,
) -> None:
    curr = await _get_session(tg_user_id)
    new_bconn = curr["business_connection_id"] if b_conn_id is None else (b_conn_id or curr["business_connection_id"])
    new_state = curr["state"] if state is None else state
    new_draft = curr["draft"] if draft is None else draft
    new_wel = curr["last_welcome_at"] if last_welcome_at is None else last_welcome_at
    new_pause = curr["paused_until"] if paused_until is None else paused_until
    new_mid = curr["active_menu_msg_id"] if active_menu_msg_id is None else active_menu_msg_id
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO dm_sessions (
                tg_user_id, business_connection_id, state, draft_json,
                last_welcome_at, paused_until, active_menu_msg_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tg_user_id) DO UPDATE SET
                business_connection_id = excluded.business_connection_id,
                state = excluded.state,
                draft_json = excluded.draft_json,
                last_welcome_at = excluded.last_welcome_at,
                paused_until = excluded.paused_until,
                active_menu_msg_id = excluded.active_menu_msg_id,
                updated_at = excluded.updated_at
            """,
            (
                int(tg_user_id),
                new_bconn,
                new_state,
                json.dumps(new_draft),
                new_wel,
                new_pause,
                new_mid,
                now_iso,
            ),
        )
        await db.commit()


def _is_iso_in_future(iso_str: str) -> bool:
    if not iso_str:
        return False
    try:
        dt = datetime.datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=MMT_TZ)
        return dt > datetime.datetime.now(MMT_TZ)
    except Exception:
        return False


def _is_cooldown_elapsed(iso_str: str, hours: int) -> bool:
    if not iso_str:
        return True
    try:
        dt = datetime.datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=MMT_TZ)
        return (datetime.datetime.now(MMT_TZ) - dt) >= datetime.timedelta(hours=hours)
    except Exception:
        return True


def _get_cmd_token(text: str) -> str:
    first = (text or "").strip().split()[0].lower() if (text or "").strip() else ""
    if "@" in first:
        first = first.split("@", 1)[0]
    return first


# ==============================================================================
# PRODUCT & MENU RENDERERS
# ==============================================================================
def _build_main_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(DM_COPY["btn_plus"], callback_data="dmsh:view:PLUS"),
            InlineKeyboardButton(DM_COPY["btn_group"], callback_data="dmsh:view:GROUP"),
        ],
        [
            InlineKeyboardButton(DM_COPY["btn_giftcard"], callback_data="dmsh:view:GIFTCARD"),
            InlineKeyboardButton(DM_COPY["btn_guide"], callback_data="dmsh:view:GUIDE"),
        ],
    ])


async def _send_main_menu(bot, chat_id: int, b_conn_id: str = "", adding_more: bool = False) -> None:
    shop_name = await get_config("shop_name", "AShop")
    if adding_more:
        markup = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(DM_COPY["btn_plus"], callback_data="dmsh:buy:PLUS"),
                InlineKeyboardButton(DM_COPY["btn_group"], callback_data="dmsh:buy:GROUP"),
            ],
            [
                InlineKeyboardButton(DM_COPY["btn_giftcard"], callback_data="dmsh:buy:GIFTCARD"),
                InlineKeyboardButton(DM_COPY["btn_back"], callback_data="dmsh:review"),
            ],
        ])
        await _send_dm(bot, chat_id, DM_COPY["add_more_picker"], reply_markup=markup, b_conn_id=b_conn_id)
        return

    text = DM_COPY["main_menu"].format(shop_name=html.escape(shop_name))
    markup = _build_main_menu_markup()
    welcome_img = (await get_config("dm_img_welcome", "")).strip()
    if welcome_img:
        try:
            await _send_dm_photo(bot, chat_id, welcome_img, text, reply_markup=markup, b_conn_id=b_conn_id)
            return
        except Exception:
            pass
    await _send_dm(bot, chat_id, text, reply_markup=markup, b_conn_id=b_conn_id)


async def _send_product_view(bot, chat_id: int, section: str, b_conn_id: str = "") -> None:
    sec = section.strip().upper()
    t1 = float(await get_config("tier1_rate", "59") or "59")
    t2 = float(await get_config("tier2_rate", "58") or "58")
    t3 = float(await get_config("tier3_rate", "57") or "57")
    t2_5 = (t2 + t3) / 2.0
    gp_sell = float(await get_config("gp_sell_rate", "46") or "46")
    gc_sell = int(round(float(await get_config("gc_10_sell", "58000") or "58000")))

    plus_ok = await is_feature_enabled("toggle_plus_in_stock", "1")
    gp_ok = await is_feature_enabled("toggle_gp_in_stock", "1")
    gc_ok = await is_feature_enabled("toggle_gc_available", "1")

    img_fid = ""
    rows: list[list[InlineKeyboardButton]] = []

    if sec == "PLUS":
        img_fid = (await get_config("dm_img_plus", "")).strip()
        caption = (
            "⚡ <b>Roblox Plus Transfer ဈေးနှုန်းများ</b>\n\n"
            f"• 100 R$ = <b>{int(round(100 * t1)):,} Ks</b>\n"
            f"• 200 R$ = <b>{int(round(200 * t2)):,} Ks</b>\n"
            f"• 300 R$ = <b>{int(round(300 * t2)):,} Ks</b>\n"
            f"• 400 R$ = <b>{int(round(400 * t2_5)):,} Ks</b>\n"
            f"• 500 R$ = <b>{int(round(500 * t3)):,} Ks</b>\n"
            f"• 1,000 R$ = <b>{int(round(1000 * t3)):,} Ks</b>\n\n"
            "💡 <i>Fast Delivery • စိတ်ကြိုက်ပမာဏ (50+ R$) လည်း ဝယ်ယူနိုင်ပါတယ်ဗျ</i>"
        )
        buy_btn = (
            InlineKeyboardButton(DM_COPY["btn_buy_now"], callback_data="dmsh:buy:PLUS")
            if plus_ok
            else InlineKeyboardButton(DM_COPY["btn_out_of_stock"], callback_data="dmsh:oos:PLUS")
        )
        rows.append([buy_btn])
        rows.append([
            InlineKeyboardButton(DM_COPY["btn_guide"], callback_data="dmsh:view:GUIDE"),
            InlineKeyboardButton(DM_COPY["btn_back_home"], callback_data="dmsh:home"),
        ])

    elif sec == "GROUP":
        img_fid = (await get_config("dm_img_group", "")).strip()
        caption = (
            "👥 <b>Group Payout ဈေးနှုန်း (၁၅ ရက်စောင့်ပြီးသူများ)</b>\n\n"
            f"• 1 Robux = <b>{int(gp_sell) if gp_sell.is_integer() else gp_sell} Ks</b>\n"
            f"• 100 R$ = <b>{int(round(100 * gp_sell)):,} Ks</b>\n"
            f"• 500 R$ = <b>{int(round(500 * gp_sell)):,} Ks</b>\n"
            f"• 1,000 R$ = <b>{int(round(1000 * gp_sell)):,} Ks</b>"
            # v2 hook: add Group 15-day Eligibility check button (dmsh:elig) here
        )
        buy_btn = (
            InlineKeyboardButton(DM_COPY["btn_buy_now"], callback_data="dmsh:buy:GROUP")
            if gp_ok
            else InlineKeyboardButton(DM_COPY["btn_out_of_stock"], callback_data="dmsh:oos:GROUP")
        )
        rows.append([buy_btn])
        rows.append([InlineKeyboardButton(DM_COPY["btn_back_home"], callback_data="dmsh:home")])

    elif sec == "GIFTCARD":
        img_fid = (await get_config("dm_img_giftcard", "")).strip()
        caption = (
            "🎁 <b>$10 Roblox Gift Card</b>\n\n"
            f"• 1x ($10 Code) = <b>{gc_sell:,} Ks</b>\n"
            "• Global Redeemable Code (10–30 mins)\n"
            "• Roblox Password မလိုပါ — Code တိုက်ရိုက်ပို့ပေးပါတယ်"
        )
        buy_btn = (
            InlineKeyboardButton(DM_COPY["btn_buy_now"], callback_data="dmsh:buy:GIFTCARD")
            if gc_ok
            else InlineKeyboardButton(DM_COPY["btn_out_of_stock"], callback_data="dmsh:oos:GIFTCARD")
        )
        rows.append([buy_btn])
        rows.append([InlineKeyboardButton(DM_COPY["btn_back_home"], callback_data="dmsh:home")])

    else:  # GUIDE
        img_fid = (await get_config("dm_img_guide", "")).strip()
        raw_guide = await get_config("plus_guide_text", DEFAULT_PLUS_GUIDE)
        caption = render_custom_emojis(raw_guide)
        rows.append([
            InlineKeyboardButton(DM_COPY["btn_plus"], callback_data="dmsh:view:PLUS"),
            InlineKeyboardButton(DM_COPY["btn_back_home"], callback_data="dmsh:home"),
        ])

    markup = InlineKeyboardMarkup(rows)
    if img_fid:
        try:
            await _send_dm_photo(bot, chat_id, img_fid, caption, reply_markup=markup, b_conn_id=b_conn_id)
            return
        except Exception:
            pass
    await _send_dm(bot, chat_id, caption, reply_markup=markup, b_conn_id=b_conn_id)


def _method_label(method: str) -> str:
    m = (method or "PLUS").upper()
    if m == "GROUP":
        return "Group Payout"
    if m == "GIFTCARD":
        return "$10 Gift Card"
    return "Roblox Plus Transfer"


async def _send_amount_picker(bot, chat_id: int, method: str, b_conn_id: str = "") -> None:
    m = method.strip().upper()
    if m == "PLUS":
        buttons = [
            [
                InlineKeyboardButton("100 R$", callback_data="dmsh:amt:PLUS:100"),
                InlineKeyboardButton("200 R$", callback_data="dmsh:amt:PLUS:200"),
            ],
            [
                InlineKeyboardButton("300 R$", callback_data="dmsh:amt:PLUS:300"),
                InlineKeyboardButton("500 R$", callback_data="dmsh:amt:PLUS:500"),
            ],
            [InlineKeyboardButton(DM_COPY["btn_custom_amount"], callback_data="dmsh:custom:PLUS")],
            [InlineKeyboardButton(DM_COPY["btn_back"], callback_data="dmsh:view:PLUS")],
        ]
        prompt = "⚡ <b>Roblox Plus Transfer</b>\nဝယ်ယူလိုသော Robux ပမာဏကို ရွေးချယ်ပေးပါဗျ 👇"
    elif m == "GROUP":
        buttons = [
            [
                InlineKeyboardButton("100 R$", callback_data="dmsh:amt:GROUP:100"),
                InlineKeyboardButton("200 R$", callback_data="dmsh:amt:GROUP:200"),
                InlineKeyboardButton("300 R$", callback_data="dmsh:amt:GROUP:300"),
            ],
            [
                InlineKeyboardButton("500 R$", callback_data="dmsh:amt:GROUP:500"),
                InlineKeyboardButton("1,000 R$", callback_data="dmsh:amt:GROUP:1000"),
            ],
            [InlineKeyboardButton(DM_COPY["btn_custom_amount"], callback_data="dmsh:custom:GROUP")],
            [InlineKeyboardButton(DM_COPY["btn_back"], callback_data="dmsh:view:GROUP")],
        ]
        prompt = "👥 <b>Group Payout</b>\nဝယ်ယူလိုသော Robux ပမာဏကို ရွေးချယ်ပေးပါဗျ 👇"
    else:  # GIFTCARD
        gc_sell = int(round(float(await get_config("gc_10_sell", "58000") or "58000")))
        buttons = [
            [
                InlineKeyboardButton(f"1x ({gc_sell:,} Ks)", callback_data="dmsh:amt:GIFTCARD:1"),
                InlineKeyboardButton(f"2x ({gc_sell*2:,} Ks)", callback_data="dmsh:amt:GIFTCARD:2"),
            ],
            [InlineKeyboardButton(f"3x ({gc_sell*3:,} Ks)", callback_data="dmsh:amt:GIFTCARD:3")],
            [InlineKeyboardButton(DM_COPY["btn_back"], callback_data="dmsh:view:GIFTCARD")],
        ]
        prompt = "🎁 <b>$10 Roblox Gift Card</b>\nဝယ်ယူလိုသော အရေအတွက်ကို ရွေးချယ်ပေးပါဗျ 👇"

    await _send_dm(bot, chat_id, prompt, reply_markup=InlineKeyboardMarkup(buttons), b_conn_id=b_conn_id)


async def _send_order_review(bot, chat_id: int, items: list[dict[str, Any]], b_conn_id: str = "") -> None:
    if not items:
        await _send_main_menu(bot, chat_id, b_conn_id=b_conn_id)
        return

    lines = ["🛒 <b>Order Summary (အတည်ပြုရန်)</b>\n"]
    total_mmk = 0
    for idx, it in enumerate(items, 1):
        m = str(it.get("method") or "PLUS").upper()
        sp = int(it.get("sale_price") or 0)
        total_mmk += sp
        if m == "GIFTCARD":
            qty = int(it.get("amount") or 1)
            lines.append(f"{idx}. 🎁 <b>{qty}x $10 Gift Card</b> — <code>{sp:,} Ks</code>")
        else:
            r_user = html.escape(str(it.get("roblox_username") or ""))
            amt = int(it.get("amount") or 0)
            lines.append(f"{idx}. <b>{html.escape(_method_label(m))}</b> · <code>{r_user}</code> ({amt:,} R$) — <code>{sp:,} Ks</code>")

    lines.append(f"\n💰 <b>စုစုပေါင်း (Total):</b> <code>{total_mmk:,} MMK</code>")
    lines.append("\nနောက်ထပ် Roblox Account ထပ်ထည့်လိုပါက <b>Add Another Account</b> ကို နှိပ်နိုင်ပါတယ် 👇")

    kb = [[InlineKeyboardButton(DM_COPY["btn_confirm_kpay"], callback_data="dmsh:checkout")]]
    if len(items) < _DM_MAX_ITEMS:
        kb.append([InlineKeyboardButton(DM_COPY["btn_add_account"], callback_data="dmsh:add_more")])
    kb.append([
        InlineKeyboardButton(DM_COPY["btn_remove_last"], callback_data="dmsh:remove_last"),
        InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel"),
    ])
    await _send_dm(bot, chat_id, "\n".join(lines), reply_markup=InlineKeyboardMarkup(kb), b_conn_id=b_conn_id)


async def _compute_server_item(method: str, amount: int, roblox_username: str = "", rblx_profile: dict | None = None) -> dict[str, Any]:
    m = method.strip().upper()
    if m == "GIFTCARD":
        qty = int(amount)
        gc_sell = int(round(float(await get_config("gc_10_sell", "58000") or "58000")))
        gc_buy = int(round(float(await get_config("gc_10_buy", "50000") or "50000")))
        return {
            "product_id": "robux-giftcard",
            "title_en": "$10 Roblox Gift Card",
            "method": "GIFTCARD",
            "roblox_username": "N/A",
            "roblox_user_id": None,
            "avatar_url": "",
            "amount": qty,
            "sale_price": qty * gc_sell,
            "cost_price": qty * gc_buy,
        }

    sale_price, _ = await calculate_robux_price(amount, m)
    _, buy_rate = await get_method_rates(m, amount)
    cost_price = int(round(amount * buy_rate))
    clean_u = rblx_profile["username"] if rblx_profile else roblox_username.strip().lstrip("@")
    return {
        "product_id": "robux-group" if m == "GROUP" else "robux-plus",
        "title_en": "Robux Group Payout" if m == "GROUP" else "Roblox Plus Transfer",
        "method": m,
        "roblox_username": clean_u,
        "roblox_user_id": rblx_profile.get("id") if rblx_profile else None,
        "avatar_url": rblx_profile.get("avatar_url", "") if rblx_profile else "",
        "amount": int(amount),
        "sale_price": int(sale_price),
        "cost_price": int(cost_price),
    }


async def _start_checkout_and_prompt_kpay(bot, tg_user, chat_id: int, draft: dict[str, Any], b_conn_id: str = "") -> None:
    items = list(draft.get("items") or [])
    if not items:
        await _save_session(chat_id, state="IDLE", draft={})
        await _send_main_menu(bot, chat_id, b_conn_id=b_conn_id)
        return

    quoted_total = sum(int(it.get("sale_price") or 0) for it in items)
    paid_to = (await get_config("default_payment_collector", "FRIEND") or "FRIEND").strip().upper()
    if paid_to not in ("FRIEND", "ME"):
        paid_to = "FRIEND"
    kpay_name = (await get_config("friend_kpay_name" if paid_to == "FRIEND" else "my_kpay_name", "")).strip()
    if not kpay_name:
        kpay_name = await get_partner_name() if paid_to == "FRIEND" else "Admin"
    kpay_phone = (await get_config("friend_kpay_phone" if paid_to == "FRIEND" else "my_kpay_phone", "")).strip() or "Not set"
    qr_fid = (await get_config("friend_kpay_qr_file_id" if paid_to == "FRIEND" else "my_kpay_qr_file_id", "")).strip()

    now_dt = datetime.datetime.now(MMT_TZ)
    exp_dt = now_dt + datetime.timedelta(minutes=_DM_CHECKOUT_TTL_MIN)
    cid = f"CHK-{now_dt.strftime('%Y%m%d')}-{random.randint(1000, 9999)}"
    now_iso = now_dt.isoformat()
    exp_iso = exp_dt.isoformat()
    uname = (getattr(tg_user, "username", "") or "").strip().lstrip("@")
    fname = f"{getattr(tg_user, 'first_name', '') or ''} {getattr(tg_user, 'last_name', '') or ''}".strip() or uname or str(chat_id)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        try:
            await db.execute(
                """
                UPDATE miniapp_checkouts
                SET status = 'EXPIRED', updated_at = ?
                WHERE tg_user_id = ? AND status = 'AWAITING_PAYMENT'
                """,
                (now_iso, int(chat_id)),
            )
            ver_summary = json.dumps(_build_verification_summary([], quoted_total))
            await db.execute(
                """
                INSERT INTO miniapp_checkouts (
                    checkout_id, tg_user_id, tg_username, tg_full_name, status,
                    quoted_total_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                    items_json, verification_summary_json, business_connection_id, source,
                    created_at, expires_at, updated_at
                ) VALUES (?, ?, ?, ?, 'AWAITING_PAYMENT', ?, ?, ?, ?, ?, ?, ?, 'DM', ?, ?, ?)
                """,
                (
                    cid, int(chat_id), uname, fname, quoted_total, paid_to, kpay_name, kpay_phone,
                    json.dumps(items), ver_summary, b_conn_id, now_iso, exp_iso, now_iso,
                ),
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise

    await _save_session(
        chat_id,
        b_conn_id=b_conn_id,
        state="AWAITING_RECEIPT",
        draft={"checkout_id": cid, "hint_sent": False},
    )

    kpay_text = (
        f"💳 <b>KBZPay ငွေလွှဲရန် — {html.escape(cid)}</b>\n\n"
        f"• <b>အမည်:</b> {html.escape(kpay_name)}\n"
        f"• <b>KPay ဖုန်း:</b> <code>{html.escape(kpay_phone)}</code>\n"
        f"• <b>လွှဲရမည့်ပမာဏ:</b> <code>{quoted_total:,} MMK</code>\n\n"
        "📸 ငွေလွှဲပြီးပါက <b>ပြေစာ (Screenshot)</b> ပုံကို ဒီ Chat ထဲသို့ ပို့ပေးပါဗျ 👇\n"
        "<i>(၂ စောင်ခွဲလွှဲထားပါက တစ်ပုံပြီးတစ်ပုံ ပို့နိုင်ပါတယ် • ၃၀ မိနစ်အတွင်း ပေးချေပေးပါ)</i>"
    )
    cancel_kb = InlineKeyboardMarkup([[InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel")]])
    if qr_fid:
        try:
            await _send_dm_photo(bot, chat_id, qr_fid, kpay_text, reply_markup=cancel_kb, b_conn_id=b_conn_id)
            return
        except Exception:
            pass
    await _send_dm(bot, chat_id, kpay_text, reply_markup=cancel_kb, b_conn_id=b_conn_id)


async def _send_receipt_review_card(bot, chat_id: int, cid: str, last_scan: dict[str, Any], b_conn_id: str = "") -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        cur_c = await db.execute(
            "SELECT quoted_total_mmk, verification_summary_json FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        c_row = await cur_c.fetchone()
        if not c_row:
            return
        quoted = int(c_row[0] or 0)
        summary = json.loads(c_row[1] or "{}")
        cnt = int(summary.get("receipt_count") or 0)
        detected = int(summary.get("detected_total_mmk") or 0)

    v_status = last_scan.get("verify_status") or "UNREADABLE"
    amt_str = f"{int(last_scan['resolved_amount_mmk']):,} Ks" if last_scan.get("resolved_amount_mmk") else "ပမာဏ စစ်ဆေးဆဲ"
    badge = "✅" if v_status == "VERIFIED_BOTH" else ("⚠️" if v_status in ("OCR_ONLY", "QR_ONLY", "CONFLICT") else "📝")

    det_line = (
        f"• စစ်ဆေးတွေ့ရှိပမာဏ: <code>{detected:,} / {quoted:,} MMK</code>"
        if detected > 0
        else f"• လွှဲရမည့်ပမာဏ: <code>{quoted:,} MMK</code> (Admin မှ မျက်မြင်စစ်ဆေးပေးပါမည်)"
    )
    msg_txt = (
        f"🧾 <b>ပြေစာ #{cnt} လက်ခံရရှိပါပြီ</b> ({badge} {html.escape(v_status)})\n"
        f"• ယခုပြေစာ: <code>{amt_str}</code>\n"
        f"{det_line}\n\n"
        "ပြေစာအားလုံး စုံလင်ပါက <b>Confirm &amp; Submit Order</b> ကို နှိပ်ပေးပါဗျ 👇"
    )
    rows = [[InlineKeyboardButton(DM_COPY["btn_submit_order"], callback_data=f"dmsh:submit:{cid}")]]
    second_row = []
    if cnt < _DM_MAX_RECEIPTS:
        second_row.append(InlineKeyboardButton(DM_COPY["btn_add_receipt"], callback_data=f"dmsh:addslip:{cid}"))
    if cnt >= 1:
        second_row.append(InlineKeyboardButton(DM_COPY["btn_replace_receipt"], callback_data=f"dmsh:replaceslip:{cid}"))
    if second_row:
        rows.append(second_row)
    rows.append([InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel")])
    await _send_dm(bot, chat_id, msg_txt, reply_markup=InlineKeyboardMarkup(rows), b_conn_id=b_conn_id)


async def _handle_receipt_photo(bot, msg: Message, sess: dict[str, Any], b_conn_id: str) -> None:
    chat_id = msg.chat.id
    draft = dict(sess.get("draft") or {})
    cid = str(draft.get("checkout_id") or "").strip().upper()
    if not cid:
        await _save_session(chat_id, state="IDLE", draft={})
        await _send_main_menu(bot, chat_id, b_conn_id=b_conn_id)
        return

    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT tg_user_id, status, quoted_total_mmk, expires_at FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        c_row = await cur.fetchone()
        if not c_row or int(c_row[0]) != int(chat_id):
            await _save_session(chat_id, state="IDLE", draft={})
            await _send_main_menu(bot, chat_id, b_conn_id=b_conn_id)
            return
        if c_row[1] == "AWAITING_PAYMENT" and c_row[3] < now_iso:
            await db.execute("UPDATE miniapp_checkouts SET status = 'EXPIRED', updated_at = ? WHERE checkout_id = ?", (now_iso, cid))
            await db.commit()
            await _save_session(chat_id, state="IDLE", draft={})
            await _send_dm(bot, chat_id, DM_COPY["expired"], b_conn_id=b_conn_id)
            return
        if c_row[1] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            await _save_session(chat_id, state="IDLE", draft={})
            await _send_main_menu(bot, chat_id, b_conn_id=b_conn_id)
            return
        cur_cnt = await db.execute(
            "SELECT COUNT(*) FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
            (cid,),
        )
        cnt = int((await cur_cnt.fetchone())[0] or 0)
        if cnt >= _DM_MAX_RECEIPTS:
            await _send_dm(
                bot,
                chat_id,
                f"⚠️ ပြေစာ အများဆုံး <b>{_DM_MAX_RECEIPTS}</b> စောင်သာ ပို့နိုင်ပါတယ်ဗျ။ Confirm နှိပ်ရန် သို့မဟုတ် Replace လုပ်ရန် ရွေးချယ်ပေးပါ။",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(DM_COPY["btn_submit_order"], callback_data=f"dmsh:submit:{cid}")],
                    [InlineKeyboardButton(DM_COPY["btn_replace_receipt"], callback_data=f"dmsh:replaceslip:{cid}")],
                ]),
                b_conn_id=b_conn_id,
            )
            return

    largest = msg.photo[-1]
    if largest.file_size and largest.file_size > _MAX_RECEIPT_BYTES:
        await _send_dm(bot, chat_id, "⚠️ ပုံ Size 5 MB ထက် ကြီးနေပါတယ်ဗျ — Screenshot အသေးလေး ပို့ပေးပါ 🙏", b_conn_id=b_conn_id)
        return

    try:
        tg_file = await bot.get_file(largest.file_id)
        raw_bytes = bytes(await tg_file.download_as_bytearray())
        clean_jpeg = _validate_and_clean_receipt_image(raw_bytes)
    except Exception as exc:
        print(f"[DM SELFHELP PHOTO ERR] {exc}")
        await _send_dm(bot, chat_id, "⚠️ ပြေစာပုံ ဖတ်မရပါ — Screenshot အကြည်တစ်ပုံ ပြန်ပို့ပေးပါဗျ 🙏", b_conn_id=b_conn_id)
        return

    scan_res = await verify_kpay_receipt_cross_check_async(clean_jpeg)
    sha_hex = scan_res["image_sha256"]
    resolved_txn = scan_res["resolved_txn_id"]

    dup_hash, ref_hash = await check_duplicate_receipt_hash(sha_hex)
    if dup_hash:
        await _send_dm(
            bot,
            chat_id,
            f"🚨 ဒီပြေစာပုံကို ယခင်က ပို့ထားပြီးသားဖြစ်နေပါတယ် (<code>{html.escape(str(ref_hash or ''))}</code>)။ ပြေစာအမှန် အသစ်တစ်ပုံ ပို့ပေးပါဗျ။",
            b_conn_id=b_conn_id,
        )
        return

    if resolved_txn:
        dup_txn, ref_txn, _ = await check_duplicate_txn_id(resolved_txn)
        if dup_txn:
            await _send_dm(
                bot,
                chat_id,
                f"🚨 KPay Transaction No (<code>{html.escape(str(resolved_txn))}</code>) ကို <code>{html.escape(str(ref_txn or ''))}</code> မှာ အသုံးပြုပြီးသား ဖြစ်နေပါတယ်ဗျ။",
                b_conn_id=b_conn_id,
            )
            return

    uname = (msg.from_user.username if msg.from_user else "") or str(chat_id)
    cap = (
        f"💬 DM Receipt #{cnt + 1} for <code>{html.escape(cid)}</code>\n"
        f"Buyer: @{html.escape(uname)} (<code>{chat_id}</code>)\n"
        f"Status: <b>{scan_res['verify_status']}</b> | Amt: <code>{scan_res['resolved_amount_mmk'] or '?'}</code> | Txn: <code>{resolved_txn or '?'}</code>"
    )
    tg_file_id = await _upload_receipt_to_telegram_storage(clean_jpeg, cap)
    if not tg_file_id:
        tg_file_id = largest.file_id

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            await db.execute(
                """
                INSERT INTO miniapp_receipts (
                    checkout_id, tg_user_id, image_sha256, tg_file_id,
                    qr_raw, qr_txn_id, qr_amount_mmk,
                    ocr_txn_id, ocr_amount_mmk, ocr_raw,
                    resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags, is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    cid, int(chat_id), sha_hex, tg_file_id,
                    scan_res["qr_raw"], scan_res["qr_txn_id"], scan_res["qr_amount_mmk"],
                    scan_res["ocr_txn_id"], scan_res["ocr_amount_mmk"], (scan_res["raw_text"] or "")[:2000],
                    resolved_txn, scan_res["resolved_amount_mmk"], scan_res["verify_status"],
                    json.dumps(scan_res["warnings"]), now_iso,
                ),
            )
            cur_all = await db.execute(
                "SELECT resolved_amount_mmk, warning_flags FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
                (cid,),
            )
            agg_rows = [{"resolved_amount_mmk": r[0], "warnings": json.loads(r[1] or "[]")} for r in await cur_all.fetchall()]
            summary = _build_verification_summary(agg_rows, int(c_row[2]))
            await db.execute(
                "UPDATE miniapp_checkouts SET verification_summary_json = ?, updated_at = ? WHERE checkout_id = ?",
                (json.dumps(summary), now_iso, cid),
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise

    draft["hint_sent"] = False
    await _save_session(chat_id, b_conn_id=b_conn_id, state="AWAITING_RECEIPT", draft=draft)
    await _send_receipt_review_card(bot, chat_id, cid, scan_res, b_conn_id=b_conn_id)


# ==============================================================================
# PUBLIC ENTRYPOINTS FOR MESSAGE & CALLBACK ROUTING
# ==============================================================================
async def handle_dm_selfhelp_message(bot, msg: Message, b_conn_id: str) -> None:
    """Handles all whitelisted Business DM customer messages inside @aceyredd's DMs."""
    if not msg.chat:
        return
    chat_id = int(msg.chat.id)
    text = (msg.text or msg.caption or "").strip()
    cmd = _get_cmd_token(text)
    sess = await _get_session(chat_id)
    state = sess["state"]
    draft = dict(sess.get("draft") or {})

    # 1. Explicit /start or .start ALWAYS opens Main Menu cleanly
    if cmd in ("/start", ".start", "/menu", ".menu"):
        await _save_session(chat_id, b_conn_id=b_conn_id, state="IDLE", draft={}, paused_until="")
        await _send_main_menu(bot, chat_id, b_conn_id=b_conn_id)
        return

    # 2. Respect Admin manual reply pause (30m)
    if state == "PAUSED_HUMAN" or _is_iso_in_future(sess["paused_until"]):
        return

    # 3. Handle awaiting receipt photos or subtle 1-time hint
    if state == "AWAITING_RECEIPT":
        if msg.photo:
            await _handle_receipt_photo(bot, msg, sess, b_conn_id)
            return
        if not draft.get("hint_sent"):
            draft["hint_sent"] = True
            await _save_session(chat_id, b_conn_id=b_conn_id, draft=draft)
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton(DM_COPY["btn_talk_admin"], callback_data="dmsh:human"),
                InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel"),
            ]])
            await _send_dm(bot, chat_id, DM_COPY["ask_receipt_hint"], reply_markup=kb, b_conn_id=b_conn_id)
        return

    # 4. Handle Custom Amount text input
    if state == "AWAITING_CUSTOM_AMOUNT":
        if msg.photo or not text:
            return
        raw_num = re.sub(r"[,\s]", "", text.lower().replace("r$", "").replace("robux", ""))
        if not raw_num.isdigit():
            await _send_dm(bot, chat_id, DM_COPY["bad_custom_amount"], b_conn_id=b_conn_id)
            return
        amt = int(raw_num)
        if amt < 50 or amt > 20000:
            await _send_dm(bot, chat_id, DM_COPY["bad_custom_amount"], b_conn_id=b_conn_id)
            return

        method = str(draft.get("pending_method") or "PLUS").upper()
        sale_price, _ = await calculate_robux_price(amt, method)
        draft["pending_amount"] = amt
        draft["pending_sale_price"] = sale_price
        await _save_session(chat_id, b_conn_id=b_conn_id, state="AWAITING_ROBLOX_USER", draft=draft)
        await _send_dm(
            bot,
            chat_id,
            DM_COPY["ask_roblox_username"].format(method_label=_method_label(method), amount=amt, price=sale_price),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel")]]),
            b_conn_id=b_conn_id,
        )
        return

    # 5. Handle Roblox Username input
    if state == "AWAITING_ROBLOX_USER":
        if msg.photo or not text:
            return
        clean_u = text.strip().lstrip("@").split()[0]
        if not _RBLX_NAME_RE.match(clean_u):
            await _send_dm(bot, chat_id, DM_COPY["bad_roblox_username"], b_conn_id=b_conn_id)
            return
        rblx = await _lookup_roblox_user_live(clean_u)
        if rblx and rblx.get("not_found"):
            await _send_dm(
                bot,
                chat_id,
                DM_COPY["roblox_not_found"].format(username=html.escape(clean_u)),
                b_conn_id=b_conn_id,
            )
            return

        method = str(draft.get("pending_method") or "PLUS").upper()
        amt = int(draft.get("pending_amount") or 100)
        new_item = await _compute_server_item(method, amt, clean_u, rblx)
        items = list(draft.get("items") or [])
        items.append(new_item)
        draft = {"items": items[:_DM_MAX_ITEMS]}
        await _save_session(chat_id, b_conn_id=b_conn_id, state="CONFIRM_ORDER", draft=draft)
        await _send_order_review(bot, chat_id, draft["items"], b_conn_id=b_conn_id)
        return

    # 6. IDLE / general message: send welcome at most once per 12 hours
    if _is_cooldown_elapsed(sess["last_welcome_at"], _WELCOME_COOLDOWN_HOURS):
        shop_name = await get_config("shop_name", "AShop")
        now_iso = datetime.datetime.now(MMT_TZ).isoformat()
        await _save_session(chat_id, b_conn_id=b_conn_id, state="IDLE", last_welcome_at=now_iso)
        wel_txt = DM_COPY["welcome"].format(shop_name=html.escape(shop_name))
        wel_kb = InlineKeyboardMarkup([[InlineKeyboardButton(DM_COPY["btn_open_menu"], callback_data="dmsh:home")]])
        await _send_dm(bot, chat_id, wel_txt, reply_markup=wel_kb, b_conn_id=b_conn_id)


async def handle_dm_selfhelp_callback(query, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Processes `dmsh:*` callbacks inside Business DM or bot chat. Returns True if handled."""
    data = getattr(query, "data", "") or ""
    if not data.startswith("dmsh:"):
        return False

    msg = getattr(query, "message", None)
    chat_id = msg.chat.id if (msg and msg.chat) else query.from_user.id
    b_conn_id = getattr(msg, "business_connection_id", "") or ""
    if not b_conn_id:
        sess_tmp = await _get_session(chat_id)
        b_conn_id = sess_tmp["business_connection_id"]

    parts = data.split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "oos":
        try:
            await query.answer("လောလောဆယ် Out of Stock ဖြစ်နေပါတယ်ဗျ။", show_alert=True)
        except Exception:
            pass
        return True

    if action == "elig":
        try:
            await query.answer("Group Eligibility Checker ကို မကြာမီ ထည့်သွင်းပေးပါမယ်ဗျ!", show_alert=True)
        except Exception:
            pass
        return True

    try:
        await query.answer()
    except Exception:
        pass

    sess = await _get_session(chat_id)
    draft = dict(sess.get("draft") or {})

    if action == "home":
        await _save_session(chat_id, b_conn_id=b_conn_id, state="IDLE", draft={}, paused_until="")
        await _send_main_menu(context.bot, chat_id, b_conn_id=b_conn_id, adding_more=False)
        return True

    if action == "add_more":
        items = list(draft.get("items") or [])
        if len(items) >= _DM_MAX_ITEMS:
            await _send_order_review(context.bot, chat_id, items, b_conn_id=b_conn_id)
            return True
        await _save_session(chat_id, b_conn_id=b_conn_id, state="ADDING_ITEM", draft={"items": items})
        await _send_main_menu(context.bot, chat_id, b_conn_id=b_conn_id, adding_more=True)
        return True

    if action == "review":
        items = list(draft.get("items") or [])
        await _save_session(chat_id, b_conn_id=b_conn_id, state="CONFIRM_ORDER", draft={"items": items})
        await _send_order_review(context.bot, chat_id, items, b_conn_id=b_conn_id)
        return True

    if action == "remove_last":
        items = list(draft.get("items") or [])
        if items:
            items.pop()
        draft = {"items": items}
        await _save_session(chat_id, b_conn_id=b_conn_id, state="CONFIRM_ORDER" if items else "IDLE", draft=draft)
        await _send_order_review(context.bot, chat_id, items, b_conn_id=b_conn_id)
        return True

    if action == "view" and len(parts) >= 3:
        await _save_session(chat_id, b_conn_id=b_conn_id, paused_until="")
        await _send_product_view(context.bot, chat_id, parts[2], b_conn_id=b_conn_id)
        return True

    if action == "buy" and len(parts) >= 3:
        method = parts[2].strip().upper()
        await _send_amount_picker(context.bot, chat_id, method, b_conn_id=b_conn_id)
        return True

    if action == "custom" and len(parts) >= 3:
        method = parts[2].strip().upper()
        items = list(draft.get("items") or [])
        await _save_session(
            chat_id,
            b_conn_id=b_conn_id,
            state="AWAITING_CUSTOM_AMOUNT",
            draft={"items": items, "pending_method": method},
        )
        await _send_dm(
            context.bot,
            chat_id,
            DM_COPY["ask_custom_amount"].format(method_label=_method_label(method)),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel")]]),
            b_conn_id=b_conn_id,
        )
        return True

    if action == "amt" and len(parts) >= 4:
        method = parts[2].strip().upper()
        amt_str = parts[3].strip()
        if not amt_str.isdigit():
            return True
        amt = int(amt_str)
        items = list(draft.get("items") or [])

        if method == "GIFTCARD":
            new_item = await _compute_server_item("GIFTCARD", max(1, min(10, amt)))
            items.append(new_item)
            draft = {"items": items[:_DM_MAX_ITEMS]}
            await _save_session(chat_id, b_conn_id=b_conn_id, state="CONFIRM_ORDER", draft=draft)
            await _send_order_review(context.bot, chat_id, draft["items"], b_conn_id=b_conn_id)
            return True

        sale_price, _ = await calculate_robux_price(amt, method)
        await _save_session(
            chat_id,
            b_conn_id=b_conn_id,
            state="AWAITING_ROBLOX_USER",
            draft={
                "items": items,
                "pending_method": method,
                "pending_amount": amt,
                "pending_sale_price": sale_price,
            },
        )
        await _send_dm(
            context.bot,
            chat_id,
            DM_COPY["ask_roblox_username"].format(method_label=_method_label(method), amount=amt, price=sale_price),
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(DM_COPY["btn_cancel"], callback_data="dmsh:cancel")]]),
            b_conn_id=b_conn_id,
        )
        return True

    if action == "checkout":
        await _clear_msg_markup(context.bot, msg, b_conn_id=b_conn_id)
        await _start_checkout_and_prompt_kpay(context.bot, query.from_user, chat_id, draft, b_conn_id=b_conn_id)
        return True

    if action == "cancel":
        await _clear_msg_markup(context.bot, msg, b_conn_id=b_conn_id)
        cid = str(draft.get("checkout_id") or "").strip().upper()
        if cid:
            now_iso = datetime.datetime.now(MMT_TZ).isoformat()
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    """
                    UPDATE miniapp_checkouts
                    SET status = 'CANCELLED', updated_at = ?
                    WHERE checkout_id = ? AND tg_user_id = ? AND status IN ('AWAITING_PAYMENT', 'REUPLOAD_REQUESTED')
                    """,
                    (now_iso, cid, int(chat_id)),
                )
                await db.commit()
        await _save_session(chat_id, b_conn_id=b_conn_id, state="IDLE", draft={})
        await _send_dm(context.bot, chat_id, DM_COPY["cancelled"], b_conn_id=b_conn_id)
        return True

    if action == "addslip" and len(parts) >= 3:
        await _send_dm(
            context.bot,
            chat_id,
            "➕ နောက်ထပ် KPay ပြေစာပုံ (Screenshot) ကို ဒီ Chat ထဲသို့ ထပ်ပို့ပေးပါဗျ 👇",
            b_conn_id=b_conn_id,
        )
        return True

    if action == "replaceslip" and len(parts) >= 3:
        cid = parts[2].strip().upper()
        now_iso = datetime.datetime.now(MMT_TZ).isoformat()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("BEGIN IMMEDIATE")
            cur_chk = await db.execute(
                "SELECT tg_user_id, quoted_total_mmk, status FROM miniapp_checkouts WHERE checkout_id = ?",
                (cid,),
            )
            c_row = await cur_chk.fetchone()
            if c_row and int(c_row[0]) == int(chat_id) and c_row[2] in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                cur_last = await db.execute(
                    "SELECT id FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1 ORDER BY id DESC LIMIT 1",
                    (cid,),
                )
                l_row = await cur_last.fetchone()
                if l_row:
                    await db.execute("UPDATE miniapp_receipts SET is_active = 0 WHERE id = ?", (l_row[0],))
                cur_all = await db.execute(
                    "SELECT resolved_amount_mmk, warning_flags FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
                    (cid,),
                )
                agg_rows = [{"resolved_amount_mmk": r[0], "warnings": json.loads(r[1] or "[]")} for r in await cur_all.fetchall()]
                summary = _build_verification_summary(agg_rows, int(c_row[1]))
                await db.execute(
                    "UPDATE miniapp_checkouts SET verification_summary_json = ?, updated_at = ? WHERE checkout_id = ?",
                    (json.dumps(summary), now_iso, cid),
                )
                await db.commit()
            else:
                await db.rollback()
        await _send_dm(
            context.bot,
            chat_id,
            "🔄 နောက်ဆုံးပို့ထားသော ပြေစာကို ဖယ်ရှားပြီးပါပြီ။ ပြေစာအသစ်ပုံကို ပြန်ပို့ပေးပါဗျ 👇",
            b_conn_id=b_conn_id,
        )
        return True

    if action == "human":
        await _clear_msg_markup(context.bot, msg, b_conn_id=b_conn_id)
        await pause_dm_session(chat_id, minutes=_ADMIN_PAUSE_MINUTES)
        await _save_session(chat_id, b_conn_id=b_conn_id, state="PAUSED_HUMAN")
        await _send_dm(context.bot, chat_id, DM_COPY["human_paused"], b_conn_id=b_conn_id)
        ops_chat = await get_ops_chat_id()
        if ops_chat:
            u = query.from_user
            who = f"@{u.username}" if u.username else html.escape(u.first_name or str(chat_id))
            try:
                await context.bot.send_message(
                    chat_id=ops_chat,
                    text=f"💬 <b>DM Self-Help Support Requested</b>\n• Buyer: {who} (<code>{chat_id}</code>)\n• Active Draft: <code>{html.escape(str(draft.get('checkout_id') or '-'))}</code>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return True

    if action == "submit" and len(parts) >= 3:
        cid = parts[2].strip().upper()
        now_iso = datetime.datetime.now(MMT_TZ).isoformat()
        checkout_row = None
        rec_dicts: list[dict[str, Any]] = []
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                cur = await db.execute(
                    """
                    SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                           paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                           created_at, expires_at, updated_at, review_note, COALESCE(source, 'DM')
                    FROM miniapp_checkouts WHERE checkout_id = ?
                    """,
                    (cid,),
                )
                c_row = await cur.fetchone()
                if not c_row or int(c_row[1]) != int(chat_id):
                    await db.rollback()
                    await _send_main_menu(context.bot, chat_id, b_conn_id=b_conn_id)
                    return True
                if c_row[4] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                    await db.rollback()
                    await _send_dm(context.bot, chat_id, f"ℹ️ Order <code>{html.escape(cid)}</code> ကို တင်သွင်းပြီးသား ဖြစ်ပါတယ်ဗျ။", b_conn_id=b_conn_id)
                    return True
                cur_rec = await db.execute(
                    """
                    SELECT id, tg_file_id, resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags
                    FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1
                    ORDER BY id ASC
                    """,
                    (cid,),
                )
                rec_rows = await cur_rec.fetchall()
                if not rec_rows:
                    await db.rollback()
                    await _send_dm(bot=context.bot, chat_id=chat_id, text="⚠️ အနည်းဆုံး ပြေစာ ၁ စောင် အရင်ပို့ပေးပါဗျ 👇", b_conn_id=b_conn_id)
                    return True

                rec_dicts = [
                    {
                        "id": r[0],
                        "tg_file_id": r[1],
                        "resolved_txn_id": r[2],
                        "resolved_amount_mmk": r[3],
                        "verify_status": r[4],
                        "warnings": json.loads(r[5] or "[]"),
                    }
                    for r in rec_rows
                ]
                summary = _build_verification_summary(rec_dicts, int(c_row[5]))
                await db.execute(
                    """
                    UPDATE miniapp_checkouts
                    SET status = 'PENDING_REVIEW', verification_summary_json = ?, updated_at = ?
                    WHERE checkout_id = ?
                    """,
                    (json.dumps(summary), now_iso, cid),
                )
                await db.commit()
                checkout_row = {
                    "checkout_id": c_row[0],
                    "tg_user_id": int(c_row[1]),
                    "tg_username": c_row[2] or "",
                    "tg_full_name": c_row[3] or "",
                    "quoted_total_mmk": int(c_row[5]),
                    "paid_to": c_row[6],
                    "kpay_name_snapshot": c_row[7] or "",
                    "items": json.loads(c_row[9] or "[]"),
                    "verification_summary": summary,
                    "source": c_row[15] or "DM",
                }
            except Exception:
                await db.rollback()
                raise

        ops_mid, ops_cid = await _send_ops_approval_card(checkout_row, rec_dicts)
        if ops_mid:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE miniapp_checkouts SET ops_message_id = ?, ops_chat_id = ? WHERE checkout_id = ?",
                    (ops_mid, ops_cid, cid),
                )
                await db.commit()

        await _clear_msg_markup(context.bot, msg, b_conn_id=b_conn_id)
        await _save_session(chat_id, b_conn_id=b_conn_id, state="IDLE", draft={})
        await _send_dm(
            context.bot,
            chat_id,
            DM_COPY["submitted"].format(checkout_id=html.escape(cid), quoted=checkout_row["quoted_total_mmk"], slip_count=len(rec_dicts)),
            b_conn_id=b_conn_id,
        )
        return True

    return True


# ==============================================================================
# ADMIN COMMANDS (/testuser & /setdmimg)
# ==============================================================================
async def cmd_testuser(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    mode = await get_dm_selfhelp_mode()
    users = await get_dm_test_users()

    if not args or args[0].lower() == "list":
        u_lines = ", ".join(f"<code>{uid}</code>" for uid in sorted(users)) or "<i>None (blocked for everyone)</i>"
        await update.message.reply_text(
            f"🧪 <b>DM Self-Help Rollout Control</b>\n"
            f"• <b>Mode:</b> <code>{mode}</code>\n"
            f"• <b>Whitelisted IDs:</b> {u_lines}\n\n"
            f"<b>Usage:</b>\n"
            f"• <code>/testuser &lt;tg_id&gt;</code> — Allow user in DM\n"
            f"• <code>/testuser remove &lt;tg_id&gt;</code> — Remove user\n"
            f"• <code>/testuser all</code> — Open to ALL DM users\n"
            f"• <code>/testuser allowlist</code> — Restrict to test users\n"
            f"• <code>/testuser off</code> — Turn OFF completely",
            parse_mode="HTML",
        )
        return

    sub = args[0].strip().lower()
    if sub in ("all", "public", "on"):
        await set_config("dm_selfhelp_mode", "ALL")
        await update.message.reply_text("🟢 <b>DM Self-Help is now OPEN to ALL customers</b> in @aceyredd DMs.", parse_mode="HTML")
        return
    if sub in ("allowlist", "test", "whitelist"):
        await set_config("dm_selfhelp_mode", "ALLOWLIST")
        await update.message.reply_text(f"🟡 <b>DM Self-Help set to ALLOWLIST mode</b> ({len(users)} test user(s)).", parse_mode="HTML")
        return
    if sub in ("off", "disable"):
        await set_config("dm_selfhelp_mode", "OFF")
        await update.message.reply_text("🔴 <b>DM Self-Help turned OFF completely.</b>", parse_mode="HTML")
        return
    if sub in ("remove", "del", "rm") and len(args) >= 2 and args[1].lstrip("-").isdigit():
        uid = int(args[1])
        users.discard(uid)
        await set_dm_test_users(users)
        await update.message.reply_text(f"🗑️ Removed <code>{uid}</code> from DM self-help allowlist.", parse_mode="HTML")
        return
    if sub.lstrip("-").isdigit() and int(sub) > 0:
        uid = int(sub)
        users.add(uid)
        await set_dm_test_users(users)
        if mode == "OFF":
            await set_config("dm_selfhelp_mode", "ALLOWLIST")
        await update.message.reply_text(
            f"✅ Whitelisted Telegram ID <code>{uid}</code> for Business DM self-help testing.",
            parse_mode="HTML",
        )
        return

    await update.message.reply_text("⚠️ Invalid usage. Try <code>/testuser list</code> or <code>/testuser 123456789</code>.", parse_mode="HTML")


async def cmd_setdmimg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args or args[0].lower() == "list":
        rows = []
        for slot in ("plus", "group", "giftcard", "guide", "welcome"):
            cfg_key, lbl = _IMAGE_KEY_MAP[slot]
            st = "SET ✅" if (await get_config(cfg_key, "")).strip() else "Not set (text fallback)"
            rows.append(f"• <code>{slot}</code> ({lbl}): <b>{st}</b>")
        await update.message.reply_text(
            "🖼️ <b>DM Self-Help Menu Images</b>\n\n"
            + "\n".join(rows)
            + "\n\n<b>Usage:</b> Reply to a photo with <code>/setdmimg &lt;plus|group|giftcard|guide|welcome&gt;</code>, or run <code>/setdmimg clear &lt;slot&gt;</code>.",
            parse_mode="HTML",
        )
        return

    if args[0].lower() == "clear" and len(args) >= 2:
        slot = args[1].strip().lower()
        if slot not in _IMAGE_KEY_MAP:
            await update.message.reply_text("⚠️ Unknown image slot. Use: <code>plus</code>, <code>group</code>, <code>giftcard</code>, <code>guide</code>, <code>welcome</code>.", parse_mode="HTML")
            return
        cfg_key, lbl = _IMAGE_KEY_MAP[slot]
        await set_config(cfg_key, "")
        await update.message.reply_text(f"🗑️ Cleared <b>{html.escape(lbl)}</b> image.", parse_mode="HTML")
        return

    slot = args[0].strip().lower()
    if slot not in _IMAGE_KEY_MAP:
        await update.message.reply_text("⚠️ Unknown slot. Use: <code>plus</code>, <code>group</code>, <code>giftcard</code>, <code>guide</code>, or <code>welcome</code>.", parse_mode="HTML")
        return

    rep = getattr(update.message, "reply_to_message", None)
    fid = ""
    if rep and getattr(rep, "photo", None):
        fid = rep.photo[-1].file_id
    elif rep and getattr(rep, "document", None) and str(rep.document.mime_type or "").startswith("image/"):
        fid = rep.document.file_id

    if not fid:
        await update.message.reply_text(
            f"⚠️ Reply directly to a photo with <code>/setdmimg {html.escape(slot)}</code>.",
            parse_mode="HTML",
        )
        return

    cfg_key, lbl = _IMAGE_KEY_MAP[slot]
    await set_config(cfg_key, fid)
    await update.message.reply_text(f"✅ Saved <b>{html.escape(lbl)}</b> image for Business DM menu.", parse_mode="HTML")
