import asyncio
import datetime
import html
import json
import os
import random
import re
import time
import aiosqlite
import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from config_db import (
    ADMIN_USER_ID,
    DB_PATH,
    DEFAULT_ORDER_RECEIVED_NOTE,
    DEFAULT_PLUS_GUIDE,
    MMT_TZ,
    calculate_robux_price,
    get_config,
    get_ops_chat_id,
    get_order_chat_id,
    get_shop_name,
    is_admin,
    is_feature_enabled,
    notify_ops_error,
    render_custom_emojis,
    set_config,
    user_states,
)
from receipt_gen import (
    fetch_roblox_profile,
    generate_order_receipt_image,
)
from kpay_ocr import (
    check_duplicate_txn_id,
    estimate_robux_from_mmk,
    scan_kpay_receipt_bytes_async,
)

GEMINI_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
]

DEFAULT_AI_PAYMENT_TEXT = (
    "💳 <b>AShop KPay Payment Info</b>\n\n"
    "• <b>KPay:</b> <code>09-xxxxxxxxx</code> (Name)\n"
    "• <b>Wave:</b> <code>09-xxxxxxxxx</code> (Name)\n\n"
    "ငွေလွှဲပြီးပါက ပြေစာ (Screenshot) နှင့် Robux ထည့်လိုသော <b>Roblox Username</b> ပို့ပေးပါနော် 🙏"
)

DEFAULT_AI_MSG_GREETING = (
    "မင်္ဂလာပါဗျ 👋 AShop Robux မှ ကြိုဆိုပါတယ်။ ဝယ်ယူလိုသော Robux ပမာဏ (သို့) သိလိုသည်များကို ရေးထားနိုင်ပါတယ်ဗျ။"
)

DEFAULT_AI_MSG_NEEDS_HUMAN = (
    "Admin ခဏနေ လာဖြေပေးပါမယ်ဗျ 🙏"
)

DEFAULT_AI_MSG_PRICELIST_NOTE = (
    "💡 စိတ်ကြိုက် Robux ပမာဏ (100+ R$) လည်း ဝယ်ယူနိုင်ပါတယ်ဗျ။"
)

DEFAULT_AI_MSG_STATUS_PENDING = (
    "⏳ <b>Order လုပ်ဆောင်နေပါတယ်ဗျ ({ref_id})</b>\n\n"
    "• Username: <code>{roblox_user}</code> ({robux_amount:,} R$)\n"
    "လက်ရှိ Queue ထဲတွင်ရှိနေပြီး ပြီးစီးသည်နှင့် ချက်ချင်းအကြောင်းကြားပေးပါမယ်ဗျ 🙏"
)

DEFAULT_AI_MSG_STATUS_PARTIAL = (
    "⏳ <b>Order အခြေအနေ ({ref_id})</b>\n\n"
    "• Username: <code>{roblox_user}</code>\n"
    "• ပို့ပြီး: <b>{delivered:,} / {total:,} R$</b> (ကျန်ရှိ: <b>{rem:,} R$</b>)\n"
    "ကျန်ရှိသော Robux ကို Limit ပြည့်သည်နှင့် ဆက်လက်ထည့်ပေးပါမည်ဗျ 🙏"
)

DEFAULT_AI_MSG_STATUS_NONE = (
    "လက်ရှိ Pending Order မရှိသေးပါဘူးဗျ။ ဝယ်ယူလိုပါက Roblox Username နဲ့ Robux ပမာဏ ပို့ထားနိုင်ပါတယ်နော် 🙏"
)

DEBOUNCE_WAIT_SEC = 4.0

# Runtime state buffers
_debounce_buffers: dict[int, list[str]] = {}
_debounce_tasks: dict[int, asyncio.Task] = {}
_admin_last_active: dict[int, float] = {}

# Staged Orders memory
pending_staged_orders: dict[str, dict] = {}
_staged_customer_sessions: dict[int, dict] = {}
_staged_username_wait_tasks: dict[int, asyncio.Task] = {}

ROUTER_SYSTEM_PROMPT = """You are a frontline customer service intent classifier for AShop, a Myanmar Roblox Robux store on Telegram.
Analyze the customer's message(s) in Burmese, English, or Burmese-English (Tinglish).
Return ONLY a valid JSON object with EXACTLY these keys:
{
  "intent": "...",
  "amount": 0,
  "method": "PLUS",
  "roblox_user": ""
}

Allowed values for "intent":
- "PRICELIST": Asking for prices, rates, or pricelist in general ("ဈေးနှုန်း", "rate", "pricelist", "ဘယ်လောက်လဲ" without specific robux amount).
- "QUOTE": Asking the price for a specific Robux amount ("500 rbx ဘယ်လောက်လဲ", "200 rbx", "1000 gp").
- "GUIDE": Asking how buying / Plus / Group payout works ("ဘယ်လိုဝယ်ရလဲ", "plus ဆိုတာဘာလဲ", "guide", "how to buy").
- "PAYMENT_INFO": Asking for payment number / KPay / Wave / bank account or saying they want to pay/buy now ("kpay ပို့", "acc ပို့", "ငွေလွှဲမယ်", "ဝယ်မယ်", "kpay").
- "ORDER_STATUS": Asking about an existing order status ("ပြီးပြီလား", "ရပြီလား", "done?", "status", "ကြာဦးမလား").
- "ORDER_DETAILS": Customer providing their Roblox username and/or amount to order (e.g. "roblox name: coolguy_99", "user: acey99, 500 rbx", "Username က ... ပါ").
- "GREETING": Pure greeting only ("hi", "hello", "mingalarbar", "မင်္ဂလာပါ", "bro", "ဗျို့").
- "IGNORE": Pure acknowledgments, thanks, laughter, ok, or casual chatter ("ok", "okay", "k", "thanks", "ty", "tysm", "ကျေးဇူး", "ဟုတ်", "ဟုတ်ကဲ့", "haha", "555", single emojis).
- "NEEDS_HUMAN": Complaints, missing Robux, account problems, negotiation, or anything complex requiring Admin.

Field rules:
- "amount": integer Robux number if mentioned, else 0.
- "method": "GROUP" if user explicitly specifies group/gp/15 days/၁၅ရက်, else "PLUS".
- "roblox_user": Roblox username string if provided in the text (3-20 chars alphanumeric/underscores), else "".
"""


def record_admin_dm_activity(chat_id: int):
    """Tracks Admin DM activity for record-keeping and cancels ongoing debounces."""
    if not chat_id:
        return
    cid = int(chat_id)
    _admin_last_active[cid] = time.time()
    t = _debounce_tasks.pop(cid, None)
    if t and not t.done():
        t.cancel()
    _debounce_buffers.pop(cid, None)


def reset_ai_session(chat_id: int | None = None):
    """Resets memory buffers & sessions for a single chat or all chats."""
    if chat_id is not None:
        cid = int(chat_id)
        _debounce_buffers.pop(cid, None)
        _staged_customer_sessions.pop(cid, None)
        t = _staged_username_wait_tasks.pop(cid, None)
        if t and not t.done():
            t.cancel()
    else:
        _debounce_buffers.clear()
        _staged_customer_sessions.clear()
        for t in _staged_username_wait_tasks.values():
            if t and not t.done():
                t.cancel()
        _staged_username_wait_tasks.clear()


async def _get_gemini_key() -> str:
    db_key = (await get_config("gemini_api_key", "")).strip()
    if db_key:
        return db_key
    return os.getenv("GEMINI_API_KEY", "").strip()


def validate_and_clean_username(raw: str) -> str | None:
    """Validates and cleans candidate Roblox usernames."""
    if not raw:
        return None
    t = raw.strip()
    for suf in ("ပါဗျ", "ပါခင်ဗျ", "ပါနော်", "ပါ", "ဗျ", "ခင်ဗျ", "နော်"):
        if t.endswith(suf):
            t = t[:-len(suf)].strip()

    m_pref = re.search(r"(?:username|user|rblx|roblox\s*name|acc)\s*[:=\-]?\s*([a-zA-Z0-9_]{3,20})", t, re.IGNORECASE)
    if m_pref:
        candidate = m_pref.group(1).strip()
    else:
        candidate = t.strip().lstrip("@")

    if re.match(r"^[a-zA-Z0-9_]{3,20}$", candidate):
        if not (candidate.startswith("_") or candidate.endswith("_")):
            reserved = {
                "roblox", "kpay", "admin", "hello", "plus", "group", "thanks",
                "thank", "order", "price", "guide", "status", "waves", "wavepay",
                "wave", "burmese", "yangon", "ok", "okay", "done", "cancel", "pending"
            }
            if candidate.lower() not in reserved:
                return candidate
    return None


def _fast_keyword_classify(text: str) -> dict | None:
    """Fast zero-latency keyword matcher for standard queries."""
    t = text.strip().lower()
    if not t or len(t) > 200:
        return None

    # 1. Pure IGNORE
    ignore_patterns = [
        r"^(?:ok+|k+|okk+|okay|ty|thx|thanks|thank\s*you|tysm|tyvm)$",
        r"^(?:ကျေးဇူး|ကျေးဇူးပါ|ကျေးဇူးတင်ပါတယ်|ကျေးဇူးတင်ပါတယ်ခင်ဗျ|ကျေးဇူးတင်ပါတယ်ဗျ)$",
        r"^(?:ဟုတ်|ဟုတ်ကဲ့|ဟုတ်ကဲ့ပါ|ဟုတ်ကဲ့ခင်ဗျ|ဟုတ်ဗျ|ဟုတ်ပါ့)$",
        r"^(?:ha+h*a*|555+|lol+|xd+)$",
        r"^[\U00010000-\U0010ffff\u2600-\u26ff\u2700-\u27bf\s]+$",
    ]
    for pat in ignore_patterns:
        if re.match(pat, t):
            return {"intent": "IGNORE", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "keyword"}

    # 2. Pure greeting
    if re.fullmatch(r"(hi+|hello+|hey+|bro+|mingalarbar|မင်္ဂလာပါ|ဗျို့|အကို|ညီလေး)[!?.~ ]*", t):
        return {"intent": "GREETING", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "keyword"}

    # 3. Order status
    if any(w in t for w in ("ပြီးပြီလား", "ရပြီလား", "done yet", "done?", "r p lr", "p p lr", "ကြာဦးမလား", "order status")):
        return {"intent": "ORDER_STATUS", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "keyword"}

    # 4. Payment info
    if any(w in t for w in ("kpay ပို့", "kpay acc", "kpay no", "wave no", "ငွေလွှဲမယ်", "ဘယ်ကိုလွှဲ", "acc ပေး", "kpay ပေး", "wave ပေး")):
        return {"intent": "PAYMENT_INFO", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "keyword"}

    # 5. Guide
    if any(w in t for w in ("plus guide", "ဘယ်လိုဝယ်", "how to buy", "plus ဆိုတာဘာလဲ", "group ဆိုတာဘာလဲ")):
        return {"intent": "GUIDE", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "keyword"}

    # 6. Pricelist
    if any(w in t for w in ("pricelist", "price list", "ဈေးနှုန်း", "ဈေးစာရင်း")) and not re.search(r"\b\d{2,5}\s*(?:r\$|rbx|robux)\b", t):
        return {"intent": "PRICELIST", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "keyword"}

    # 7. Quote with specific robux number
    m_q = re.search(r"\b(\d{2,5})\s*(?:r\$|rbx|robux)\b", t)
    if m_q and any(w in t for w in ("ဘယ်လောက်", "blout", "price", "rate", "ks", "mmk", "?", "လဲ", "gp", "group", "plus")):
        amt = int(m_q.group(1))
        if amt >= 50:
            meth = "GROUP" if any(g in t for g in ("gp", "group", "၁၅")) else "PLUS"
            return {"intent": "QUOTE", "amount": amt, "method": meth, "roblox_user": "", "source": "keyword"}

    # 8. Order details with explicit username prefix
    m_u = re.search(r"(?:username|user|rblx|roblox\s*name)\s*[:=\-]?\s*([a-zA-Z0-9_]{3,20})", t, re.IGNORECASE)
    if m_u:
        cand = validate_and_clean_username(m_u.group(1))
        if cand:
            amt = int(m_q.group(1)) if m_q else 0
            meth = "GROUP" if any(g in t for g in ("gp", "group", "၁၅")) else "PLUS"
            return {"intent": "ORDER_DETAILS", "amount": amt, "method": meth, "roblox_user": cand, "source": "keyword"}

    return None


async def classify_customer_intent(combined_text: str) -> dict:
    """Classifies customer message using fast keywords first, then Gemini REST API."""
    kw = _fast_keyword_classify(combined_text)
    if kw:
        return kw

    api_key = await _get_gemini_key()
    if not api_key:
        return {"intent": "NEEDS_HUMAN", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "no_api_key"}

    payload = {
        "systemInstruction": {"parts": [{"text": ROUTER_SYSTEM_PROMPT}]},
        "contents": [{"role": "user", "parts": [{"text": combined_text[:800]}]}],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 100,
            "responseMimeType": "application/json",
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }

    async with httpx.AsyncClient(timeout=12.0) as client:
        for model_name in GEMINI_MODELS:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            try:
                resp = await client.post(url, headers=headers, json=payload)
                if resp.status_code != 200:
                    continue
                data = resp.json()
                raw_out = (
                    data.get("candidates", [{}])[0]
                    .get("content", {})
                    .get("parts", [{}])[0]
                    .get("text", "")
                    .strip()
                )
                if not raw_out:
                    continue
                parsed = json.loads(raw_out)
                intent = str(parsed.get("intent", "NEEDS_HUMAN")).upper().strip()
                if intent not in (
                    "PRICELIST", "QUOTE", "GUIDE", "PAYMENT_INFO",
                    "ORDER_STATUS", "ORDER_DETAILS", "GREETING", "IGNORE", "NEEDS_HUMAN"
                ):
                    intent = "NEEDS_HUMAN"
                amt = int(parsed.get("amount") or 0)
                meth = "GROUP" if str(parsed.get("method", "PLUS")).upper() == "GROUP" else "PLUS"
                r_user = str(parsed.get("roblox_user") or "").strip()
                r_clean = validate_and_clean_username(r_user) or ""
                return {"intent": intent, "amount": amt, "method": meth, "roblox_user": r_clean, "source": model_name}
            except Exception:
                continue

    return {"intent": "NEEDS_HUMAN", "amount": 0, "method": "PLUS", "roblox_user": "", "source": "api_fallback"}


async def _build_response_for_intent(chat_id: int, route: dict) -> tuple[str | None, bool]:
    """
    Builds the pre-written Burmese reply from live DB data and checks intent toggles.
    Returns (reply_html_or_None, should_alert_admin).
    """
    intent = route.get("intent", "NEEDS_HUMAN")
    amount = int(route.get("amount") or 0)
    method = route.get("method", "PLUS")

    if intent == "IGNORE":
        return None, False

    is_tgl_on = await is_feature_enabled(f"ai_tgl_{intent}", default="1")
    if not is_tgl_on:
        if intent == "NEEDS_HUMAN":
            return None, True
        return None, False

    if intent == "PRICELIST":
        t1 = float(await get_config("tier1_rate", "59"))
        t2 = float(await get_config("tier2_rate", "58"))
        t3 = float(await get_config("tier3_rate", "57"))
        t2_5 = (t2 + t3) / 2.0
        gp = await get_config("gp_sell_rate", "46")
        note = await get_config("ai_msg_pricelist_note", DEFAULT_AI_MSG_PRICELIST_NOTE)

        body = (
            "⚡ <b>Roblox Plus Transfer (ချက်ချင်းရ)</b>\n"
            f"• 100 R$ = <b>{int(round(100 * t1)):,} Ks</b>\n"
            f"• 200 R$ = <b>{int(round(200 * t2)):,} Ks</b>\n"
            f"• 300 R$ = <b>{int(round(300 * t2)):,} Ks</b>\n"
            f"• 400 R$ = <b>{int(round(400 * t2_5)):,} Ks</b>\n"
            f"• 500 R$ = <b>{int(round(500 * t3)):,} Ks</b>\n"
            f"• 1,000 R$ = <b>{int(round(1000 * t3)):,} Ks</b>\n\n"
            f"👥 <b>Group Payout (၁၅ ရက်စောင့်):</b> 1 R$ = <b>{gp} Ks</b>\n"
            f"{note}"
        )
        return render_custom_emojis(body), False

    if intent == "QUOTE":
        if amount < 100:
            return "⚠️ Robux အနည်းဆုံး <b>100 R$</b> မှစတင်ဝယ်ယူနိုင်ပါတယ်ဗျ။", False
        mmk, rate_used = await calculate_robux_price(amount, method)
        m_label = "Group Payout (၁၅ ရက်စောင့်)" if method == "GROUP" else "Roblox Plus Transfer (ချက်ချင်းရ)"
        body = (
            f"⚡ <b>{m_label}</b>\n\n"
            f"• ပမာဏ: <b>{amount:,} Robux</b> ({rate_used:g} Ks / R$)\n"
            f"• ကျသင့်ငွေ: <b>{mmk:,} MMK</b>"
        )
        return render_custom_emojis(body), False

    if intent == "GUIDE":
        raw_guide = await get_config("plus_guide_text", DEFAULT_PLUS_GUIDE)
        return render_custom_emojis(raw_guide), False

    if intent == "PAYMENT_INFO":
        pay_txt = await get_config("ai_payment_text", DEFAULT_AI_PAYMENT_TEXT)
        return render_custom_emojis(pay_txt), False

    if intent == "ORDER_STATUS":
        async with aiosqlite.connect(DB_PATH) as db:
            cur = await db.execute(
                "SELECT ref_id, roblox_user, robux_amount, status, COALESCE(delivered_robux, 0) "
                "FROM orders WHERE customer_chat_id = ? AND status IN ('PENDING', 'PARTIAL', 'ON_HOLD') "
                "ORDER BY start_time DESC LIMIT 1",
                (chat_id,)
            )
            row = await cur.fetchone()
        if row:
            o_ref, o_rblx, o_rbx, o_st, o_deliv = row
            if o_st == "PARTIAL":
                rem = max(0, int(o_rbx) - int(o_deliv))
                tpl = await get_config("ai_msg_status_partial", DEFAULT_AI_MSG_STATUS_PARTIAL)
                body = tpl.format(
                    ref_id=html.escape(o_ref),
                    roblox_user=html.escape(o_rblx),
                    delivered=int(o_deliv),
                    total=int(o_rbx),
                    rem=rem,
                )
            elif o_st == "ON_HOLD":
                body = (
                    f"⏸️ <b>Order On-Hold ({html.escape(o_ref)})</b>\n\n"
                    "Roblox Account အချက်အလက် စစ်ဆေးရန် ခေတ္တ On-Hold ထားရှိပါတယ်ဗျ။ Admin မှ မကြာမီ ဆက်သွယ်ပေးပါမည် 🙏"
                )
            else:
                tpl = await get_config("ai_msg_status_pending", DEFAULT_AI_MSG_STATUS_PENDING)
                body = tpl.format(
                    ref_id=html.escape(o_ref),
                    roblox_user=html.escape(o_rblx),
                    robux_amount=int(o_rbx),
                )
            return render_custom_emojis(body), False

        none_tpl = await get_config("ai_msg_status_none", DEFAULT_AI_MSG_STATUS_NONE)
        return render_custom_emojis(none_tpl), False

    if intent == "GREETING":
        greeting = await get_config("ai_msg_greeting", DEFAULT_AI_MSG_GREETING)
        return render_custom_emojis(greeting), False

    if intent == "NEEDS_HUMAN":
        needs_msg = await get_config("ai_msg_needs_human", DEFAULT_AI_MSG_NEEDS_HUMAN)
        return render_custom_emojis(needs_msg), True

    return None, True


def _render_stage_card_caption(staged: dict) -> str:
    stage_id = staged["stage_id"]
    cust_tag = f"@{html.escape(staged['customer_username'])}" if staged.get("customer_username") else html.escape(staged.get("customer_name") or str(staged["chat_id"]))
    txn_str = ", ".join(staged.get("txn_ids", [])) or "N/A"
    return (
        f"📥 <b>STAGED ORDER VERIFICATION</b> (<code>#{stage_id}</code>)\n\n"
        f"• <b>Customer:</b> {cust_tag} (<code>{staged['chat_id']}</code>)\n"
        f"• <b>Roblox User:</b> <code>{html.escape(staged['roblox_user'])}</code>\n"
        f"  {staged.get('r_info', '')}\n"
        f"• <b>Amount:</b> <b>{staged['amount']:,} Robux</b> [{'🟠 GROUP PAYOUT' if str(staged.get('method', '')).upper() == 'GROUP' else '🟣 PLUS'}]\n"
        f"• <b>Sale / Cost:</b> <b>{staged['sale_price']:,} Ks</b> / {staged['cost_price']:,} Ks (Profit: {staged['profit']:,} Ks)\n"
        f"• <b>Collector:</b> <code>{staged['paid_to']}</code> | Txn ID: <code>{html.escape(txn_str)}</code>"
    )


def _build_stage_keyboard(stage_id: str, method: str, paid_to: str) -> InlineKeyboardMarkup:
    m_lbl = "🟠 GROUP" if str(method or "").upper() == "GROUP" else "🟣 PLUS"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm & Dispatch", callback_data=f"stg_ok:{stage_id}")],
        [
            InlineKeyboardButton(f"🔄 Method: {m_lbl}", callback_data=f"stg_mth:{stage_id}"),
            InlineKeyboardButton(f"💳 Collector: {paid_to}", callback_data=f"stg_kpay:{stage_id}"),
        ],
        [InlineKeyboardButton("❌ Reject", callback_data=f"stg_no:{stage_id}")],
    ])


async def _dispatch_staged_order_to_admin(bot, chat_id: int, b_conn_id: str | None, sess: dict):
    """Verifies Roblox profile, notifies customer, and sends Staged Order Card to Admin."""
    stage_id = f"STG{int(time.time()) % 100000:05d}{random.randint(10, 99)}"
    roblox_user = sess.get("roblox_user", "Unknown")

    prof = None
    try:
        prof = await fetch_roblox_profile(roblox_user)
    except Exception as e:
        print(f"[AI ROBLOX PROFILE LOOKUP ERR] {e}")

    if prof:
        canonical_user = prof["name"]
        age_info = f" (Age: {prof.get('age_str', 'N/A')}, Joined: {prof.get('joined_str', 'N/A')})"
        r_info = f"✅ Verified: <b>{html.escape(canonical_user)}</b>{age_info}"
    else:
        canonical_user = roblox_user
        r_info = "⚠️ <i>Roblox Profile Lookup Failed / Not Found</i>"

    amount = int(sess.get("amount") or 0)
    method = sess.get("method", "PLUS")
    paid_to = sess.get("paid_to", "FRIEND")
    total_mmk = int(sess.get("total_mmk") or 0)

    if total_mmk > 0:
        sale_price = total_mmk
        if amount <= 0:
            amount = await estimate_robux_from_mmk(total_mmk, method)
    else:
        sale_price, _ = await calculate_robux_price(amount, method)

    buy_rate_key = "plus_buy_rate" if method == "PLUS" else "gp_buy_rate"
    buy_rate_def = "46" if method == "PLUS" else "36"
    buy_rate = float(await get_config(buy_rate_key, buy_rate_def))
    cost_price = int(amount * buy_rate)
    profit = sale_price - cost_price

    cust_name = sess.get("customer_name") or ""
    cust_uname = sess.get("customer_username") or ""
    photo_ids = list(sess.get("photo_ids", []))
    txn_ids = list(sess.get("txn_ids", []))

    staged_data = {
        "stage_id": stage_id,
        "chat_id": chat_id,
        "customer_name": cust_name,
        "customer_username": cust_uname,
        "b_conn_id": b_conn_id,
        "roblox_user": canonical_user,
        "amount": amount,
        "method": method,
        "paid_to": paid_to,
        "sale_price": sale_price,
        "cost_price": cost_price,
        "profit": profit,
        "photo_ids": photo_ids,
        "txn_ids": txn_ids,
        "total_mmk": total_mmk,
        "created_at": time.time(),
        "r_info": r_info,
        "admin_msg_id": None,
    }
    pending_staged_orders[stage_id] = staged_data
    _staged_customer_sessions.pop(chat_id, None)

    # Acknowledge to customer in Business DM
    reassure_msg = "ငွေလွှဲပြေစာနှင့် အချက်အလက် လက်ခံရရှိပါပြီဗျ ✅ Admin မှ စစ်ဆေးပြီး အတည်ပြုပေးပါမည် 🙏"
    send_kw = {"chat_id": chat_id, "text": reassure_msg, "parse_mode": "HTML"}
    if b_conn_id:
        send_kw["business_connection_id"] = b_conn_id
    try:
        await bot.send_message(**send_kw)
    except Exception as e:
        print(f"[AI CUSTOMER REASSURE ERR] {e}")

    # Send card to Order Group (falls back to Ops/Noti Group if Order Group is off/unset)
    caption = _render_stage_card_caption(staged_data)
    markup = _build_stage_keyboard(stage_id, method, paid_to)

    order_chat = await get_order_chat_id()
    if order_chat:
        try:
            if photo_ids:
                sent = await bot.send_photo(
                    chat_id=order_chat,
                    photo=photo_ids[0],
                    caption=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            else:
                sent = await bot.send_message(
                    chat_id=order_chat,
                    text=caption,
                    parse_mode="HTML",
                    reply_markup=markup,
                )
            staged_data["admin_msg_id"] = sent.message_id
        except Exception as e:
            print(f"[AI ADMIN STAGE CARD ERR] {e}")


async def _debounced_ai_worker(
    bot,
    chat_id: int,
    b_conn_id: str | None,
    customer_name: str,
    customer_username: str,
    is_test_mode: bool,
):
    try:
        await asyncio.sleep(DEBOUNCE_WAIT_SEC)
    except asyncio.CancelledError:
        return

    msgs = _debounce_buffers.pop(chat_id, [])
    _debounce_tasks.pop(chat_id, None)
    if not msgs:
        return

    combined_text = "\n".join(msgs).strip()
    t0 = time.time()
    route = await classify_customer_intent(combined_text)
    latency_ms = int((time.time() - t0) * 1000)
    intent = route.get("intent", "NEEDS_HUMAN")

    buyer_label = (
        f"@{customer_username}"
        if customer_username
        else (customer_name or str(chat_id))
    )

    if intent == "IGNORE":
        return

    if intent == "ORDER_DETAILS":
        extracted_user = route.get("roblox_user") or validate_and_clean_username(combined_text)
        amount = route.get("amount", 0)
        method = route.get("method", "PLUS")
        if extracted_user:
            sess = _staged_customer_sessions.setdefault(chat_id, {
                "customer_name": customer_name,
                "customer_username": customer_username,
                "roblox_user": "",
                "amount": 0,
                "method": "PLUS",
                "paid_to": await get_config("default_payment_collector", "FRIEND"),
                "photo_ids": [],
                "txn_ids": [],
                "amounts_mmk": [],
                "total_mmk": 0,
                "prompted_username": False,
            })
            sess["roblox_user"] = extracted_user
            sess["customer_name"] = customer_name
            sess["customer_username"] = customer_username
            if amount > 0:
                sess["amount"] = amount
            sess["method"] = method

            if sess.get("photo_ids"):
                await _dispatch_staged_order_to_admin(bot, chat_id, b_conn_id, sess)
                return
            else:
                pay_info = await get_config("ai_payment_text", DEFAULT_AI_PAYMENT_TEXT)
                note_msg = (
                    f"Roblox Username (<code>{html.escape(extracted_user)}</code>) မှတ်ထားပါပြီဗျ ✅\n"
                    "ငွေလွှဲပြီးပါက KPay ပြေစာ Screenshot လေး ပို့ပေးပါနော် 🙏\n\n"
                    f"{pay_info}"
                )
                send_kw = {
                    "chat_id": chat_id,
                    "text": render_custom_emojis(note_msg),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                }
                if b_conn_id:
                    send_kw["business_connection_id"] = b_conn_id
                try:
                    await bot.send_message(**send_kw)
                except Exception as e:
                    print(f"[AI ORDER DETAILS REPLY ERR] {e}")
                return

    reply_html, alert_admin = await _build_response_for_intent(chat_id, route)

    if reply_html:
        try:
            send_kw = {
                "chat_id": chat_id,
                "text": reply_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            if b_conn_id:
                send_kw["business_connection_id"] = b_conn_id
            await bot.send_message(**send_kw)
        except Exception as e:
            print(f"[AI DM SEND ERR] {e}")

    ops_chat = await get_ops_chat_id()
    if is_test_mode and ops_chat:
        debug_msg = (
            f"🧪 <b>AI Router Test ({latency_ms}ms)</b>\n"
            f"• <b>Input:</b> <code>{html.escape(combined_text[:200])}</code>\n"
            f"• <b>Engine:</b> <code>{html.escape(str(route.get('source')))}</code>\n"
            f"• <b>Intent:</b> <code>{route.get('intent')}</code> | Amount: <code>{route.get('amount')}</code> | User: <code>{html.escape(route.get('roblox_user') or 'None')}</code>\n"
            f"• <b>DM Sent:</b> {'Yes ✅' if reply_html else 'Silent / Staged 🤫'}"
        )
        try:
            await bot.send_message(chat_id=ops_chat, text=debug_msg, parse_mode="HTML")
        except Exception:
            pass
    elif alert_admin and ops_chat:
        try:
            await bot.send_message(
                chat_id=ops_chat,
                text=(
                    f"🔔 <b>Customer Needs Reply ({route.get('intent')})</b>\n"
                    f"• <b>From:</b> {html.escape(buyer_label)} (<code>{chat_id}</code>)\n"
                    f"• <b>Message:</b> <code>{html.escape(combined_text[:250])}</code>"
                ),
                parse_mode="HTML",
            )
        except Exception:
            pass


async def _wait_for_username_worker(bot, chat_id: int, b_conn_id: str | None):
    """Waits 8 seconds for customer to send Roblox username following a KPay screenshot."""
    try:
        await asyncio.sleep(8.0)
    except asyncio.CancelledError:
        return
    sess = _staged_customer_sessions.get(chat_id)
    if sess and sess.get("photo_ids") and not sess.get("roblox_user") and not sess.get("prompted_username"):
        sess["prompted_username"] = True
        prompt_msg = "ငွေလွှဲပြေစာ လက်ခံရရှိပါပြီဗျ ✅ Robux ထည့်ပေးရမယ့် Roblox Username လေး ပို့ပေးပါဦးနော် 🙏"
        send_kw = {"chat_id": chat_id, "text": prompt_msg, "parse_mode": "HTML"}
        if b_conn_id:
            send_kw["business_connection_id"] = b_conn_id
        try:
            await bot.send_message(**send_kw)
        except Exception as e:
            print(f"[AI USERNAME PROMPT ERR] {e}")


async def handle_customer_ai_media_or_text(bot, msg, b_conn_id: str | None) -> bool:
    """Handles frontline AI routing, spam filtering, and safe order staging for Business DMs."""
    if not msg or not msg.chat:
        return False

    ai_mode = (await get_config("ai_mode", "OFF")).upper().strip()
    if ai_mode not in ("TEST", "ON"):
        return False

    chat_id = int(msg.chat.id)
    is_test_mode = ai_mode == "TEST"

    if is_test_mode:
        raw_test_id = (await get_config("ai_test_user_id", "0")).strip()
        test_uid = int(raw_test_id) if raw_test_id.isdigit() else 0
        if test_uid <= 0 or chat_id != test_uid:
            return False

    customer_name = f"{msg.chat.first_name or ''} {msg.chat.last_name or ''}".strip()
    customer_username = msg.chat.username or ""

    # 1. Check for Photo (KPay receipt)
    if msg.photo:
        photo_id = msg.photo[-1].file_id
        try:
            tg_file = await bot.get_file(photo_id)
            img_bytes = bytes(await tg_file.download_as_bytearray())
        except Exception as e:
            print(f"[AI DOWNLOAD RECEIPT ERR] {e}")
            return False

        ocr_res = await scan_kpay_receipt_bytes_async(img_bytes)
        if ocr_res.get("error"):
            await notify_ops_error(bot, "KPAY_OCR", "AI staged KPay OCR error", ocr_res["error"])
        txn_id = ocr_res.get("txn_id")
        amt_mmk = ocr_res.get("amount_mmk") or 0

        if txn_id:
            is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_id)
            if is_dup:
                ops_chat = await get_ops_chat_id()
                if ops_chat:
                    cust_lbl = f"@{customer_username}" if customer_username else (customer_name or str(chat_id))
                    await bot.send_message(
                        chat_id=ops_chat,
                        text=(
                            f"🚨 <b>DUPLICATE KPAY RECEIPT DETECTED!</b>\n"
                            f"• Customer: {html.escape(cust_lbl)} (<code>{chat_id}</code>)\n"
                            f"• Txn ID: <code>{html.escape(txn_id)}</code>\n"
                            f"• Already used in: <code>{html.escape(dup_ref or 'Order')}</code> (@{html.escape(dup_cust or 'Unknown')})"
                        ),
                        parse_mode="HTML",
                    )
                return True

        sess = _staged_customer_sessions.setdefault(chat_id, {
            "customer_name": customer_name,
            "customer_username": customer_username,
            "roblox_user": "",
            "amount": 0,
            "method": "PLUS",
            "paid_to": await get_config("default_payment_collector", "FRIEND"),
            "photo_ids": [],
            "txn_ids": [],
            "amounts_mmk": [],
            "total_mmk": 0,
            "prompted_username": False,
        })
        sess["customer_name"] = customer_name
        sess["customer_username"] = customer_username
        sess["photo_ids"].append(photo_id)
        if txn_id and txn_id not in sess["txn_ids"]:
            sess["txn_ids"].append(txn_id)
        if amt_mmk > 0:
            sess["amounts_mmk"].append(amt_mmk)
        sess["total_mmk"] = sum(sess["amounts_mmk"])

        if sess.get("amount", 0) <= 0 and sess["total_mmk"] > 0:
            est_rbx = await estimate_robux_from_mmk(sess["total_mmk"], sess.get("method", "PLUS"))
            if est_rbx > 0:
                sess["amount"] = est_rbx

        if sess.get("roblox_user"):
            t = _staged_username_wait_tasks.pop(chat_id, None)
            if t and not t.done():
                t.cancel()
            await _dispatch_staged_order_to_admin(bot, chat_id, b_conn_id, sess)
            return True
        else:
            old_timer = _staged_username_wait_tasks.get(chat_id)
            if old_timer and not old_timer.done():
                old_timer.cancel()
            _staged_username_wait_tasks[chat_id] = asyncio.create_task(
                _wait_for_username_worker(bot, chat_id, b_conn_id)
            )
            return True

    # 2. Check for Text
    if msg.text or msg.caption:
        text = (msg.text or msg.caption or "").strip()

        # Check if an existing session is waiting for a username
        sess = _staged_customer_sessions.get(chat_id)
        if sess and sess.get("photo_ids") and not sess.get("roblox_user"):
            cand_user = validate_and_clean_username(text)
            if cand_user:
                sess["roblox_user"] = cand_user
                t = _staged_username_wait_tasks.pop(chat_id, None)
                if t and not t.done():
                    t.cancel()

                m_amt = re.search(r"\b(\d{2,5})\s*(?:r\$|rbx|robux)?\b", text)
                if m_amt:
                    val = int(m_amt.group(1))
                    if val >= 50:
                        sess["amount"] = val
                if any(g in text.lower() for g in ("gp", "group", "၁၅")):
                    sess["method"] = "GROUP"

                await _dispatch_staged_order_to_admin(bot, chat_id, b_conn_id, sess)
                return True

        # Group text with debounce
        buf = _debounce_buffers.setdefault(chat_id, [])
        buf.append(text)
        if len(buf) > 5:
            _debounce_buffers[chat_id] = buf[-5:]

        old_task = _debounce_tasks.get(chat_id)
        if old_task and not old_task.done():
            old_task.cancel()

        _debounce_tasks[chat_id] = asyncio.create_task(
            _debounced_ai_worker(bot, chat_id, b_conn_id, customer_name, customer_username, is_test_mode)
        )
        return True

    return False


async def queue_customer_ai_message(bot, msg, b_conn_id: str | None) -> bool:
    """Backward-compatible alias for handle_customer_ai_media_or_text."""
    return await handle_customer_ai_media_or_text(bot, msg, b_conn_id)


# ==========================================
# ADMIN CONTROL PANEL & COMMANDS
# ==========================================
async def render_ai_control_panel(target, current_dm_chat_id: int | None = None, is_edit: bool = False):
    ai_mode = (await get_config("ai_mode", "OFF")).upper().strip()
    test_uid = (await get_config("ai_test_user_id", "0")).strip()
    has_key = bool(await _get_gemini_key())

    mode_badge = {
        "OFF": "🔴 OFF",
        "TEST": "🧪 TEST (Alt Only)",
        "ON": "🟢 ON (Frontline Active)",
    }.get(ai_mode, "🔴 OFF")

    key_status = "✅ Configured" if has_key else "❌ Missing (use /aikey)"
    test_disp = f"<code>{html.escape(test_uid)}</code>" if test_uid and test_uid != "0" else "<i>Not set</i>"

    msg = (
        "🤖 <b>AShop Frontline AI Assistant</b>\n\n"
        f"• <b>Status:</b> {mode_badge}\n"
        f"• <b>Model:</b> <code>{GEMINI_MODELS[0]}</code>\n"
        f"• <b>Gemini Key:</b> {key_status}\n"
        f"• <b>Test Alt ID:</b> {test_disp}\n"
        f"• <b>Staged Orders Pending:</b> <code>{len(pending_staged_orders)}</code>\n\n"
        "<i>In ON mode, the assistant handles frontline queries in Business DMs and stages incoming orders for verification.</i>"
    )

    rows = [
        [
            InlineKeyboardButton("🔴 OFF" + (" ✓" if ai_mode == "OFF" else ""), callback_data="aimode:OFF"),
            InlineKeyboardButton("🧪 TEST" + (" ✓" if ai_mode == "TEST" else ""), callback_data="aimode:TEST"),
            InlineKeyboardButton("🟢 ON" + (" ✓" if ai_mode == "ON" else ""), callback_data="aimode:ON"),
        ],
        [
            InlineKeyboardButton("📝 Replies & Toggles", callback_data="ai_replies_menu"),
            InlineKeyboardButton("🔄 Reset Sessions", callback_data="ai_reset_locks"),
        ],
    ]
    if current_dm_chat_id and not is_admin(current_dm_chat_id):
        rows.append([
            InlineKeyboardButton(
                f"🎯 Set This DM ({current_dm_chat_id}) as Test Alt",
                callback_data=f"ai_set_test:{current_dm_chat_id}"
            )
        ])

    markup = InlineKeyboardMarkup(rows)
    if is_edit:
        await target.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(msg, parse_mode="HTML", reply_markup=markup)


async def render_ai_replies_menu(target, is_edit: bool = False):
    """Sub-menu for toggling individual intents and editing response templates."""
    intents = [
        ("PRICELIST", "Pricelist"),
        ("QUOTE", "Quote"),
        ("GUIDE", "Plus Guide"),
        ("PAYMENT_INFO", "Payment Info"),
        ("ORDER_STATUS", "Order Status"),
        ("GREETING", "Greeting"),
        ("NEEDS_HUMAN", "Needs Human"),
    ]
    tgl_states = {}
    for code, _ in intents:
        tgl_states[code] = await is_feature_enabled(f"ai_tgl_{code}", default="1")

    lines = ["📝 <b>AI Replies &amp; Intent Toggles</b>\n\n<b>Intent Responses:</b>"]
    for code, label in intents:
        badge = "🟢 ON" if tgl_states[code] else "🔴 OFF"
        lines.append(f"• <b>{label}:</b> {badge}")
    lines.append("\n<i>Tap any intent toggle to enable/disable it, or edit pre-written templates below:</i>")
    msg = "\n".join(lines)

    rows = []
    for i in range(0, len(intents), 2):
        row = []
        for code, label in intents[i:i+2]:
            icon = "✅" if tgl_states[code] else "❌"
            row.append(InlineKeyboardButton(f"{icon} {label}", callback_data=f"aitgl:{code}"))
        rows.append(row)

    rows.append([
        InlineKeyboardButton("✏️ Payment Info", callback_data="aiedit:ai_payment_text"),
        InlineKeyboardButton("✏️ Greeting", callback_data="aiedit:ai_msg_greeting"),
    ])
    rows.append([
        InlineKeyboardButton("✏️ Needs Human", callback_data="aiedit:ai_msg_needs_human"),
        InlineKeyboardButton("✏️ Plus Guide", callback_data="aiedit:plus_guide_text"),
    ])
    rows.append([
        InlineKeyboardButton("✏️ Status (Pending)", callback_data="aiedit:ai_msg_status_pending"),
        InlineKeyboardButton("✏️ Status (Partial)", callback_data="aiedit:ai_msg_status_partial"),
    ])
    rows.append([
        InlineKeyboardButton("✏️ Status (None)", callback_data="aiedit:ai_msg_status_none"),
        InlineKeyboardButton("✏️ Pricelist Note", callback_data="aiedit:ai_msg_pricelist_note"),
    ])
    rows.append([
        InlineKeyboardButton("⬅️ Back to Main AI Panel", callback_data="ai_main_menu"),
    ])

    markup = InlineKeyboardMarkup(rows)
    if is_edit:
        await target.edit_message_text(msg, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(msg, parse_mode="HTML", reply_markup=markup)


async def cmd_ai(update, context):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_ai_control_panel(update.message, is_edit=False)


async def cmd_aikey(update, context):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/aikey &lt;GEMINI_API_KEY&gt;</code>", parse_mode="HTML")
        return
    new_key = context.args[0].strip()
    await set_config("gemini_api_key", new_key)
    try:
        await update.message.delete()
    except Exception:
        pass
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="✅ <b>Gemini API Key saved!</b> (Trigger message deleted for security.)",
        parse_mode="HTML",
    )


async def cmd_aitest(update, context):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args or not context.args[0].isdigit():
        curr = await get_config("ai_test_user_id", "0")
        await update.message.reply_text(
            f"⚠️ <b>Usage:</b> <code>/aitest &lt;alt_tg_user_id&gt;</code> (Current: <code>{html.escape(curr)}</code>)\n"
            "💡 Or type <code>.ai</code> inside your alt account's DM and tap <b>Set This DM as Test Alt</b>.",
            parse_mode="HTML",
        )
        return
    await set_config("ai_test_user_id", context.args[0].strip())
    await set_config("ai_mode", "TEST")
    await update.message.reply_text(
        f"✅ <b>AI Test Mode enabled</b> for user ID <code>{context.args[0].strip()}</code>.",
        parse_mode="HTML",
    )


async def cmd_aikpay(update, context):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    raw_html = update.message.text_html or update.message.text
    body = raw_html.partition(" ")[2].strip()
    if not body:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/aikpay &lt;payment message&gt;</code>",
            parse_mode="HTML",
        )
        return
    await set_config("ai_payment_text", body)
    await update.message.reply_text("✅ <b>AI Payment Info template updated!</b>", parse_mode="HTML")


async def handle_ai_callback(query, context) -> bool:
    data = query.data or ""
    if not (
        data.startswith("aimode:")
        or data.startswith("ai_set_test:")
        or data in ("ai_reset_locks", "ai_main_menu", "ai_replies_menu")
        or data.startswith("aitgl:")
        or data.startswith("aiedit:")
        or data.startswith("stg_")
    ):
        return False

    user_id = query.from_user.id
    chat_id = query.message.chat_id if query.message else user_id
    if not is_admin(user_id, chat_id):
        try:
            await query.answer("Admin only.", show_alert=True)
        except Exception:
            pass
        return True

    # --- Staged Order Callbacks ---
    if data.startswith("stg_mth:"):
        stage_id = data.split(":", 1)[1].strip()
        staged = pending_staged_orders.get(stage_id)
        if not staged:
            await query.answer("Staged order expired or not found.", show_alert=True)
            return True
        staged["method"] = "GROUP" if staged["method"] == "PLUS" else "PLUS"
        if staged.get("total_mmk", 0) <= 0 and staged["amount"] > 0:
            staged["sale_price"], _ = await calculate_robux_price(staged["amount"], staged["method"])
        buy_rate_key = "plus_buy_rate" if staged["method"] == "PLUS" else "gp_buy_rate"
        buy_rate = float(await get_config(buy_rate_key, "46" if staged["method"] == "PLUS" else "36"))
        staged["cost_price"] = int(staged["amount"] * buy_rate)
        staged["profit"] = staged["sale_price"] - staged["cost_price"]
        await query.answer(f"Method: {staged['method']}")
        new_cap = _render_stage_card_caption(staged)
        new_mk = _build_stage_keyboard(stage_id, staged["method"], staged["paid_to"])
        if query.message.photo:
            await query.edit_message_caption(caption=new_cap, parse_mode="HTML", reply_markup=new_mk)
        else:
            await query.edit_message_text(text=new_cap, parse_mode="HTML", reply_markup=new_mk)
        return True

    if data.startswith("stg_kpay:"):
        stage_id = data.split(":", 1)[1].strip()
        staged = pending_staged_orders.get(stage_id)
        if not staged:
            await query.answer("Staged order expired or not found.", show_alert=True)
            return True
        staged["paid_to"] = "ME" if staged["paid_to"] == "FRIEND" else "FRIEND"
        await query.answer(f"Collector: {staged['paid_to']}")
        new_cap = _render_stage_card_caption(staged)
        new_mk = _build_stage_keyboard(stage_id, staged["method"], staged["paid_to"])
        if query.message.photo:
            await query.edit_message_caption(caption=new_cap, parse_mode="HTML", reply_markup=new_mk)
        else:
            await query.edit_message_text(text=new_cap, parse_mode="HTML", reply_markup=new_mk)
        return True

    if data.startswith("stg_ok:"):
        stage_id = data.split(":", 1)[1].strip()
        staged = pending_staged_orders.pop(stage_id, None)
        if not staged:
            await query.answer("Staged order expired or already processed.", show_alert=True)
            return True
        await query.answer("Processing & Confirming Order...")

        today_str = datetime.datetime.now(MMT_TZ).strftime("%d%m%y")
        ref_id = f"#ORD-{today_str}-{random.randint(1000, 9999)}"
        now_iso = datetime.datetime.now(MMT_TZ).isoformat()
        joined_photo_ids = ",".join(staged["photo_ids"])
        kpay_txn_id = ",".join(staged["txn_ids"]) if staged["txn_ids"] else None
        from config_db import log_order_debt_add
        from orders_crm import dispatch_order_to_friend, resolve_order_debt_fields
        cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(
            staged["method"], staged["sale_price"], staged["cost_price"], staged["paid_to"]
        )

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute('''
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, receipt_file_id, customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?, 'TELEGRAM')
            ''', (
                ref_id,
                staged["customer_username"] or staged["customer_name"] or str(staged["chat_id"]),
                staged["roblox_user"],
                staged["amount"],
                staged["sale_price"],
                cost_price,
                now_iso,
                staged["method"],
                staged["paid_to"],
                settled_val,
                joined_photo_ids,
                staged["chat_id"],
                staged["b_conn_id"],
                kpay_txn_id,
                own_stock_val,
            ))
            await db.commit()
        await log_order_debt_add(
            ref_id,
            staged["sale_price"],
            cost_price,
            staged["paid_to"],
            own_stock_val,
            settled_val,
            actor_id=query.from_user.id,
            note=f"AI {staged['method']} {staged['roblox_user']}",
        )

        # Dispatch order to friend / partner
        dispatched = await dispatch_order_to_friend(
            context.bot,
            ref_id,
            staged["customer_username"] or staged["customer_name"] or str(staged["chat_id"]),
            staged["roblox_user"],
            staged["amount"],
            staged["sale_price"],
            cost_price,
            profit,
            staged["method"],
            staged["paid_to"],
            staged["photo_ids"],
            kpay_txn_id,
            settled=settled_val,
            source="TELEGRAM",
        )

        if await is_feature_enabled('toggle_dm_order_receipt', default='1'):
            received_note = await get_config('dm_order_received_text', DEFAULT_ORDER_RECEIVED_NOTE)
            dm_receipt = (
                "<b>Order Received! <tg-emoji emoji-id='5956127068314930874'>✅</tg-emoji></b>\n\n"
                f"• Username: <code>{html.escape(staged['roblox_user'])}</code>\n"
                f"• Amount: <b>{staged['amount']:,} Robux</b> ({staged['sale_price']:,} Ks)\n"
                f"• Ref: <code>{ref_id}</code>\n\n"
                f"{render_custom_emojis(received_note)}"
            )
            shop_name = await get_shop_name()
            try:
                banner_png = await generate_order_receipt_image(
                    ref_id, staged["roblox_user"], staged["amount"], staged["sale_price"], status="PENDING", method=staged["method"], shop_name=shop_name
                )
                banner_png.seek(0)
                await context.bot.send_photo(
                    chat_id=staged["chat_id"],
                    photo=banner_png,
                    caption=dm_receipt,
                    parse_mode="HTML",
                    business_connection_id=staged["b_conn_id"]
                )
            except Exception as e_img:
                await notify_ops_error(context.bot, "RECEIPT_GEN", f"AI staged receipt failed for {ref_id}", str(e_img))
                try:
                    await context.bot.send_message(
                        chat_id=staged["chat_id"],
                        text=dm_receipt,
                        parse_mode="HTML",
                        business_connection_id=staged["b_conn_id"]
                    )
                except Exception:
                    pass

        conf_cap = (
            f"✅ <b>CONFIRMED &amp; LOGGED (<code>{ref_id}</code>)</b>\n\n"
            f"• <b>Roblox User:</b> <code>{html.escape(staged['roblox_user'])}</code> ({staged['amount']:,} R$)\n"
            f"• <b>Customer:</b> @{html.escape(staged['customer_username'] or str(staged['chat_id']))}\n"
            f"• <b>Sale / Cost:</b> {staged['sale_price']:,} / {staged['cost_price']:,} Ks (Profit: {staged['profit']:,} Ks)\n"
            f"• <b>Method:</b> {staged['method']} | Collector: {staged['paid_to']}\n"
            f"• <b>Dispatched:</b> {'Yes ✅' if dispatched else 'Handled by Admin'}"
        )
        if query.message.photo:
            await query.edit_message_caption(caption=conf_cap, parse_mode="HTML", reply_markup=None)
        else:
            await query.edit_message_text(text=conf_cap, parse_mode="HTML", reply_markup=None)
        return True

    if data.startswith("stg_no:"):
        stage_id = data.split(":", 1)[1].strip()
        pending_staged_orders.pop(stage_id, None)
        await query.answer("Staged order rejected.")
        rej_cap = f"❌ <b>REJECTED (<code>#{stage_id}</code>)</b>"
        if query.message.photo:
            await query.edit_message_caption(caption=rej_cap, parse_mode="HTML", reply_markup=None)
        else:
            await query.edit_message_text(text=rej_cap, parse_mode="HTML", reply_markup=None)
        return True

    # --- Mode & Navigation Callbacks ---
    if data.startswith("aimode:"):
        new_mode = data.split(":", 1)[1].upper().strip()
        if new_mode in ("OFF", "TEST", "ON"):
            await set_config("ai_mode", new_mode)
            try:
                await query.answer(f"AI Mode: {new_mode}")
            except Exception:
                pass
            await render_ai_control_panel(query, is_edit=True)
        return True

    if data.startswith("ai_set_test:"):
        tid = data.split(":", 1)[1].strip()
        await set_config("ai_test_user_id", tid)
        await set_config("ai_mode", "TEST")
        try:
            await query.answer(f"Test Alt ID set to {tid}!")
        except Exception:
            pass
        await render_ai_control_panel(query, is_edit=True)
        return True

    if data == "ai_reset_locks":
        reset_ai_session()
        try:
            await query.answer("AI buffers & sessions reset!")
        except Exception:
            pass
        await render_ai_control_panel(query, is_edit=True)
        return True

    if data == "ai_main_menu":
        try:
            await query.answer()
        except Exception:
            pass
        await render_ai_control_panel(query, is_edit=True)
        return True

    if data == "ai_replies_menu":
        try:
            await query.answer()
        except Exception:
            pass
        await render_ai_replies_menu(query, is_edit=True)
        return True

    if data.startswith("aitgl:"):
        intent = data.split(":", 1)[1].upper().strip()
        cfg_key = f"ai_tgl_{intent}"
        curr = await is_feature_enabled(cfg_key, default="1")
        new_val = "0" if curr else "1"
        await set_config(cfg_key, new_val)
        try:
            await query.answer(f"{intent}: {'ON' if new_val == '1' else 'OFF'}")
        except Exception:
            pass
        await render_ai_replies_menu(query, is_edit=True)
        return True

    if data.startswith("aiedit:"):
        tpl_key = data.split(":", 1)[1].strip()
        user_states[user_id] = {"state": "WAITING_AI_TEMPLATE", "key": tpl_key}
        curr_val = await get_config(tpl_key, "")
        try:
            await query.answer()
        except Exception:
            pass
        prompt_txt = (
            f"✏️ <b>Edit AI Template: <code>{html.escape(tpl_key)}</code></b>\n\n"
            f"<b>Current Value:</b>\n<blockquote>{html.escape(curr_val or '(Not set / default)')}</blockquote>\n\n"
            "Send the new text / HTML for this template below (or type /cancel to cancel):"
        )
        await context.bot.send_message(chat_id=user_id, text=prompt_txt, parse_mode="HTML")
        return True

    return False
