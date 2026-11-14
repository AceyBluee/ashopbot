import datetime
import html
import io
import os
import random
import re
import time
import aiosqlite
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, LinkPreviewOptions, Update
from telegram.ext import ContextTypes

from receipt_gen import (
    fetch_roblox_profile,
    generate_order_receipt_image,
    generate_stats_card_image,
    generate_user_card_image,
)
from kpay_ocr import (
    check_duplicate_txn_id,
    ensure_kpay_column,
    estimate_robux_from_mmk,
    scan_kpay_receipt_bytes,
)
from config_db import (
    ADMIN_DM_URL,
    ADMIN_USER_ID,
    BOT_LINK,
    DB_PATH,
    DEFAULT_DONE_MESSAGE,
    DEFAULT_PLUS_GUIDE,
    FALLBACK_PRIVATE_GROUP_ID,
    MMT_TZ,
    PRIVATE_GROUP_ID,
    PUBLIC_RECEIPT_CHANNEL_ID,
    REVIEW_POST_URL,
    admin_forward_cache,
    calculate_robux_price,
    can_prompt_customer_vouch,
    censor_roblox_name,
    extract_first_url,
    format_debt_equation_line,
    format_duration,
    format_user_amount_lines,
    get_config,
    get_current_partner_debt,
    get_friend_id,
    get_kpay_label,
    get_method_rates,
    is_admin,
    is_feature_enabled,
    is_friend_or_admin,
    lookup_customer_profile,
    parse_multi_account_tokens,
    parse_order_args_async,
    pending_vouch_reviews,
    record_customer_completed_order,
    record_customer_vouch,
    render_custom_emojis,
    set_config,
    user_states,
    validate_and_clean_username,
)

# Caches recent photos sent by a customer in a Business DM: {chat_id: [{"file_id": str, "ts": float}, ...]}
recent_dm_photos: dict[int, list[dict]] = {}

def _get_recent_dm_photo_ids(chat_id: int, reply_msg=None, pop: bool = True) -> list[str]:
    now = time.time()
    entries = [p for p in recent_dm_photos.get(chat_id, []) if now - p["ts"] <= 300]
    photo_ids = [p["file_id"] for p in entries]

    if reply_msg and getattr(reply_msg, "photo", None):
        rep_id = reply_msg.photo[-1].file_id
        if rep_id not in photo_ids:
            photo_ids.append(rep_id)

    if pop:
        recent_dm_photos.pop(chat_id, None)

    return photo_ids[-5:]

def _parse_mmk_token(tok: str) -> int | None:
    if not tok:
        return None
    t = tok.lower().replace(",", "").replace("ks", "").replace("mmk", "").strip()
    if t.endswith("k") and t[:-1].replace(".", "", 1).isdigit():
        return int(round(float(t[:-1]) * 1000))
    if t.isdigit():
        return int(t)
    return None

def _parse_dm_order_args(tokens: list[str], default_collector: str):
    rem = list(tokens)
    paid_to = default_collector
    if rem and rem[-1].lower() in ("me", "fr", "friend"):
        tok = rem.pop(-1).lower()
        paid_to = "ME" if tok == "me" else "FRIEND"

    robux_amount = 0
    roblox_user = "N/A"
    custom_sale = None
    custom_cost = None

    multi_tokens = []
    idx = 0
    while idx < len(rem) and re.match(r"^[a-zA-Z0-9_]{3,20}[:=]\d+$", rem[idx].replace(",", "")):
        multi_tokens.append(rem[idx])
        idx += 1

    if multi_tokens:
        multi_res = parse_multi_account_tokens(multi_tokens)
        if multi_res:
            pairs, robux_amount = multi_res
            roblox_user = ", ".join(f"{u}:{a}" for u, a in pairs)
            trailing = rem[idx:]
            if len(trailing) >= 1:
                custom_sale = _parse_mmk_token(trailing[0])
            if len(trailing) >= 2:
                custom_cost = _parse_mmk_token(trailing[1])
            return robux_amount, roblox_user, custom_sale, custom_cost, paid_to

    if len(rem) >= 2:
        if rem[0].replace(",", "").isdigit():
            robux_amount = int(rem[0].replace(",", ""))
            roblox_user = rem[1]
            trailing = rem[2:]
        elif rem[1].replace(",", "").isdigit():
            roblox_user = rem[0]
            robux_amount = int(rem[1].replace(",", ""))
            trailing = rem[2:]
        else:
            roblox_user = rem[0]
            trailing = rem[1:]

        if len(trailing) >= 1:
            custom_sale = _parse_mmk_token(trailing[0])
        if len(trailing) >= 2:
            custom_cost = _parse_mmk_token(trailing[1])
    elif len(rem) == 1:
        if rem[0].replace(",", "").isdigit():
            robux_amount = int(rem[0].replace(",", ""))
        else:
            roblox_user = rem[0].strip()

    return robux_amount, roblox_user, custom_sale, custom_cost, paid_to

# ==========================================
# FORWARD-TO-LOG EXTRACTION HELPERS
# ==========================================
def extract_forward_metadata(msg) -> dict | None:
    origin = getattr(msg, "forward_origin", None)
    f_from = getattr(msg, "forward_from", None)
    f_name = getattr(msg, "forward_sender_name", None)
    f_date = getattr(msg, "forward_date", None)

    if not origin and not f_from and not f_name and not f_date:
        return None

    customer = "Unknown"
    customer_chat_id = None
    orig_dt = None

    if origin:
        orig_dt = getattr(origin, "date", None)
        sender_user = getattr(origin, "sender_user", None)
        sender_user_name = getattr(origin, "sender_user_name", None)
        sender_chat = getattr(origin, "sender_chat", None)
        chat_obj = getattr(origin, "chat", None)

        if sender_user:
            customer_chat_id = sender_user.id
            if sender_user.username:
                customer = sender_user.username
            else:
                full = f"{sender_user.first_name or ''} {sender_user.last_name or ''}".strip()
                customer = full.replace(" ", "_") if full else str(sender_user.id)
        elif sender_user_name:
            customer = sender_user_name.strip().replace(" ", "_")
        elif sender_chat:
            customer = sender_chat.username or (sender_chat.title or "Chat").replace(" ", "_")
        elif chat_obj:
            customer = chat_obj.username or (chat_obj.title or "Channel").replace(" ", "_")
    else:
        orig_dt = f_date
        if f_from:
            customer_chat_id = f_from.id
            if f_from.username:
                customer = f_from.username
            else:
                full = f"{f_from.first_name or ''} {f_from.last_name or ''}".strip()
                customer = full.replace(" ", "_") if full else str(f_from.id)
        elif f_name:
            customer = f_name.strip().replace(" ", "_")

    if orig_dt:
        if orig_dt.tzinfo is not None:
            local_dt = orig_dt.astimezone(MMT_TZ).replace(tzinfo=None)
        else:
            local_dt = orig_dt
    else:
        local_dt = datetime.datetime.now()

    raw_content = (msg.text or msg.caption or "").strip()
    detected_roblox = "N/A"
    if raw_content:
        first_line = raw_content.splitlines()[0].strip()
        if " " not in first_line and not first_line.isdigit():
            is_val, cleaned_rblx = validate_and_clean_username(first_line)
            if is_val:
                detected_roblox = cleaned_rblx

    photo_id = msg.photo[-1].file_id if msg.photo else None

    return {
        "customer": customer,
        "customer_chat_id": customer_chat_id,
        "roblox_user": detected_roblox,
        "timestamp_dt": local_dt,
        "msg_id": msg.message_id,
        "photo_id": photo_id,
        "kpay_mmk": None,
        "kpay_txn_id": None,
    }

def parse_quick_forward_code(text: str):
    clean_t = text.strip()

    m_multi = re.match(r"^(po|porder|go|gorder|p|plus|g|gp|group)\s+(.+)$", clean_t, re.IGNORECASE)
    if m_multi:
        prefix = m_multi.group(1).lower()
        rest_tokens = m_multi.group(2).split()
        collector_override = None
        if rest_tokens and rest_tokens[-1].lower() in ("me", "fr", "friend"):
            tok = rest_tokens.pop(-1).lower()
            collector_override = "ME" if tok == "me" else "FRIEND"

        multi_res = parse_multi_account_tokens(rest_tokens)
        if multi_res:
            pairs, total_robux = multi_res
            is_pending = prefix in ("po", "porder", "go", "gorder")
            method = "PLUS" if prefix.startswith("p") else "GROUP"
            combined_rblx = ", ".join(f"{u}:{a}" for u, a in pairs)
            return method, is_pending, total_robux, combined_rblx, None, collector_override

    m = re.match(
        r"^(po|porder|go|gorder|p|plus|g|gp|group)\s*([0-9][0-9,]*)(?:\s+(.*))?$",
        clean_t,
        re.IGNORECASE
    )
    if not m:
        return None

    prefix = m.group(1).lower()
    is_pending_order = prefix in ("po", "porder", "go", "gorder")
    method = "PLUS" if prefix.startswith("p") else "GROUP"

    amt_str = m.group(2).replace(",", "")
    if not amt_str.isdigit():
        return None

    robux_amount = int(amt_str)
    rest = (m.group(3) or "").split()

    collector_override = None
    if rest and rest[-1].lower() in ("me", "fr", "friend"):
        tok = rest.pop(-1).lower()
        collector_override = "ME" if tok == "me" else "FRIEND"

    extra_1 = rest[0] if len(rest) >= 1 else None
    extra_2 = rest[1] if len(rest) >= 2 else None
    return method, is_pending_order, robux_amount, extra_1, extra_2, collector_override

# ==========================================
# DEBT & OWN STOCK CALCULATION / DISPATCH
# ==========================================
async def should_dispatch_method_to_friend(method: str) -> bool:
    if method == "GROUP":
        return await is_feature_enabled('toggle_auto_dispatch_gp_friend', default='0')
    return await is_feature_enabled('toggle_auto_dispatch_friend', default='1')

async def resolve_order_debt_fields(method: str, sale_price: int, base_cost_price: int, paid_to: str = "FRIEND") -> tuple[int, int, int, int]:
    """Returns (cost_price, profit, settled_val, own_stock_val) respecting Debt Tracking & Own Stock Mode."""
    debt_tracking = await is_feature_enabled('toggle_partner_ledger', default='1')
    own_stock_enabled = await is_feature_enabled('toggle_own_stock', default='0')

    cost_price = base_cost_price
    profit = sale_price - cost_price
    own_stock_val = 1 if own_stock_enabled else 0

    if not debt_tracking:
        settled_val = 1
    elif own_stock_enabled:
        settled_val = 0 if paid_to == "FRIEND" else 1
    else:
        dispatches_to_friend = await should_dispatch_method_to_friend(method)
        settled_val = 0 if dispatches_to_friend else 1

    return cost_price, profit, settled_val, own_stock_val

async def toggle_own_stock_status() -> str:
    curr = await get_config('toggle_own_stock', '0')
    new_val = '0' if curr == '1' else '1'
    await set_config('toggle_own_stock', new_val)

    debt_on = await get_config('toggle_partner_ledger', '1') == '1'
    own_on = new_val == '1'

    debt_str = "ON 🟢" if debt_on else "OFF 🔴"
    own_str = "ON 🟢" if own_on else "OFF 🔴"

    if not debt_on:
        mode_desc = "Debt tracking is disabled (settled = 1, no debt added)."
    elif own_on:
        mode_desc = "Own Stock Mode: Real Robux cost/profit tracked for store; Partner owes 100% of KPay collected."
    else:
        mode_desc = "Normal Mode: Robux cost subtracted from debt &amp; orders dispatched to Partner."

    return (
        "⚙️ <b>Partner &amp; Stock Mode Updated</b>\n\n"
        f"• <b>Debt Tracking:</b> {debt_str}\n"
        f"• <b>Own Stock Mode:</b> {own_str}\n\n"
        f"<i>{mode_desc}</i>"
    )

async def cmd_ownstock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    status_text = await toggle_own_stock_status()
    await update.message.reply_text(status_text, parse_mode="HTML")

async def build_friend_dispatch_text(ref_id: str, roblox_user: str, robux_amount: int, sale_price: int, cost_price: int, profit: int, paid_to: str, kpay_txn_id: str = None, own_stock: bool = None) -> str:
    if own_stock is None:
        own_stock = await is_feature_enabled('toggle_own_stock', default='0')
    top_lines = format_user_amount_lines(roblox_user, robux_amount)
    kpay_name = await get_kpay_label(paid_to)
    prev_debt = await get_current_partner_debt(exclude_ref=ref_id)
    debt_line = format_debt_equation_line(prev_debt, sale_price, cost_price, profit, paid_to, own_stock=own_stock)
    txn_line = f"\ntxn: <code>{html.escape(str(kpay_txn_id))}</code>" if kpay_txn_id else ""

    return (
        f"{top_lines}\n\n"
        f"kpay - {html.escape(kpay_name)}\n\n"
        f"collected: {sale_price:,} - {cost_price:,} = {profit:,}\n"
        f"{debt_line}\n"
        f"ref: <code>{html.escape(ref_id)}</code>{txn_line}"
    )

async def forward_kpay_receipt_to_friend(
    bot,
    ref_id: str,
    sale_price: int,
    paid_to: str,
    photo_ids: str | list[str] | None = None,
    kpay_txn_id: str = None,
) -> bool:
    """Forwards only the customer's KPay receipt to the partner for payment verification (Own Stock Mode)."""
    if paid_to != "FRIEND":
        return False

    f_id = await get_friend_id()
    if not f_id:
        return False

    if isinstance(photo_ids, str):
        photos = [p for p in photo_ids.split(",") if p]
    elif isinstance(photo_ids, list):
        photos = [p for p in photo_ids if p]
    else:
        photos = []

    if not photos:
        return False

    kpay_name = await get_kpay_label(paid_to)
    prev_debt = await get_current_partner_debt(exclude_ref=ref_id)
    debt_tracking = await is_feature_enabled('toggle_partner_ledger', default='1')
    txn_line = f"\ntxn: <code>{html.escape(str(kpay_txn_id))}</code>" if kpay_txn_id else ""
    debt_line = "\n" + format_debt_equation_line(prev_debt, sale_price, 0, sale_price, paid_to, own_stock=True) if debt_tracking else ""

    receipt_caption = (
        f"💳 <b>KPay Payment Verification (Own Stock)</b>\n\n"
        f"kpay - {html.escape(kpay_name)}\n"
        f"received: <b>{sale_price:,} MMK</b>{debt_line}\n"
        f"ref: <code>{html.escape(ref_id)}</code>{txn_line}"
    )

    friend_b_conn = await get_config('friend_business_conn_id', '')

    async def _send_with_conn(b_conn: str | None):
        conn_kw = {"business_connection_id": b_conn} if b_conn else {}
        if len(photos) >= 2:
            media = [
                InputMediaPhoto(
                    media=pid,
                    caption=receipt_caption if idx == 0 else None,
                    parse_mode="HTML" if idx == 0 else None,
                )
                for idx, pid in enumerate(photos)
            ]
            await bot.send_media_group(chat_id=f_id, media=media, **conn_kw)
        else:
            await bot.send_photo(
                chat_id=f_id,
                photo=photos[0],
                caption=receipt_caption,
                parse_mode="HTML",
                **conn_kw
            )

    try:
        if friend_b_conn:
            try:
                await _send_with_conn(friend_b_conn)
                return True
            except Exception as e_biz:
                print(f"[BIZ KPAY FORWARD FALLBACK] {e_biz}")

        await _send_with_conn(None)
        return True
    except Exception as e:
        print(f"[FRIEND KPAY FORWARD ERROR] {e}")
        return False

async def dispatch_order_to_friend(
    bot,
    ref_id: str,
    customer: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    cost_price: int,
    profit: int,
    method: str,
    paid_to: str,
    photo_ids: str | list[str] | None = None,
    kpay_txn_id: str = None
):
    if await is_feature_enabled('toggle_own_stock', default='0'):
        await forward_kpay_receipt_to_friend(
            bot, ref_id, sale_price, paid_to, photo_ids, kpay_txn_id
        )
        return False

    if not await should_dispatch_method_to_friend(method):
        return False

    f_id = await get_friend_id()
    if not f_id:
        return False

    if isinstance(photo_ids, str):
        photos = [p for p in photo_ids.split(",") if p]
    elif isinstance(photo_ids, list):
        photos = [p for p in photo_ids if p]
    else:
        photos = []

    dispatch_card = await build_friend_dispatch_text(
        ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id
    )
    btn = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ Done ({robux_amount:,} R$)", callback_data=f"fulfill_{ref_id}")]
    ])

    friend_b_conn = await get_config('friend_business_conn_id', '')

    async def _send_with_conn(b_conn: str | None):
        conn_kw = {"business_connection_id": b_conn} if b_conn else {}
        if len(photos) >= 2:
            media = [
                InputMediaPhoto(media=pid, caption=dispatch_card if idx == 0 else None, parse_mode="HTML" if idx == 0 else None)
                for idx, pid in enumerate(photos)
            ]
            await bot.send_media_group(chat_id=f_id, media=media, **conn_kw)
            await bot.send_message(
                chat_id=f_id,
                text=f"👆 <b>{len(photos)} Receipts Attached</b> ({ref_id})",
                parse_mode="HTML",
                reply_markup=btn,
                **conn_kw
            )
        elif len(photos) == 1:
            await bot.send_photo(
                chat_id=f_id,
                photo=photos[0],
                caption=dispatch_card,
                parse_mode="HTML",
                reply_markup=btn,
                **conn_kw
            )
        else:
            await bot.send_message(
                chat_id=f_id,
                text=dispatch_card,
                parse_mode="HTML",
                reply_markup=btn,
                **conn_kw
            )

    try:
        if friend_b_conn:
            try:
                await _send_with_conn(friend_b_conn)
                return True
            except Exception as e_biz:
                print(f"[BIZ DISPATCH FALLBACK] {e_biz}")

        await _send_with_conn(None)
        return True
    except Exception as e:
        print(f"[FRIEND DISPATCH ERROR] {e}")
        return False

# ==========================================
# AUTO-VOUCH & DISCUSSION GROUP REVIEW SYSTEM
# ==========================================
def build_vouch_star_keyboard(ref_id: str | None, review_url: str) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    star_row = [
        InlineKeyboardButton(f"⭐ {i}", callback_data=f"vouch_star:{i}:{safe_ref}")
        for i in range(1, 6)
    ]
    return InlineKeyboardMarkup([
        star_row,
        [InlineKeyboardButton("💬 Comment on Post", url=review_url)],
    ])


def build_vouch_followup_keyboard(stars: int, ref_id: str | None, review_url: str) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ Post Rating Only ({stars}★)", callback_data=f"vouch_submit:{safe_ref}")],
        [InlineKeyboardButton("💬 Comment on Post", url=review_url)],
    ])


async def post_vouch_to_discussion_group(
    bot,
    stars: int,
    review_text: str,
    buyer_uid: int,
    buyer_username: str = "",
    buyer_name: str = "",
    robux_amount: int = 0,
    method: str = "PLUS",
) -> bool:
    """Posts a formatted customer review reply under the linked Discussion Group review post."""
    star_icons = "⭐" * max(1, min(5, int(stars)))
    clean_u = (buyer_username or "").strip().lstrip("@")
    clean_n = (buyer_name or "").strip()

    if clean_u and clean_u.lower() != "unknown" and not clean_u.isdigit():
        buyer_disp = f"@{html.escape(clean_u)}"
    elif buyer_uid and int(buyer_uid) > 0:
        label = html.escape(clean_n or "Customer")
        buyer_disp = f'<a href="tg://user?id={int(buyer_uid)}">{label}</a>'
    else:
        buyer_disp = html.escape(clean_n or "Verified Buyer")

    method_label = "Group Payout" if str(method).upper() == "GROUP" else "Plus Transfer"
    item_disp = f"{int(robux_amount):,} Robux ({method_label})" if robux_amount else f"Robux ({method_label})"

    clean_quote = (review_text or "").strip()
    quote_block = f'\n\n<blockquote>"{html.escape(clean_quote)}"</blockquote>' if clean_quote else ""

    comment_html = (
        f"{star_icons} <b>({int(stars)}/5)</b>\n"
        f"📦 <b>Item:</b> {item_disp}\n"
        f"👤 <b>Buyer:</b> {buyer_disp}"
        f"{quote_block}"
    )

    raw_grp = await get_config('vouch_group_id', '0')
    raw_msg = await get_config('vouch_post_msg_id', '0')

    try:
        grp_id = int(str(raw_grp).strip())
        reply_msg_id = int(str(raw_msg).strip())
    except ValueError:
        grp_id = 0
        reply_msg_id = 0

    posted = False
    if grp_id != 0 and reply_msg_id > 0:
        try:
            await bot.send_message(
                chat_id=grp_id,
                text=comment_html,
                parse_mode="HTML",
                reply_to_message_id=reply_msg_id,
                disable_web_page_preview=True,
            )
            posted = True
        except Exception as e:
            print(f"[AUTO VOUCH GROUP POST ERR] {e}")

    if ADMIN_USER_ID:
        status_note = "✅ <i>Posted to Review Thread</i>" if posted else "⚠️ <i>Not posted to group yet — reply <code>/setvouchpost</code> to your review post in the discussion group!</i>"
        try:
            await bot.send_message(
                chat_id=ADMIN_USER_ID,
                text=f"🌟 <b>New Customer Vouch Received</b>\n\n{comment_html}\n\n{status_note}",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception:
            pass

    return posted


async def handle_vouch_callback(query, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handles vouch_star:* and vouch_submit:* inline button taps in Business DMs or bot chats."""
    data = query.data or ""
    if not data.startswith("vouch_"):
        return False

    msg = query.message
    chat_id = msg.chat_id if msg else query.from_user.id
    b_conn_id = getattr(msg, "business_connection_id", None) if msg else None
    from_u = query.from_user
    buyer_uid = from_u.id if from_u else chat_id
    buyer_uname = (from_u.username or "") if from_u else ""
    buyer_fname = (
        f"{from_u.first_name or ''} {from_u.last_name or ''}".strip()
        if from_u
        else ""
    )
    review_url = await get_config('vouch_post_url', REVIEW_POST_URL) or REVIEW_POST_URL

    # 1. Customer tapped 1..5 stars
    if data.startswith("vouch_star:"):
        parts = data.split(":", 2)
        if len(parts) < 3 or not parts[1].isdigit():
            await query.answer("Invalid rating.")
            return True

        stars = max(1, min(5, int(parts[1])))
        ref_id = parts[2] if parts[2] != "NONE" else ""

        roblox_user = ""
        robux_amount = 0
        method = "PLUS"

        async with aiosqlite.connect(DB_PATH) as db:
            if ref_id:
                cur = await db.execute(
                    "SELECT roblox_user, robux_amount, COALESCE(method, 'PLUS') FROM orders WHERE ref_id = ?",
                    (ref_id,)
                )
                row = await cur.fetchone()
            else:
                cur = await db.execute(
                    "SELECT ref_id, roblox_user, robux_amount, COALESCE(method, 'PLUS') FROM orders "
                    "WHERE customer_chat_id = ? AND status = 'COMPLETED' ORDER BY end_time DESC LIMIT 1",
                    (chat_id,)
                )
                r2 = await cur.fetchone()
                if r2:
                    ref_id, roblox_user, robux_amount, method = r2
                    row = None
                else:
                    row = None
            if row:
                roblox_user, robux_amount, method = row

        pending_vouch_reviews[chat_id] = {
            "stars": stars,
            "ref_id": ref_id,
            "roblox_user": roblox_user,
            "robux_amount": int(robux_amount or 0),
            "method": method or "PLUS",
            "buyer_uid": buyer_uid,
            "buyer_username": buyer_uname,
            "buyer_name": buyer_fname,
            "b_conn_id": b_conn_id,
            "prompt_msg_id": msg.message_id if msg else None,
            "expires_at": time.time() + 7200,  # 2-hour window
        }

        try:
            await query.answer(f"⭐ {stars}/5 selected!")
        except Exception:
            pass

        star_icons = "⭐" * stars
        followup_text = (
            f"{star_icons} <b>({stars}/5) ရွေးချယ်ပေးသည့်အတွက် ကျေးဇူးတင်ပါတယ်ဗျ!</b>\n\n"
            "✍️ အကြံပြုစာ (Review Message) တိုတိုလေး ရေးပို့ပေးနိုင်ပါတယ်ဗျ (သို့) စာမရေးဘဲ အောက်ကခလုတ်ကိုနှိပ်ပြီး ကြယ်ပွင့်သီးသန့် တင်နိုင်ပါတယ် 👇"
        )
        markup = build_vouch_followup_keyboard(stars, ref_id or "NONE", review_url)

        try:
            if b_conn_id and msg:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg.message_id,
                    text=followup_text,
                    parse_mode="HTML",
                    reply_markup=markup,
                    business_connection_id=b_conn_id,
                    link_preview_options=LinkPreviewOptions(is_disabled=True)
                )
            else:
                await query.edit_message_text(
                    text=followup_text,
                    parse_mode="HTML",
                    reply_markup=markup,
                    link_preview_options=LinkPreviewOptions(is_disabled=True)
                )
        except Exception as e_edit:
            print(f"[VOUCH STAR EDIT ERR] {e_edit}")
            try:
                send_kwargs = {
                    "chat_id": chat_id,
                    "text": followup_text,
                    "parse_mode": "HTML",
                    "reply_markup": markup,
                    "disable_web_page_preview": True,
                }
                if b_conn_id:
                    send_kwargs["business_connection_id"] = b_conn_id
                sent = await context.bot.send_message(**send_kwargs)
                pending_vouch_reviews[chat_id]["prompt_msg_id"] = sent.message_id
            except Exception:
                pass
        return True

    # 2. Customer tapped "Post Rating Only (X★)"
    if data.startswith("vouch_submit:"):
        state = pending_vouch_reviews.pop(chat_id, None)
        stars = state["stars"] if state else 5
        robux_amount = state["robux_amount"] if state else 0
        method = state["method"] if state else "PLUS"
        b_uid = state["buyer_uid"] if state else buyer_uid
        b_uname = (state["buyer_username"] if state else "") or buyer_uname
        b_fname = (state["buyer_name"] if state else "") or buyer_fname

        try:
            await query.answer("✅ Review submitted! Thank you!")
        except Exception:
            pass

        await record_customer_vouch(
            tg_user_id=b_uid or chat_id,
            stars=stars,
            review_text="",
            username=b_uname,
            full_name=b_fname,
        )
        await post_vouch_to_discussion_group(
            context.bot,
            stars=stars,
            review_text="",
            buyer_uid=b_uid or chat_id,
            buyer_username=b_uname,
            buyer_name=b_fname,
            robux_amount=robux_amount,
            method=method,
        )

        star_icons = "⭐" * stars
        done_thanks = (
            f"💖 <b>Review ပေးပို့ပြီးပါပြီ ({star_icons})!</b>\n\n"
            "ဝယ်ယူအားပေးမှုအတွက် အထူးကျေးဇူးတင်ပါတယ်ဗျ 🙏"
        )
        view_markup = InlineKeyboardMarkup([[InlineKeyboardButton("💬 View Reviews", url=review_url)]])
        try:
            if b_conn_id and msg:
                await context.bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=msg.message_id,
                    text=done_thanks,
                    parse_mode="HTML",
                    reply_markup=view_markup,
                    business_connection_id=b_conn_id,
                    link_preview_options=LinkPreviewOptions(is_disabled=True)
                )
            else:
                await query.edit_message_text(
                    text=done_thanks,
                    parse_mode="HTML",
                    reply_markup=view_markup,
                    link_preview_options=LinkPreviewOptions(is_disabled=True)
                )
        except Exception:
            pass
        return True

    return False


async def handle_vouch_text_review(
    bot,
    chat_id: int,
    sender_id: int,
    text: str,
    b_conn_id: str = None,
    from_user=None,
) -> bool:
    f_id = await get_friend_id()
    if chat_id not in pending_vouch_reviews or sender_id in (ADMIN_USER_ID, f_id):
        return False

    v_state = pending_vouch_reviews.get(chat_id)
    if not v_state:
        return False

    if time.time() > v_state.get("expires_at", 0):
        pending_vouch_reviews.pop(chat_id, None)
        return False

    if text.startswith(".") or text.startswith("/"):
        return False

    pending_vouch_reviews.pop(chat_id, None)
    stars = v_state.get("stars", 5)
    b_uid = getattr(from_user, "id", None) or v_state.get("buyer_uid") or chat_id
    b_uname = (getattr(from_user, "username", None) or "") or v_state.get("buyer_username", "")
    b_fname = (
        f"{getattr(from_user, 'first_name', '') or ''} {getattr(from_user, 'last_name', '') or ''}".strip()
        or v_state.get("buyer_name", "")
    )

    await record_customer_vouch(
        tg_user_id=b_uid,
        stars=stars,
        review_text=text,
        username=b_uname,
        full_name=b_fname,
    )
    await post_vouch_to_discussion_group(
        bot,
        stars=stars,
        review_text=text,
        buyer_uid=b_uid,
        buyer_username=b_uname,
        buyer_name=b_fname,
        robux_amount=v_state.get("robux_amount", 0),
        method=v_state.get("method", "PLUS"),
    )

    review_url = await get_config('vouch_post_url', REVIEW_POST_URL) or REVIEW_POST_URL
    star_icons = "⭐" * stars
    thanks_msg = (
        f"💖 <b>Review ပေးပို့ပြီးပါပြီ ({star_icons})!</b>\n\n"
        "အချိန်ပေးပြီး Review ရေးပေးသည့်အတွက် အထူးကျေးဇူးတင်ပါတယ်ဗျ 🙏"
    )
    view_markup = InlineKeyboardMarkup([[InlineKeyboardButton("💬 View Reviews", url=review_url)]])

    prompt_mid = v_state.get("prompt_msg_id")
    if prompt_mid:
        try:
            markup_kwargs = {
                "chat_id": chat_id,
                "message_id": prompt_mid,
                "reply_markup": None,
            }
            if b_conn_id:
                markup_kwargs["business_connection_id"] = b_conn_id
            await bot.edit_message_reply_markup(**markup_kwargs)
        except Exception:
            pass

    try:
        send_kwargs = {
            "chat_id": chat_id,
            "text": thanks_msg,
            "parse_mode": "HTML",
            "reply_markup": view_markup,
            "link_preview_options": LinkPreviewOptions(is_disabled=True),
        }
        if b_conn_id:
            send_kwargs["business_connection_id"] = b_conn_id
        await bot.send_message(**send_kwargs)
    except Exception:
        pass
    return True


async def cmd_setvouchpost(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command run as a reply to the forwarded Review post in the linked Discussion Group."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    msg = update.message
    if not msg or not msg.reply_to_message:
        await msg.reply_text(
            "⚠️ <b>How to set the Vouch Comment Thread:</b>\n\n"
            "Go to your channel's linked <b>Discussion Group</b>, find the forwarded Review post, and reply <code>/setvouchpost</code> directly to it.",
            parse_mode="HTML"
        )
        return

    grp_id = update.effective_chat.id
    target_msg_id = msg.reply_to_message.message_id
    await set_config('vouch_group_id', str(grp_id))
    await set_config('vouch_post_msg_id', str(target_msg_id))

    await msg.reply_text(
        "✅ <b>Auto-Vouch Comment Thread Linked!</b>\n\n"
        f"• <b>Discussion Group ID:</b> <code>{grp_id}</code>\n"
        f"• <b>Review Post Message ID:</b> <code>{target_msg_id}</code>\n\n"
        "All customer star ratings &amp; quotes will now post as replies under this thread.",
        parse_mode="HTML"
    )


async def send_customer_done_review_message(
    bot,
    chat_id: int,
    b_conn_id: str = None,
    ref_id: str = None,
    roblox_user: str = None,
    robux_amount: int = None,
    sale_price: int = None,
    method: str = "PLUS",
    cust_profile: dict | None = None,
):
    if not chat_id or not await is_feature_enabled('toggle_dm_done_message'):
        return False

    if ref_id and roblox_user and robux_amount and sale_price:
        try:
            done_banner = await generate_order_receipt_image(
                ref_id, roblox_user, robux_amount, sale_price, status="COMPLETED", method=method
            )
            done_banner.seek(0)
            photo_kwargs = {
                "chat_id": chat_id,
                "photo": done_banner,
            }
            if b_conn_id:
                photo_kwargs["business_connection_id"] = b_conn_id
            await bot.send_photo(**photo_kwargs)
        except Exception as e_img:
            print(f"[DONE BANNER SEND ERR] {e_img}")
            if ADMIN_USER_ID:
                await bot.send_message(chat_id=ADMIN_USER_ID, text=f"⚠️ Done Banner Image Error: <code>{html.escape(str(e_img))}</code>", parse_mode="HTML")

    eligible_to_vouch = await can_prompt_customer_vouch(chat_id)
    review_url = await get_config('vouch_post_url', REVIEW_POST_URL) or REVIEW_POST_URL

    if eligible_to_vouch:
        raw_template = await get_config('order_done_text', DEFAULT_DONE_MESSAGE)
        # Strip any legacy raw review URL line if inline buttons are active so message stays clean
        cleaned_lines = [
            ln for ln in raw_template.splitlines()
            if "t.me/AShopAcey/17" not in ln and (not review_url or review_url not in ln)
        ]
        final_html = render_custom_emojis("\n".join(cleaned_lines).strip() or DEFAULT_DONE_MESSAGE)
        markup = build_vouch_star_keyboard(ref_id, review_url)

        try:
            kwargs = {
                "chat_id": chat_id,
                "text": final_html,
                "parse_mode": "HTML",
                "reply_markup": markup,
                "disable_web_page_preview": True,
            }
            if b_conn_id:
                kwargs["business_connection_id"] = b_conn_id
            await bot.send_message(**kwargs)
            return True
        except Exception as e:
            print(f"[DONE VOUCH PROMPT ERR] {e}")
            return False

    # Repeat customer still within 7-day vouch cooldown -> clean thank-you without vouch prompt
    tot_orders = int(cust_profile.get("total_orders", 0)) if cust_profile else 0
    loyalty_note = f"\n✨ <i>AShop Repeat Buyer • Order #{tot_orders}</i>" if tot_orders > 1 else ""
    repeat_thanks_html = (
        "Order လုပ်ဆောင်ပြီးပါပြီ ✔️ ထပ်မံဝယ်ယူအားပေးမှုအတွက် အထူးကျေးဇူးတင်ပါတယ်ဗျ ❤️"
        f"{loyalty_note}"
    )

    try:
        kwargs = {
            "chat_id": chat_id,
            "text": repeat_thanks_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if b_conn_id:
            kwargs["business_connection_id"] = b_conn_id
        await bot.send_message(**kwargs)
        return True
    except Exception as e:
        print(f"[REPEAT DONE MSG ERR] {e}")
        return False

async def send_customer_partial_message(
    bot,
    chat_id: int,
    b_conn_id: str = None,
    ref_id: str = None,
    roblox_user: str = None,
    delivered_amount: int = None,
    total_amount: int = None,
    rem_amount: int = None,
    sale_price: int = None,
    duration_str: str = "",
    method: str = "PLUS"
):
    if not chat_id or not await is_feature_enabled('toggle_dm_done_message'):
        return False

    if ref_id and roblox_user and delivered_amount and sale_price:
        try:
            partial_banner = await generate_order_receipt_image(
                ref_id, roblox_user, delivered_amount, sale_price, status="PARTIAL", method=method
            )
            partial_banner.seek(0)
            photo_kwargs = {
                "chat_id": chat_id,
                "photo": partial_banner,
            }
            if b_conn_id:
                photo_kwargs["business_connection_id"] = b_conn_id
            await bot.send_photo(**photo_kwargs)
        except Exception as e_img:
            print(f"[PARTIAL BANNER SEND ERR] {e_img}")

    safe_ref = html.escape(ref_id or "")
    safe_user = html.escape(censor_roblox_name(roblox_user or "User"))
    dur_line = f"⏱️ ကြာချိန်: {duration_str}\n" if duration_str and duration_str != "N/A" else ""

    partial_text = (
        f"🔹 <b>Order တစ်စိတ်တစ်ပိုင်း ပို့ဆောင်ပြီးပါပြီ (Partial Delivery)</b>\n"
        f"───────────────────\n"
        f"🆔 Ref: <code>{safe_ref}</code>\n"
        f"🎮 Roblox: <code>@{safe_user}</code>\n"
        f"📦 ပို့ပြီး: <b>{delivered_amount:,} R$ / {total_amount:,} R$</b>\n"
        f"⏳ ကျန်ရှိ: <b>{rem_amount:,} R$</b>\n"
        f"{dur_line}"
        f"───────────────────\n"
        f"ကျန်ရှိသော <b>{rem_amount:,} R$</b> ကို သတ်မှတ် Limit ပြည့်ပါက ဆက်လက်ပို့ဆောင်ပေးပါမည် ခင်ဗျာ။ စိတ်ရှည်စွာစောင့်ဆိုင်းပေးသည့်အတွက် ကျေးဇူးတင်ပါသည်။ 🙏"
    )

    try:
        kwargs = {
            "chat_id": chat_id,
            "text": partial_text,
            "parse_mode": "HTML",
        }
        if b_conn_id:
            kwargs["business_connection_id"] = b_conn_id
        await bot.send_message(**kwargs)
        return True
    except Exception as e:
        print(f"[PARTIAL CUSTOMER MSG ERR] {e}")
        return False

# ==========================================
# MANUAL / RETROACTIVE RECEIPT SENDER
# ==========================================
async def send_order_receipt_to_customer(
    bot,
    ref_id: str = None,
    override_chat_id: int = None,
    override_bconn_id: str = None
) -> tuple[bool, str]:
    async with aiosqlite.connect(DB_PATH) as db:
        if ref_id:
            clean_ref = ref_id.strip()
            if not clean_ref.startswith("#"):
                clean_ref = f"#{clean_ref}"
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE ref_id = ? OR ref_id = ?",
                (clean_ref, ref_id.strip())
            )
            order = await cursor.fetchone()
        elif override_chat_id:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE status IN ('PENDING', 'PARTIAL') AND customer_chat_id = ? ORDER BY start_time DESC LIMIT 1",
                (override_chat_id,)
            )
            order = await cursor.fetchone()
            if not order:
                cursor = await db.execute(
                    "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                    "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
                )
                order = await cursor.fetchone()
        else:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
            )
            order = await cursor.fetchone()

        if not order:
            return False, "❌ No matching pending order found."

        o_ref, o_cust, o_rblx, o_rbx, o_sale, o_status, o_method, db_chat_id, db_bconn_id = order
        target_chat_id = override_chat_id or db_chat_id
        target_bconn_id = override_bconn_id or db_bconn_id

        if not target_chat_id and o_cust and o_cust.lower() != "unknown":
            c_prev = await db.execute(
                "SELECT customer_chat_id, customer_bconn_id FROM orders "
                "WHERE LOWER(customer) = LOWER(?) AND customer_chat_id IS NOT NULL ORDER BY start_time DESC LIMIT 1",
                (o_cust,)
            )
            prev_row = await c_prev.fetchone()
            if prev_row:
                target_chat_id = prev_row[0]
                target_bconn_id = target_bconn_id or prev_row[1]

        if target_chat_id and not target_bconn_id:
            c_bconn = await db.execute(
                "SELECT customer_bconn_id FROM orders "
                "WHERE customer_chat_id = ? AND customer_bconn_id IS NOT NULL AND customer_bconn_id != '' ORDER BY start_time DESC LIMIT 1",
                (target_chat_id,)
            )
            b_row = await c_bconn.fetchone()
            if b_row:
                target_bconn_id = b_row[0]

        if target_chat_id and (target_chat_id != db_chat_id or target_bconn_id != db_bconn_id):
            await db.execute(
                "UPDATE orders SET customer_chat_id = ?, customer_bconn_id = ? WHERE ref_id = ?",
                (target_chat_id, target_bconn_id, o_ref)
            )
            await db.commit()

    dm_receipt = (
        "<b>Order Received! <tg-emoji emoji-id='5956127068314930874'>✅</tg-emoji></b>\n\n"
        f"• Username: <code>{html.escape(o_rblx)}</code>\n"
        f"• Amount: <b>{o_rbx:,} Robux</b> ({o_sale:,} Ks)\n"
        f"• Ref: <code>{o_ref}</code>\n\n"
        "Order လက်ခံရရှိပါတယ်ဗျ၊ robux ထည့်ပြီးသွားရင်ပြန်ပြောပေးပါမယ်ဗျ၊ အချိန်အနည်းငယ်ကြာနိုင်ပါတယ်။"
    )

    banner_png = await generate_order_receipt_image(
        o_ref, o_rblx, o_rbx, o_sale, status=o_status, method=o_method
    )
    banner_png.seek(0)

    if target_chat_id:
        try:
            send_kwargs = {
                "chat_id": target_chat_id,
                "photo": banner_png,
                "caption": dm_receipt,
                "parse_mode": "HTML",
            }
            if target_bconn_id:
                send_kwargs["business_connection_id"] = target_bconn_id
            await bot.send_photo(**send_kwargs)
            return True, f"✅ Receipt for <code>{o_ref}</code> sent to @{html.escape(o_cust)}!"
        except Exception as e:
            print(f"[MANUAL RECEIPT SEND ERR] {e}")

    banner_png.seek(0)
    await bot.send_photo(
        chat_id=ADMIN_USER_ID,
        photo=banner_png,
        caption=(
            f"{dm_receipt}\n\n"
            "⚠️ <i>Customer DM not linked to this order yet. Forward this to them or type <code>.receipt</code> inside their DM.</i>"
        ),
        parse_mode="HTML"
    )
    return True, f"📤 Generated receipt for <code>{o_ref}</code> (sent to your bot chat since customer DM wasn't linked)."

def parse_receipt_test_args(args: list[str]) -> dict | None:
    if not args:
        return None
    if len(args) == 1 and (args[0].startswith("#") or args[0].upper().startswith("ORD-") or args[0].upper().startswith("SAL-")):
        return None

    tokens = [a.strip() for a in args if a.strip()]
    if not tokens:
        return None

    method = "PLUS"
    status = "PENDING"
    rem_tokens = []

    for tok in tokens:
        t_low = tok.lower()
        if t_low in ("p", "plus"):
            method = "PLUS"
        elif t_low in ("g", "gp", "group"):
            method = "GROUP"
        elif t_low in ("done", "complete", "completed"):
            status = "COMPLETED"
        elif t_low in ("hold", "onhold", "on_hold"):
            status = "ON_HOLD"
        elif t_low in ("part", "partial"):
            status = "PARTIAL"
        elif t_low in ("pending", "pend", "pnd"):
            status = "PENDING"
        else:
            rem_tokens.append(tok)

    if not rem_tokens:
        return None

    robux_amount = 0
    roblox_user = "Roblox"

    multi_tokens = []
    idx = 0
    while idx < len(rem_tokens) and re.match(r"^[a-zA-Z0-9_]{3,20}[:=]\d+$", rem_tokens[idx].replace(",", "")):
        multi_tokens.append(rem_tokens[idx])
        idx += 1

    if multi_tokens:
        multi_res = parse_multi_account_tokens(multi_tokens)
        if multi_res:
            pairs, robux_amount = multi_res
            roblox_user = ", ".join(f"{u}:{a}" for u, a in pairs)
    else:
        num_idx = -1
        for i, tok in enumerate(rem_tokens):
            clean_tok = tok.lower().replace(",", "").replace("r", "").replace("rbx", "")
            if clean_tok.isdigit() and int(clean_tok) > 0:
                robux_amount = int(clean_tok)
                num_idx = i
                break
        if num_idx != -1:
            name_parts = [tok for i, tok in enumerate(rem_tokens) if i != num_idx]
            if name_parts:
                roblox_user = " ".join(name_parts)

    if robux_amount <= 0:
        return None

    return {
        "method": method,
        "status": status,
        "robux_amount": robux_amount,
        "roblox_user": roblox_user,
    }

async def generate_and_send_test_receipt(
    bot,
    chat_id: int,
    b_conn_id: str | None,
    method: str,
    robux_amount: int,
    roblox_user: str,
    status: str = "PENDING"
):
    sale_price, rate_used = await calculate_robux_price(robux_amount, method)
    ref_id = f"#TEST-{random.randint(1000, 9999)}"

    img_bytes = await generate_order_receipt_image(
        ref_id=ref_id,
        roblox_user=roblox_user,
        robux_amount=robux_amount,
        sale_price=sale_price,
        status=status,
        method=method
    )
    img_bytes.seek(0)

    caption = (
        f"🧪 <b>Test Receipt Preview</b> (Not saved in DB)\n\n"
        f"• Status: <b>{status}</b>\n"
        f"• Method: <b>{method}</b> ({rate_used:g} Ks/R$)\n"
        f"• Roblox: <code>{html.escape(roblox_user)}</code>\n"
        f"• Amount: <b>{robux_amount:,} R$</b> | <b>{sale_price:,} MMK</b>\n"
        f"• Ref ID: <code>{ref_id}</code>"
    )

    send_kwargs = {
        "chat_id": chat_id,
        "photo": img_bytes,
        "caption": caption,
        "parse_mode": "HTML"
    }
    if b_conn_id:
        send_kwargs["business_connection_id"] = b_conn_id

    await bot.send_photo(**send_kwargs)

async def cmd_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    test_data = parse_receipt_test_args(context.args)
    if test_data:
        await generate_and_send_test_receipt(
            context.bot,
            chat_id=update.effective_chat.id,
            b_conn_id=None,
            method=test_data["method"],
            robux_amount=test_data["robux_amount"],
            roblox_user=test_data["roblox_user"],
            status=test_data["status"]
        )
        return

    ref_arg = context.args[0] if context.args else None
    _, status_msg = await send_order_receipt_to_customer(context.bot, ref_id=ref_arg)
    await update.message.reply_text(status_msg, parse_mode="HTML")

# ==========================================
# LITE CUSTOMER PROFILE FORMATTER & COMMANDS
# ==========================================
def format_customer_profile_html(prof: dict) -> str:
    tot_ord = int(prof.get("total_orders", 0))
    tot_rbx = int(prof.get("total_robux", 0))
    tot_mmk = int(prof.get("total_spent_mmk", 0))
    avg_mmk = round(tot_mmk / tot_ord) if tot_ord > 0 else 0

    if tot_rbx >= 5000 or tot_ord >= 10:
        tier_badge = "💎 VIP Repeat Buyer"
    elif tot_ord >= 2:
        tier_badge = "🔁 Repeat Buyer"
    elif tot_ord == 1:
        tier_badge = "🆕 First-Time Buyer"
    else:
        tier_badge = "👤 Lead / Unverified"

    uname = prof.get("username") or ""
    fname = prof.get("full_name") or ""
    uid = int(prof.get("tg_user_id") or 0)

    if uname:
        ident_line = f"@{html.escape(uname)}"
        if fname:
            ident_line += f" ({html.escape(fname)})"
    elif fname:
        ident_line = html.escape(fname)
    else:
        ident_line = "Unknown"

    uid_str = f"<code>{uid}</code>" if uid > 0 else "<i>Not linked</i>"
    rblx_str = html.escape(prof.get("roblox_usernames") or "None recorded")

    first_dt = (prof.get("first_order_at") or "")[:10] or "N/A"
    last_dt = (prof.get("last_order_at") or "")[:10] or "N/A"

    v_count = int(prof.get("vouch_count", 0))
    v_stars = int(prof.get("vouch_stars", 0))
    v_text = (prof.get("vouch_text") or "").strip()
    last_v = (prof.get("last_vouched_at") or "")[:10]

    if v_count > 0 or int(prof.get("has_vouched", 0)) == 1:
        star_icons = "⭐" * max(1, min(5, v_stars or 5))
        vouch_line = f"{star_icons} ({v_count}x • last: {last_v or 'N/A'})"
        if v_text:
            short_q = v_text[:90] + ("..." if len(v_text) > 90 else "")
            vouch_line += f'\n  <i>"{html.escape(short_q)}"</i>'
    else:
        vouch_line = "Not vouched yet"

    return (
        f"👤 <b>AShop Customer Profile</b>\n"
        f"───────────────────\n"
        f"• <b>Tier:</b> {tier_badge}\n"
        f"• <b>Telegram:</b> {ident_line}\n"
        f"• <b>TG ID:</b> {uid_str}\n"
        f"• <b>Roblox Accs:</b> <code>{rblx_str}</code>\n\n"
        f"📊 <b>Purchase Stats:</b>\n"
        f"• <b>Orders:</b> {tot_ord:,} completed\n"
        f"• <b>Total Robux:</b> {tot_rbx:,} R$\n"
        f"• <b>Total Spent:</b> {tot_mmk:,} MMK (Avg: {avg_mmk:,} Ks)\n"
        f"• <b>Active:</b> {first_dt} → {last_dt}\n\n"
        f"🌟 <b>Vouch Status:</b> {vouch_line}"
    )


async def cmd_customer_lookup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return

    query_arg = " ".join(context.args).strip() if context.args else ""
    if not query_arg:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/cust &lt;@tg_user | tg_id | roblox_username&gt;</code>",
            parse_mode="HTML"
        )
        return

    prof = await lookup_customer_profile(query_arg)
    if not prof:
        await update.message.reply_text(
            f"❌ No customer record found for <code>{html.escape(query_arg)}</code>.",
            parse_mode="HTML"
        )
        return

    await update.message.reply_text(format_customer_profile_html(prof), parse_mode="HTML")


# ==========================================
# DM SELF-SERVICE MENU & BUSINESS DM HANDLER
# ==========================================
async def build_dm_self_service_menu(mode: str = "MAIN"):
    t1 = await get_config('tier1_rate', '57')
    t2 = await get_config('tier2_rate', '55')
    t3 = await get_config('tier3_rate', '53')
    gp_sell = await get_config('gp_sell_rate', '44')

    if mode == "PLUS_PRICES":
        text = (
            "⚡ <b>Roblox Plus Transfer ဈေးနှုန်းများ</b>\n\n"
            f"• 100 – 299 R$: 1 R$ = <b>{t1} Ks</b>\n"
            f"• 300 – 499 R$: 1 R$ = <b>{t2} Ks</b>\n"
            f"• 500+ R$: 1 R$ = <b>{t3} Ks</b>\n\n"
            "• 100 R$ = " + f"{100*int(float(t1)):,} Ks\n"
            "• 300 R$ = " + f"{300*int(float(t2)):,} Ks\n"
            "• 500 R$ = " + f"{500*int(float(t3)):,} Ks\n"
            "• 1,000 R$ = " + f"{1000*int(float(t3)):,} Ks"
        )
    elif mode == "GROUP_PRICES":
        text = (
            "👥 <b>Group Payout ဈေးနှုန်း (၁၅ ရက်စောင့်)</b>\n\n"
            f"• 1 Robux = <b>{gp_sell} Ks</b>\n"
            f"• 100 R$ = {100*int(float(gp_sell)):,} Ks\n"
            f"• 500 R$ = {500*int(float(gp_sell)):,} Ks\n"
            f"• 1,000 R$ = {1000*int(float(gp_sell)):,} Ks"
        )
    elif mode == "PLUS_GUIDE":
        raw_guide = await get_config('plus_guide_text', DEFAULT_PLUS_GUIDE)
        text = render_custom_emojis(raw_guide)
    else:
        text = (
            "👋 <b>AShop Robux Service</b>\n\n"
            "သိရှိလိုသော အချက်အလက်များကို အောက်ပါ ခလုတ်များနှိပ်၍ ကြည့်ရှုနိုင်ပါသည် 👇"
        )

    buttons = [
        [
            InlineKeyboardButton("⚡ Plus ဈေးနှုန်း", callback_data="dmmenu:PLUS_PRICES"),
            InlineKeyboardButton("📖 Plus Guide", callback_data="dmmenu:PLUS_GUIDE")
        ],
        [
            InlineKeyboardButton("👥 Group ဈေးနှုန်း", callback_data="dmmenu:GROUP_PRICES"),
            InlineKeyboardButton("🛒 Buy Now", url=ADMIN_DM_URL)
        ]
    ]
    return text, InlineKeyboardMarkup(buttons)

async def handle_business_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.business_message
    if not msg:
        return

    b_conn_id = msg.business_connection_id
    f_id = await get_friend_id()

    if msg.chat and msg.chat.id == f_id and b_conn_id:
        await set_config('friend_business_conn_id', b_conn_id)

    if msg.photo and msg.chat:
        now_ts = time.time()
        lst = [p for p in recent_dm_photos.get(msg.chat.id, []) if now_ts - p["ts"] <= 300]
        lst.append({"file_id": msg.photo[-1].file_id, "ts": now_ts})
        recent_dm_photos[msg.chat.id] = lst[-5:]

    if not msg.text:
        return

    sender_id = msg.from_user.id
    text = msg.text.strip()

    # Intercept customer's plain-text review message after tapping 1..5 stars
    if msg.chat and await handle_vouch_text_review(context.bot, msg.chat.id, sender_id, text, b_conn_id=b_conn_id, from_user=msg.from_user):
        return

    if not (text.startswith(".") or text.startswith("/")):
        return

    parts = text.split()
    raw_cmd = parts[0].lower()
    if "@" in raw_cmd:
        raw_cmd = raw_cmd.split("@", 1)[0]
    cmd = "." + raw_cmd[1:]
    args = parts[1:]

    # 1. Partner Permission Check: Friend can use .pending, .done, .doneall, .completeall
    if sender_id == f_id and sender_id != ADMIN_USER_ID:
        if cmd == ".pending":
            text_view, markup_view = await render_pending_orders_view()
            await context.bot.send_message(
                chat_id=msg.chat.id,
                text=text_view,
                parse_mode="HTML",
                reply_markup=markup_view,
                business_connection_id=b_conn_id
            )
            return

        if cmd in (".doneall", ".completeall") or (cmd == ".done" and args and args[0].lower() == "all"):
            count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by="Sitt Nyein Aung")
            if count == 0:
                out_txt = "✨ <b>No pending orders to complete.</b>"
            else:
                refs_prev = ", ".join(completed_refs[:5])
                more_str = "..." if count > 5 else ""
                out_txt = f"⚡ <b>All {count} pending order(s) completed!</b>\n<code>{refs_prev}{more_str}</code>"
            await context.bot.send_message(
                chat_id=msg.chat.id,
                text=out_txt,
                parse_mode="HTML",
                business_connection_id=b_conn_id
            )
            if ADMIN_USER_ID:
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"⚡ <b>Sitt Nyein Aung completed all {count} pending order(s)!</b>",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
            return

        if cmd == ".done":
            target_ref, partial_amount = parse_done_args(args)
            if not target_ref:
                async with aiosqlite.connect(DB_PATH) as db:
                    cursor = await db.execute("SELECT ref_id FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC LIMIT 1")
                    row = await cursor.fetchone()
                    if row:
                        target_ref = row[0]

            if not target_ref:
                await context.bot.send_message(
                    chat_id=msg.chat.id,
                    text="❌ No active pending or partial orders found.",
                    parse_mode="HTML",
                    business_connection_id=b_conn_id
                )
                return

            ok, msg_out, order_row = await complete_order_by_ref(context.bot, target_ref, triggered_by="Sitt Nyein Aung", partial_amount=partial_amount)
            await context.bot.send_message(
                chat_id=msg.chat.id,
                text=msg_out,
                parse_mode="HTML",
                business_connection_id=b_conn_id
            )
            if ok and ADMIN_USER_ID:
                try:
                    usr_label = order_row[2] if order_row else "Order"
                    amt_label = f"{order_row[3]:,} R$" if order_row else ""
                    status_tag = "partially fulfilled" if (order_row and order_row[10] == 'PARTIAL') else "completed"
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"⚡ <b>Sitt Nyein Aung {status_tag} {html.escape(target_ref)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
            return

        return

    if sender_id != ADMIN_USER_ID:
        return

    customer_chat = msg.chat
    customer_full_name = f"{customer_chat.first_name or ''} {customer_chat.last_name or ''}".strip()
    customer_handle = customer_chat.username or (customer_full_name or str(customer_chat.id)).replace(" ", "_")

    async def _del_trigger():
        try:
            await msg.delete()
        except Exception:
            pass

    async def _send_in_dm(reply_text: str, reply_markup=None):
        await context.bot.send_message(
            chat_id=customer_chat.id,
            text=reply_text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            business_connection_id=b_conn_id
        )

    # ------------------------------------------
    # A. Instant Price Quote Shorthand: .p200, .g500
    # ------------------------------------------
    m_quote = re.match(r"^\.(p|plus|g|gp)(\d+)$", cmd)
    if m_quote and not args:
        await _del_trigger()
        method = "PLUS" if m_quote.group(1).startswith("p") else "GROUP"
        amt = int(m_quote.group(2))
        tot_mmk, rate_used = await calculate_robux_price(amt, method)
        if method == "GROUP":
            quote_text = (
                "Group Payout Method <tg-emoji emoji-id='5282843764451195532'>🖥</tg-emoji>\n\n"
                f"- Amount: \n{amt:,} Robux ( {rate_used:g}Ks / Unit)\n"
                f"- Total: \n{tot_mmk:,} MMK"
            )
        else:
            quote_text = (
                "Roblox Plus Transfer <tg-emoji emoji-id='5456140674028019486'>⚡️</tg-emoji>\n\n"
                f"- Amount: \n{amt:,} Robux ( {rate_used:g}Ks / Unit)\n"
                f"- Total: {tot_mmk:,}\n MMK"
            )
        await _send_in_dm(quote_text)
        return

    # ------------------------------------------
    # B. Customer Self-Service Menu / Guide (.menu, .price, .guide)
    # ------------------------------------------
    if cmd in (".menu", ".price", ".guide"):
        await _del_trigger()
        mode = "PLUS_GUIDE" if cmd == ".guide" else "MAIN"
        m_text, m_markup = await build_dm_self_service_menu(mode)
        await _send_in_dm(m_text, reply_markup=m_markup)
        return

    # ------------------------------------------
    # C. KPay OCR Diagnostic (.scan) & Lite Customer Profile (.cust)
    # ------------------------------------------
    if cmd in (".cust", ".customer", ".profile"):
        await _del_trigger()
        lookup_q = " ".join(args).strip() if args else str(customer_chat.id)
        prof = await lookup_customer_profile(lookup_q)
        if not prof and not args and customer_chat.username:
            prof = await lookup_customer_profile(customer_chat.username)

        if not prof:
            await context.bot.send_message(
                chat_id=ADMIN_USER_ID,
                text=f"👤 <b>New / Unrecorded Customer</b>\n• Name: {html.escape(customer_full_name or customer_handle)}\n• TG ID: <code>{customer_chat.id}</code>\n• Completed Orders: <code>0</code>",
                parse_mode="HTML"
            )
            return

        await context.bot.send_message(
            chat_id=ADMIN_USER_ID,
            text=format_customer_profile_html(prof),
            parse_mode="HTML"
        )
        return

    if cmd == ".scan":
        await _del_trigger()
        photo_ids = _get_recent_dm_photo_ids(customer_chat.id, reply_msg=msg.reply_to_message, pop=False)
        if not photo_ids:
            await context.bot.send_message(chat_id=ADMIN_USER_ID, text="⚠️ Reply <code>.scan</code> to a KPay screenshot.", parse_mode="HTML")
            return

        scan_lines = [f"🔍 <b>KPay OCR Scan ({len(photo_ids)} receipt{'s' if len(photo_ids) > 1 else ''}):</b>\n"]
        total_mmk = 0
        for idx, pid in enumerate(photo_ids, 1):
            tg_file = await context.bot.get_file(pid)
            img_bytes = bytes(await tg_file.download_as_bytearray())
            ocr_res = scan_kpay_receipt_bytes(img_bytes)
            amt = ocr_res.get("amount_mmk") or 0
            total_mmk += amt
            txn_val = ocr_res.get("txn_id")
            dup_status = "✅ Unused"
            if txn_val:
                is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_val)
                if is_dup:
                    dup_status = f"🚨 DUPLICATE ({dup_ref} - @{html.escape(dup_cust or 'Unknown')})"
            scan_lines.append(f"<b>#{idx}:</b> Paid <code>{amt:,} Ks</code> | Txn: <code>{txn_val or 'N/A'}</code> ({dup_status})")

        if len(photo_ids) > 1:
            scan_lines.append(f"\n💰 <b>Combined Total:</b> <code>{total_mmk:,} MMK</code>")

        await context.bot.send_message(chat_id=ADMIN_USER_ID, text="\n".join(scan_lines), parse_mode="HTML")
        return

    # ------------------------------------------
    # D. Full Admin Suite Inside Any DM
    # ------------------------------------------
    if cmd == ".ownstock":
        await _del_trigger()
        status_text = await toggle_own_stock_status()
        await context.bot.send_message(chat_id=ADMIN_USER_ID, text=status_text, parse_mode="HTML")
        return

    if cmd == ".kpay":
        await _del_trigger()
        curr = await get_config('default_payment_collector', 'FRIEND')
        new_col = 'ME' if curr == 'FRIEND' else 'FRIEND'
        await set_config('default_payment_collector', new_col)
        k_label = await get_kpay_label(new_col)
        await _send_in_dm(f"💳 Default KPay switched to: <b>kpay - {html.escape(k_label)}</b>")
        return

    if cmd in (".debt", ".partner"):
        await _del_trigger()
        class _DummyTarget:
            async def reply_text(self, t, parse_mode=None, reply_markup=None):
                await _send_in_dm(t, reply_markup=reply_markup)
        await render_partner_ledger(_DummyTarget(), is_edit=False)
        return

    if cmd == ".setdebt":
        await _del_trigger()
        if not args:
            cur_d = await get_config('partner_balance_offset', '0')
            await _send_in_dm(f"⚠️ <b>Usage:</b> <code>.setdebt 63.4k</code> (Current: <code>{cur_d}</code>)")
            return
        raw = args[0].lower().replace(",", "").strip()
        mult = 1000 if raw.endswith("k") else 1
        if raw.endswith("k"):
            raw = raw[:-1]
        try:
            int_val = int(round(float(raw) * mult))
            await set_config('partner_balance_offset', str(int_val))
            await _send_in_dm(f"✅ Debt base set to: <code>{int_val:,} MMK</code>")
        except ValueError:
            await _send_in_dm("❌ Invalid number.")
        return

    if cmd == ".settle":
        await _del_trigger()
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("UPDATE orders SET settled = 1 WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0")
            count = cursor.rowcount
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_offset', '0')")
            await db.commit()
        await _send_in_dm(f"✅ Settled {count} orders & reset debt to 0 MMK.")
        return

    if cmd == ".pending":
        await _del_trigger()
        text_view, markup_view = await render_pending_orders_view()
        await _send_in_dm(text_view, reply_markup=markup_view)
        return

    if cmd in (".doneall", ".completeall") or (cmd == ".done" and args and args[0].lower() == "all"):
        await _del_trigger()
        count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by="Acey")
        if count == 0:
            await _send_in_dm("✨ <b>No pending orders to complete.</b>")
        else:
            refs_prev = ", ".join(completed_refs[:5])
            more_str = "..." if count > 5 else ""
            await _send_in_dm(f"⚡ <b>All {count} pending order(s) completed!</b>\n<code>{refs_prev}{more_str}</code>")
        return

    if cmd in (".orders", ".table"):
        await _del_trigger()
        class _DummyTarget:
            async def reply_text(self, t, parse_mode=None, reply_markup=None):
                await _send_in_dm(t, reply_markup=reply_markup)
        await render_orders_table(_DummyTarget(), filter_mode="ALL", page=1, is_edit=False)
        return

    if cmd in (".settings", ".rates"):
        await _del_trigger()
        class _DummyTarget:
            async def reply_text(self, t, parse_mode=None, reply_markup=None):
                await _send_in_dm(t, reply_markup=reply_markup)
        await render_admin_settings(_DummyTarget(), is_edit=False)
        return

    if cmd == ".setrate" and len(args) >= 3:
        await _del_trigger()
        await set_config('tier1_rate', str(args[0]))
        await set_config('tier2_rate', str(args[1]))
        await set_config('tier3_rate', str(args[2]))
        await _send_in_dm(f"✅ Plus Tiers: {args[0]} / {args[1]} / {args[2]} Ks")
        return

    if cmd == ".setplus" and len(args) >= 2:
        await _del_trigger()
        await set_config('plus_sell_rate', str(args[0]))
        await set_config('plus_buy_rate', str(args[1]))
        await set_config('tier3_rate', str(args[0]))
        await _send_in_dm(f"✅ Plus Base: {args[0]} Ks | Buy Cost: {args[1]} Ks")
        return

    if cmd == ".setgp" and len(args) >= 2:
        await _del_trigger()
        await set_config('gp_sell_rate', str(args[0]))
        await set_config('gp_buy_rate', str(args[1]))
        await _send_in_dm(f"✅ Group Sell: {args[0]} Ks | Buy Cost: {args[1]} Ks")
        return

    if cmd == ".today":
        await _del_trigger()
        stats_data = await fetch_period_stats_data("TODAY")
        card_buf = await generate_stats_card_image(stats_data)
        markup = build_stats_keyboard("TODAY")
        await context.bot.send_photo(
            chat_id=customer_chat.id,
            photo=card_buf,
            reply_markup=markup,
            business_connection_id=b_conn_id,
        )
        return

    if cmd == ".stats":
        await _del_trigger()
        await _send_in_dm(build_command_directory_text())
        return

    if cmd == ".check" and args:
        await _del_trigger()
        ref_arg = args[0].strip()
        ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"
        await ensure_kpay_column()
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, status, COALESCE(paid_to, 'ME'), COALESCE(settled, 1), kpay_txn_id FROM orders WHERE ref_id = ? OR ref_id = ?",
                (ref_id, ref_arg)
            )
            order = await cursor.fetchone()
        if not order:
            await _send_in_dm("❌ Order not found.")
            return
        kpay_lbl = await get_kpay_label(order[8])
        settled_str = "Settled" if order[9] == 1 else "Unsettled"
        profit = order[6] if order[6] is not None else (order[4] - order[5])
        txn_line = f"\ntxn: <code>{html.escape(str(order[10]))}</code>" if order[10] else ""
        await _send_in_dm(
            f"<code>{html.escape(order[2])}</code> - {order[3]:,} robux\n\n"
            f"kpay - {html.escape(kpay_lbl)} ({settled_str})\n"
            f"collected: {order[4]:,} - {order[5]:,} = {profit:,}\n"
            f"customer: @{html.escape(order[1])} | status: <b>{order[7]}</b>\n"
            f"ref: <code>{html.escape(order[0])}</code>{txn_line}"
        )
        return

    if cmd == ".delete" and args:
        await _del_trigger()
        ref_arg = args[0].strip()
        ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM orders WHERE ref_id = ? OR ref_id = ?", (ref_id, ref_arg))
            await db.commit()
        await _send_in_dm(f"🗑️ Deleted <code>{html.escape(ref_id)}</code>.")
        return

    if cmd == ".undo":
        await _del_trigger()
        ref_id = None
        if args:
            ref_arg = args[0].strip()
            ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"
        else:
            async with aiosqlite.connect(DB_PATH) as db:
                cursor = await db.execute("SELECT ref_id FROM orders WHERE status = 'COMPLETED' ORDER BY end_time DESC LIMIT 1")
                row = await cursor.fetchone()
                if row:
                    ref_id = row[0]
        if not ref_id:
            await _send_in_dm("❌ No completed orders found to undo.")
            return
        revert_status = "PREORDER" if ref_id.startswith("#PRE") else "PENDING"
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("UPDATE orders SET status = ?, end_time = NULL, duration_seconds = NULL, profit = NULL WHERE ref_id = ?", (revert_status, ref_id))
            await db.commit()
        await _send_in_dm(f"↩️ Reverted <code>{html.escape(ref_id)}</code> to <b>{revert_status}</b>.")
        return

    if cmd in (".export", ".backup"):
        await _del_trigger()
        class _DummyMsg:
            async def reply_text(self, t, parse_mode=None):
                await context.bot.send_message(chat_id=ADMIN_USER_ID, text=t, parse_mode=parse_mode)
            async def reply_document(self, document, filename=None, caption=None, parse_mode=None):
                await context.bot.send_document(chat_id=ADMIN_USER_ID, document=document, filename=filename, caption=caption, parse_mode=parse_mode)
        dummy_upd = type("DummyUpd", (), {"effective_user": msg.from_user, "effective_chat": msg.chat, "message": _DummyMsg()})()
        if cmd == ".export":
            await cmd_export(dummy_upd, context)
        else:
            await cmd_backup(dummy_upd, context)
        await _send_in_dm(f"📤 Sent {cmd} file to your bot chat.")
        return

    if cmd in (".receipt", ".rec"):
        await _del_trigger()
        test_data = parse_receipt_test_args(args)
        if test_data:
            await generate_and_send_test_receipt(
                context.bot,
                chat_id=customer_chat.id,
                b_conn_id=b_conn_id,
                method=test_data["method"],
                robux_amount=test_data["robux_amount"],
                roblox_user=test_data["roblox_user"],
                status=test_data["status"]
            )
            return

        ref_arg = args[0] if args else None
        _, status_msg = await send_order_receipt_to_customer(
            context.bot,
            ref_id=ref_arg,
            override_chat_id=customer_chat.id,
            override_bconn_id=b_conn_id
        )
        await context.bot.send_message(chat_id=ADMIN_USER_ID, text=status_msg, parse_mode="HTML")
        return

    if cmd == ".done":
        await _del_trigger()
        target_ref, partial_amount = parse_done_args(args)
        if target_ref:
            ok, msg_out, _ = await complete_order_by_ref(context.bot, target_ref, triggered_by="Acey", fallback_chat_id=customer_chat.id, fallback_bconn_id=b_conn_id, partial_amount=partial_amount)
            await _send_in_dm(msg_out)
            return

        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT ref_id FROM orders WHERE (customer_chat_id = ? OR customer = ? OR customer = ?) AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC LIMIT 1",
                (customer_chat.id, customer_handle, f"@{customer_handle}")
            )
            row = await cursor.fetchone()
        if row:
            ok, msg_out, _ = await complete_order_by_ref(context.bot, row[0], triggered_by="Acey", fallback_chat_id=customer_chat.id, fallback_bconn_id=b_conn_id, partial_amount=partial_amount)
            await _send_in_dm(msg_out)
        else:
            if partial_amount is not None:
                await _send_in_dm("❌ No active pending or partial order found for this customer.")
            else:
                cust_prof = await lookup_customer_profile(str(customer_chat.id))
                await send_customer_done_review_message(
                    context.bot,
                    customer_chat.id,
                    b_conn_id,
                    cust_profile=cust_prof,
                )
        return

    if cmd in (".user", ".roblox", ".lookup"):
        await _del_trigger()
        if not args:
            await _send_in_dm("⚠️ <b>Usage:</b> <code>.user &lt;roblox_username&gt;</code>")
            return
        username = args[0].strip().lstrip("@")
        profile = await fetch_roblox_profile(username)
        if not profile:
            await _send_in_dm(f"❌ Roblox user <code>@{html.escape(username)}</code> not found.")
            return

        card_buf = await generate_user_card_image(profile)
        caption = (
            f"<b>{html.escape(profile['display_name'])}</b> (<code>@{html.escape(profile['name'])}</code>)\n"
            f"ID: <code>{profile['id']}</code> • Joined: <code>{html.escape(profile['joined_str'])}</code>\n"
            f"https://www.roblox.com/users/{profile['id']}/profile"
        )
        await context.bot.send_photo(
            chat_id=customer_chat.id,
            photo=card_buf,
            caption=caption,
            parse_mode="HTML",
            business_connection_id=b_conn_id,
        )
        return

    if cmd in (".hold", ".onhold"):
        await _del_trigger()
        ref_arg = None
        note_str = ""
        if args:
            if args[0].startswith("#") or args[0].replace("-", "").isdigit():
                ref_arg = args[0]
                note_str = " ".join(args[1:]) if len(args) > 1 else ""
            else:
                note_str = " ".join(args)

        ok, msg_out = await hold_order_by_ref(
            context.bot,
            ref_id=ref_arg,
            customer_handle=customer_handle,
            target_chat_id=customer_chat.id,
            target_bconn_id=b_conn_id,
            custom_note=note_str
        )
        await context.bot.send_message(chat_id=ADMIN_USER_ID, text=msg_out, parse_mode="HTML")
        return

    # ------------------------------------------
    # E. Order Logging inside Customer DM (.p, .g, .ps, .gs)
    # ------------------------------------------
    if cmd in (".p", ".plus", ".g", ".gp", ".ps", ".gs"):
        method = "PLUS" if cmd.startswith(".p") else "GROUP"
        is_silent = cmd in (".ps", ".gs")
        default_col = await get_config('default_payment_collector', 'FRIEND')

        robux_amount, roblox_user, custom_sale, custom_cost, paid_to = _parse_dm_order_args(args, default_col)
        dm_photo_ids = _get_recent_dm_photo_ids(customer_chat.id, reply_msg=msg.reply_to_message, pop=True)

        scanned_txns = []
        ocr_mmk_sum = 0
        any_mmk_found = False
        ocr_note = ""

        for pid in dm_photo_ids:
            try:
                tg_file = await context.bot.get_file(pid)
                img_bytes = bytes(await tg_file.download_as_bytearray())
                ocr_res = scan_kpay_receipt_bytes(img_bytes)
                amt = ocr_res.get("amount_mmk")
                txn = ocr_res.get("txn_id")

                if amt:
                    ocr_mmk_sum += amt
                    any_mmk_found = True

                if txn:
                    is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn)
                    if is_dup:
                        await _del_trigger()
                        await context.bot.send_message(
                            chat_id=ADMIN_USER_ID,
                            text=(
                                "🚨 <b>DUPLICATE KPAY RECEIPT DETECTED!</b>\n\n"
                                f"• <b>Txn ID:</b> <code>{txn}</code>\n"
                                f"• <b>Already Used On:</b> <code>{dup_ref}</code> (@{html.escape(dup_cust or 'Unknown')})\n"
                                "⛔ <i>Order was blocked to prevent double-spending.</i>"
                            ),
                            parse_mode="HTML"
                        )
                        return
                    if txn not in scanned_txns:
                        scanned_txns.append(txn)
            except Exception as e_ocr:
                print(f"[DM KPAY OCR ERR] {e_ocr}")

        kpay_txn_id = ", ".join(scanned_txns) if scanned_txns else None
        ocr_mmk = ocr_mmk_sum if any_mmk_found else None
        joined_photo_ids = ",".join(dm_photo_ids) if dm_photo_ids else None

        if robux_amount <= 0:
            est_source_mmk = custom_sale or ocr_mmk
            if est_source_mmk:
                robux_amount = await estimate_robux_from_mmk(est_source_mmk, method)

        await _del_trigger()

        if robux_amount <= 0:
            await context.bot.send_message(
                chat_id=ADMIN_USER_ID,
                text="⚠️ <b>Invalid DM Order Format:</b>\nUse <code>.p 100 username [paid_mmk]</code> (e.g. <code>.p 100 coolguy 6k</code>).",
                parse_mode="HTML"
            )
            return

        if not is_silent and (not roblox_user or roblox_user == "N/A"):
            await context.bot.send_message(
                chat_id=ADMIN_USER_ID,
                text="⚠️ <b>Roblox Username Required!</b>\nPending orders must include a username.\nExample: <code>.p 100 coolguy123</code>",
                parse_mode="HTML"
            )
            return

        sell_rate, buy_rate = await get_method_rates(method, robux_amount)
        sale_price = custom_sale if custom_sale is not None else int(round(robux_amount * sell_rate))
        base_cost_price = custom_cost if custom_cost is not None else int(round(robux_amount * buy_rate))
        cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)

        if ocr_mmk and ocr_mmk != sale_price:
            rcp_cnt = len(dm_photo_ids)
            ocr_note = f"\n⚠️ <b>KPAY MISMATCH:</b> {rcp_cnt} receipt{'s' if rcp_cnt > 1 else ''} sum to <code>{ocr_mmk:,} Ks</code>, logged <code>{sale_price:,} Ks</code>!"

        now_dt = datetime.datetime.now()
        today_str = now_dt.strftime("%Y%m%d")
        now_iso = now_dt.isoformat()

        own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
        await ensure_kpay_column()

        if is_silent:
            ref_id = f"#SAL-{today_str}-{random.randint(1000, 9999)}"
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute('''
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (ref_id, customer_handle, roblox_user, robux_amount, sale_price, cost_price, profit, now_iso, now_iso, method, paid_to, settled_val, joined_photo_ids, customer_chat.id, b_conn_id, kpay_txn_id, own_stock_val))
                await db.commit()

            await record_customer_completed_order(
                tg_user_id=customer_chat.id,
                username=customer_chat.username or customer_handle,
                full_name=customer_full_name,
                roblox_user=roblox_user,
                robux_amount=robux_amount,
                sale_price=sale_price,
                order_time=now_iso,
            )

            own_note = ""
            if own_stock_on:
                kpay_fwd = await forward_kpay_receipt_to_friend(
                    context.bot, ref_id, sale_price, paid_to, dm_photo_ids, kpay_txn_id
                )
                own_note = (
                    "\n📦 <i>Own Stock Mode (KPay receipt forwarded to Partner)</i>"
                    if kpay_fwd
                    else "\n📦 <i>Own Stock Mode (No KPay receipt forwarded)</i>"
                )

            card_preview = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id, own_stock=own_stock_on)
            await context.bot.send_message(
                chat_id=ADMIN_USER_ID,
                text=f"✅ <b>Silent Sale Logged [{method}]</b>\n\n{card_preview}{own_note}{ocr_note}",
                parse_mode="HTML"
            )
            return

        ref_id = f"#ORD-{today_str}-{random.randint(1000, 9999)}"
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute('''
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, receipt_file_id, customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (ref_id, customer_handle, roblox_user, robux_amount, sale_price, cost_price, now_iso, method, paid_to, settled_val, joined_photo_ids, customer_chat.id, b_conn_id, kpay_txn_id, own_stock_val))
            await db.commit()

        dispatched = await dispatch_order_to_friend(
            context.bot, ref_id, customer_handle, roblox_user, robux_amount, sale_price, cost_price, profit, method, paid_to, dm_photo_ids, kpay_txn_id
        )

        if await is_feature_enabled('toggle_dm_order_receipt', default='1'):
            dm_receipt = (
                "<b>Order Received! <tg-emoji emoji-id='5956127068314930874'>✅</tg-emoji></b>\n\n"
                f"• Username: <code>{html.escape(roblox_user)}</code>\n"
                f"• Amount: <b>{robux_amount:,} Robux</b> ({sale_price:,} Ks)\n"
                f"• Ref: <code>{ref_id}</code>\n\n"
                "Order လက်ခံရရှိပါတယ်ဗျ၊ robux ထည့်ပြီးသွားရင်ပြန်ပြောပေးပါမယ်ဗျ၊ အချိန်အနည်းငယ်ကြာနိုင်ပါတယ်။"
            )
            try:
                banner_png = await generate_order_receipt_image(
                    ref_id, roblox_user, robux_amount, sale_price, status="PENDING", method=method
                )
                banner_png.seek(0)
                await context.bot.send_photo(
                    chat_id=customer_chat.id,
                    photo=banner_png,
                    caption=dm_receipt,
                    parse_mode="HTML",
                    business_connection_id=b_conn_id
                )
            except Exception as e:
                print(f"[BUSINESS DM PHOTO SEND ERR - FALLING BACK TO TEXT] {e}")
                if ADMIN_USER_ID:
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"⚠️ <b>Receipt Image Card Error:</b> <code>{html.escape(str(e))}</code>",
                        parse_mode="HTML"
                    )
                try:
                    await context.bot.send_message(
                        chat_id=customer_chat.id,
                        text=dm_receipt,
                        parse_mode="HTML",
                        business_connection_id=b_conn_id
                    )
                except Exception:
                    pass

        card_preview = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id)
        if own_stock_on:
            if paid_to == "FRIEND" and dm_photo_ids:
                gp_note = "\n📦 <i>Own Stock Mode (Fulfilled by Acey — KPay receipt only sent to Partner)</i>"
            else:
                gp_note = "\n📦 <i>Own Stock Mode (Fulfilled by Acey — not sent to Partner)</i>"
        elif method == "GROUP" and not dispatched:
            gp_note = "\n👤 <i>Group Payout order (Handled by Acey — not sent to Partner)</i>"
        else:
            gp_note = ""

        admin_btn = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Done ({robux_amount:,} R$)", callback_data=f"fulfill_{ref_id}")]])
        await context.bot.send_message(
            chat_id=ADMIN_USER_ID,
            text=f"{card_preview}{gp_note}{ocr_note}",
            parse_mode="HTML",
            reply_markup=admin_btn
        )

async def handle_forwarded_customer_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not is_admin(user_id, chat_id):
        return

    meta = extract_forward_metadata(msg)
    if not meta:
        return

    ocr_lines = ""
    if meta.get("photo_id"):
        try:
            tg_file = await context.bot.get_file(meta["photo_id"])
            img_bytes = bytes(await tg_file.download_as_bytearray())
            ocr_res = scan_kpay_receipt_bytes(img_bytes)
            mmk_val = ocr_res.get("amount_mmk")
            txn_val = ocr_res.get("txn_id")
            meta["kpay_mmk"] = mmk_val
            meta["kpay_txn_id"] = txn_val

            est_rbx = await estimate_robux_from_mmk(mmk_val, "PLUS") if mmk_val else 0
            dup_str = "✅ Valid / Unused"
            if txn_val:
                is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_val)
                if is_dup:
                    dup_str = f"🚨 <b>DUPLICATE (Used on {dup_ref} by @{html.escape(dup_cust or '')})</b>"
            ocr_lines = (
                f"\n🧾 <b>KPay OCR Scan:</b>\n"
                f"• Paid: <code>{f'{mmk_val:,} Ks' if mmk_val else 'Not detected'}</code>" + (f" (≈ <b>{est_rbx:,} R$</b>)" if est_rbx else "") + "\n"
                f"• Txn ID: <code>{txn_val or 'Not detected'}</code>\n"
                f"• Status: {dup_str}\n"
            )
        except Exception as e_ocr:
            print(f"[FORWARD KPAY OCR ERR] {e_ocr}")

    admin_forward_cache[user_id] = meta
    admin_forward_cache[f"msg_{msg.message_id}"] = meta

    rblx_disp = f"<code>{html.escape(meta['roblox_user'])}</code>" if meta["roblox_user"] != "N/A" else "<i>None (Include username in reply)</i>"
    def_col = await get_config('default_payment_collector', 'FRIEND')
    kpay_label = await get_kpay_label(def_col)

    prompt = (
        "📥 <b>Forwarded Message Captured</b>\n"
        f"• Roblox: {rblx_disp} | KPay: <code>{html.escape(kpay_label)}</code>\n"
        f"{ocr_lines}\n"
        "• Pending Order: <code>po100 username</code> (or <code>po u1:200 u2:300</code>)\n"
        "• Silent Sale: <code>p100</code> or <code>g100</code>"
    )
    await msg.reply_text(prompt, parse_mode="HTML")

# ==========================================
# SHARED ORDER COMPLETION ENGINE
# ==========================================
def parse_done_args(args: list[str]) -> tuple[str | None, int | None]:
    ref_id = None
    amount = None
    for a in args:
        val = a.strip()
        if not val:
            continue
        if val.startswith("#"):
            ref_id = val
            continue
        clean_num = val.replace(",", "").replace("_", "").lower().replace("r$", "").replace("r", "")
        if clean_num.isdigit() and amount is None and not val.upper().startswith(("ORD", "PRE")):
            amount = int(clean_num)
        elif ref_id is None:
            ref_id = f"#{val}"
    return ref_id, amount

async def complete_order_by_ref(
    bot,
    ref_id: str,
    triggered_by: str = "Admin",
    fallback_chat_id: int = None,
    fallback_bconn_id: str = None,
    partial_amount: int | None = None
) -> tuple[bool, str, tuple | None]:
    await ensure_kpay_column()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, COALESCE(method, 'GROUP'), COALESCE(paid_to, 'ME'), COALESCE(settled, 1), customer_chat_id, customer_bconn_id, kpay_txn_id, COALESCE(delivered_robux, 0), first_done_time FROM orders WHERE ref_id = ?",
            (ref_id,)
        )
        order = await cursor.fetchone()

        if not order or order[10] == "COMPLETED":
            return False, "❌ Order not found or already completed.", None

        if partial_amount is not None and partial_amount <= 0:
            return False, "❌ Invalid partial Robux amount.", order

        total_robux = order[3]
        cur_delivered = order[17] or 0
        rem = max(0, total_robux - cur_delivered)

        is_preorder = order[0].startswith("#PRE") or order[10] == "PREORDER"
        now_dt = datetime.datetime.now()
        start_time_dt = datetime.datetime.fromisoformat(order[7])

        if partial_amount is not None and partial_amount < rem:
            new_delivered = cur_delivered + partial_amount
            rem_after = total_robux - new_delivered

            if not order[18]:
                first_done_iso = now_dt.isoformat()
                if is_preorder:
                    duration_seconds = None
                    duration_str = "Pre-Order"
                else:
                    duration_seconds = max(1, int((now_dt - start_time_dt).total_seconds()))
                    duration_str = format_duration(duration_seconds)
            else:
                first_done_iso = order[18]
                duration_seconds = order[9]
                duration_str = format_duration(duration_seconds) if duration_seconds else "N/A"

            await db.execute('''
                UPDATE orders 
                SET status = 'PARTIAL', delivered_robux = ?, first_done_time = COALESCE(first_done_time, ?), duration_seconds = COALESCE(duration_seconds, ?)
                WHERE ref_id = ?
            ''', (new_delivered, first_done_iso, duration_seconds, ref_id))
            await db.commit()

            cust_chat_id = order[14] or fallback_chat_id
            cust_bconn_id = order[15] or fallback_bconn_id
            order_method = order[11]

            if cust_chat_id:
                await send_customer_partial_message(
                    bot,
                    cust_chat_id,
                    cust_bconn_id,
                    ref_id=ref_id,
                    roblox_user=order[2],
                    delivered_amount=new_delivered,
                    total_amount=total_robux,
                    rem_amount=rem_after,
                    sale_price=order[4],
                    duration_str=duration_str,
                    method=order_method
                )

            safe_customer = html.escape(order[1])
            safe_ref = html.escape(ref_id)
            censored_roblox = html.escape(censor_roblox_name(order[2]))

            partial_log = (
                f"🔹 <b>PARTIAL DELIVERY: {safe_ref}</b>\n"
                f"───────────────────\n"
                f"👤 Customer: @{safe_customer}\n"
                f"🎮 Roblox: <code>{censored_roblox}</code>\n"
                f"📦 Delivered: <b>{new_delivered:,} / {total_robux:,} R$</b> (+{partial_amount:,} R$)\n"
                f"⏳ Remaining: <b>{rem_after:,} R$</b>\n"
                f"⏱️ Turnaround: {duration_str}\n"
                f"⚡ <b>Partially fulfilled by {html.escape(triggered_by)}</b>"
            )

            try:
                partial_banner = await generate_order_receipt_image(
                    ref_id, order[2], new_delivered, order[4], status="PARTIAL", method=order_method
                )
                partial_banner.seek(0)
                if ADMIN_USER_ID:
                    await bot.send_photo(
                        chat_id=ADMIN_USER_ID,
                        photo=partial_banner,
                        caption=partial_log,
                        parse_mode="HTML"
                    )
            except Exception as e_adm:
                print(f"[ADMIN PARTIAL BANNER ERR] {e_adm}")

            for group_target in [PRIVATE_GROUP_ID, FALLBACK_PRIVATE_GROUP_ID]:
                if not group_target:
                    continue
                try:
                    await bot.send_message(chat_id=group_target, text=partial_log, parse_mode="HTML")
                    break
                except Exception:
                    continue

            return True, f"🔹 Partial Done: <code>{safe_ref}</code> ({new_delivered:,}/{total_robux:,} R$ delivered, {rem_after:,} R$ left)", order

        # Full completion
        end_time_dt = now_dt
        if order[18] and order[9] is not None:
            duration_seconds = order[9]
            duration_str = format_duration(duration_seconds)
            first_done_iso = order[18]
        elif is_preorder:
            duration_seconds = None
            duration_str = "Pre-Order"
            first_done_iso = end_time_dt.isoformat()
        else:
            duration_seconds = max(1, int((end_time_dt - start_time_dt).total_seconds()))
            duration_str = format_duration(duration_seconds)
            first_done_iso = end_time_dt.isoformat()

        profit = order[4] - order[5]
        order_method = order[11]
        paid_to = order[12]
        cust_chat_id = order[14] or fallback_chat_id
        cust_bconn_id = order[15] or fallback_bconn_id
        kpay_txn_id = order[16]

        await db.execute('''
            UPDATE orders 
            SET end_time = ?, duration_seconds = COALESCE(duration_seconds, ?), first_done_time = COALESCE(first_done_time, ?), delivered_robux = ?, profit = ?, status = 'COMPLETED'
            WHERE ref_id = ?
        ''', (end_time_dt.isoformat(), duration_seconds, first_done_iso, total_robux, profit, ref_id))
        await db.commit()

    cust_profile = None
    if cust_chat_id:
        cust_profile = await record_customer_completed_order(
            tg_user_id=cust_chat_id,
            username=order[1],
            roblox_user=order[2],
            robux_amount=order[3],
            sale_price=order[4],
            order_time=end_time_dt.isoformat(),
        )
        await send_customer_done_review_message(
            bot,
            cust_chat_id,
            cust_bconn_id,
            ref_id=ref_id,
            roblox_user=order[2],
            robux_amount=order[3],
            sale_price=order[4],
            method=order_method,
            cust_profile=cust_profile,
        )

    safe_customer = html.escape(order[1])
    safe_ref = html.escape(ref_id)
    censored_roblox = html.escape(censor_roblox_name(order[2]))

    private_log = await build_friend_dispatch_text(
        ref_id, order[2], order[3], order[4], order[5], profit, paid_to, kpay_txn_id
    )
    private_log += f"\n✅ <b>Completed by {html.escape(triggered_by)} ({duration_str})</b>"

    try:
        admin_done_banner = await generate_order_receipt_image(
            ref_id, order[2], order[3], order[4], status="COMPLETED", method=order_method
        )
        admin_done_banner.seek(0)
        if ADMIN_USER_ID:
            await bot.send_photo(
                chat_id=ADMIN_USER_ID,
                photo=admin_done_banner,
                caption=private_log,
                parse_mode="HTML"
            )
    except Exception as e_adm:
        print(f"[ADMIN DONE BANNER ERR] {e_adm}")

    for group_target in [PRIVATE_GROUP_ID, FALLBACK_PRIVATE_GROUP_ID]:
        if not group_target:
            continue
        try:
            await bot.send_message(chat_id=group_target, text=private_log, parse_mode="HTML")
            break
        except Exception:
            continue

    if await is_feature_enabled('toggle_public_receipts'):
        header = "🔹 <b>PRE-ORDER ပို့ဆောင်ပြီးပါပြီ</b>" if is_preorder else "🔹 <b>ORDER ပြီးမြောက်ပါပြီ</b>"
        duration_line = "" if is_preorder else f"⏱️ ကြာချိန်: {duration_str}\n"
        roblox_line = "" if order[2] == "N/A" else f"🎮 Roblox Username: <code>{censored_roblox}</code>\n"

        public_receipt = (
            f"{header}\n"
            "───────────────────\n"
            f"👤 Customer: @{safe_customer}\n"
            f"📦 ပစ္စည်း: {order[3]:,} Robux\n"
            f"💳 ကျသင့်ငွေ: {order[4]:,} MMK\n"
            f"{roblox_line}"
            f"{duration_line}"
            "───────────────────\n"
            f"🆔 Ref: <code>{safe_ref}</code>"
        )
        try:
            await bot.send_message(
                chat_id=PUBLIC_RECEIPT_CHANNEL_ID,
                text=public_receipt,
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Buy Robux", url=ADMIN_DM_URL)]])
            )
        except Exception as e:
            print(f"[PUBLIC RECEIPT ERR] {e}")

    return True, f"✅ Done: <code>{safe_ref}</code> ({order[3]:,} R$)", order

async def hold_order_by_ref(
    bot,
    ref_id: str = None,
    customer_handle: str = None,
    target_chat_id: int = None,
    target_bconn_id: str = None,
    custom_note: str = ""
) -> tuple[bool, str]:
    await ensure_kpay_column()
    async with aiosqlite.connect(DB_PATH) as db:
        if ref_id:
            clean_ref = ref_id.strip()
            if not clean_ref.startswith("#"):
                clean_ref = f"#{clean_ref}"
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE ref_id = ? OR ref_id = ?",
                (clean_ref, ref_id.strip())
            )
            order = await cursor.fetchone()
        elif customer_handle:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE customer = ? AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1",
                (customer_handle,)
            )
            order = await cursor.fetchone()
        elif target_chat_id:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE customer_chat_id = ? AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1",
                (target_chat_id,)
            )
            order = await cursor.fetchone()
        else:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id "
                "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
            )
            order = await cursor.fetchone()

        if not order:
            return False, "❌ No pending order found to put on hold."

        o_ref, o_cust, o_rblx, o_rbx, o_sale, o_status, o_method, db_chat_id, db_bconn_id = order
        dest_chat_id = target_chat_id or db_chat_id
        dest_bconn_id = target_bconn_id or db_bconn_id

        await db.execute(
            "UPDATE orders SET status = 'ON_HOLD', settled = 1 WHERE ref_id = ?",
            (o_ref,)
        )
        await db.commit()

    banner_png = await generate_order_receipt_image(
        o_ref, o_rblx, o_rbx, o_sale, status="ON_HOLD", method=o_method
    )
    banner_png.seek(0)

    note_text = f"\n\n📝 <b>Note:</b> {html.escape(custom_note)}" if custom_note else ""
    hold_caption = (
        "⚠️ <b>Order On-Hold Notice</b>\n\n"
        f"• Order: <code>{o_ref}</code>\n"
        f"• Username: <code>{html.escape(o_rblx)}</code> ({o_rbx:,} R$)\n\n"
        "ငွေလွှဲလက်ခံရရှိထားပြီးဖြစ်သော်လည်း Roblox Account အချက်အလက် / Eligibility စစ်ဆေးရန်လိုအပ်နေသဖြင့် Order အား ခေတ္တ On-Hold ထားရှိပါသည်ခင်ဗျာ။\n\n"
        "အဆင်ပြေစေရန်အတွက် Admin ထံ ဆက်သွယ်ပေးပါရန် မေတ္တာရပ်ခံအပ်ပါသည် 🙏"
        f"{note_text}"
    )

    if dest_chat_id:
        try:
            send_kwargs = {
                "chat_id": dest_chat_id,
                "photo": banner_png,
                "caption": hold_caption,
                "parse_mode": "HTML",
            }
            if dest_bconn_id:
                send_kwargs["business_connection_id"] = dest_bconn_id
            await bot.send_photo(**send_kwargs)
            return True, f"⚠️ Order <code>{o_ref}</code> put ON HOLD and notice sent to @{html.escape(o_cust)}."
        except Exception as e:
            print(f"[HOLD DM SEND ERR] {e}")

    banner_png.seek(0)
    await bot.send_photo(
        chat_id=ADMIN_USER_ID,
        photo=banner_png,
        caption=f"{hold_caption}\n\n⚠️ <i>Customer DM was not linked. Please forward this card to them.</i>",
        parse_mode="HTML"
    )
    return True, f"⚠️ Order <code>{o_ref}</code> marked ON HOLD (card sent to your bot chat)."

async def complete_all_pending_orders(bot, triggered_by: str = "Admin") -> tuple[int, list[str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT ref_id FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC")
        rows = await cursor.fetchall()

    if not rows:
        return 0, []

    completed_refs = []
    for r in rows:
        ref_id = r[0]
        try:
            ok, _, _ = await complete_order_by_ref(bot, ref_id, triggered_by=triggered_by)
            if ok:
                completed_refs.append(ref_id)
        except Exception as e:
            print(f"[COMPLETE ALL ERR {ref_id}]: {e}")

    return len(completed_refs), completed_refs

async def render_pending_orders_view() -> tuple[str, InlineKeyboardMarkup | None]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ref_id, roblox_user, robux_amount, COALESCE(method, 'GROUP'), status, COALESCE(delivered_robux, 0) "
            "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC"
        )
        rows = await cursor.fetchall()

    if not rows:
        return "✨ <b>No pending orders.</b> All caught up!", None

    lines = [f"⏳ <b>Pending / Partial Orders ({len(rows)}):</b>\n"]
    buttons = []
    for r in rows:
        ref_id, r_user, r_amt, r_meth, r_stat, r_deliv = r[0], r[1], r[2], r[3], r[4], r[5]
        if r_stat == "PARTIAL":
            rem = max(0, r_amt - r_deliv)
            lines.append(f"• <code>{ref_id}</code> [{r_meth}]: <code>{html.escape(r_user)}</code> - <b>{r_deliv:,}/{r_amt:,} R$</b> ({rem:,} R$ left) <i>[PARTIAL]</i>")
            buttons.append([InlineKeyboardButton(f"✅ Finish {ref_id} (left {rem:,} R$)", callback_data=f"fulfill_pend_{ref_id}")])
        else:
            lines.append(f"• <code>{ref_id}</code> [{r_meth}]: <code>{html.escape(r_user)}</code> - {r_amt:,} R$")
            buttons.append([InlineKeyboardButton(f"✅ Done {ref_id} ({r_amt:,} R$)", callback_data=f"fulfill_pend_{ref_id}")])

    buttons.append([
        InlineKeyboardButton("⚡ Complete All", callback_data="fulfill_all_pending"),
        InlineKeyboardButton("🔄 Refresh", callback_data="pending_refresh")
    ])

    return "\n".join(lines), InlineKeyboardMarkup(buttons)

async def cmd_doneall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return

    who = "Sitt Nyein Aung" if update.effective_user.id == await get_friend_id() else "Acey"
    count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=who)
    if count == 0:
        await update.message.reply_text("✨ <b>No pending orders to complete.</b>", parse_mode="HTML")
    else:
        refs_preview = ", ".join(completed_refs[:5])
        more_str = "..." if count > 5 else ""
        await update.message.reply_text(
            f"⚡ <b>All {count} pending order(s) completed by {who}!</b>\n<code>{refs_preview}{more_str}</code>",
            parse_mode="HTML"
        )
        if update.effective_user.id == await get_friend_id() and ADMIN_USER_ID:
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"⚡ <b>Sitt Nyein Aung completed all {count} pending order(s)!</b>",
                    parse_mode="HTML"
                )
            except Exception:
                pass

# ==========================================
# ORDER / SALE COMMAND HANDLERS
# ==========================================
async def _create_pending_order(update: Update, context: ContextTypes.DEFAULT_TYPE, method: str, cmd_name: str):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    parsed = await parse_order_args_async(context.args, method)
    if not parsed:
        await update.message.reply_text(
            f"⚠️ <b>Format ({method}):</b>\n"
            f"• Single: <code>/{cmd_name} @tg_user 100 roblox_user [me|fr]</code>\n"
            f"• Custom Sale/Cost: <code>/{cmd_name} @tg_user roblox_user 100 6000 4600 [me|fr]</code>\n"
            f"• Multi-Acc: <code>/{cmd_name} @tg_user u1:200 u2:300 [me|fr]</code>",
            parse_mode="HTML"
        )
        return

    customer, roblox_user, robux_amount, sale_price, base_cost_price, paid_to = parsed
    if not roblox_user or roblox_user == "N/A":
        await update.message.reply_text(
            f"⚠️ <b>Roblox Username Required!</b>\n"
            f"Pending orders must include a username.\n"
            f"👉 <code>/{cmd_name} @{html.escape(customer)} {robux_amount} roblox_username</code>",
            parse_mode="HTML"
        )
        return

    cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    ref_id = f"#ORD-{today_str}-{random.randint(1000, 9999)}"
    start_time = datetime.datetime.now().isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, own_stock)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?)
        ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, method, paid_to, settled_val, own_stock_val))
        await db.commit()

    await dispatch_order_to_friend(
        context.bot, ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, method, paid_to
    )

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    own_note = "\n📦 <i>Own Stock Mode (Fulfilled by Acey — not sent to Partner)</i>" if own_stock_on else ""
    card_text = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, own_stock=own_stock_on)
    btn = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Done ({robux_amount:,} R$)", callback_data=f"fulfill_{ref_id}")]])
    await update.message.reply_text(f"{card_text}{own_note}", parse_mode="HTML", reply_markup=btn)

async def _create_silent_sale(update: Update, context: ContextTypes.DEFAULT_TYPE, method: str, cmd_name: str):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    parsed = await parse_order_args_async(context.args, method)
    if not parsed:
        await update.message.reply_text(
            f"⚠️ <b>Silent Sale Format ({method}):</b>\n"
            f"• Normal: <code>/{cmd_name} @tg_user 100 [roblox_user] [me|fr]</code>\n"
            f"• Custom Sale/Cost: <code>/{cmd_name} @tg_user roblox_user 100 6000 4500 [me|fr]</code>",
            parse_mode="HTML"
        )
        return

    customer, roblox_user, robux_amount, sale_price, base_cost_price, paid_to = parsed
    cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    ref_id = f"#SAL-{today_str}-{random.randint(1000, 9999)}"
    now_iso = datetime.datetime.now().isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, own_stock)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', ?, ?, ?, ?)
        ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, now_iso, now_iso, method, paid_to, settled_val, own_stock_val))
        await db.commit()

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    own_note = "\n📦 <i>Own Stock Mode</i>" if own_stock_on else ""
    card_text = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, own_stock=own_stock_on)
    await update.message.reply_text(f"✅ <b>Silent Sale Logged</b>\n\n{card_text}{own_note}", parse_mode="HTML")

async def cmd_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_pending_order(update, context, method="PLUS", cmd_name="order")

async def cmd_sale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_silent_sale(update, context, method="PLUS", cmd_name="sale")

async def cmd_gporder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_pending_order(update, context, method="GROUP", cmd_name="gporder")

async def cmd_gpsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_silent_sale(update, context, method="GROUP", cmd_name="gpsale")

async def cmd_batchsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    raw_lines = [line.strip() for line in update.message.text.splitlines() if line.strip()]
    if len(raw_lines) < 2:
        help_msg = (
            "📦 <b>Batch Silent Sale Logger</b>\n\n"
            "<code>/batchsale plus\n"
            "@user1 1000\n"
            "@user2 500 coolguy123 me</code>"
        )
        await update.message.reply_text(help_msg, parse_mode="HTML")
        return

    header_parts = raw_lines[0].split()
    method = "PLUS"
    if len(header_parts) > 1 and header_parts[1].lower() in ("group", "gp"):
        method = "GROUP"

    now_dt = datetime.datetime.now()

    records_to_insert = []
    failed_lines = []
    total_robux = 0
    total_sale = 0
    total_cost = 0
    total_profit = 0

    for idx, line in enumerate(raw_lines[1:], start=1):
        parts = line.split()
        if len(parts) < 2:
            failed_lines.append(f"Line {idx}: <code>{html.escape(line)}</code>")
            continue

        custom_date_str = None
        if len(parts) >= 3 and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[-1]):
            custom_date_str = parts.pop(-1)

        parsed = await parse_order_args_async(parts, method)
        if not parsed:
            failed_lines.append(f"Line {idx}: <code>{html.escape(line)}</code>")
            continue

        customer, roblox_user, robux_amount, sale_price, base_cost_price, paid_to = parsed
        cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)

        if custom_date_str:
            date_compact = custom_date_str.replace("-", "")
            ts_iso = f"{custom_date_str}T{now_dt.strftime('%H:%M:%S')}"
        else:
            date_compact = now_dt.strftime("%Y%m%d")
            ts_iso = now_dt.isoformat()

        ref_id = f"#SAL-{date_compact}-{random.randint(1000, 9999)}"
        records_to_insert.append(
            (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, ts_iso, ts_iso, 0, "COMPLETED", method, paid_to, settled_val, None, own_stock_val)
        )

        total_robux += robux_amount
        total_sale += sale_price
        total_cost += cost_price
        total_profit += profit

    if records_to_insert:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.executemany('''
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, own_stock)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', records_to_insert)
            await db.commit()

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    own_note = "\n📦 <i>Own Stock Mode</i>" if own_stock_on else ""
    summary = (
        f"✅ <b>Batch Logged ({len(records_to_insert)} sales | {method})</b>\n"
        f"• Robux: {total_robux:,} R$\n"
        f"• Collected: {total_sale:,} - {total_cost:,} = <b>+{total_profit:,} Ks</b>{own_note}"
    )
    if failed_lines:
        summary += "\n\n⚠️ Skipped:\n" + "\n".join(failed_lines)

    await update.message.reply_text(summary, parse_mode="HTML")

async def cmd_preorder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    parsed = await parse_order_args_async(context.args, "GROUP")
    if not parsed or parsed[1] == "N/A":
        await update.message.reply_text(
            "⚠️ <b>Pre-Order Format (Username Required):</b>\n"
            "<code>/preorder @tg_user 500 roblox_user [me|fr]</code>",
            parse_mode="HTML"
        )
        return

    customer, roblox_user, robux_amount, sale_price, cost_price, paid_to = parsed
    profit = sale_price - cost_price
    today_str = datetime.datetime.now().strftime("%Y%m%d")
    ref_id = f"#PRE-{today_str}-{random.randint(1000, 9999)}"
    start_time = datetime.datetime.now().isoformat()
    settled_val = 1

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'PREORDER', 'GROUP', ?, ?)
        ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, paid_to, settled_val))
        await db.commit()

    card_text = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to)
    await update.message.reply_text(f"📌 <b>Pre-Order Logged</b>\n\n{card_text}", parse_mode="HTML")

async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return

    who = "Sitt Nyein Aung" if update.effective_user.id == await get_friend_id() else "Acey"

    if context.args and context.args[0].lower() == "all":
        count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=who)
        if count == 0:
            await update.message.reply_text("✨ <b>No pending orders to complete.</b>", parse_mode="HTML")
        else:
            refs_prev = ", ".join(completed_refs[:5])
            more_str = "..." if count > 5 else ""
            await update.message.reply_text(
                f"⚡ <b>All {count} pending order(s) completed by {who}!</b>\n<code>{refs_prev}{more_str}</code>",
                parse_mode="HTML"
            )
            if update.effective_user.id == await get_friend_id() and ADMIN_USER_ID:
                try:
                    await context.bot.send_message(
                        chat_id=ADMIN_USER_ID,
                        text=f"⚡ <b>Sitt Nyein Aung completed all {count} pending order(s)!</b>",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
        return

    target_ref, partial_amount = parse_done_args(context.args or [])
    if not target_ref:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT ref_id FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC LIMIT 1")
            row = await cursor.fetchone()
            if row:
                target_ref = row[0]

    if not target_ref:
        await update.message.reply_text("❌ No active pending or partial orders found.", parse_mode="HTML")
        return

    ok, msg_out, order_row = await complete_order_by_ref(context.bot, target_ref, triggered_by=who, partial_amount=partial_amount)
    await update.message.reply_text(msg_out, parse_mode="HTML")
    if ok and update.effective_user.id == await get_friend_id() and ADMIN_USER_ID:
        try:
            usr_label = order_row[2] if order_row else "Order"
            amt_label = f"{order_row[3]:,} R$" if order_row else ""
            status_tag = "partially fulfilled" if (order_row and order_row[10] == 'PARTIAL') else "completed"
            await context.bot.send_message(
                chat_id=ADMIN_USER_ID,
                text=f"⚡ <b>Sitt Nyein Aung {status_tag} {html.escape(target_ref)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                parse_mode="HTML"
            )
        except Exception:
            pass

async def cmd_user_lookup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return

    text = (update.message.text or "").strip()
    parts = text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/user &lt;roblox_username&gt;</code>", parse_mode="HTML")
        return

    username = parts[1].strip().lstrip("@")
    wait_msg = await update.message.reply_text(f"🔍 Looking up <code>@{html.escape(username)}</code>...", parse_mode="HTML")

    profile = await fetch_roblox_profile(username)
    if not profile:
        await wait_msg.edit_text(f"❌ Roblox user <code>@{html.escape(username)}</code> not found.", parse_mode="HTML")
        return

    card_buf = await generate_user_card_image(profile)
    caption = (
        f"<b>{html.escape(profile['display_name'])}</b> (<code>@{html.escape(profile['name'])}</code>)\n"
        f"ID: <code>{profile['id']}</code> • Joined: <code>{html.escape(profile['joined_str'])}</code>\n"
        f"https://www.roblox.com/users/{profile['id']}/profile"
    )
    await update.message.reply_photo(photo=card_buf, caption=caption, parse_mode="HTML")
    try:
        await wait_msg.delete()
    except Exception:
        pass

async def cmd_hold(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    ref_arg = context.args[0] if context.args else None
    note_str = " ".join(context.args[1:]) if len(context.args) > 1 else ""
    ok, msg_out = await hold_order_by_ref(context.bot, ref_id=ref_arg, custom_note=note_str)
    await update.message.reply_text(msg_out, parse_mode="HTML")

async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    ref_id = None
    if context.args:
        ref_arg = context.args[0].strip()
        ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"
    else:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT ref_id FROM orders WHERE status = 'COMPLETED' ORDER BY end_time DESC LIMIT 1")
            row = await cursor.fetchone()
            if row:
                ref_id = row[0]

    if not ref_id:
        await update.message.reply_text("❌ No completed orders found to undo.", parse_mode="HTML")
        return

    revert_status = "PREORDER" if ref_id.startswith("#PRE") else "PENDING"

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            UPDATE orders 
            SET status = ?, end_time = NULL, duration_seconds = NULL, profit = NULL
            WHERE ref_id = ?
        ''', (revert_status, ref_id))
        await db.commit()

    await update.message.reply_text(f"↩️ Reverted <code>{html.escape(ref_id)}</code> to <b>{revert_status}</b>.", parse_mode="HTML")

async def cmd_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/check #REF-ID</code>", parse_mode="HTML")
        return

    ref_arg = context.args[0].strip()
    ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"

    await ensure_kpay_column()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, COALESCE(method, 'GROUP'), COALESCE(paid_to, 'ME'), COALESCE(settled, 1), kpay_txn_id FROM orders WHERE ref_id = ? OR ref_id = ?",
            (ref_id, ref_arg)
        )
        order = await cursor.fetchone()

    if not order:
        await update.message.reply_text("❌ Order not found.", parse_mode="HTML")
        return

    kpay_lbl = await get_kpay_label(order[12])
    settled_str = "Settled" if order[13] == 1 else "Unsettled"
    profit = order[6] if order[6] is not None else (order[4] - order[5])
    txn_line = f"\ntxn: <code>{html.escape(str(order[14]))}</code>" if order[14] else ""

    msg = (
        f"<code>{html.escape(order[2])}</code> - {order[3]:,} robux\n\n"
        f"kpay - {html.escape(kpay_lbl)} ({settled_str})\n"
        f"collected: {order[4]:,} - {order[5]:,} = {profit:,}\n"
        f"customer: @{html.escape(order[1])} | status: <b>{order[10]}</b>\n"
        f"ref: <code>{html.escape(order[0])}</code>{txn_line}"
    )
    await update.message.reply_text(msg, parse_mode="HTML")

async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/delete #REF-ID</code>", parse_mode="HTML")
        return

    ref_arg = context.args[0].strip()
    ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM orders WHERE ref_id = ? OR ref_id = ?", (ref_id, ref_arg))
        await db.commit()

    await update.message.reply_text(f"🗑️ Deleted <code>{html.escape(ref_id)}</code>.", parse_mode="HTML")

async def cmd_pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return
    text_view, markup_view = await render_pending_orders_view()
    await update.message.reply_text(text_view, parse_mode="HTML", reply_markup=markup_view)

async def cmd_preorders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT ref_id, customer, roblox_user, robux_amount, sale_price FROM orders WHERE status = 'PREORDER'")
        rows = await cursor.fetchall()

    if not rows:
        await update.message.reply_text("✨ No active pre-orders.", parse_mode="HTML")
        return

    msg = "📌 <b>Active Pre-Orders:</b>\n\n"
    for r in rows:
        msg += f"• <code>{r[0]}</code> - <code>{html.escape(r[2])}</code> ({r[3]:,} R$ | {r[4]:,} Ks)\n"
    await update.message.reply_text(msg, parse_mode="HTML")

# ==========================================
# IN-TELEGRAM PAGINATED TABLE & PARTNER LEDGER
# ==========================================
async def render_orders_table(target, filter_mode: str = "ALL", page: int = 1, is_edit: bool = False):
    page_size = 10
    where_clauses = []
    if filter_mode == "PENDING":
        where_clauses.append("status IN ('PENDING', 'PREORDER', 'PARTIAL')")
    elif filter_mode == "PLUS":
        where_clauses.append("COALESCE(method, 'GROUP') = 'PLUS'")
    elif filter_mode == "GROUP":
        where_clauses.append("COALESCE(method, 'GROUP') = 'GROUP'")
    elif filter_mode == "UNSETTLED":
        where_clauses.append("status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0")

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    async with aiosqlite.connect(DB_PATH) as db:
        count_cur = await db.execute(f"SELECT COUNT(*) FROM orders {where_sql}")
        total_rows = (await count_cur.fetchone())[0]
        total_pages = max(1, (total_rows + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        offset = (page - 1) * page_size

        cursor = await db.execute(f'''
            SELECT ref_id, COALESCE(method, 'GROUP'), customer, roblox_user, robux_amount, sale_price, COALESCE(profit, sale_price - cost_price), status, start_time, COALESCE(paid_to, 'ME'), COALESCE(settled, 1)
            FROM orders
            {where_sql}
            ORDER BY start_time DESC
            LIMIT ? OFFSET ?
        ''', (page_size, offset))
        rows = await cursor.fetchall()

    table_lines = [
        f"🗂️ <b>Orders [{filter_mode}]</b> ({page}/{total_pages} • {total_rows} total)",
        "<pre>Date  |M|R$   |Sale  |Prf   |K|Roblox</pre>"
    ]

    if not rows:
        table_lines.append("<i>No matching records found.</i>")
    else:
        mono_rows = []
        for r in rows:
            ref_id, mth, cust, rblx, rbx, sale, prf, st, st_time, paid_to, settled = r
            dt_short = st_time[5:10] if len(st_time) >= 10 else "N/A  "
            m_char = "P" if mth == "PLUS" else "G"
            if st != "COMPLETED":
                m_char = "⏳"
            col_tag = ("S" if paid_to == "FRIEND" else "M") + ("*" if settled == 0 else " ")
            rblx_short = (rblx[:9] + "…") if len(rblx) > 10 else rblx.ljust(10)
            mono_rows.append(f"{dt_short} |{m_char}|{rbx:<5}|{sale:<6}|{prf:<6}|{col_tag:<2}|{html.escape(rblx_short)}")
        table_lines.append("<pre>" + "\n".join(mono_rows) + "</pre>")

    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"ordtbl:{filter_mode}:{page-1}"))
    nav_row.append(InlineKeyboardButton(f"🔄 {page}/{total_pages}", callback_data=f"ordtbl:{filter_mode}:{page}"))
    if page < total_pages:
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"ordtbl:{filter_mode}:{page+1}"))

    filter_row_1 = [
        InlineKeyboardButton("📋 All" + (" ✅" if filter_mode == "ALL" else ""), callback_data="ordtbl:ALL:1"),
        InlineKeyboardButton("⚡ Plus" + (" ✅" if filter_mode == "PLUS" else ""), callback_data="ordtbl:PLUS:1"),
        InlineKeyboardButton("👥 Group" + (" ✅" if filter_mode == "GROUP" else ""), callback_data="ordtbl:GROUP:1"),
    ]
    filter_row_2 = [
        InlineKeyboardButton("⏳ Pending" + (" ✅" if filter_mode == "PENDING" else ""), callback_data="ordtbl:PENDING:1"),
        InlineKeyboardButton("🤝 Unsettled" + (" ✅" if filter_mode == "UNSETTLED" else ""), callback_data="ordtbl:UNSETTLED:1"),
    ]

    markup = InlineKeyboardMarkup([nav_row, filter_row_1, filter_row_2])
    text_out = "\n".join(table_lines)

    if is_edit:
        await target.edit_message_text(text_out, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text_out, parse_mode="HTML", reply_markup=markup)

async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_orders_table(update.message, filter_mode="ALL", page=1, is_edit=False)

async def render_partner_ledger(target, is_edit: bool = False, banner: str = ""):
    f_name = await get_config('friend_kpay_name', 'Sitt Nyein Aung')
    m_name = await get_config('my_kpay_name', 'Me')
    def_col = await get_config('default_payment_collector', 'FRIEND')
    active_kpay = f_name if def_col == "FRIEND" else m_name

    debt_on = await get_config('toggle_partner_ledger', '1') == '1'
    own_on = await get_config('toggle_own_stock', '0') == '1'
    t_own_stock = "🟢" if own_on else "🔴"

    offset_raw = await get_config('partner_balance_offset', '0')
    try:
        offset_val = int(round(float(offset_raw)))
    except ValueError:
        offset_val = 0

    async with aiosqlite.connect(DB_PATH) as db:
        cur_f = await db.execute('''
            SELECT COUNT(*), COALESCE(SUM(robux_amount), 0), COALESCE(SUM(sale_price), 0), COALESCE(SUM(cost_price), 0),
                   COALESCE(SUM(
                       CASE WHEN COALESCE(own_stock, 0) = 1 THEN sale_price
                            ELSE (sale_price - cost_price)
                       END
                   ), 0)
            FROM orders WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0 AND COALESCE(paid_to, 'ME') = 'FRIEND'
        ''')
        f_cnt, f_rbx, f_sale, f_cost, f_profit = await cur_f.fetchone()

        cur_m = await db.execute('''
            SELECT COUNT(*), COALESCE(SUM(robux_amount), 0), COALESCE(SUM(sale_price), 0),
                   COALESCE(SUM(
                       CASE WHEN COALESCE(own_stock, 0) = 1 THEN 0
                            ELSE cost_price
                       END
                   ), 0)
            FROM orders WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0 AND COALESCE(paid_to, 'ME') = 'ME'
        ''')
        m_cnt, m_rbx, m_sale, m_cost = await cur_m.fetchone()

    net_balance = offset_val + f_profit - m_cost

    if net_balance >= 0:
        verdict = f"<b>You ({html.escape(f_name)}) owe = {net_balance:,} MMK</b>"
    else:
        verdict = f"<b>I ({html.escape(m_name)}) owe = {abs(net_balance):,} MMK</b>"

    banner_line = f"<i>{html.escape(banner)}</i>\n\n" if banner else ""
    msg = (
        f"🤝 <b>Partner Debt Ledger</b>\n"
        f"{banner_line}"
        f"• Starting Base: <code>{offset_val:,} Ks</code>\n"
        f"• kpay - {html.escape(f_name)} ({f_cnt} orders): <code>+{f_profit:,} Ks</code>\n"
        f"• kpay - {html.escape(m_name)} ({m_cnt} orders): <code>-{m_cost:,} Ks</code>\n\n"
        f"debt: {verdict}\n"
        f"<i>Debt Tracking: {'ON 🟢' if debt_on else 'OFF 🔴'} | Own Stock: {'ON 🟢' if own_on else 'OFF 🔴'}</i>\n"
        f"<i>Active KPay: kpay - {html.escape(active_kpay)}</i>"
    )

    buttons = [
        [
            InlineKeyboardButton("✏️ Edit Debt Base", callback_data="cfg_prompt:DEBT"),
            InlineKeyboardButton("✅ Settle to 0", callback_data="partner_settle_confirm")
        ],
        [
            InlineKeyboardButton(f"📦 Own Stock: {t_own_stock}", callback_data="partner_toggle_own_stock"),
            InlineKeyboardButton("🗂️ Unsettled Orders", callback_data="ordtbl:UNSETTLED:1")
        ],
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="partner_refresh")
        ]
    ]
    if is_edit:
        await target.edit_message_text(msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))
    else:
        await target.reply_text(msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))

async def cmd_partner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_partner_ledger(update.message, is_edit=False)

async def cmd_setdebt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        cur_d = await get_config('partner_balance_offset', '0')
        await update.message.reply_text(f"⚠️ <b>Usage:</b> <code>/setdebt 63.4k</code> (Current: <code>{cur_d}</code>)", parse_mode="HTML")
        return

    raw = context.args[0].lower().replace(",", "").strip()
    multiplier = 1000 if raw.endswith("k") else 1
    if raw.endswith("k"):
        raw = raw[:-1]

    try:
        int_val = int(round(float(raw) * multiplier))
    except ValueError:
        await update.message.reply_text("❌ Enter a valid number (e.g. <code>/setdebt 63.4k</code>).", parse_mode="HTML")
        return

    await set_config('partner_balance_offset', str(int_val))
    await update.message.reply_text(f"✅ Debt base set to: <code>{int_val:,} MMK</code>", parse_mode="HTML")

async def cmd_settle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("UPDATE orders SET settled = 1 WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0")
        count = cursor.rowcount
        await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_offset', '0')")
        await db.commit()
    await update.message.reply_text(f"✅ Settled {count} orders & reset debt to 0 MMK.", parse_mode="HTML")

def build_stats_keyboard(active_period: str = "TODAY") -> InlineKeyboardMarkup:
    """Inline period switcher buttons attached below the visual stats card."""
    def _lbl(key: str, text: str) -> str:
        return f"• {text} •" if active_period == key else text

    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(_lbl("TODAY", "Today"), callback_data="stats_view:TODAY"),
            InlineKeyboardButton(_lbl("YESTERDAY", "Yesterday"), callback_data="stats_view:YESTERDAY"),
        ],
        [
            InlineKeyboardButton(_lbl("WEEK", "Past 7 Days"), callback_data="stats_view:WEEK"),
            InlineKeyboardButton(_lbl("ALL", "All-Time"), callback_data="stats_view:ALL"),
        ],
    ])


async def fetch_period_stats_data(period: str = "TODAY") -> dict:
    """Aggregates completed/pending order metrics from SQLite for TODAY, YESTERDAY, WEEK, or ALL."""
    now_dt = datetime.datetime.now()
    p_key = period.upper().strip()

    if p_key == "YESTERDAY":
        target_dt = now_dt - datetime.timedelta(days=1)
        day_prefix = target_dt.strftime("%Y-%m-%d")
        period_title = "YESTERDAY'S SUMMARY"
        date_label = target_dt.strftime("%b %d, %Y")
        where_date = "start_time LIKE ?"
        params = (f"{day_prefix}%",)
    elif p_key == "WEEK":
        start_dt = now_dt - datetime.timedelta(days=6)
        start_prefix = start_dt.strftime("%Y-%m-%d")
        period_title = "PAST 7 DAYS SUMMARY"
        date_label = f"{start_dt.strftime('%b %d')} - {now_dt.strftime('%b %d, %Y')}"
        where_date = "substr(start_time, 1, 10) >= ?"
        params = (start_prefix,)
    elif p_key == "ALL":
        period_title = "ALL-TIME SUMMARY"
        date_label = f"THROUGH {now_dt.strftime('%b %d, %Y')}"
        where_date = "1=1"
        params = ()
    else:
        day_prefix = now_dt.strftime("%Y-%m-%d")
        period_title = "DAILY SUMMARY"
        date_label = now_dt.strftime("%b %d, %Y")
        where_date = "start_time LIKE ?"
        params = (f"{day_prefix}%",)

    async with aiosqlite.connect(DB_PATH) as db:
        cur_comp = await db.execute(
            f"""
            SELECT
                COUNT(*),
                COALESCE(SUM(robux_amount), 0),
                COALESCE(SUM(sale_price), 0),
                COALESCE(SUM(COALESCE(profit, sale_price - cost_price)), 0)
            FROM orders
            WHERE status = 'COMPLETED' AND {where_date}
            """,
            params,
        )
        comp_cnt, rbx_sold, gross_rev, net_profit = await cur_comp.fetchone()

        cur_pend = await db.execute(
            f"SELECT COUNT(*) FROM orders WHERE status IN ('PENDING', 'PARTIAL') AND {where_date}",
            params,
        )
        pend_cnt = (await cur_pend.fetchone())[0]

        cur_split = await db.execute(
            f"""
            SELECT COALESCE(method, 'GROUP'), COALESCE(SUM(robux_amount), 0)
            FROM orders
            WHERE status = 'COMPLETED' AND {where_date}
            GROUP BY COALESCE(method, 'GROUP')
            """,
            params,
        )
        split_rows = await cur_split.fetchall()

    split_map = {r[0]: r[1] for r in split_rows}
    return {
        "period_key": p_key,
        "period_title": period_title,
        "date_label": date_label,
        "completed_count": comp_cnt or 0,
        "pending_count": pend_cnt or 0,
        "robux_sold": rbx_sold or 0,
        "gross_revenue": gross_rev or 0,
        "net_profit": net_profit or 0,
        "group_robux": split_map.get("GROUP", 0) or 0,
        "plus_robux": split_map.get("PLUS", 0) or 0,
        "refreshed_at": now_dt.strftime("%I:%M %p").lstrip("0"),
    }

def build_command_directory_text() -> str:
    """Clean categorized reference of all active AShop bot commands."""
    return (
        "📖 <b>AShop Bot Command Directory</b>\n\n"
        "<b>1. Reports &amp; Lookup:</b>\n"
        "• <code>/today</code> (or <code>.today</code>) — Visual performance dashboard (Today / Yesterday / 7D / All-Time)\n"
        "• <code>/user &lt;username&gt;</code> (or <code>.user</code>) — Roblox player profile &amp; full-body card\n"
        "• <code>/cust &lt;user|id|roblox&gt;</code> (or <code>.cust</code>) — Customer purchase history &amp; loyalty profile\n"
        "• <code>/orders</code> | <code>/pending</code> | <code>/preorders</code> — Browse &amp; filter order tables\n"
        "• <code>/check #REF</code> — Inspect full order &amp; KPay receipt details\n\n"
        "<b>2. Logging Orders (Business DM <code>.cmd</code> or Bot Chat <code>/cmd</code>):</b>\n"
        "• <code>.p200</code> / <code>.g500</code> / <code>/calc 500</code> — Instant price calculator\n"
        "• <code>.p 100 user [paid] [cost] [me|fr]</code> — Pending Plus order\n"
        "• <code>.g 100 user [paid] [cost] [me|fr]</code> — Pending Group order\n"
        "• <code>.p u1:200 u2:300</code> — Multi-account order\n"
        "• <code>.ps 100 user</code> / <code>.gs 100 user</code> — Silent completed sale\n"
        "• <code>/batchsale</code> — Multi-line bulk sale logger\n"
        "• <code>/preorder @tg 500 user</code> — Log Group pre-order\n\n"
        "<b>3. Order Status &amp; Receipts:</b>\n"
        "• <code>.done [#REF] [amount]</code> / <code>/doneall</code> — Complete order (full or partial R$) &amp; send banner\n"
        "• <code>.hold [#REF] [note]</code> — Put order on-hold &amp; send warning banner\n"
        "• <code>.receipt [#REF]</code> — Send/preview receipt card (e.g. <code>.receipt p 500 user done</code>)\n"
        "• <code>.undo [#REF]</code> | <code>.delete #REF</code> — Revert or delete order\n\n"
        "<b>4. Partner Debt &amp; Stock Modes:</b>\n"
        "• <code>/partner</code> (or <code>/debt</code>) — Partner debt ledger &amp; settle controls\n"
        "• <code>/ownstock</code> (or <code>.ownstock</code>) — Toggle Own Stock mode (full KPay debt, no order dispatch)\n"
        "• <code>.kpay</code> — Switch active KPay collector (Friend / Me)\n"
        "• <code>/setdebt 63.4k</code> | <code>/settle</code> — Adjust debt base or settle balance to 0\n\n"
        "<b>5. Rates, Settings &amp; Tools:</b>\n"
        "• <code>/settings</code> — Admin Control Center (toggles, rates, templates)\n"
        "• <code>/setvouchpost</code> — Reply to review post in discussion group to link auto-vouches\n"
        "• <code>/setrate 57 55 53</code> | <code>/setplus 53 46</code> | <code>/setgp 44 35</code>\n"
        "• <code>.scan</code> — OCR scan KPay receipt &amp; check duplicate Txn ID\n"
        "• <code>.menu</code> | <code>.guide</code> — Send self-service menu or Plus guide in DM\n"
        "• <code>/post</code> | <code>/buttons</code> | <code>/emoji</code> | <code>/export</code> | <code>/backup</code>"
    )

async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return
    await update.message.reply_text(build_command_directory_text(), parse_mode="HTML")

async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    stats_data = await fetch_period_stats_data("TODAY")
    card_buf = await generate_stats_card_image(stats_data)
    markup = build_stats_keyboard("TODAY")
    await update.message.reply_photo(photo=card_buf, reply_markup=markup)

async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute('''
            SELECT ref_id, COALESCE(method, 'GROUP'), customer, roblox_user, robux_amount, sale_price, cost_price, profit, COALESCE(paid_to, 'ME'), COALESCE(settled, 1), duration_seconds, start_time 
            FROM orders WHERE status = 'COMPLETED' ORDER BY start_time ASC
        ''')
        rows = await cursor.fetchall()

    if not rows:
        await update.message.reply_text("✨ No completed records found.", parse_mode="HTML")
        return

    tsv_data = "Ref\tMethod\tCustomer\tRoblox\tRobux\tSale_MMK\tCost_MMK\tProfit_MMK\tCollected_By\tSettled\tSeconds\tDate\n"
    for r in rows:
        date_str = r[11].split("T")[0] if "T" in r[11] else r[11][:10]
        sec_val = r[10] if r[10] is not None else ""
        tsv_data += f"{r[0]}\t{r[1]}\t{r[2]}\t{r[3]}\t{r[4]}\t{r[5]}\t{r[6]}\t{r[7]}\t{r[8]}\t{r[9]}\t{sec_val}\t{date_str}\n"

    file_bytes = io.BytesIO(tsv_data.encode("utf-8"))
    file_bytes.name = f"ashop_sales_{datetime.date.today().strftime('%Y%m%d')}.tsv"

    await update.message.reply_document(
        document=file_bytes,
        caption="📋 <b>Sales Export (.tsv)</b>",
        parse_mode="HTML"
    )

async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    if not os.path.exists(DB_PATH):
        await update.message.reply_text("❌ Database file not found.")
        return

    now_str = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    with open(DB_PATH, "rb") as f:
        await update.message.reply_document(
            document=f,
            filename=f"ashop_backup_{now_str}.db",
            caption="📦 <b>Database Backup (.db)</b>",
            parse_mode="HTML"
        )

# ==========================================
# BUTTON-DRIVEN ADMIN SETTINGS CONTROL CENTER
# ==========================================
async def render_admin_settings(target, is_edit=False):
    t_maint = "🟢" if await get_config('toggle_maintenance', '0') == '1' else "🔴"
    t_receipt = "🟢" if await get_config('toggle_public_receipts', '1') == '1' else "🔴"

    t_tiered = "🟢" if await get_config('toggle_plus_tiered', '1') == '1' else "🔴"
    t_ledger = "🟢" if await get_config('toggle_partner_ledger', '1') == '1' else "🔴"
    t_own_stock = "🟢" if await get_config('toggle_own_stock', '0') == '1' else "🔴"
    t_dispatch = "🟢" if await get_config('toggle_auto_dispatch_friend', '1') == '1' else "🔴"
    t_gp_dispatch = "🟢" if await get_config('toggle_auto_dispatch_gp_friend', '0') == '1' else "🔴"
    t_dm_rec = "🟢" if await get_config('toggle_dm_order_receipt', '1') == '1' else "🔴"
    t_dm_done = "🟢" if await get_config('toggle_dm_done_message', '1') == '1' else "🔴"
    t_vouch = "🟢" if await get_config('toggle_auto_vouch', '1') == '1' else "🔴"

    def_col = await get_config('default_payment_collector', 'FRIEND')
    kpay_label = await get_kpay_label(def_col)
    curr_debt = await get_current_partner_debt()

    t1 = await get_config('tier1_rate', '57')
    t2 = await get_config('tier2_rate', '55')
    t3 = await get_config('tier3_rate', '53')
    plus_buy = await get_config('plus_buy_rate', '46')
    gp_sell = await get_config('gp_sell_rate', '44')
    gp_buy = await get_config('gp_buy_rate', '35')

    msg = (
        "⚙️ <b>AShop Control Center</b>\n\n"
        f"• <b>Active KPay:</b> <code>kpay - {html.escape(kpay_label)}</code>\n"
        f"• <b>Current Debt:</b> <code>{curr_debt:,} MMK</code>\n"
        f"• <b>Debt Tracking:</b> {'ON 🟢' if t_ledger == '🟢' else 'OFF 🔴'} | <b>Own Stock:</b> {'ON 🟢' if t_own_stock == '🟢' else 'OFF 🔴'}\n"
        f"• <b>Plus Tiers (100/300/500+):</b> {t1} / {t2} / {t3} Ks (Cost: {plus_buy} Ks)\n"
        f"• <b>Group (Sell/Buy):</b> {gp_sell} / {gp_buy} Ks"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"💳 kpay - {kpay_label}", callback_data="switch_collector_default"),
            InlineKeyboardButton(f"🤝 Debt Track: {t_ledger}", callback_data="tgl_toggle_partner_ledger")
        ],
        [
            InlineKeyboardButton(f"📦 Own Stock: {t_own_stock}", callback_data="tgl_toggle_own_stock"),
            InlineKeyboardButton(f"🛠️ Maintenance: {t_maint}", callback_data="tgl_toggle_maintenance")
        ],
        [
            InlineKeyboardButton(f"📨 Send Plus Friend: {t_dispatch}", callback_data="tgl_toggle_auto_dispatch_friend"),
            InlineKeyboardButton(f"📨 Send GP Friend: {t_gp_dispatch}", callback_data="tgl_toggle_auto_dispatch_gp_friend")
        ],
        [
            InlineKeyboardButton(f"⚡ Tiered: {t_tiered}", callback_data="tgl_toggle_plus_tiered"),
            InlineKeyboardButton(f"📢 Vouch Ch: {t_receipt}", callback_data="tgl_toggle_public_receipts")
        ],
        [
            InlineKeyboardButton(f"🧾 DM Receipt: {t_dm_rec}", callback_data="tgl_toggle_dm_order_receipt"),
            InlineKeyboardButton(f"⭐ DM Done Msg: {t_dm_done}", callback_data="tgl_toggle_dm_done_message")
        ],
        [
            InlineKeyboardButton(f"🌟 Auto Vouch (7d): {t_vouch}", callback_data="tgl_toggle_auto_vouch"),
            InlineKeyboardButton("✏️ Debt Base", callback_data="cfg_prompt:DEBT")
        ],
        [
            InlineKeyboardButton("✏️ KPay Names", callback_data="cfg_prompt:KPAY_NAMES"),
            InlineKeyboardButton("✏️ Plus Tiers", callback_data="cfg_prompt:PLUS_TIERS")
        ],
        [
            InlineKeyboardButton("✏️ Plus Cost", callback_data="cfg_prompt:PLUS_COST"),
            InlineKeyboardButton("✏️ Group Rates", callback_data="cfg_prompt:GP_RATES")
        ],
        [
            InlineKeyboardButton("✏️ Done Review Msg", callback_data="cfg_prompt:DONE_TEXT"),
            InlineKeyboardButton("✏️ Plus Guide", callback_data="cfg_prompt:PLUS_GUIDE")
        ]
    ])

    if is_edit:
        await target.edit_message_text(msg, parse_mode="HTML", reply_markup=keyboard)
    else:
        await target.reply_text(msg, parse_mode="HTML", reply_markup=keyboard)

async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_admin_settings(update.message)

async def cmd_setplusguide(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    raw_html = update.message.text_html or update.message.text
    body = raw_html.partition(' ')[2].strip()
    if not body:
        user_states[update.effective_user.id] = {"state": "WAITING_SET_PLUS_GUIDE"}
        await update.message.reply_text("✏️ Send the new <b>Plus Transfer Guide</b> text below:", parse_mode="HTML")
        return
    await set_config('plus_guide_text', body)
    await update.message.reply_text("✅ Plus Transfer Guide updated!", parse_mode="HTML")

async def cmd_setdonetext(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    raw_html = update.message.text_html or update.message.text
    body = raw_html.partition(' ')[2].strip()
    if not body:
        user_states[update.effective_user.id] = {"state": "WAITING_SET_DONE_TEXT"}
        await update.message.reply_text("✏️ Send the new <b>Order Completed & Review</b> message below:", parse_mode="HTML")
        return
    await set_config('order_done_text', body)
    await update.message.reply_text("✅ Order Completed Review message updated!", parse_mode="HTML")

async def cmd_rates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_admin_settings(update.message)

async def cmd_setplus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setplus 53 46</code>", parse_mode="HTML")
        return
    await set_config('plus_sell_rate', str(context.args[0]))
    await set_config('plus_buy_rate', str(context.args[1]))
    await set_config('tier3_rate', str(context.args[0]))
    await update.message.reply_text(f"✅ Plus Base: {context.args[0]} Ks | Buy Cost: {context.args[1]} Ks", parse_mode="HTML")

async def cmd_setgp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setgp 44 35</code>", parse_mode="HTML")
        return
    await set_config('gp_sell_rate', str(context.args[0]))
    await set_config('gp_buy_rate', str(context.args[1]))
    await update.message.reply_text(f"✅ Group Sell: {context.args[0]} Ks | Buy Cost: {context.args[1]} Ks", parse_mode="HTML")

async def cmd_setrate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if len(context.args) < 3:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setrate 57 55 53</code>", parse_mode="HTML")
        return
    await set_config('tier1_rate', str(context.args[0]))
    await set_config('tier2_rate', str(context.args[1]))
    await set_config('tier3_rate', str(context.args[2]))
    await update.message.reply_text(f"✅ Plus Tiers: {context.args[0]} / {context.args[1]} / {context.args[2]} Ks", parse_mode="HTML")

async def cmd_setfriend(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args or not context.args[0].isdigit():
        f_id = await get_friend_id()
        await update.message.reply_text(f"⚠️ <b>Usage:</b> <code>/setfriend &lt;tg_id&gt;</code> (Current: <code>{f_id}</code>)", parse_mode="HTML")
        return
    await set_config('friend_tg_id', context.args[0])
    await update.message.reply_text(f"✅ Partner ID updated to: <code>{context.args[0]}</code>", parse_mode="HTML")