import asyncio
from collections import OrderedDict
import ctypes
import datetime
import html
import io
import json
import math
import os
import random
import re
import statistics
import sys
import time
from typing import Any
import uuid
import aiosqlite
import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, LinkPreviewOptions, Update, WebAppInfo
from telegram.ext import ContextTypes

from bf_gamepasses import (
    DEFAULT_BF_GP_BUY_RATE_MMK,
    DEFAULT_BF_GP_RATE_MMK,
    build_bf_catalog_help_html,
    calc_bf_gp_mmk,
    calc_bf_item_prices,
    format_bf_multi_items,
    resolve_bf_gp_token,
)
from bshop_client import (
    BShopAPIError,
    bshop_bf_create_order,
    bshop_bf_release_hold,
    cancel_order as bshop_cancel_order,
    check_eligibility_batch as bshop_check_eligibility_batch,
    create_order as bshop_create_order,
    get_balance as bshop_get_balance,
    get_balance_transactions as bshop_get_balance_transactions,
    get_order as bshop_get_order,
    get_status as bshop_get_status,
    is_bshop_configured,
    is_bshop_staging,
    list_orders as bshop_list_orders,
    parse_ashop_recipients,
    place_plus_order,
    quote_plus_order,
)

from receipt_gen import (
    fetch_roblox_profile,
    generate_bf_voucher_image,
    generate_giftcard_voucher_image,
    generate_order_receipt_image,
    generate_stats_card_image,
    generate_user_card_image,
    get_avatar_cache_size,
    get_roblox_display_name,
    prefetch_roblox_accounts,
    roblox_http_request,
)
from kpay_ocr import (
    cache_qr_payload,
    check_duplicate_txn_id,
    enhance_kpay_receipt_photo_async,
    ensure_kpay_column,
    estimate_robux_from_mmk,
    format_kpay_scan_summary_html,
    format_kpay_warnings_html,
    get_cached_qr_payload,
    render_clean_qr_png,
    scan_kpay_receipt_bytes_async,
    verify_kpay_receipt_cross_check_async,
)
from config_db import (
    ADMIN_CHAT_DISPLAY_NAME,
    ADMIN_USER_ID,
    ADMIN_USER_IDS,
    add_user_notification,
    adjust_method_stock_qty,
    log_app_event,
    normalize_stock_units,
    resolve_stock_bucket,
    notify_store_meta_changed,
    remove_staged_file,
    BOT_LINK,
    BOT_START_TIME,
    BOT_TOKEN,
    DB_PATH,
    DEFAULT_DONE_MESSAGE,
    DEFAULT_GIFTCARD_COST,
    DEFAULT_GIFTCARD_ROBUX,
    DEFAULT_GIFTCARD_SALE,
    DEFAULT_ORDER_HOLD_NOTE,
    DEFAULT_ORDER_RECEIVED_NOTE,
    DEFAULT_PLUS_GUIDE,
    FALLBACK_PRIVATE_GROUP_ID,
    MMT_TZ,
    PRIVATE_GROUP_ID,
    PUBLIC_RECEIPT_CHANNEL_ID,
    REVIEW_POST_URL,
    XMAS_PROMO_DEFAULT_CODE,
    add_db_admin,
    adjust_partner_debt,
    admin_forward_cache,
    append_debt_ledger,
    apply_partner_debt_delta,
    calculate_robux_price,
    can_fulfill_orders,
    censor_roblox_name,
    clean_giftcard_code,
    compute_order_debt_delta,
    compute_xmas_promo_bonus,
    create_online_db_backup,
    credit_wallet_mmk,
    debit_wallet_mmk,
    ensure_customer_row,
    ensure_promo_columns,
    extract_first_url,
    format_debt_equation_line,
    format_duration,
    format_giftcard_item_label,
    format_user_amount_lines,
    get_action_chat_id,
    get_action_group_id,
    get_admin_dm_url,
    get_admin_handle,
    get_admin_name,
    get_app_order_chat_id,
    get_app_orders_group_id,
    get_ashop_roblox_cookie,
    get_backup_chat_id,
    get_backup_group_id,
    get_bf_gp_rate_mmk,
    get_config,
    get_current_partner_debt,
    get_debt_ledger_entries,
    get_friend_id,
    get_giftcard_robux_equiv,
    get_kpay_group_id,
    get_kpay_label,
    get_method_rates,
    get_noti_group_id,
    get_ops_chat_id,
    get_order_chat_id,
    get_order_group_id,
    get_partner_name,
    get_promo_bonus_used,
    get_review_channel_id,
    get_revoked_admin_ids,
    get_roblox_group_ids,
    get_shop_name,
    get_support_group_id,
    get_xmas_promo_config,
    invalidate_config_cache,
    is_admin,
    is_feature_enabled,
    is_friend_or_admin,
    is_order_group_enforced,
    is_partner_fulfill_enabled,
    is_telegram_uid,
    is_valid_http_url,
    list_db_admins,
    log_order_debt_add,
    lookup_customer_profile,
    mask_giftcard_code,
    mask_giftcard_codes_list,
    normalize_channel_id,
    notify_ops_error,
    now_mmt,
    now_mmt_iso,
    open_db,
    parse_debt_amount,
    parse_giftcard_codes,
    parse_mmt,
    parse_roblox_group_ids,
    parse_multi_account_tokens,
    parse_order_args_async,
    pending_vouch_reviews,
    prune_old_backups,
    record_customer_completed_order,
    record_customer_vouch,
    refund_checkout_acoins_if_any,
    refund_checkout_wallet_if_any,
    remove_db_admin,
    render_custom_emojis,
    resolve_telegram_dm_chat_id,
    restore_env_admin,
    revert_customer_completed_order,
    revoke_env_admin,
    set_config,
    set_ashop_roblox_cookie,
    set_exact_partner_debt,
    today_mmt_str,
    toggle_db_admin,
    user_states,
    validate_and_clean_username,
)

# Shared BShop locks so background poller and manual commands/buttons never race
_bshop_sync_lock = asyncio.Lock()
_bshop_sending_refs: set[str] = set()

# Bounded cache of recent customer Business DM photos for 2nd KPay receipt detection:
# {chat_id: [(photo_file_id, ts_monotonic), ...]}
_recent_dm_kpay_photos: OrderedDict[int, list[tuple[str, float]]] = OrderedDict()
_RECENT_DM_PHOTOS_MAX_CHATS = 128
_RECENT_DM_PHOTOS_TTL_SEC = 900.0


def _record_dm_customer_photo(chat_id: int, photo_file_id: str) -> None:
    if not chat_id or not photo_file_id:
        return
    now_m = time.monotonic()
    items = [(pid, ts) for pid, ts in _recent_dm_kpay_photos.get(chat_id, []) if (now_m - ts) < _RECENT_DM_PHOTOS_TTL_SEC]
    items.append((photo_file_id, now_m))
    _recent_dm_kpay_photos[chat_id] = items[-5:]
    _recent_dm_kpay_photos.move_to_end(chat_id)
    while len(_recent_dm_kpay_photos) > _RECENT_DM_PHOTOS_MAX_CHATS:
        _recent_dm_kpay_photos.popitem(last=False)


def _has_other_recent_dm_photo(chat_id: int, used_photo_id: str | None, within_sec: float = 300.0) -> bool:
    now_m = time.monotonic()
    for pid, ts in _recent_dm_kpay_photos.get(chat_id, []):
        if pid != used_photo_id and (now_m - ts) <= within_sec:
            return True
    return False


def _calc_active_duration_seconds(
    start_time_str: str | None,
    end_dt: datetime.datetime,
    paused_seconds: int = 0,
    paused_at_str: str | None = None,
) -> int:
    """Computes timezone-safe active fulfillment seconds excluding any paused/hold time."""
    st_dt = parse_mmt(start_time_str)
    if st_dt is None:
        return 1
    end_mmt = end_dt.astimezone(MMT_TZ) if end_dt.tzinfo is not None else end_dt.replace(tzinfo=MMT_TZ)
    total_paused = max(0, int(paused_seconds or 0))
    if paused_at_str:
        p_dt = parse_mmt(paused_at_str)
        if p_dt is not None and end_mmt > p_dt:
            total_paused += int((end_mmt - p_dt).total_seconds())
    raw_elapsed = int((end_mmt - st_dt).total_seconds())
    return max(1, raw_elapsed - total_paused)


def _format_order_age_label(start_time_str: str | None, paused_at_str: str | None = None) -> str:
    st_dt = parse_mmt(start_time_str)
    if st_dt is None:
        return ""
    now_dt = now_mmt()
    secs = max(0, int((now_dt - st_dt).total_seconds()))
    if secs < 60:
        age = f"{secs}s"
    elif secs < 3600:
        age = f"{secs // 60}m"
    elif secs < 86400:
        age = f"{secs // 3600}h {(secs % 3600) // 60}m"
    else:
        age = f"{secs // 86400}d {(secs % 86400) // 3600}h"
    return f"⏸ {age}" if paused_at_str else f"{age} ago"

# Tracks completed review keys so customers cannot submit duplicate reviews from old buttons
submitted_vouch_keys: set[str] = set()
vouch_timeout_tasks: dict[int, asyncio.Task] = {}

PREMIUM_STAR_TAG = "<tg-emoji emoji-id='5438496463044752972'>⭐️</tg-emoji>"
PREMIUM_THUMBS_TAG = "<tg-emoji emoji-id='5337080053119336309'>👍</tg-emoji>"
PREMIUM_MAIL_TAG = "<tg-emoji emoji-id='5253742260054409879'>✉️</tg-emoji>"
PREMIUM_MONEY_TAG = "<tg-emoji emoji-id='5406705291213417505'>💸</tg-emoji>"
PREMIUM_BUYER_TAG = "<tg-emoji emoji-id='5879682959753088509'>👤</tg-emoji>"


def _render_premium_stars(count: int) -> str:
    n = max(1, min(5, int(count)))
    return PREMIUM_STAR_TAG * n


def _get_replied_photo_id(msg) -> str | None:
    """Returns the photo (or image document) file_id of the replied message, or photo attached to msg itself."""
    rep = getattr(msg, "reply_to_message", None)
    if rep:
        if getattr(rep, "photo", None):
            return rep.photo[-1].file_id
        doc = getattr(rep, "document", None)
        if doc and str(getattr(doc, "mime_type", "") or "").startswith("image/"):
            return doc.file_id
    if getattr(msg, "photo", None):
        return msg.photo[-1].file_id
    return None


async def build_order_mistake_warnings(
    robux_amount: int,
    sale_price: int,
    cost_price: int,
    method: str,
    ocr_mmk: int | None = None,
    bonus_robux: int = 0,
) -> str:
    """
    Non-blocking admin mistake guard warnings:
    - OCR MMK mismatch against logged sale_price
    - Abnormal implied MMK/R$ rate vs expected method rate
    - Unusually large or suspiciously tiny Robux amount
    - Negative profit margin
    """
    warns: list[str] = []

    if ocr_mmk is not None and ocr_mmk > 0 and ocr_mmk != sale_price:
        diff = ocr_mmk - sale_price
        sign = "+" if diff > 0 else ""
        warns.append(
            f"⚠️ <b>KPAY MISMATCH:</b> Receipt shows <code>{ocr_mmk:,} Ks</code>, logged <code>{sale_price:,} Ks</code> ({sign}{diff:,} Ks)"
        )

    try:
        max_rbx = int(await get_config("warn_max_robux", "10000"))
    except ValueError:
        max_rbx = 10000
    try:
        tol_pct = float(await get_config("warn_rate_tolerance_pct", "20"))
    except ValueError:
        tol_pct = 20.0

    if str(method or "PLUS").upper().strip() == "GIFTCARD":
        if cost_price <= 0:
            warns.append(
                f"⚠️ <b>ZERO/INVALID COST:</b> Cost is <code>{cost_price:,} Ks</code> — verify buy cost."
            )
        if cost_price > sale_price:
            warns.append(
                f"⚠️ <b>NEGATIVE PROFIT:</b> Sale <code>{sale_price:,} Ks</code> &lt; Cost <code>{cost_price:,} Ks</code>"
            )
        return ("\n" + "\n".join(warns)) if warns else ""

    if robux_amount >= max_rbx:
        warns.append(f"⚠️ <b>LARGE AMOUNT:</b> <code>{robux_amount:,} R$</code> — double-check for typos.")
    elif robux_amount < 50:
        warns.append(f"⚠️ <b>TINY AMOUNT:</b> <code>{robux_amount:,} R$</code> — did you swap Robux &amp; price?")

    if robux_amount > 0:
        rate_denom = max(1, robux_amount - bonus_robux) if (bonus_robux > 0 and robux_amount > bonus_robux) else robux_amount
        expected_sell_rate, _ = await get_method_rates(method, rate_denom)
        implied_rate = sale_price / rate_denom
        if expected_sell_rate > 0:
            dev_pct = abs(implied_rate - expected_sell_rate) / expected_sell_rate * 100.0
            if dev_pct > tol_pct:
                warns.append(
                    f"⚠️ <b>ABNORMAL RATE:</b> <code>{implied_rate:,.1f} Ks/R$</code> vs normal <code>{expected_sell_rate:g} Ks/R$</code> ({dev_pct:.0f}% diff)"
                )

    if cost_price <= 0:
        warns.append(
            f"⚠️ <b>ZERO/INVALID COST:</b> Cost is <code>{cost_price:,} Ks</code> — verify buy cost."
        )
    if cost_price > sale_price:
        warns.append(
            f"⚠️ <b>NEGATIVE PROFIT:</b> Sale <code>{sale_price:,} Ks</code> &lt; Cost <code>{cost_price:,} Ks</code>"
        )

    return ("\n" + "\n".join(warns)) if warns else ""

def _parse_mmk_token(tok: str) -> int | None:
    if not tok:
        return None
    t = tok.lower().replace(",", "").replace("ks", "").replace("mmk", "").strip()
    if t.endswith("k") and t[:-1].replace(".", "", 1).isdigit():
        return int(round(float(t[:-1]) * 1000))
    if t.isdigit():
        return int(t)
    return None

def _pop_notime_flag(tokens: list[str]) -> tuple[list[str], int]:
    """Extracts special-case timer exclusion flag (`nt` / `notime`) without changing hold status."""
    cleaned: list[str] = []
    exclude_timer = 0
    for tok in tokens:
        if tok.strip().lower() in ("nt", "notime", "--nt"):
            exclude_timer = 1
        else:
            cleaned.append(tok)
    return cleaned, exclude_timer


def _pop_xmas_promo_flag(tokens: list[str], allow_solo_xmas: bool = False) -> tuple[list[str], bool]:
    """Extracts short Christmas promo flag (`x`, `xm`, `--xmas`, or `xmas`/`christmas` safely)."""
    cleaned: list[str] = []
    has_promo = False
    other_non_num_tokens = [
        t for t in tokens
        if t.strip().lower() not in ("x", "xm", "--xmas", "xmas", "christmas", "me", "my", "admin", "fr", "friend", "partner")
        and not t.strip().replace(",", "").isdigit()
    ]
    for tok in tokens:
        tl = tok.strip().lower()
        if tl in ("x", "xm", "--xmas"):
            has_promo = True
        elif tl in ("xmas", "christmas") and (allow_solo_xmas or other_non_num_tokens):
            has_promo = True
        else:
            cleaned.append(tok)
    return cleaned, has_promo


def _apply_bonus_to_multi_accounts(roblox_user: str, base_robux: int, bonus_robux: int) -> str:
    """Proportionally distributes bonus Robux across multi-account `user:amt, ...` entries."""
    if bonus_robux <= 0 or base_robux <= 0 or not roblox_user or ":" not in roblox_user:
        return roblox_user
    parts = [p.strip() for p in roblox_user.split(",") if p.strip()]
    multi_res = parse_multi_account_tokens(parts)
    if not multi_res:
        return roblox_user
    pairs, _ = multi_res
    additions = [int((amt * bonus_robux) // base_robux) for _, amt in pairs]
    rem = bonus_robux - sum(additions)
    if rem > 0 and pairs:
        largest_idx = max(range(len(pairs)), key=lambda i: pairs[i][1])
        additions[largest_idx] += rem
    return ", ".join(f"{u}:{amt + add}" for (u, amt), add in zip(pairs, additions))


def _parse_dm_order_args_ex(tokens: list[str], default_collector: str):
    rem = list(tokens)
    paid_to = default_collector
    explicit_paid_to = False
    if rem and rem[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner"):
        tok = rem.pop(-1).lower()
        paid_to = "ME" if tok in ("me", "my", "admin") else "FRIEND"
        explicit_paid_to = True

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
            return robux_amount, roblox_user, custom_sale, custom_cost, paid_to, explicit_paid_to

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

    return robux_amount, roblox_user, custom_sale, custom_cost, paid_to, explicit_paid_to


async def _download_and_scan_kpay_photo(
    bot,
    file_id: str | None,
    *,
    err_label: str = "KPAY_OCR",
    reference_dt: datetime.datetime | None = None,
) -> tuple[dict | None, str | None]:
    """Downloads a Telegram photo file_id, runs unified KPay OCR+QR verification, and checks duplicates."""
    if not file_id:
        return None, None
    try:
        tg_file = await bot.get_file(file_id)
        img_bytes = bytes(await tg_file.download_as_bytearray())
        ocr_res = await scan_kpay_receipt_bytes_async(img_bytes, reference_dt=reference_dt)
    except Exception as e_ocr:
        print(f"[KPAY OCR EXC] {err_label}: {e_ocr}")
        await notify_ops_error(bot, "KPAY_OCR", f"{err_label} OCR exception", str(e_ocr))
        return None, None

    if ocr_res.get("error"):
        await notify_ops_error(bot, "KPAY_OCR", f"{err_label} OCR error", ocr_res["error"])

    txn = ocr_res.get("txn_id")
    if txn:
        is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn)
        if is_dup:
            dup_html = (
                "🚨 <b>DUPLICATE KPAY RECEIPT DETECTED!</b>\n\n"
                f"• <b>Txn ID:</b> <code>{html.escape(txn)}</code>\n"
                f"• <b>Already Used On:</b> <code>{html.escape(dup_ref or '')}</code> (@{html.escape(dup_cust or 'Unknown')})\n"
                "⛔ <i>Order was blocked to prevent double-spending.</i>"
            )
            return ocr_res, dup_html
    return ocr_res, None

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
    m = str(method or "PLUS").upper().strip()
    if m in ("GIFTCARD", "BLOXFRUIT", "BF_GAMEPASS"):
        return False
    if m == "GROUP":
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
    elif str(paid_to or "").strip().upper() == "WALLET":
        settled_val = 1
    elif own_stock_enabled:
        settled_val = 0 if paid_to == "FRIEND" else 1
    else:
        if paid_to == "FRIEND":
            settled_val = 0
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

def format_method_dot(method: str | None) -> str:
    m = str(method or "PLUS").upper().strip()
    if m == "GIFTCARD":
        return "🎁"
    if m == "BLOXFRUIT":
        return "🍎"
    if m == "BF_GAMEPASS":
        return "🎮"
    return "🟠" if m == "GROUP" else "🟣"


def format_method_badge(method: str | None) -> str:
    m = str(method or "PLUS").upper().strip()
    if m == "GIFTCARD":
        return "🎁 GIFT CARD"
    if m == "BLOXFRUIT":
        return "🍎 BLOX FRUITS"
    if m == "BF_GAMEPASS":
        return "🎮 BF GAMEPASS / PERM"
    if m == "GROUP":
        return "🟠 GROUP PAYOUT"
    return "🟣 PLUS"


def _short_btn_user(roblox_user: str | None, max_len: int = 18) -> str:
    s = (roblox_user or "Unknown").strip()
    return (s[:max_len - 1] + "…") if len(s) > max_len else s


async def ensure_order_group_allowed(update: Update) -> bool:
    """Blocks order creation outside the configured Order Group when Order Group lock is ON."""
    enforced, order_gid = await is_order_group_enforced()
    if not enforced:
        return True
    chat = update.effective_chat
    if chat and chat.id == order_gid:
        return True
    grp_title = (await get_config('order_group_title', '')).strip()
    grp_label = (
        f"<b>{html.escape(grp_title)}</b> (<code>{order_gid}</code>)"
        if grp_title
        else f"<code>{order_gid}</code>"
    )
    if update.message:
        await update.message.reply_text(
            "📦 <b>Orders can only be placed in the Order Group!</b>\n\n"
            f"• <b>Order Group:</b> {grp_label}\n"
            "👉 Please check and place orders inside that group.\n"
            "<i>(Admins can toggle this off anytime with <code>/setordergroup off</code>.)</i>",
            parse_mode="HTML",
        )
    return False


async def build_friend_dispatch_text(
    ref_id: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    cost_price: int,
    profit: int,
    paid_to: str,
    kpay_txn_id: str = None,
    own_stock: bool = None,
    source: str = "TELEGRAM",
    method: str = "PLUS",
    promo_tag: str = "",
    bonus_robux: int = 0,
) -> str:
    if own_stock is None:
        own_stock = await is_feature_enabled('toggle_own_stock', default='0')

    display_names: dict[str, str] = {}
    if str(method or "").upper().strip() not in ("GIFTCARD", "BLOXFRUIT") and roblox_user and roblox_user.strip().upper() not in ("N/A", "GIFT_CARD"):
        usernames: list[str] = []
        seen_u: set[str] = set()
        raw_parts = roblox_user.split(",") if (":" in roblox_user and "," in roblox_user) else [roblox_user]
        for part in raw_parts:
            u_cand = part.split(":", 1)[0].strip().lstrip("@")
            if u_cand and u_cand.upper() not in ("N/A", "GIFT_CARD") and u_cand.lower() not in seen_u:
                seen_u.add(u_cand.lower())
                usernames.append(u_cand)
        if usernames:
            try:
                dn_results = await asyncio.wait_for(
                    asyncio.gather(*(get_roblox_display_name(u) for u in usernames), return_exceptions=True),
                    timeout=2.5,
                )
                for u_cand, dn in zip(usernames, dn_results):
                    if isinstance(dn, str) and dn.strip():
                        display_names[u_cand.lower()] = dn.strip()
            except Exception:
                pass

    top_lines = format_user_amount_lines(roblox_user, robux_amount, method=method, display_names=display_names)
    kpay_name = await get_kpay_label(paid_to)
    partner_name = await get_partner_name()
    admin_name = await get_admin_name()
    prev_debt = await get_current_partner_debt(exclude_ref=ref_id)
    debt_line = format_debt_equation_line(
        prev_debt, sale_price, cost_price, profit, paid_to,
        own_stock=own_stock, partner_name=partner_name, admin_name=admin_name,
    )
    method_hdr = f"<b>{format_method_badge(method)}</b>"
    src_tag = " • 🎵 TikTok" if str(source or "").upper() == "TIKTOK" else ""
    txn_line = f" | Txn: <code>{html.escape(str(kpay_txn_id))}</code>" if kpay_txn_id else ""
    promo_line = ""
    if (promo_tag or "").strip() or int(bonus_robux or 0) > 0:
        b_val = max(0, int(bonus_robux or 0))
        paid_r = max(0, int(robux_amount or 0) - b_val)
        p_raw = (promo_tag or "BONUS").strip()
        p_up = p_raw.upper()
        if p_up.startswith("XMAS"):
            promo_icon = "🎄"
            p_lbl = html.escape(p_raw)
        elif p_up == "APP_FIRST_5PCT":
            promo_icon = "🎁"
            p_lbl = "First App +5% Bonus"
        else:
            promo_icon = "🎁"
            p_lbl = html.escape(p_raw)
        promo_line = f"{promo_icon} <b>{p_lbl}</b> (+{b_val:,} R$ bonus · {paid_r:,} paid → {int(robux_amount or 0):,} total)\n"

    pay_lbl_html = (
        "Paid: <b>AShop Wallet</b>"
        if str(paid_to or "").strip().upper() == "WALLET"
        else f"KPay: <b>{html.escape(kpay_name)}</b>"
    )
    return (
        f"{method_hdr}{src_tag}\n"
        f"{top_lines}\n"
        f"{promo_line}"
        f"{pay_lbl_html} | {sale_price:,} - {cost_price:,} = <b>{profit:,} Ks</b>\n"
        f"{debt_line}\n"
        f"Ref: <code>{html.escape(ref_id)}</code>{txn_line}"
    )


async def _resolve_kpay_destination() -> tuple[int, bool]:
    """Returns (target_chat_id, is_group) for KPay receipt logging."""
    use_group = await is_feature_enabled('toggle_kpay_group', default='0')
    kpay_grp = await get_kpay_group_id()
    if use_group and kpay_grp != 0:
        return kpay_grp, True
    f_id = await get_friend_id()
    return f_id, False


async def _notify_stock_zero(bot, depleted_methods: list[str]) -> None:
    """Alerts action/ops group when a finite stock counter drops to 0."""
    if not bot or not depleted_methods:
        return
    try:
        dest = (await get_action_chat_id()) or (await get_order_chat_id()) or (await get_ops_chat_id())
        if not dest:
            return
        lbls = ", ".join(f"<b>{html.escape(m)}</b>" for m in dict.fromkeys(depleted_methods))
        await bot.send_message(
            chat_id=dest,
            text=f"🚨 <b>Stock Depleted (0 left)</b>\n• Method(s): {lbls}\n<i>Auto-switched to Out of Stock. Restock with <code>/setstock</code>.</i>",
            parse_mode="HTML",
        )
    except Exception:
        pass


async def forward_kpay_receipt_to_friend(
    bot,
    ref_id: str,
    sale_price: int,
    paid_to: str,
    photo_ids: str | list[str] | None = None,
    kpay_txn_id: str = None,
    cost_price: int = 0,
    profit: int | None = None,
    own_stock: bool = True,
    method: str = "PLUS",
    roblox_user: str = "",
    robux_amount: int = 0,
    settled: int = 0,
    kpay_meta_html: str = "",
    qr_cache_key: str = "",
    qr_cache_keys: list[str] | None = None,
    prev_debt_override: int | None = None,
) -> bool:
    """
    Logs a Friend-KPay payment verification (photo OR text-only fallback) along with debt tracking
    to the private KPay Group (if enabled) or Partner DM.
    Only sends when paid_to == 'FRIEND' (friend's KPay was used).
    Never silently drops when no photo is attached if debt was updated.
    """
    if paid_to != "FRIEND":
        return False

    target_chat_id, is_group = await _resolve_kpay_destination()
    if not target_chat_id:
        return False

    if isinstance(photo_ids, str):
        photos = [p for p in photo_ids.split(",") if p]
    elif isinstance(photo_ids, list):
        photos = [p for p in photo_ids if p]
    else:
        photos = []

    kpay_name = await get_kpay_label(paid_to)
    partner_name = await get_partner_name()
    admin_name = await get_admin_name()
    prev_debt = int(prev_debt_override) if prev_debt_override is not None else await get_current_partner_debt(exclude_ref=ref_id)
    debt_tracking = await is_feature_enabled('toggle_partner_ledger', default='1')
    calc_profit = sale_price if own_stock else (profit if profit is not None else (sale_price - cost_price))

    debt_line = ""
    if debt_tracking and settled == 0:
        debt_line = "\n" + format_debt_equation_line(
            prev_debt, sale_price, 0 if own_stock else cost_price, calc_profit, paid_to,
            own_stock=own_stock, partner_name=partner_name, admin_name=admin_name,
        )

    method_badge = format_method_badge(method)
    mode_lbl = f"Own Stock • {method_badge}" if own_stock else method_badge
    m_up_k = str(method or "").upper().strip()
    if m_up_k == "GIFTCARD":
        gc_lbl = format_giftcard_item_label(robux_amount, short=True)
        item_line = f"\nItem: <code>{html.escape(gc_lbl)}</code>"
    elif m_up_k == "BLOXFRUIT":
        item_line = f"\nItem: 🍎 <code>{html.escape(roblox_user or 'Blox Fruits Account')}</code>"
    else:
        item_line = f"\nItem: <code>{html.escape(roblox_user)}</code> ({robux_amount:,} R$)" if (roblox_user and robux_amount) else ""
    txn_line = f" | Txn: <code>{html.escape(str(kpay_txn_id))}</code>" if kpay_txn_id else ""
    no_photo_note = "\n<i>(No receipt photo attached)</i>" if not photos else ""

    if own_stock:
        amt_line = f"KPay: <b>{html.escape(kpay_name)}</b> | Paid: <b>{sale_price:,} Ks</b>"
    else:
        amt_line = f"KPay: <b>{html.escape(kpay_name)}</b> | {sale_price:,} - {cost_price:,} = <b>{calc_profit:,} Ks</b>"

    extra_meta = f"\n{kpay_meta_html.strip()}" if kpay_meta_html and kpay_meta_html.strip() else ""
    receipt_caption = (
        f"💳 <b>KPay Verify [{mode_lbl}]</b>\n"
        f"{amt_line}{item_line}{debt_line}\n"
        f"Ref: <code>{html.escape(ref_id)}</code>{txn_line}{no_photo_note}{extra_meta}"
    )

    friend_b_conn = "" if is_group else await get_config('friend_business_conn_id', '')
    merged_qr_keys: list[str] = []
    for k in list(qr_cache_keys or []) + ([qr_cache_key] if qr_cache_key else []):
        if k and k not in merged_qr_keys:
            merged_qr_keys.append(k)
    clean_qr_pngs: list[bytes] = []
    if is_group and merged_qr_keys:
        for qk in merged_qr_keys:
            qr_raw = get_cached_qr_payload(qk)
            if qr_raw:
                png = render_clean_qr_png(qr_raw, size=512)
                if png:
                    clean_qr_pngs.append(png)
    primary_qr_key = merged_qr_keys[0] if merged_qr_keys else ""

    qr_markup = (
        InlineKeyboardMarkup([[InlineKeyboardButton("🔍 Clean QR", callback_data=f"kpay_clean_qr:{primary_qr_key}")]])
        if (primary_qr_key and not (is_group and clean_qr_pngs))
        else None
    )

    async def _send_with_conn(b_conn: str | None):
        conn_kw = {"business_connection_id": b_conn} if (b_conn and not is_group) else {}
        if is_group and clean_qr_pngs:
            total_media = len(photos) + len(clean_qr_pngs)
            if total_media == 1:
                await bot.send_photo(
                    chat_id=target_chat_id,
                    photo=io.BytesIO(clean_qr_pngs[0]),
                    caption=receipt_caption,
                    parse_mode="HTML",
                    **conn_kw
                )
            elif total_media <= 10:
                media = [
                    InputMediaPhoto(
                        media=pid,
                        caption=receipt_caption if idx == 0 else None,
                        parse_mode="HTML" if idx == 0 else None,
                    )
                    for idx, pid in enumerate(photos)
                ]
                for q_idx, q_bytes in enumerate(clean_qr_pngs):
                    media.append(
                        InputMediaPhoto(
                            media=io.BytesIO(q_bytes),
                            caption=receipt_caption if (not photos and q_idx == 0) else None,
                            parse_mode="HTML" if (not photos and q_idx == 0) else None,
                        )
                    )
                await bot.send_media_group(chat_id=target_chat_id, media=media, **conn_kw)
            else:
                if photos:
                    p_media = [
                        InputMediaPhoto(
                            media=pid,
                            caption=receipt_caption if idx == 0 else None,
                            parse_mode="HTML" if idx == 0 else None,
                        )
                        for idx, pid in enumerate(photos[:10])
                    ]
                    await bot.send_media_group(chat_id=target_chat_id, media=p_media, **conn_kw)
                for chunk_start in range(0, len(clean_qr_pngs), 10):
                    chunk = clean_qr_pngs[chunk_start:chunk_start + 10]
                    if len(chunk) == 1:
                        await bot.send_photo(
                            chat_id=target_chat_id,
                            photo=io.BytesIO(chunk[0]),
                            caption=f"🔍 <b>Clean QR</b> (<code>{html.escape(ref_id)}</code>)",
                            parse_mode="HTML",
                            **conn_kw,
                        )
                    else:
                        q_media = [
                            InputMediaPhoto(
                                media=io.BytesIO(qb),
                                caption=(f"🔍 <b>Clean QRs ({len(clean_qr_pngs)})</b> (<code>{html.escape(ref_id)}</code>)" if qi == 0 else None),
                                parse_mode="HTML" if qi == 0 else None,
                            )
                            for qi, qb in enumerate(chunk)
                        ]
                        await bot.send_media_group(chat_id=target_chat_id, media=q_media, **conn_kw)
        elif len(photos) >= 2:
            media = [
                InputMediaPhoto(
                    media=pid,
                    caption=receipt_caption if idx == 0 else None,
                    parse_mode="HTML" if idx == 0 else None,
                )
                for idx, pid in enumerate(photos)
            ]
            await bot.send_media_group(chat_id=target_chat_id, media=media, **conn_kw)
            if qr_markup:
                await bot.send_message(
                    chat_id=target_chat_id,
                    text=f"🔍 <b>Clean QR Available</b> (<code>{html.escape(ref_id)}</code>)",
                    parse_mode="HTML",
                    reply_markup=qr_markup,
                    **conn_kw
                )
        elif len(photos) == 1:
            await bot.send_photo(
                chat_id=target_chat_id,
                photo=photos[0],
                caption=receipt_caption,
                parse_mode="HTML",
                reply_markup=qr_markup,
                **conn_kw
            )
        else:
            await bot.send_message(
                chat_id=target_chat_id,
                text=receipt_caption,
                parse_mode="HTML",
                reply_markup=qr_markup,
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
        print(f"[KPAY VERIFY SEND ERROR] {e}")
        dest_name = f"KPay Group ({target_chat_id})" if is_group else f"Partner DM ({target_chat_id})"
        await notify_ops_error(bot, "DISPATCH_FAIL", f"KPay verification failed for {ref_id} -> {dest_name}", str(e))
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
    kpay_txn_id: str = None,
    settled: int = 0,
    source: str = "TELEGRAM",
    kpay_meta_html: str = "",
    qr_cache_key: str = "",
    qr_cache_keys: list[str] | None = None,
    prev_debt_override: int | None = None,
    promo_tag: str = "",
    bonus_robux: int = 0,
):
    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    use_kpay_group = await is_feature_enabled('toggle_kpay_group', default='0') and (await get_kpay_group_id() != 0)

    if own_stock_on:
        if paid_to == "FRIEND":
            await forward_kpay_receipt_to_friend(
                bot, ref_id, sale_price, paid_to, photo_ids, kpay_txn_id,
                cost_price=cost_price, profit=profit, own_stock=True,
                method=method, roblox_user=roblox_user, robux_amount=robux_amount,
                settled=settled, kpay_meta_html=kpay_meta_html,
                qr_cache_key=qr_cache_key,
                qr_cache_keys=qr_cache_keys,
                prev_debt_override=prev_debt_override,
            )
        return False

    # Normal mode: if Friend's KPay was used AND KPay Group is ON, log receipt + debt in KPay Group
    kpay_logged_to_group = False
    if paid_to == "FRIEND" and use_kpay_group:
        kpay_logged_to_group = await forward_kpay_receipt_to_friend(
            bot, ref_id, sale_price, paid_to, photo_ids, kpay_txn_id,
            cost_price=cost_price, profit=profit, own_stock=False,
            method=method, roblox_user=roblox_user, robux_amount=robux_amount,
            settled=settled, kpay_meta_html=kpay_meta_html,
            qr_cache_key=qr_cache_key,
            qr_cache_keys=qr_cache_keys,
            prev_debt_override=prev_debt_override,
        )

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
        ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id,
        own_stock=False, source=source, method=method,
        promo_tag=promo_tag, bonus_robux=bonus_robux,
    )
    btn = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"✅ {format_method_dot(method)} {_short_btn_user(roblox_user)} ({robux_amount:,} R$)",
            callback_data=f"fulfill_{ref_id}"
        )]
    ])

    # When KPay receipt already went to the KPay Group, send clean fulfillment card to Friend DM (no duplicate screenshot spam)
    dm_photos = [] if kpay_logged_to_group else photos
    friend_b_conn = await get_config('friend_business_conn_id', '')

    async def _send_with_conn(b_conn: str | None):
        conn_kw = {"business_connection_id": b_conn} if b_conn else {}
        if len(dm_photos) >= 2:
            media = [
                InputMediaPhoto(media=pid, caption=dispatch_card if idx == 0 else None, parse_mode="HTML" if idx == 0 else None)
                for idx, pid in enumerate(dm_photos)
            ]
            await bot.send_media_group(chat_id=f_id, media=media, **conn_kw)
            await bot.send_message(
                chat_id=f_id,
                text=f"👆 <b>{len(dm_photos)} Receipts Attached</b> ({ref_id})",
                parse_mode="HTML",
                reply_markup=btn,
                **conn_kw
            )
        elif len(dm_photos) == 1:
            await bot.send_photo(
                chat_id=f_id,
                photo=dm_photos[0],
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
        await notify_ops_error(bot, "DISPATCH_FAIL", f"Partner DM dispatch failed for {ref_id}", str(e))
        return False

async def approve_wallet_topup(
    bot,
    topup_id: str,
    actor_id: int,
    actor_name: str,
    force_confirm: bool = False,
    amount_override_mmk: int | None = None,
) -> dict:
    """Atomically approves a PENDING_REVIEW AShop Wallet top-up and credits MMK once.
    Pass amount_override_mmk when the buyer sent a different actual amount than requested (e.g. sent 5,000 on 10,000 request).
    """
    tid = topup_id.strip().upper()
    try:
        from miniapp_api import await_pending_receipt_scans
        await await_pending_receipt_scans(tid)
    except Exception:
        pass
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    active_bot = bot or (_HttpBotFallback(BOT_TOKEN) if BOT_TOKEN else None)

    if amount_override_mmk is not None:
        try:
            ov_int = int(amount_override_mmk)
        except Exception:
            return {"status": "invalid_amount", "error": "Invalid override amount"}
        if ov_int < 100 or ov_int > 5_000_000:
            return {"status": "invalid_amount", "error": "Amount must be between 100 and 5,000,000 MMK"}
    else:
        ov_int = None

    orig_amt_mmk = 0
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        try:
            row = await (
                await db.execute(
                    """
                    SELECT tg_user_id, tg_username, tg_full_name, amount_mmk, paid_to,
                           status, receipt_file_id, resolved_txn_id, verification_json
                    FROM wallet_topups WHERE topup_id = ?
                    """,
                    (tid,),
                )
            ).fetchone()
            if not row:
                await db.rollback()
                return {"status": "not_found"}

            tg_uid, tg_uname, tg_fname, amt_mmk, paid_to, st, rec_fid, txn_id, ver_json = row
            orig_amt_mmk = int(amt_mmk or 0)
            amt_mmk = ov_int if ov_int is not None else orig_amt_mmk
            if st != "PENDING_REVIEW":
                await db.rollback()
                return {"status": "already_handled", "current_status": st}

            ver_obj = json.loads(ver_json or "{}")
            warnings = list(ver_obj.get("warnings") or [])
            det_amt = int(ver_obj.get("resolved_amount_mmk") or 0)
            if ov_int is None:
                if det_amt == 0 and "AMOUNT_NOT_DETECTED" not in warnings:
                    warnings.append("AMOUNT_NOT_DETECTED")
                elif det_amt > 0 and det_amt != amt_mmk and "AMOUNT_MISMATCH" not in warnings:
                    warnings.append("AMOUNT_MISMATCH")
                if warnings and not force_confirm:
                    await db.rollback()
                    return {
                        "status": "needs_confirm",
                        "warnings": warnings,
                        "detected_mmk": det_amt,
                        "quoted_mmk": amt_mmk,
                    }

            review_note = (
                f"Approved {amt_mmk:,} Ks (requested {orig_amt_mmk:,} Ks) by {actor_name}"
                if ov_int is not None and ov_int != orig_amt_mmk
                else f"Approved by {actor_name}"
            )
            upd = await db.execute(
                """
                UPDATE wallet_topups
                SET amount_mmk = ?, status = 'APPROVED', reviewed_by = ?, review_note = ?, updated_at = ?
                WHERE topup_id = ? AND status = 'PENDING_REVIEW'
                """,
                (amt_mmk, int(actor_id), review_note, now_iso, tid),
            )
            if upd.rowcount != 1:
                await db.rollback()
                return {"status": "already_handled", "current_status": st}

            adj_note = (
                f"KBZPay Wallet Top-Up {tid} (actual {amt_mmk:,} Ks vs req {orig_amt_mmk:,} Ks)"
                if ov_int is not None and ov_int != orig_amt_mmk
                else f"KBZPay Wallet Top-Up {tid}"
            )
            new_bal = await credit_wallet_mmk(
                db, int(tg_uid), amt_mmk, "TOPUP",
                ref_id=tid, note=adj_note, count_as_topup=True,
            )
            diff_en = f" (adjusted from {orig_amt_mmk:,} Ks requested)" if ov_int is not None and ov_int != orig_amt_mmk else ""
            diff_mm = f" (တောင်းဆိုထားသော {orig_amt_mmk:,} Ks မှ ပြင်ဆင်အတည်ပြု)" if ov_int is not None and ov_int != orig_amt_mmk else ""
            await add_user_notification(
                int(tg_uid), "TOPUP_APPROVED", tid,
                f"Wallet Top-Up +{amt_mmk:,} Ks Approved",
                f"Wallet ငွေဖြည့် +{amt_mmk:,} Ks အတည်ပြုပြီး",
                f"Your top-up {tid} was approved for +{amt_mmk:,} Ks{diff_en}. New balance: {new_bal:,} Ks.",
                f"ငွေဖြည့် {tid} အတွက် +{amt_mmk:,} Ks အတည်ပြုပြီးပါပြီ{diff_mm}။ လက်ကျန်ငွေ - {new_bal:,} Ks",
                deep_link_type="wallet", deep_link_id=tid, db=db,
            )
            await db.commit()
        except Exception:
            await db.rollback()
            raise

    if (paid_to or "").upper() == "FRIEND" and await is_feature_enabled("toggle_partner_ledger", default="1"):
        debt_res = await adjust_partner_debt(+amt_mmk, "WALLET_TOPUP", actor_id=actor_id, note=f"Wallet Top-Up {tid}")
        kpay_gid = await get_kpay_group_id()
        if active_bot is not None and kpay_gid and await is_feature_enabled("toggle_kpay_group", default="0"):
            k_name = await get_kpay_label("FRIEND")
            u_lbl = f"@{html.escape((tg_uname or '').lstrip('@'))}" if tg_uname else html.escape(tg_fname or str(tg_uid))
            txn_s = f" | Txn: <code>{html.escape(txn_id)}</code>" if txn_id else ""
            cap = (
                f"💳 <b>KPay Verify [AShop Wallet Top-Up]</b>\n"
                f"KPay: <b>{html.escape(k_name)}</b> | Paid: <b>{amt_mmk:,} Ks</b>\n"
                f"Buyer: {u_lbl} (<code>{tg_uid}</code>)\n"
                f"Debt: {debt_res['balance_before']:,} + {amt_mmk:,} = <b>{debt_res['balance_after']:,} Ks</b>\n"
                f"Ref: <code>{html.escape(tid)}</code>{txn_s}"
            )
            try:
                if rec_fid:
                    await active_bot.send_photo(chat_id=kpay_gid, photo=rec_fid, caption=cap, parse_mode="HTML")
                else:
                    await active_bot.send_message(chat_id=kpay_gid, text=cap, parse_mode="HTML")
            except Exception as exc_kpg:
                print(f"[TOPUP KPAY GP ERR] {exc_kpg}")

    if active_bot is not None and int(tg_uid or 0) > 0:
        dm_uid = await resolve_telegram_dm_chat_id(int(tg_uid))
        if is_telegram_uid(dm_uid):
            try:
                adj_dm_line = (
                    f"\n• <b>Note:</b> Adjusted from requested <code>{orig_amt_mmk:,} MMK</code> to actual received amount."
                    if ov_int is not None and ov_int != orig_amt_mmk
                    else ""
                )
                await active_bot.send_message(
                    chat_id=dm_uid,
                    text=(
                        f"💳 <b>AShop Wallet Top-Up Approved!</b>\n\n"
                        f"• <b>Added:</b> <code>+{amt_mmk:,} MMK</code>\n"
                        f"• <b>New Wallet Balance:</b> <code>{new_bal:,} MMK</code>\n"
                        f"• <b>Ref:</b> <code>{html.escape(tid)}</code>{adj_dm_line}"
                    ),
                    parse_mode="HTML",
                )
            except Exception as exc_dm:
                print(f"[TOPUP BUYER DM ERR] {exc_dm}")

    await log_app_event(
        "topup_approved", tg_user_id=int(tg_uid), ref_id=tid,
        detail={"amount_mmk": amt_mmk, "requested_mmk": orig_amt_mmk, "paid_to": paid_to},
    )
    return {
        "ok": True,
        "status": "approved",
        "topup_id": tid,
        "tg_user_id": int(tg_uid),
        "amount_mmk": amt_mmk,
        "requested_mmk": orig_amt_mmk,
        "new_balance_mmk": new_bal,
        "paid_to": paid_to,
        "txn_id": txn_id or "",
    }


async def reject_wallet_topup(bot, topup_id: str, actor_id: int, reason: str) -> dict:
    """Atomically rejects a PENDING_REVIEW or AWAITING_PAYMENT wallet top-up."""
    tid = topup_id.strip().upper()
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    keep_blocked = "duplicate" in (reason or "").lower() or "fake" in (reason or "").lower()
    active_bot = bot or (_HttpBotFallback(BOT_TOKEN) if BOT_TOKEN else None)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        row = await (
            await db.execute("SELECT tg_user_id, status FROM wallet_topups WHERE topup_id = ?", (tid,))
        ).fetchone()
        if not row:
            await db.rollback()
            return {"status": "not_found"}
        if row[1] not in ("PENDING_REVIEW", "AWAITING_PAYMENT"):
            await db.rollback()
            return {"status": "already_handled", "current_status": row[1]}
        sp_row = await (
            await db.execute("SELECT COALESCE(local_staging_path, '') FROM wallet_topups WHERE topup_id = ?", (tid,))
        ).fetchone()
        staged_p = str(sp_row[0] or "") if sp_row else ""
        await db.execute(
            """
            UPDATE wallet_topups
            SET status = 'REJECTED', reviewed_by = ?, review_note = ?,
                is_receipt_active = ?, local_staging_path = '', updated_at = ?
            WHERE topup_id = ?
            """,
            (int(actor_id), reason, 1 if keep_blocked else 0, now_iso, tid),
        )
        await add_user_notification(
            int(row[0]), "TOPUP_REJECTED", tid,
            f"Wallet Top-Up Rejected ({tid})",
            f"Wallet ငွေဖြည့် ငြင်းပယ်ခံရသည် ({tid})",
            f"Reason: {reason}",
            f"အကြောင်းရင်း - {reason}",
            deep_link_type="wallet", deep_link_id=tid, db=db,
        )
        await db.commit()
    remove_staged_file(staged_p)

    if active_bot is not None and int(row[0] or 0) > 0:
        dm_uid = await resolve_telegram_dm_chat_id(int(row[0]))
        if is_telegram_uid(dm_uid):
            try:
                support_handle = await get_admin_handle() or "@aceyredd"
                await active_bot.send_message(
                    chat_id=dm_uid,
                    text=(
                        f"❌ <b>Wallet Top-Up Rejected</b>\n\n"
                        f"• <b>Ref:</b> <code>{html.escape(tid)}</code>\n"
                        f"• <b>Reason:</b> {html.escape(reason)}\n"
                        f"Message {html.escape(support_handle)} if you need help."
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
    await log_app_event("topup_rejected", level="warn", tg_user_id=int(row[0] or 0), ref_id=tid, detail={"reason": reason[:160]})
    return {"ok": True, "status": "rejected", "topup_id": tid, "reason": reason}


async def cmd_setrblxcookie(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin-only, private-DM-only command to verify/update/test/clear ASHOP_ROBLOX_COOKIE in .env (zero restart)."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    chat = update.effective_chat
    msg = update.message
    if chat is None or msg is None:
        return
    # Always delete the message immediately so a pasted cookie never stays in Telegram history
    has_args = bool(context.args)
    if has_args and (context.args[0] or "").strip().lower() not in ("test", "clear", "off", "status"):
        try:
            await msg.delete()
        except Exception:
            pass
    if getattr(chat, "type", "") != "private":
        await chat.send_message(
            "⚠️ For security, use <code>/setrblxcookie</code> only in a <b>private DM</b> with the bot — "
            "or update it safely inside the <b>App Admin Panel → Group Requirements</b>.",
            parse_mode="HTML",
        )
        return
    if not has_args:
        cfg_txt = "✅ Configured" if get_ashop_roblox_cookie() else "Not set"
        await msg.reply_text(
            f"🔐 <b>AShop Group Eligibility Cookie</b> ({cfg_txt})\n\n"
            "<b>Recommended:</b> Update it in the <b>App Admin Panel → Group Requirements</b>.\n"
            "<b>Or in this private DM:</b>\n"
            "• <code>/setrblxcookie &lt;cookie&gt;</code> — verify & save (auto-deletes your message)\n"
            "• <code>/setrblxcookie test</code> — test the active cookie\n"
            "• <code>/setrblxcookie clear</code> — remove the cookie",
            parse_mode="HTML",
        )
        return

    import miniapp_api
    raw_arg = " ".join(context.args).strip()
    low = raw_arg.lower()
    if low in ("clear", "off", "remove"):
        set_ashop_roblox_cookie("")
        with miniapp_api._group_elig_lock:
            miniapp_api._group_elig_cache.clear()
        miniapp_api._roblox_cookie_alert_ts = 0.0
        await chat.send_message("🗑 Cleared <code>ASHOP_ROBLOX_COOKIE</code> from server <code>.env</code>.", parse_mode="HTML")
        return

    if low in ("test", "status"):
        existing = get_ashop_roblox_cookie()
        if not existing:
            await chat.send_message("ℹ️ No <code>ASHOP_ROBLOX_COOKIE</code> is currently configured.", parse_mode="HTML")
            return
        wait_m = await chat.send_message("⏳ Testing active Roblox cookie...", parse_mode="HTML")
        res = await miniapp_api.verify_ashop_roblox_cookie(existing)
        if res.get("valid"):
            await wait_m.edit_text(
                f"✅ Cookie active for <b>@{html.escape(str(res['account_name']))}</b> (Group <code>#{res['group_id']}</code>).",
                parse_mode="HTML",
            )
        else:
            await wait_m.edit_text(
                f"⚠️ Cookie check failed: {html.escape(str(res.get('error') or 'Unknown error'))}",
                parse_mode="HTML",
            )
        return

    wait_m = await chat.send_message("⏳ Verifying Roblox cookie & group permission...", parse_mode="HTML")
    res = await miniapp_api.verify_ashop_roblox_cookie(raw_arg)
    if not res.get("valid"):
        await wait_m.edit_text(
            f"❌ Cookie NOT saved: {html.escape(str(res.get('error') or 'Invalid cookie'))}",
            parse_mode="HTML",
        )
        return
    set_ashop_roblox_cookie(raw_arg)
    with miniapp_api._group_elig_lock:
        miniapp_api._group_elig_cache.clear()
    miniapp_api._roblox_cookie_alert_ts = 0.0
    await wait_m.edit_text(
        f"✅ Verified & saved cookie for <b>@{html.escape(str(res['account_name']))}</b> "
        f"(Group <code>#{res['group_id']}</code>) to server <code>.env</code>.\n"
        f"<i>Active immediately — no restart needed.</i>",
        parse_mode="HTML",
    )


async def cmd_checkgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command: /checkgroup <roblox_username> — checks payout eligibility across ALL configured groups."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "👥 <b>Group Payout Eligibility Check</b>\n"
            "Usage: <code>/checkgroup &lt;roblox_username&gt;</code>",
            parse_mode="HTML",
        )
        return
    target = args[0].strip().lstrip("@")
    wait_msg = await update.message.reply_text(
        f"⏳ Checking group payout eligibility for <code>@{html.escape(target)}</code>...",
        parse_mode="HTML",
    )
    try:
        import miniapp_api
        res = await miniapp_api.evaluate_group_payout_eligibility(
            target, bypass_cache=True, include_admin_meta=True
        )
    except Exception as e_chk:
        detail = getattr(e_chk, "detail", None) or str(e_chk)
        await wait_msg.edit_text(
            f"❌ Eligibility check failed for <code>@{html.escape(target)}</code>: {html.escape(str(detail))}",
            parse_mode="HTML",
        )
        return

    status_icon = {
        "eligible": "✅ Eligible",
        "waiting_cooldown": "⏳ Waiting 14d",
        "joined_unverified": "🔵 Joined (unverified)",
        "not_joined": "❌ Not Joined",
        "restricted": "🚫 Restricted",
    }
    overall = str(res.get("overall_status") or "not_joined")
    lines = [
        f"👥 <b>Group Eligibility — @{html.escape(str(res.get('username') or target))}</b> (<code>{res.get('user_id')}</code>)",
        f"• <b>Verdict:</b> {status_icon.get(overall, overall)} ({res.get('eligible_count', 0)}/{res.get('total_groups', 0)} ready · {res.get('joined_count', 0)} joined)\n",
    ]
    for g in (res.get("groups") or []):
        st_lbl = status_icon.get(str(g.get("status") or ""), str(g.get("status") or ""))
        lines.append(f"{g.get('index', '?')}. {html.escape(str(g.get('name') or ''))} — {st_lbl}")

    meta = res.get("_admin_meta") or {}
    ck_cfg = meta.get("ashop_cookie_configured")
    ck_val = meta.get("ashop_cookie_valid")
    if not ck_cfg:
        ck_line = "not set (membership only)"
    elif ck_val is True:
        ck_line = "active ✅"
    elif ck_val is False:
        ck_line = "expired/401/403 ⚠️"
    else:
        ck_line = "set"
    lines.append(
        "\n<i>Diagnostics: "
        f"BShop={html.escape(str(meta.get('bshop_status') or 'n/a'))}"
        + (f" ({html.escape(str(meta.get('bshop_reason')))})" if meta.get("bshop_reason") else "")
        + f" · AShop cookie={ck_line}</i>"
    )
    await wait_msg.edit_text("\n".join(lines), parse_mode="HTML")


async def cmd_setrblxgroups(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command: /setrblxgroups <id1,id2,...> — sets Roblox groups displayed in Mini App Tools."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        ids = await get_roblox_group_ids()
        ids_str = ", ".join(str(x) for x in ids) if ids else "None configured"
        await update.message.reply_text(
            f"👥 <b>Configured Roblox Groups</b>\n"
            f"• IDs: <code>{html.escape(ids_str)}</code>\n\n"
            f"<b>Usage:</b> <code>/setrblxgroups 12345678,87654321</code> or <code>/setrblxgroups off</code>",
            parse_mode="HTML",
        )
        return
    raw_joined = " ".join(args).strip()
    if raw_joined.lower() in ("off", "none", "clear", "0"):
        await set_config("roblox_group_ids", "")
        await update.message.reply_text("🔴 Cleared Roblox groups list.", parse_mode="HTML")
        return
    parsed = [str(x) for x in parse_roblox_group_ids(raw_joined)]
    if not parsed:
        await update.message.reply_text(
            "❌ Provide numeric Roblox Group IDs or links, e.g. <code>/setrblxgroups 574707928,33181437</code>.",
            parse_mode="HTML",
        )
        return
    await set_config("roblox_group_ids", ",".join(parsed))
    await update.message.reply_text(
        f"✅ Saved Roblox Group IDs: <code>{html.escape(', '.join(parsed))}</code>",
        parse_mode="HTML",
    )


async def cmd_walletadd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command: /walletadd <tg_user_id|@username> <+/-amount_mmk> [note]"""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "💳 <b>Adjust User Wallet Balance</b>\n"
            "• <code>/walletadd &lt;tg_user_id|@username&gt; &lt;+/-amount&gt; [note]</code>\n"
            "• Example: <code>/walletadd @aceyredd 5000 Cashback</code> or <code>/walletadd 6577562237 -2000 Correction</code>",
            parse_mode="HTML",
        )
        return
    target_tok = args[0].strip()
    amt_raw = args[1].strip().replace(",", "").replace("ks", "").replace("mmk", "")
    try:
        delta = int(amt_raw)
    except ValueError:
        await update.message.reply_text("❌ Invalid MMK amount.", parse_mode="HTML")
        return
    if delta == 0:
        await update.message.reply_text("❌ Amount cannot be 0.", parse_mode="HTML")
        return
    note = " ".join(args[2:]).strip() or f"Admin adjust by {update.effective_user.first_name or update.effective_user.id}"

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        uid = 0
        if target_tok.isdigit():
            uid = int(target_tok)
        else:
            uname = target_tok.lstrip("@")
            row_u = await (
                await db.execute("SELECT tg_user_id FROM customers WHERE LOWER(username) = LOWER(?) LIMIT 1", (uname,))
            ).fetchone()
            if row_u:
                uid = int(row_u[0] or 0)
        if uid <= 0:
            await db.rollback()
            await update.message.reply_text(f"❌ User <code>{html.escape(target_tok)}</code> not found. Use numeric Telegram ID.", parse_mode="HTML")
            return
        try:
            if delta > 0:
                new_bal = await credit_wallet_mmk(db, uid, delta, "ADMIN_ADJUST", ref_id="", note=note)
            else:
                new_bal = await debit_wallet_mmk(db, uid, abs(delta), "ADMIN_ADJUST", ref_id="", note=note, count_as_spent=False)
            await db.commit()
        except ValueError as err:
            await db.rollback()
            await update.message.reply_text(f"❌ Adjustment failed: <code>{html.escape(str(err))}</code>", parse_mode="HTML")
            return

    sign = f"+{delta:,}" if delta > 0 else f"{delta:,}"
    await update.message.reply_text(
        f"✅ <b>AShop Wallet Updated</b>\n"
        f"• User: <code>{uid}</code>\n"
        f"• Change: <code>{sign} MMK</code>\n"
        f"• New Balance: <code>{new_bal:,} MMK</code>\n"
        f"• Note: {html.escape(note)}",
        parse_mode="HTML",
    )


async def cmd_setbal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command: /setbal <tg_user_id|@username> <exact_mmk> [note]"""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "💳 <b>Set Exact User Wallet Balance</b>\n"
            "• <code>/setbal &lt;tg_user_id|@username&gt; &lt;exact_mmk&gt; [note]</code>\n"
            "• Example: <code>/setbal @aceyredd 15000 Reset</code>\n"
            "<i>(Or use <code>/addbal @user +5000</code> / <code>-2000</code> to adjust.)</i>",
            parse_mode="HTML",
        )
        return
    target_tok = args[0].strip()
    amt_raw = args[1].strip().replace(",", "").replace("ks", "").replace("mmk", "")
    if not amt_raw.isdigit() or int(amt_raw) > 50_000_000:
        await update.message.reply_text("❌ Enter a valid MMK balance (0–50,000,000).", parse_mode="HTML")
        return
    target_bal = int(amt_raw)
    note = " ".join(args[2:]).strip() or f"Set exact by {update.effective_user.first_name or update.effective_user.id}"

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        uid = 0
        uname_disp = ""
        if target_tok.isdigit():
            uid = int(target_tok)
            row_u = await (await db.execute("SELECT COALESCE(username, ''), COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
            old_bal = int(row_u[1] or 0) if row_u else 0
            uname_disp = str(row_u[0] or "") if row_u else ""
        else:
            uname = target_tok.lstrip("@")
            row_u = await (await db.execute("SELECT tg_user_id, COALESCE(username, ''), COALESCE(wallet_balance_mmk, 0) FROM customers WHERE LOWER(username) = LOWER(?) LIMIT 1", (uname,))).fetchone()
            if not row_u:
                await db.rollback()
                await update.message.reply_text(f"❌ User <code>{html.escape(target_tok)}</code> not found. Use numeric Telegram ID.", parse_mode="HTML")
                return
            uid = int(row_u[0] or 0)
            uname_disp = str(row_u[1] or "")
            old_bal = int(row_u[2] or 0)

        delta = target_bal - old_bal
        try:
            if delta > 0:
                new_bal = await credit_wallet_mmk(db, uid, delta, "ADMIN_ADJUST", ref_id="", note=note)
                await add_user_notification(
                    uid, "WALLET_CREDIT", "",
                    f"Wallet Credited +{delta:,} Ks",
                    f"Wallet ထဲသို့ +{delta:,} Ks ထည့်ပြီး",
                    f"{note}. New balance: {new_bal:,} Ks.",
                    f"{note}။ လက်ကျန်ငွေ - {new_bal:,} Ks",
                    deep_link_type="wallet", deep_link_id="", db=db,
                )
            elif delta < 0:
                new_bal = await debit_wallet_mmk(db, uid, abs(delta), "ADMIN_ADJUST", ref_id="", note=note, count_as_spent=False)
            else:
                new_bal = old_bal
            await db.commit()
        except ValueError as err:
            await db.rollback()
            await update.message.reply_text(f"❌ Failed: <code>{html.escape(str(err))}</code>", parse_mode="HTML")
            return

    u_lbl = f"@{html.escape(uname_disp)} (<code>{uid}</code>)" if uname_disp else f"<code>{uid}</code>"
    await update.message.reply_text(
        f"✅ <b>AShop Wallet Balance Set</b>\n"
        f"• User: {u_lbl}\n"
        f"• Previous: <code>{old_bal:,} MMK</code>\n"
        f"• New Balance: <code>{new_bal:,} MMK</code>\n"
        f"• Note: {html.escape(note)}",
        parse_mode="HTML",
    )


async def render_appusers_view(target, page: int = 1, query_str: str = "", is_edit: bool = False):
    page_size = 12
    q = (query_str or "").strip().lstrip("@")
    where_sql = ""
    params: list = []
    if q:
        like = f"%{q}%"
        where_sql = "WHERE LOWER(COALESCE(username,'')) LIKE LOWER(?) OR LOWER(COALESCE(full_name,'')) LIKE LOWER(?) OR CAST(tg_user_id AS TEXT) LIKE ? OR LOWER(COALESCE(roblox_usernames,'')) LIKE LOWER(?)"
        params = [like, like, like, like]

    async with open_db() as db:
        sum_row = await (await db.execute("SELECT COUNT(*), COALESCE(SUM(wallet_balance_mmk), 0) FROM customers")).fetchone()
        total_all = int(sum_row[0] or 0)
        total_wallet_all = int(sum_row[1] or 0)

        cnt_row = await (await db.execute(f"SELECT COUNT(*) FROM customers {where_sql}", params)).fetchone()
        total_matched = int(cnt_row[0] or 0)
        total_pages = max(1, (total_matched + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        offset = (page - 1) * page_size

        rows = await (await db.execute(
            f"""
            SELECT tg_user_id, COALESCE(username, ''), COALESCE(full_name, ''),
                   COALESCE(wallet_balance_mmk, 0), COALESCE(total_orders, 0),
                   COALESCE(total_robux, 0), COALESCE(total_spent_mmk, 0)
            FROM customers
            {where_sql}
            ORDER BY COALESCE(wallet_balance_mmk, 0) DESC, COALESCE(total_spent_mmk, 0) DESC, COALESCE(last_order_at, created_at, '') DESC
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        )).fetchall()

    hdr = (
        f"👥 <b>Mini App Users</b> ({page}/{total_pages} · {total_matched} shown)\n"
        f"• Total Users: <b>{total_all:,}</b> | Total Wallet Liability: <code>{total_wallet_all:,} Ks</code>"
    )
    if q:
        hdr += f"\n• Filter: <code>{html.escape(q)}</code>"
    lines = [hdr, ""]
    if not rows:
        lines.append("<i>No matching users found.</i>")
    else:
        for uid, uname, fname, w_bal, t_ord, t_rbx, t_mmk in rows:
            u_str = f"@{html.escape(uname)}" if uname else html.escape((fname or "User")[:20])
            lines.append(
                f"• {u_str} (<code>{uid}</code>) — 💰 <code>{int(w_bal or 0):,}</code> | "
                f"{int(t_ord or 0)} ord · {int(t_rbx or 0):,} R$ · {int(t_mmk or 0):,} Ks"
            )
    lines.append("\n<i>Tip: <code>/cust @user</code> · <code>/setbal @user 10000</code> · <code>/addbal @user +5000</code></i>")

    safe_q = re.sub(r"[^A-Za-z0-9_]", "", q)[:20]
    nav_row = []
    if page > 1:
        nav_row.append(InlineKeyboardButton("⬅️ Prev", callback_data=f"appusers:{page-1}:{safe_q}"))
    nav_row.append(InlineKeyboardButton(f"🔄 {page}/{total_pages}", callback_data=f"appusers:{page}:{safe_q}"))
    if page < total_pages:
        nav_row.append(InlineKeyboardButton("Next ➡️", callback_data=f"appusers:{page+1}:{safe_q}"))
    markup = InlineKeyboardMarkup([nav_row]) if total_pages > 1 or q else None
    text_out = "\n".join(lines)

    if is_edit:
        await target.edit_message_text(text_out, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text_out, parse_mode="HTML", reply_markup=markup)


async def cmd_appusers(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    page = 1
    q = ""
    if args:
        if args[0].isdigit() and len(args[0]) <= 3:
            page = int(args[0])
            q = " ".join(args[1:]).strip()
        else:
            q = " ".join(args).strip()
    await render_appusers_view(update.message, page=page, query_str=q, is_edit=False)
def build_vouch_star_keyboard(ref_id: str | None, review_url: str) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    star_row = [
        InlineKeyboardButton(f"⭐ {i}", callback_data=f"vouch_star:{i}:{safe_ref}")
        for i in range(1, 6)
    ]
    rows = [star_row]
    if is_valid_http_url(review_url):
        rows.append([InlineKeyboardButton("💬 Comment on Post", url=review_url)])
    return InlineKeyboardMarkup(rows)


def build_vouch_followup_keyboard(stars: int, ref_id: str | None) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"✅ Post Rating Only ({stars}★)", callback_data=f"vouch_submit:{stars}:{safe_ref}")],
    ])


def build_vouch_confirm_keyboard(stars: int, ref_id: str | None) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Confirm & Post Review", callback_data=f"vouch_confirm:{stars}:{safe_ref}")],
        [InlineKeyboardButton(f"⭐ Post Stars Only ({stars}★)", callback_data=f"vouch_submit:{stars}:{safe_ref}")],
    ])


def build_low_rating_prompt_keyboard(ref_id: str | None) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Change Rating", callback_data=f"vouch_reselect:{safe_ref}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"vouch_cancel:{safe_ref}"),
        ]
    ])


def build_low_rating_confirm_keyboard(stars: int, ref_id: str | None) -> InlineKeyboardMarkup:
    safe_ref = (ref_id or "NONE").strip()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📩 Send Feedback to Admin", callback_data=f"vouch_feedback:{stars}:{safe_ref}")],
        [
            InlineKeyboardButton("🔄 Change Rating", callback_data=f"vouch_reselect:{safe_ref}"),
            InlineKeyboardButton("❌ Cancel", callback_data=f"vouch_cancel:{safe_ref}"),
        ],
    ])


def _cancel_vouch_timer(chat_id: int):
    task = vouch_timeout_tasks.pop(chat_id, None)
    if task and not task.done():
        task.cancel()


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
    """Posts a formatted 4-5 star customer review reply under the linked Discussion Group review post."""
    star_icons = _render_premium_stars(stars)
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
    if clean_quote:
        comment_html = (
            f"{star_icons} ({int(stars)}/5)\n\n"
            f"<blockquote>{html.escape(clean_quote)}</blockquote>\n\n"
            f"{PREMIUM_MONEY_TAG} Item: {item_disp}\n"
            f"{PREMIUM_BUYER_TAG} Buyer: {buyer_disp}"
        )
    else:
        comment_html = (
            f"{star_icons} ({int(stars)}/5)\n\n"
            f"{PREMIUM_MONEY_TAG} Item: {item_disp}\n"
            f"{PREMIUM_BUYER_TAG} Buyer: {buyer_disp}"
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
            await notify_ops_error(bot, "VOUCH_POST", "Failed to post public vouch to discussion group", str(e))

    ops_chat = await get_ops_chat_id()
    if ops_chat:
        status_note = "✅ <i>Posted to Review Thread</i>" if posted else "⚠️ <i>Not posted to group yet — reply <code>/setvouchpost</code> to your review post in the discussion group!</i>"
        try:
            await bot.send_message(
                chat_id=ops_chat,
                text=f"🌟 <b>New Customer Review Received</b>\n\n{comment_html}\n\n{status_note}",
                parse_mode="HTML",
                disable_web_page_preview=True,
            )
        except Exception:
            pass

    return posted


async def _send_private_low_rating_alert(bot, state: dict, reason_text: str):
    """Routes a confirmed 1-3 star customer feedback privately to Ops Noti Group (NEVER publicly)."""
    stars = int(state.get("stars", 1))
    ref_id = state.get("ref_id") or "N/A"
    roblox_user = state.get("roblox_user") or "N/A"
    robux_amount = int(state.get("robux_amount") or 0)
    b_uid = int(state.get("buyer_uid") or 0)
    b_uname = (state.get("buyer_username") or "").strip().lstrip("@")
    b_fname = (state.get("buyer_name") or "").strip()

    if b_uname:
        buyer_lbl = f"@{html.escape(b_uname)}"
        if b_fname:
            buyer_lbl += f" ({html.escape(b_fname)})"
    else:
        buyer_lbl = html.escape(b_fname or str(b_uid or "Customer"))

    star_str = "⭐" * max(1, min(3, stars))
    alert_text = (
        f"🛟 <b>Private Customer Feedback ({star_str} {stars}/5)</b>\n\n"
        f"• <b>Buyer:</b> {buyer_lbl} (<code>{b_uid}</code>)\n"
        f"• <b>Order Ref:</b> <code>{html.escape(ref_id)}</code>\n"
        f"• <b>Roblox:</b> <code>{html.escape(roblox_user)}</code> ({robux_amount:,} R$)\n\n"
        f"<b>Reason:</b>\n<blockquote>{html.escape(reason_text)}</blockquote>\n\n"
        "<i>Kept private (not posted to public vouch channel).</i>"
    )

    ops_chat = await get_ops_chat_id()
    if ops_chat:
        try:
            await bot.send_message(chat_id=ops_chat, text=alert_text, parse_mode="HTML", disable_web_page_preview=True)
        except Exception as e:
            print(f"[LOW RATING ALERT ERR to {ops_chat}] {e}")


async def _finalize_low_rating_feedback(bot, chat_id: int) -> bool:
    """Records a 1-3 star reason privately in DB and routes to Admin / Noti Group (never public)."""
    state = pending_vouch_reviews.get(chat_id)
    if not state or state.get("submitted"):
        return False

    reason_text = (state.get("draft_text") or "").strip()
    if not reason_text:
        return False

    state["submitted"] = True
    review_key = state.get("review_key")
    if review_key:
        submitted_vouch_keys.add(review_key)
    pending_vouch_reviews.pop(chat_id, None)
    _cancel_vouch_timer(chat_id)

    stars = int(state.get("stars", 1))
    b_uid = int(state.get("buyer_uid") or chat_id)
    b_uname = state.get("buyer_username", "")
    b_fname = state.get("buyer_name", "")
    ref_id = state.get("ref_id", "")
    b_conn_id = state.get("b_conn_id")
    prompt_mid = state.get("prompt_msg_id")
    confirm_mid = state.get("confirm_msg_id")

    inserted = await record_customer_vouch(
        tg_user_id=b_uid,
        stars=stars,
        review_text=reason_text,
        username=b_uname,
        full_name=b_fname,
        ref_id=ref_id,
        is_public=False,
    )
    if not inserted:
        return True
    await _send_private_low_rating_alert(bot, state, reason_text)

    thanks_private = (
        "🙏 <b>အကြံပြုချက် လက်ခံရရှိပါပြီဗျ!</b>\n\n"
        "အဆင်မပြေဖြစ်ခဲ့ရတဲ့အတွက် တောင်းပန်ပါတယ်ဗျ။ Admin ထံ တိုက်ရိုက်ပေးပို့ပြီးဖြစ်၍ အမြန်ဆုံးစစ်ဆေးဖြေရှင်းပေးပါမည် 💙"
    )

    if confirm_mid and prompt_mid and confirm_mid != prompt_mid:
        try:
            kw = {"chat_id": chat_id, "message_id": prompt_mid, "reply_markup": None}
            if b_conn_id:
                kw["business_connection_id"] = b_conn_id
            await bot.edit_message_reply_markup(**kw)
        except Exception:
            pass

    target_edit_mid = confirm_mid or prompt_mid
    edited = False
    if target_edit_mid:
        try:
            edit_kw = {
                "chat_id": chat_id,
                "message_id": target_edit_mid,
                "text": thanks_private,
                "parse_mode": "HTML",
                "reply_markup": None,
            }
            if b_conn_id:
                edit_kw["business_connection_id"] = b_conn_id
            await bot.edit_message_text(**edit_kw)
            edited = True
        except Exception:
            pass

    if not edited:
        try:
            send_kw = {"chat_id": chat_id, "text": thanks_private, "parse_mode": "HTML"}
            if b_conn_id:
                send_kw["business_connection_id"] = b_conn_id
            await bot.send_message(**send_kw)
        except Exception:
            pass
    return True


async def _finalize_and_post_vouch(bot, chat_id: int, use_text: bool = False) -> bool:
    """Marks a 4-5 star pending review submitted once, records it, posts publicly, and updates DM."""
    state = pending_vouch_reviews.get(chat_id)
    if not state or state.get("submitted"):
        return False

    stars = int(state.get("stars", 5))
    # Hard safety guard: never publicly auto-post 1-3 star ratings
    if stars <= 3:
        return False

    state["submitted"] = True
    review_key = state.get("review_key")
    if review_key:
        submitted_vouch_keys.add(review_key)
    pending_vouch_reviews.pop(chat_id, None)
    _cancel_vouch_timer(chat_id)

    review_text = (state.get("draft_text", "") if use_text else "").strip()
    robux_amount = int(state.get("robux_amount", 0))
    method = state.get("method", "PLUS")
    ref_id = state.get("ref_id", "")
    b_uid = int(state.get("buyer_uid") or chat_id)
    b_uname = state.get("buyer_username", "")
    b_fname = state.get("buyer_name", "")
    b_conn_id = state.get("b_conn_id")
    prompt_mid = state.get("prompt_msg_id")
    confirm_mid = state.get("confirm_msg_id")

    inserted = await record_customer_vouch(
        tg_user_id=b_uid,
        stars=stars,
        review_text=review_text,
        username=b_uname,
        full_name=b_fname,
        ref_id=ref_id,
        is_public=True,
    )
    if not inserted:
        dup_thanks = "✅ <b>ဤအော်ဒါအတွက် Review ပေးပို့ပြီးသား ဖြစ်ပါတယ်ဗျ 🙏</b>\nအချိန်ပေးပြီး အားပေးသည့်အတွက် ကျေးဇူးတင်ပါတယ်!"
        if confirm_mid or prompt_mid:
            try:
                kw = {"chat_id": chat_id, "message_id": confirm_mid or prompt_mid, "text": dup_thanks, "parse_mode": "HTML", "reply_markup": None}
                if b_conn_id:
                    kw["business_connection_id"] = b_conn_id
                await bot.edit_message_text(**kw)
            except Exception:
                pass
        return True
    await post_vouch_to_discussion_group(
        bot,
        stars=stars,
        review_text=review_text,
        buyer_uid=b_uid,
        buyer_username=b_uname,
        buyer_name=b_fname,
        robux_amount=robux_amount,
        method=method,
    )

    star_premium = _render_premium_stars(stars)
    done_thanks = (
        f"{PREMIUM_THUMBS_TAG} Review ပေးပို့ပြီးပါပြီ ({star_premium})!\n\n"
        f"အချိန်ပေးပြီး Review ရေးပေးသည့်အတွက် အထူးကျေးဇူးတင်ပါတယ်ဗျ {PREMIUM_MAIL_TAG}"
    )

    if confirm_mid and prompt_mid and confirm_mid != prompt_mid:
        try:
            kw = {"chat_id": chat_id, "message_id": prompt_mid, "reply_markup": None}
            if b_conn_id:
                kw["business_connection_id"] = b_conn_id
            await bot.edit_message_reply_markup(**kw)
        except Exception:
            pass

    target_edit_mid = confirm_mid or prompt_mid
    edited = False
    if target_edit_mid:
        try:
            edit_kwargs = {
                "chat_id": chat_id,
                "message_id": target_edit_mid,
                "text": done_thanks,
                "parse_mode": "HTML",
                "reply_markup": None,
                "disable_web_page_preview": True,
            }
            if b_conn_id:
                edit_kwargs["business_connection_id"] = b_conn_id
            await bot.edit_message_text(**edit_kwargs)
            edited = True
        except Exception:
            pass

    if not edited:
        try:
            send_kwargs = {
                "chat_id": chat_id,
                "text": done_thanks,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            }
            if b_conn_id:
                send_kwargs["business_connection_id"] = b_conn_id
            await bot.send_message(**send_kwargs)
        except Exception:
            pass

    return True


async def _auto_submit_star_only_worker(bot, chat_id: int, review_key: str, delay_seconds: int = 900):
    """Auto-posts 4-5 star rating if customer taps stars and does not complete review within 15 mins."""
    try:
        await asyncio.sleep(delay_seconds)
        state = pending_vouch_reviews.get(chat_id)
        if state and state.get("review_key") == review_key and not state.get("submitted"):
            if int(state.get("stars", 0)) >= 4:
                await _finalize_and_post_vouch(bot, chat_id, use_text=False)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        print(f"[AUTO VOUCH TIMEOUT ERR] {e}")


async def handle_vouch_callback(query, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Handles vouch_star:*, vouch_submit:*, vouch_confirm:*, vouch_feedback:*, vouch_reselect:*, vouch_cancel:*."""
    data = query.data or ""
    if not data.startswith("vouch_"):
        return False

    msg = query.message
    chat_id = msg.chat_id if msg else query.from_user.id
    b_conn_id = getattr(msg, "business_connection_id", None) if msg else None
    from_u = query.from_user
    clicker_id = from_u.id if from_u else chat_id
    f_id = await get_friend_id()

    chat_obj = msg.chat if msg else None
    if (is_admin(clicker_id) or (f_id > 0 and clicker_id == f_id)) and chat_obj and chat_obj.id != clicker_id:
        buyer_uid = chat_obj.id
        buyer_uname = chat_obj.username or ""
        buyer_fname = f"{chat_obj.first_name or ''} {chat_obj.last_name or ''}".strip()
    else:
        buyer_uid = clicker_id
        buyer_uname = (from_u.username or "") if from_u else ""
        buyer_fname = (
            f"{from_u.first_name or ''} {from_u.last_name or ''}".strip()
            if from_u
            else ""
        )

    # 0. Reselect stars (in case of accidental 1-3 star tap) or Cancel
    if data.startswith("vouch_reselect:"):
        ref_id = data.split(":", 1)[1]
        ref_clean = ref_id if ref_id != "NONE" else ""
        pending_vouch_reviews.pop(chat_id, None)
        _cancel_vouch_timer(chat_id)
        try:
            await query.answer("ကြယ်အရေအတွက် ပြန်ရွေးပေးပါ ⭐")
        except Exception:
            pass
        review_url = await get_config('vouch_post_url', REVIEW_POST_URL) or REVIEW_POST_URL
        raw_template = await get_config('order_done_text', DEFAULT_DONE_MESSAGE)
        final_html = render_custom_emojis(raw_template.strip() or DEFAULT_DONE_MESSAGE)
        markup = build_vouch_star_keyboard(ref_clean or None, review_url)
        try:
            edit_kw = {"text": final_html, "parse_mode": "HTML", "reply_markup": markup, "disable_web_page_preview": True}
            if b_conn_id and msg:
                edit_kw["business_connection_id"] = b_conn_id
                await context.bot.edit_message_text(chat_id=chat_id, message_id=msg.message_id, **edit_kw)
            else:
                await query.edit_message_text(**edit_kw)
        except Exception:
            pass
        return True

    if data.startswith("vouch_cancel:"):
        pending_vouch_reviews.pop(chat_id, None)
        _cancel_vouch_timer(chat_id)
        try:
            await query.answer("ပယ်ဖျက်ပြီးပါပြီ")
        except Exception:
            pass
        try:
            edit_kw = {"text": "အဆင်ပြေပါတယ်ဗျ 🙏 လိုအပ်တာရှိရင် အချိန်မရွေး စာပို့မေးမြန်းနိုင်ပါတယ်ဗျ။", "parse_mode": "HTML", "reply_markup": None}
            if b_conn_id and msg:
                edit_kw["business_connection_id"] = b_conn_id
                await context.bot.edit_message_text(chat_id=chat_id, message_id=msg.message_id, **edit_kw)
            else:
                await query.edit_message_text(**edit_kw)
        except Exception:
            pass
        return True

    # 1. Customer (or Admin) tapped 1..5 stars
    if data.startswith("vouch_star:"):
        parts = data.split(":", 2)
        if len(parts) < 3 or not parts[1].isdigit():
            await query.answer("Invalid rating.")
            return True

        stars = max(1, min(5, int(parts[1])))
        ref_id = parts[2] if parts[2] != "NONE" else ""
        review_key = f"ref_{ref_id}" if ref_id else f"msg_{chat_id}_{msg.message_id if msg else 0}"

        if review_key in submitted_vouch_keys:
            try:
                await query.answer("Review ပေးပို့ပြီးသား ဖြစ်ပါတယ်ဗျ 🙏", show_alert=True)
            except Exception:
                pass
            return True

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

        _cancel_vouch_timer(chat_id)
        is_low = stars <= 3
        pending_vouch_reviews[chat_id] = {
            "review_key": review_key,
            "stars": stars,
            "is_low_rating": is_low,
            "ref_id": ref_id,
            "roblox_user": roblox_user,
            "robux_amount": int(robux_amount or 0),
            "method": method or "PLUS",
            "buyer_uid": buyer_uid,
            "buyer_username": buyer_uname,
            "buyer_name": buyer_fname,
            "b_conn_id": b_conn_id,
            "prompt_msg_id": msg.message_id if msg else None,
            "confirm_msg_id": None,
            "draft_text": "",
            "submitted": False,
            "expires_at": time.time() + (1800 if is_low else 900),
        }

        if not is_low:
            # 4-5 stars: keep 15-minute auto-submit timer
            vouch_timeout_tasks[chat_id] = asyncio.create_task(
                _auto_submit_star_only_worker(context.bot, chat_id, review_key, delay_seconds=900)
            )
            try:
                await query.answer(f"⭐ {stars}/5 ရွေးချယ်ပြီးပါပြီ!")
            except Exception:
                pass
            star_premium = _render_premium_stars(stars)
            followup_text = (
                f"{star_premium} ({stars}/5) ရွေးချယ်ပေးသည့်အတွက် ကျေးဇူးတင်ပါတယ်ဗျ\n\n"
                f"ကိုယ်ရေးချင်တဲ့ Review ကိုဒီ chat ထဲမှာပဲပို့ပေးပါဗျ၊ စာမရေးဘဲ အောက်ကခလုတ်ကိုနှိပ်ပြီး Star Rating သီးသန့်ပေးနိုင်ပါတယ် {PREMIUM_THUMBS_TAG}"
            )
            markup = build_vouch_followup_keyboard(stars, ref_id or "NONE")
        else:
            # 1-3 stars: NO timer, NO public post — ask customer to confirm & explain what went wrong
            try:
                await query.answer(f"⭐ {stars}/5 — အကြောင်းအရာလေး ရေးပေးပါဗျ")
            except Exception:
                pass
            followup_text = (
                f"😔 <b>{stars}/5 ကြယ် ရွေးချယ်ထားပါတယ်</b>\n\n"
                "အဆင်မပြေဖြစ်ခဲ့တာရှိရင် ကျွန်တော်တို့ ပြန်ပြင်ပေးနိုင်အောင် <b>ဘာအဆင်မပြေဖြစ်ခဲ့လဲ</b> ဆိုတာ ဒီ chat ထဲမှာ အတိုချုပ် ရေးပို့ပေးပါနော် 🙏\n\n"
                "<i>(မှားနှိပ်မိတာဆိုရင် အောက်က ခလုတ်နဲ့ ကြယ်ပြန်ရွေးနိုင်ပါတယ်)</i>"
            )
            markup = build_low_rating_prompt_keyboard(ref_id or "NONE")

        try:
            edit_kwargs = {
                "text": followup_text,
                "parse_mode": "HTML",
                "reply_markup": markup,
                "disable_web_page_preview": True,
            }
            if b_conn_id and msg:
                edit_kwargs["business_connection_id"] = b_conn_id
                await context.bot.edit_message_text(chat_id=chat_id, message_id=msg.message_id, **edit_kwargs)
            else:
                await query.edit_message_text(**edit_kwargs)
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

    # 2. Customer (or Admin) tapped "Send Feedback to Admin" (1-3 stars)
    if data.startswith("vouch_feedback:"):
        state = pending_vouch_reviews.get(chat_id)
        if not state or state.get("submitted"):
            try:
                await query.answer("Feedback ပေးပို့ပြီးသား ဖြစ်ပါတယ်ဗျ 🙏", show_alert=True)
            except Exception:
                pass
            return True
        if not is_admin(clicker_id) and clicker_id not in (buyer_uid, chat_id):
            try:
                await query.answer("Unauthorized.", show_alert=True)
            except Exception:
                pass
            return True
        try:
            await query.answer("📩 Admin ထံ ပေးပို့ပြီးပါပြီ!")
        except Exception:
            pass
        await _finalize_low_rating_feedback(context.bot, chat_id)
        return True

    # 3. Customer (or Admin) tapped "Post Rating Only (X★)" (4-5 stars only)
    if data.startswith("vouch_submit:"):
        parts = data.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            cb_stars = max(1, min(5, int(parts[1])))
            ref_id = parts[2] if parts[2] != "NONE" else ""
        else:
            cb_stars = 5
            ref_id = parts[1] if len(parts) > 1 and parts[1] != "NONE" else ""

        if cb_stars <= 3:
            try:
                await query.answer("Please type a short reason so Admin can help!", show_alert=True)
            except Exception:
                pass
            return True

        review_key = f"ref_{ref_id}" if ref_id else f"msg_{chat_id}_{msg.message_id if msg else 0}"
        state = pending_vouch_reviews.get(chat_id)
        if review_key in submitted_vouch_keys or (state and state.get("submitted")):
            try:
                await query.answer("Review ပေးပို့ပြီးသား ဖြစ်ပါတယ်ဗျ 🙏", show_alert=True)
            except Exception:
                pass
            return True

        if not is_admin(clicker_id) and clicker_id not in (buyer_uid, chat_id):
            try:
                await query.answer("Unauthorized.", show_alert=True)
            except Exception:
                pass
            return True

        if not state:
            robux_amount = 0
            method = "PLUS"
            if ref_id:
                async with aiosqlite.connect(DB_PATH) as db:
                    cur = await db.execute(
                        "SELECT robux_amount, COALESCE(method, 'PLUS') FROM orders WHERE ref_id = ?",
                        (ref_id,)
                    )
                    r = await cur.fetchone()
                    if r:
                        robux_amount, method = r
            pending_vouch_reviews[chat_id] = {
                "review_key": review_key,
                "stars": cb_stars,
                "is_low_rating": False,
                "ref_id": ref_id,
                "robux_amount": int(robux_amount or 0),
                "method": method,
                "buyer_uid": buyer_uid,
                "buyer_username": buyer_uname,
                "buyer_name": buyer_fname,
                "b_conn_id": b_conn_id,
                "prompt_msg_id": msg.message_id if msg else None,
                "confirm_msg_id": None,
                "draft_text": "",
                "submitted": False,
                "expires_at": time.time() + 60,
            }

        try:
            await query.answer("✅ Review ပေးပို့ပြီးပါပြီ!")
        except Exception:
            pass

        await _finalize_and_post_vouch(context.bot, chat_id, use_text=False)
        return True

    # 4. Customer (or Admin) tapped "Confirm & Post Review" (4-5 stars only)
    if data.startswith("vouch_confirm:"):
        parts = data.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            ref_id = parts[2] if parts[2] != "NONE" else ""
        else:
            ref_id = parts[1] if len(parts) > 1 and parts[1] != "NONE" else ""
        review_key = f"ref_{ref_id}" if ref_id else f"msg_{chat_id}_{msg.message_id if msg else 0}"

        state = pending_vouch_reviews.get(chat_id)
        if review_key in submitted_vouch_keys or not state or state.get("submitted"):
            try:
                await query.answer("Review ပေးပို့ပြီးသား ဖြစ်ပါတယ်ဗျ 🙏", show_alert=True)
            except Exception:
                pass
            return True

        if not is_admin(clicker_id) and clicker_id not in (buyer_uid, chat_id):
            try:
                await query.answer("Unauthorized.", show_alert=True)
            except Exception:
                pass
            return True

        if int(state.get("stars", 5)) <= 3:
            try:
                await query.answer("📩 Admin ထံ ပေးပို့ပြီးပါပြီ!")
            except Exception:
                pass
            await _finalize_low_rating_feedback(context.bot, chat_id)
            return True

        try:
            await query.answer("✅ Review တင်ပြီးပါပြီ!")
        except Exception:
            pass

        await _finalize_and_post_vouch(context.bot, chat_id, use_text=True)
        return True

    return False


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
        "✅ <b>Review Comment Thread Linked!</b>\n\n"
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
    item_label: str = "",
    source: str = "TELEGRAM",
    promo_tag: str = "",
    bonus_robux: int = 0,
):
    if not chat_id or not await is_feature_enabled('toggle_dm_done_message'):
        return False
    dm_chat_id = await resolve_telegram_dm_chat_id(int(chat_id))
    if not is_telegram_uid(dm_chat_id):
        return False
    chat_id = dm_chat_id

    shop_name = await get_shop_name()
    if ref_id and roblox_user and (robux_amount or item_label) and sale_price:
        try:
            done_banner = await generate_order_receipt_image(
                ref_id, roblox_user, robux_amount or 0, sale_price, status="COMPLETED", method=method, shop_name=shop_name, bot=bot, item_label=item_label,
                promo_tag=promo_tag, bonus_robux=bonus_robux,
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
            await notify_ops_error(bot, "RECEIPT_GEN", f"Done banner failed for {ref_id} (chat {chat_id})", str(e_img))

    # Mini App orders are rated exclusively inside the Mini App (prevents duplicate review collisions!)
    if str(source or "").upper().strip() == "MINIAPP":
        ma_url = (await get_config("miniapp_url", "")).strip()
        markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("📱 View Order & Rate in App", web_app=WebAppInfo(url=ma_url))]])
            if is_valid_http_url(ma_url) and ma_url.startswith("https://")
            else None
        )
        safe_ref = html.escape(ref_id or "")
        safe_item = html.escape(item_label or (f"{int(robux_amount):,} Robux" if robux_amount else "Order"))
        final_html = (
            f"✅ <b>Order Completed!</b>\n\n"
            f"• <b>Ref:</b> <code>{safe_ref}</code>\n"
            f"• <b>Item:</b> {safe_item}\n\n"
            f"<i>Open the app below to view your receipt &amp; rate your order for Wallet cashback!</i>"
        )
    else:
        review_url = await get_config('vouch_post_url', REVIEW_POST_URL) or REVIEW_POST_URL
        raw_template = await get_config('order_done_text', DEFAULT_DONE_MESSAGE)
        cleaned_lines = [
            ln for ln in raw_template.splitlines()
            if not (review_url and review_url in ln)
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
        print(f"[DONE REVIEW MSG ERR] {e}")
        await notify_ops_error(bot, "DM_DELIVERY", f"Done review DM failed for {ref_id or chat_id}", str(e))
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
    method: str = "PLUS",
    promo_tag: str = "",
    bonus_robux: int = 0,
):
    if not chat_id or not await is_feature_enabled('toggle_dm_done_message'):
        return False
    dm_chat_id = await resolve_telegram_dm_chat_id(int(chat_id))
    if not is_telegram_uid(dm_chat_id):
        return False
    chat_id = dm_chat_id

    shop_name = await get_shop_name()
    if ref_id and roblox_user and delivered_amount and sale_price:
        try:
            partial_banner = await generate_order_receipt_image(
                ref_id, roblox_user, delivered_amount, sale_price, status="PARTIAL", method=method, shop_name=shop_name, bot=bot,
                promo_tag=promo_tag, bonus_robux=bonus_robux,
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
            await notify_ops_error(bot, "RECEIPT_GEN", f"Partial banner failed for {ref_id}", str(e_img))

    safe_ref = html.escape(ref_id or "")

    partial_text = (
        f"<tg-emoji emoji-id='5451882707875276247'>🕯</tg-emoji> <b>Order တစ်စိတ်တစ်ပိုင်း ပို့ဆောင်ပြီးပါပြီ (Partial Delivery)</b>\n"
        f"\n"
        f" Ref: <code>{safe_ref}</code>\n"
        f"<tg-emoji emoji-id='5958332478186851994'>✅</tg-emoji> Completed: <b>{delivered_amount:,} R$ / {total_amount:,} R$</b>\n"
        f"<tg-emoji emoji-id='5444856076954520455'>🧾</tg-emoji> Remainder: <b>{rem_amount:,} R$</b>\n\n"
        f"<i>Roblox Plus မှာ ၁ ရက်လျှင် 500 R$ / ၁ လလျှင် 1,000 R$ ကန့်သတ်ချက်ရှိပါသည်။ "
        f"Limit ပြန်ပွင့်သည်နှင့် ကျန် Robux ကို ဆက်လက်ပို့ဆောင်ပေးပါမည်။ "
        f"App အော်ဒါဖြစ်ပါက အော်ဒါထဲဝင်၍ ကျန်ရှိသော ပမာဏကို AShop Wallet သို့ ပြန်အမ်းရန် ပယ်ဖျက်နိုင်ပါသည်။</i>"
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
        await notify_ops_error(bot, "DM_DELIVERY", f"Partial delivery DM failed for {ref_id or chat_id}", str(e))
        return False

# ==========================================
# PARTIAL ORDER REFUND CLOSER & ORDER EDITOR
# ==========================================
async def close_partial_order_with_refund(
    bot,
    ref_id: str | None = None,
    refund_mmk_override: int | None = None,
    target_chat_id: int | None = None,
    target_bconn_id: str | None = None,
    credit_to_wallet: bool = False,
    cancel_bshop_first: bool = True,
    actor_id: int = 0,
    reason: str = "",
) -> tuple[bool, str]:
    """
    Closes a PARTIAL (or PENDING) order when the customer wants a refund for the remaining Robux.
    Optionally cancels any active BShop waiting order FIRST (prevents double-delivery) and
    atomically credits the refund amount to the buyer's AShop Wallet (idempotent ledger ref).
    Leaves Partner Debt untouched.
    """
    # Step 1: Pre-check and cancel active BShop supplier order BEFORE DB write lock
    bshop_cancelled_note = ""
    if cancel_bshop_first and is_bshop_configured(require_secret=True):
        pre_sup_no = ""
        pre_sup_status = ""
        pre_ref = ""
        async with open_db() as db_pre:
            if ref_id:
                clean_pre = ref_id.strip()
                if not clean_pre.startswith("#"):
                    clean_pre = f"#{clean_pre}"
                pre_row = await (await db_pre.execute(
                    "SELECT ref_id, COALESCE(supplier, ''), COALESCE(supplier_order_number, ''), COALESCE(supplier_status, ''), status "
                    "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
                    (clean_pre, ref_id.strip()),
                )).fetchone()
            elif target_chat_id:
                pre_row = await (await db_pre.execute(
                    "SELECT ref_id, COALESCE(supplier, ''), COALESCE(supplier_order_number, ''), COALESCE(supplier_status, ''), status "
                    "FROM orders WHERE customer_chat_id = ? AND status IN ('PARTIAL', 'PENDING') ORDER BY start_time DESC LIMIT 1",
                    (target_chat_id,),
                )).fetchone()
            else:
                pre_row = await (await db_pre.execute(
                    "SELECT ref_id, COALESCE(supplier, ''), COALESCE(supplier_order_number, ''), COALESCE(supplier_status, ''), status "
                    "FROM orders WHERE status = 'PARTIAL' ORDER BY start_time DESC LIMIT 1"
                )).fetchone()
            if pre_row and str(pre_row[4] or "").upper() != "COMPLETED":
                pre_ref = str(pre_row[0] or "")
                pre_sup = str(pre_row[1] or "").upper().strip()
                pre_sup_no = str(pre_row[2] or "").strip() if pre_sup == "BSHOP" else ""
                pre_sup_status = str(pre_row[3] or "").lower().strip()

        if pre_sup_no and pre_sup_status not in ("completed", "cancelled", "canceled", "refunded"):
            try:
                await bshop_cancel_order(pre_sup_no)
                bshop_cancelled_note = (reason or "Cancelled & refunded remainder")[:280]
            except BShopAPIError as e_bc:
                ec = str(e_bc.error_code or "").upper()
                if ec == "PLUS_BEING_SENT":
                    return False, (
                        f"⏳ BShop staff is actively sending <code>{html.escape(pre_ref or pre_sup_no)}</code> right now "
                        "(<code>PLUS_BEING_SENT</code>). Cannot cancel to prevent double-delivery."
                    )
                if ec in ("ORDER_ALREADY_COMPLETED", "ALREADY_COMPLETED"):
                    return False, f"ℹ️ BShop already completed <code>{html.escape(pre_sup_no)}</code>. Sync the order instead of refunding."
                if ec in ("ORDER_ALREADY_CANCELLED", "ORDER_ALREADY_CANCELED", "ALREADY_CANCELLED", "ORDER_NOT_FOUND"):
                    bshop_cancelled_note = (reason or f"Supplier already {ec.lower()}")[:280]
                else:
                    return False, f"❌ Could not cancel BShop order <code>{html.escape(pre_sup_no)}</code> ({html.escape(ec)}): {html.escape(e_bc.friendly_message())}"
            except Exception as e_bc:
                return False, f"❌ Failed to reach BShop before cancelling <code>{html.escape(pre_sup_no)}</code>: {html.escape(str(e_bc)[:180])}"

    new_wallet_bal: int | None = None
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            if ref_id:
                clean_ref = ref_id.strip()
                if not clean_ref.startswith("#"):
                    clean_ref = f"#{clean_ref}"
                cur = await db.execute(
                    "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, duration_seconds, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(delivered_robux, 0), first_done_time, COALESCE(paused_seconds, 0), paused_at, COALESCE(item_label, ''), COALESCE(bonus_robux, 0), COALESCE(source, 'TELEGRAM') "
                    "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?)",
                    (clean_ref, ref_id.strip())
                )
                order = await cur.fetchone()
            elif target_chat_id:
                cur = await db.execute(
                    "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, duration_seconds, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(delivered_robux, 0), first_done_time, COALESCE(paused_seconds, 0), paused_at, COALESCE(item_label, ''), COALESCE(bonus_robux, 0), COALESCE(source, 'TELEGRAM') "
                    "FROM orders WHERE customer_chat_id = ? AND status IN ('PARTIAL', 'PENDING') ORDER BY start_time DESC LIMIT 1",
                    (target_chat_id,)
                )
                order = await cur.fetchone()
            else:
                cur = await db.execute(
                    "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, duration_seconds, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(delivered_robux, 0), first_done_time, COALESCE(paused_seconds, 0), paused_at, COALESCE(item_label, ''), COALESCE(bonus_robux, 0), COALESCE(source, 'TELEGRAM') "
                    "FROM orders WHERE status = 'PARTIAL' ORDER BY start_time DESC LIMIT 1"
                )
                order = await cur.fetchone()

            if not order:
                await db.rollback()
                return False, "❌ No active partial/pending order found to refund."

            (
                o_ref, o_cust, o_rblx, orig_rbx, orig_sale, orig_cost,
                st_time, dur_sec, o_status, o_method, db_chat_id, db_bconn_id,
                deliv_rbx, first_done_iso, p_secs, p_at, o_item_lbl, o_bonus_rbx, o_source
            ) = order

            if o_status == "COMPLETED":
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(o_ref)}</code> is already completed."

            delivered = int(deliv_rbx or 0)
            rem_rbx = max(0, int(orig_rbx) - delivered)
            if rem_rbx <= 0:
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(o_ref)}</code> has 0 remaining Robux to refund."

            if refund_mmk_override is not None:
                refund_mmk = max(0, int(refund_mmk_override))
            else:
                paid_base = max(0, int(orig_rbx) - int(o_bonus_rbx or 0))
                if paid_base > 0 and delivered < paid_base:
                    unfulfilled_paid = paid_base - delivered
                    refund_mmk = int(round(int(orig_sale) * (unfulfilled_paid / float(paid_base))))
                else:
                    kept_sale_est = int(round(orig_sale * (delivered / orig_rbx))) if orig_rbx > 0 else 0
                    refund_mmk = max(0, int(orig_sale) - kept_sale_est)

            kept_sale = max(0, int(orig_sale) - refund_mmk)
            adj_cost = (
                int(round(int(orig_cost) * (delivered / float(orig_rbx))))
                if (int(orig_rbx or 0) > 0 and delivered < int(orig_rbx))
                else int(orig_cost)
            )
            adj_profit = kept_sale - adj_cost

            now_dt = now_mmt()
            if dur_sec is not None:
                final_dur = int(dur_sec)
            else:
                final_dur = _calc_active_duration_seconds(st_time, now_dt, paused_seconds=p_secs, paused_at_str=p_at)

            upd = await db.execute('''
                UPDATE orders
                SET robux_amount = ?, delivered_robux = ?, sale_price = ?, cost_price = ?, profit = ?,
                    end_time = ?, duration_seconds = ?, first_done_time = COALESCE(first_done_time, ?),
                    paused_at = NULL, status = 'COMPLETED',
                    supplier_status = CASE WHEN ? != '' THEN 'cancelled' ELSE supplier_status END,
                    supplier_error = CASE WHEN ? != '' THEN ? ELSE supplier_error END
                WHERE ref_id = ? AND status IN ('PARTIAL', 'PENDING', 'ON_HOLD')
            ''', (
                delivered, delivered, kept_sale, adj_cost, adj_profit,
                now_dt.isoformat(), final_dur, first_done_iso or now_dt.isoformat(),
                bshop_cancelled_note, bshop_cancelled_note, bshop_cancelled_note,
                o_ref,
            ))
            if upd.rowcount != 1:
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(o_ref)}</code> status already changed."

            # Atomic idempotent wallet refund credit when requested
            if credit_to_wallet and refund_mmk > 0 and db_chat_id and int(db_chat_id) > 0:
                w_note = (reason or f"Partial order {o_ref} remainder ({rem_rbx:,} R$) refund")[:180]
                new_wallet_bal = await credit_wallet_mmk(
                    db, int(db_chat_id), refund_mmk, "PARTIAL_ORDER_REFUND",
                    ref_id=o_ref, note=w_note, reverse_spent=True,
                )

            # Auto-restock undelivered remainder when finite stock is configured
            o_bucket = resolve_stock_bucket(o_method, item_label=o_item_lbl, robux_amount=int(orig_rbx or 0))
            restock_units = normalize_stock_units(o_bucket, rem_rbx)
            if restock_units > 0:
                await adjust_method_stock_qty(db, o_bucket, +restock_units)

            if db_chat_id and int(db_chat_id) > 0:
                if credit_to_wallet and refund_mmk > 0:
                    bal_suffix_en = f" New balance: {new_wallet_bal:,} Ks." if new_wallet_bal is not None else ""
                    bal_suffix_mm = f" လက်ကျန်: {new_wallet_bal:,} Ks။" if new_wallet_bal is not None else ""
                    en_msg = f"Delivered {delivered:,} R$. Remaining {rem_rbx:,} R$ ({refund_mmk:,} Ks) added to your AShop Wallet.{bal_suffix_en}"
                    mm_msg = f"{delivered:,} R$ ပို့ပြီး။ ကျန် {rem_rbx:,} R$ အတွက် {refund_mmk:,} Ks ကို AShop Wallet ထဲသို့ ပြန်အမ်းပြီးပါပြီ။{bal_suffix_mm}"
                elif credit_to_wallet and refund_mmk == 0:
                    en_msg = f"Order closed cleanly at {delivered:,} R$ delivered (remaining {rem_rbx:,} R$ settled)."
                    mm_msg = f"{delivered:,} R$ ပို့ဆောင်ပြီးဖြင့် အော်ဒါကို ပိတ်သိမ်းပေးလိုက်ပါပြီ။"
                else:
                    en_msg = f"Delivered {delivered:,} R$. Remaining {rem_rbx:,} R$ ({refund_mmk:,} Ks) refunded."
                    mm_msg = f"{delivered:,} R$ ပို့ပြီး။ ကျန် {rem_rbx:,} R$ ({refund_mmk:,} Ks) ပြန်အမ်းပြီး။"
                await add_user_notification(
                    int(db_chat_id), "ORDER_PARTIAL", o_ref,
                    f"Order Closed & Refunded ({o_ref})" if refund_mmk > 0 else f"Order Closed ({o_ref})",
                    f"အော်ဒါ ပိတ်သိမ်းပြီး ငွေပြန်အမ်းပြီး ({o_ref})" if refund_mmk > 0 else f"အော်ဒါ ပိတ်သိမ်းပြီး ({o_ref})",
                    en_msg, mm_msg,
                    deep_link_type="order", deep_link_id=o_ref, db=db,
                )
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    invalidate_config_cache()
    try:
        await log_app_event(
            "partial_order_closed", tg_user_id=int(db_chat_id or 0), ref_id=o_ref,
            detail={
                "delivered": delivered,
                "remaining": rem_rbx,
                "refund_mmk": refund_mmk,
                "credit_to_wallet": bool(credit_to_wallet),
                "actor_id": int(actor_id or 0),
                "reason": (reason or "")[:160],
            },
        )
    except Exception:
        pass

    dest_chat_id = target_chat_id or db_chat_id
    dest_bconn_id = target_bconn_id or db_bconn_id

    if dest_chat_id and delivered > 0:
        await record_customer_completed_order(
            tg_user_id=dest_chat_id,
            username=o_cust,
            roblox_user=o_rblx,
            robux_amount=delivered,
            sale_price=kept_sale,
            order_time=now_dt.isoformat(),
            order_ref_id=o_ref,
        )

    if dest_chat_id:
        dm_dest = await resolve_telegram_dm_chat_id(int(dest_chat_id))
        if is_telegram_uid(dm_dest):
            if credit_to_wallet and refund_mmk > 0:
                bal_ln = f"\n• New Wallet Balance: <b>{new_wallet_bal:,} MMK</b>" if new_wallet_bal is not None else ""
                customer_refund_msg = (
                    f"💸 <b>Order Closed &amp; Refunded to AShop Wallet</b>\n\n"
                    f"• Ref: <code>{html.escape(o_ref)}</code>\n"
                    f"• ပို့ပြီး Robux: <b>{delivered:,} R$</b>\n"
                    f"• Wallet သို့ ပြန်အမ်းငွေ: <b>+{refund_mmk:,} MMK</b> ({rem_rbx:,} R$){bal_ln}\n\n"
                    "ကျန်ရှိသော Robux အတွက် AShop Wallet ထဲသို့ ငွေထည့်ပေးပြီး Order ကို ပိတ်သိမ်းပေးလိုက်ပါပြီဗျ 🙏"
                )
            elif credit_to_wallet and refund_mmk == 0:
                customer_refund_msg = (
                    f"✅ <b>Order Closed</b>\n\n"
                    f"• Ref: <code>{html.escape(o_ref)}</code>\n"
                    f"• ပို့ပြီး Robux: <b>{delivered:,} R$</b>\n\n"
                    "အော်ဒါကို ပိတ်သိမ်းပေးလိုက်ပါပြီဗျ 🙏"
                )
            else:
                customer_refund_msg = (
                    f"💸 <b>Order Closed &amp; Remainder Refunded</b>\n\n"
                    f"• Ref: <code>{html.escape(o_ref)}</code>\n"
                    f"• ပို့ပြီး Robux: <b>{delivered:,} R$</b>\n"
                    f"• ပြန်အမ်းငွေ (Refund): <b>{rem_rbx:,} R$ ({refund_mmk:,} MMK)</b>\n\n"
                    "ကျန်ရှိသော Robux အတွက် ငွေပြန်လွှဲပေးပြီး Order ကို ပိတ်သိမ်းပေးလိုက်ပါပြီဗျ 🙏"
                )
            try:
                send_kw = {
                    "chat_id": dm_dest,
                    "text": customer_refund_msg,
                    "parse_mode": "HTML",
                }
                if dest_bconn_id:
                    send_kw["business_connection_id"] = dest_bconn_id
                await bot.send_message(**send_kw)
            except Exception as e:
                print(f"[REFUND DM SEND ERR] {e}")

    wallet_line = (
        f"\n• Credited to AShop Wallet: <b>+{refund_mmk:,} MMK</b>"
        + (f" (bal: {new_wallet_bal:,} Ks)" if new_wallet_bal is not None else "")
        if credit_to_wallet
        else ""
    )
    summary = (
        f"✅ <b>Partial Order Closed with Refund</b>\n\n"
        f"• Ref: <code>{html.escape(o_ref or '')}</code> (@{html.escape(o_cust or '')})\n"
        f"• Final Delivered: <b>{delivered:,} R$</b> (of {orig_rbx:,} R$)\n"
        f"• Refunded Remainder: <b>{rem_rbx:,} R$</b> (<code>{refund_mmk:,} MMK</code>){wallet_line}\n"
        f"• Adjusted Cost: <code>{adj_cost:,} MMK</code> | Profit: <code>{adj_profit:,} MMK</code>\n"
        f"<i>(Partner debt unchanged)</i>"
    )
    return True, summary


async def edit_order_field(ref_arg: str, field_arg: str, val_arg: str, actor_id: int = 0) -> tuple[bool, str]:
    """Edits an existing order's user, rbx, sale, cost, or kpay collector.
    Keeps profit = sale_price - cost_price and atomically syncs partner_balance_mmk / debt_ledger.
    """
    clean_ref = ref_arg.strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    fld = field_arg.strip().lower()
    val = val_arg.strip()
    ledger_on = await is_feature_enabled("toggle_partner_ledger", default="1")

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute(
                "SELECT ref_id, roblox_user, robux_amount, sale_price, cost_price, status, COALESCE(method, 'PLUS'), COALESCE(paid_to, 'ME'), COALESCE(own_stock, 0), COALESCE(settled, 1) "
                "FROM orders WHERE ref_id = ? OR ref_id = ?",
                (clean_ref, ref_arg.strip())
            )
            order = await cur.fetchone()
            if not order:
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(clean_ref)}</code> not found."

            o_ref, o_rblx, o_rbx, o_sale, o_cost, o_status, o_method, o_paid_to, o_own_stock, o_settled = order
            o_sale_i = int(o_sale or 0)
            o_cost_i = int(o_cost or 0)
            o_status_u = str(o_status or "").upper()
            debt_active = ledger_on and o_status_u not in ("CANCELLED", "ON_HOLD")

            if fld in ("user", "username", "roblox"):
                await db.execute("UPDATE orders SET roblox_user = ? WHERE ref_id = ?", (val, o_ref))
                await db.commit()
                return True, f"✅ Updated <code>{html.escape(o_ref)}</code> Roblox user → <code>{html.escape(val)}</code>"

            def _warn_line(sale_v: int, cost_v: int) -> str:
                ws = []
                if cost_v <= 0:
                    ws.append(f"\n⚠️ <b>ZERO/INVALID COST:</b> <code>{cost_v:,} Ks</code>")
                if cost_v > sale_v:
                    ws.append(f"\n⚠️ <b>NEGATIVE PROFIT:</b> <code>{sale_v - cost_v:,} Ks</code>")
                return "".join(ws)

            async def _sync_debt(new_sale: int, new_cost: int, new_paid_to: str, note_lbl: str) -> str:
                if not debt_active:
                    return ""
                old_d = compute_order_debt_delta(o_sale_i, o_cost_i, o_paid_to, o_own_stock, o_settled)
                new_d = compute_order_debt_delta(new_sale, new_cost, new_paid_to, o_own_stock, o_settled)
                diff = new_d - old_d
                if diff == 0:
                    return ""
                d_res = await apply_partner_debt_delta(
                    diff, "ORDER_EDIT", actor_id=actor_id, ref_id=o_ref, note=note_lbl, db=db
                )
                s_diff = f"+{diff:,}" if diff > 0 else f"{diff:,}"
                return f"\n💳 Debt adjusted: <code>{s_diff} Ks</code> → <b>{d_res['balance_after']:,} Ks</b>"

            if fld in ("rbx", "robux", "amount"):
                clean_n = val.replace(",", "").lower().replace("r$", "").replace("r", "")
                if not clean_n.isdigit() or int(clean_n) <= 0:
                    await db.rollback()
                    return False, "❌ Invalid Robux amount."
                new_rbx = int(clean_n)
                sell_r, buy_r = await get_method_rates(o_method, new_rbx)
                if str(o_method or "").upper().strip() == "GIFTCARD":
                    scale = get_giftcard_robux_equiv(new_rbx) / 1000.0
                    new_sale = int(round(scale * sell_r))
                    new_cost = int(round(scale * buy_r))
                else:
                    new_sale = int(round(new_rbx * sell_r))
                    new_cost = int(round(new_rbx * buy_r))
                new_prof = new_sale - new_cost
                await db.execute(
                    "UPDATE orders SET robux_amount = ?, sale_price = ?, cost_price = ?, profit = ? WHERE ref_id = ?",
                    (new_rbx, new_sale, new_cost, new_prof, o_ref)
                )
                d_note = await _sync_debt(new_sale, new_cost, o_paid_to, f"Edit rbx {o_rbx}->{new_rbx}")
                await db.commit()
                return True, f"✅ Updated <code>{html.escape(o_ref)}</code> → <b>{new_rbx:,} R$</b> ({new_sale:,} Ks | cost {new_cost:,} Ks | profit {new_prof:,} Ks){d_note}{_warn_line(new_sale, new_cost)}"

            if fld in ("sale", "price", "mmk"):
                mmk = _parse_mmk_token(val)
                if mmk is None:
                    await db.rollback()
                    return False, "❌ Invalid sale MMK amount."
                new_prof = mmk - o_cost_i
                await db.execute("UPDATE orders SET sale_price = ?, profit = ? WHERE ref_id = ?", (mmk, new_prof, o_ref))
                d_note = await _sync_debt(mmk, o_cost_i, o_paid_to, f"Edit sale {o_sale_i}->{mmk}")
                await db.commit()
                return True, f"✅ Updated <code>{html.escape(o_ref)}</code> sale → <code>{mmk:,} MMK</code> (profit: {new_prof:,} Ks){d_note}{_warn_line(mmk, o_cost_i)}"

            if fld in ("cost", "buy"):
                mmk = _parse_mmk_token(val)
                if mmk is None:
                    await db.rollback()
                    return False, "❌ Invalid cost MMK amount."
                new_prof = o_sale_i - mmk
                await db.execute("UPDATE orders SET cost_price = ?, profit = ? WHERE ref_id = ?", (mmk, new_prof, o_ref))
                d_note = await _sync_debt(o_sale_i, mmk, o_paid_to, f"Edit cost {o_cost_i}->{mmk}")
                await db.commit()
                return True, f"✅ Updated <code>{html.escape(o_ref)}</code> cost → <code>{mmk:,} MMK</code> (profit: {new_prof:,} Ks){d_note}{_warn_line(o_sale_i, mmk)}"

            if fld in ("kpay", "paid", "collector"):
                v_low = val.lower()
                if v_low in ("me", "my"):
                    new_col = "ME"
                elif v_low in ("fr", "friend"):
                    new_col = "FRIEND"
                else:
                    await db.rollback()
                    return False, "❌ Use <code>me</code> or <code>fr</code>."
                new_prof = o_sale_i - o_cost_i
                await db.execute("UPDATE orders SET paid_to = ?, profit = ? WHERE ref_id = ?", (new_col, new_prof, o_ref))
                d_note = await _sync_debt(o_sale_i, o_cost_i, new_col, f"Edit kpay {o_paid_to}->{new_col}")
                await db.commit()
                lbl = await get_kpay_label(new_col)
                return True, f"✅ Updated <code>{html.escape(o_ref)}</code> collector → <b>{html.escape(lbl)}</b>{d_note}"

            await db.rollback()
            return False, "⚠️ Editable fields: <code>user</code>, <code>rbx</code>, <code>sale</code>, <code>cost</code>, <code>kpay</code>"
        except Exception:
            await db.rollback()
            raise


async def cmd_refund(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    ref_arg = None
    refund_mmk = None
    for a in (context.args or []):
        tok = a.strip()
        if not tok:
            continue
        parsed_m = _parse_mmk_token(tok)
        if parsed_m is not None and not tok.startswith("#") and not tok.upper().startswith(("ORD", "PRE")):
            refund_mmk = parsed_m
        elif ref_arg is None:
            ref_arg = tok

    _, out_msg = await close_partial_order_with_refund(
        context.bot,
        ref_id=ref_arg,
        refund_mmk_override=refund_mmk,
    )
    await update.message.reply_text(out_msg, parse_mode="HTML")


async def cmd_edit_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    msg = update.effective_message
    if not msg:
        return

    if not context.args or len(context.args) < 3:
        await msg.reply_text(
            "⚠️ <b>Usage:</b> <code>/edit #REF &lt;user|rbx|sale|cost|kpay&gt; &lt;value&gt;</code>\n"
            "Example: <code>/edit #ORD-20261115-1234 user new_name</code>",
            parse_mode="HTML"
        )
        return

    _, out_msg = await edit_order_field(context.args[0], context.args[1], " ".join(context.args[2:]), actor_id=update.effective_user.id)
    await msg.reply_text(out_msg, parse_mode="HTML")


# ==========================================
# MANUAL / RETROACTIVE RECEIPT SENDER
# ==========================================
async def send_order_receipt_to_customer(
    bot,
    ref_id: str = None,
    override_chat_id: int = None,
    override_bconn_id: str = None,
    reply_chat_id: int = None,
) -> tuple[bool, str]:
    await ensure_promo_columns()
    async with aiosqlite.connect(DB_PATH) as db:
        if ref_id:
            clean_ref = ref_id.strip()
            if not clean_ref.startswith("#"):
                clean_ref = f"#{clean_ref}"
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(bf_title, ''), COALESCE(warranty_tier, 'none'), COALESCE(item_label, ''), COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE ref_id = ? OR ref_id = ?",
                (clean_ref, ref_id.strip())
            )
            order = await cursor.fetchone()
        elif override_chat_id:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(bf_title, ''), COALESCE(warranty_tier, 'none'), COALESCE(item_label, ''), COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE status IN ('PENDING', 'PARTIAL') AND customer_chat_id = ? ORDER BY start_time DESC LIMIT 1",
                (override_chat_id,)
            )
            order = await cursor.fetchone()
            if not order:
                cursor = await db.execute(
                    "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(bf_title, ''), COALESCE(warranty_tier, 'none'), COALESCE(item_label, ''), COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                    "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
                )
                order = await cursor.fetchone()
        else:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(bf_title, ''), COALESCE(warranty_tier, 'none'), COALESCE(item_label, ''), COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
            )
            order = await cursor.fetchone()

        if not order:
            return False, "❌ No matching pending order found."

        o_ref, o_cust, o_rblx, o_rbx, o_sale, o_status, o_method, db_chat_id, db_bconn_id, o_bf_title, o_wtier, o_item_label, o_promo_tag, o_bonus_robux = order
        o_bonus_val = max(0, int(o_bonus_robux or 0))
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

    received_note = await get_config('dm_order_received_text', DEFAULT_ORDER_RECEIVED_NOTE)
    w_label_rc = (
        "7-Day Full Protection (+30%)" if o_wtier == "full_7d"
        else ("24h Basic Protection (+10%)" if o_wtier == "basic_24h" else "No Warranty")
    )
    if str(o_method or "").upper() == "BLOXFRUIT":
        dm_receipt = (
            "<b>🍎 Blox Fruits Order Receipt</b>\n\n"
            f"• Account: <b>{html.escape(o_bf_title or o_rblx or 'Blox Fruits Account')}</b>\n"
            f"• Total: <code>{o_sale:,} Ks</code>\n"
            f"• Warranty: {html.escape(w_label_rc)}\n"
            f"• Ref: <code>{o_ref}</code>"
        )
    elif str(o_method or "").upper() == "BF_GAMEPASS":
        dm_receipt = (
            "<b>🎮 Blox Fruits Gamepass / Perm Receipt</b>\n\n"
            f"• Item: <b>{html.escape(o_item_label or 'Blox Fruits Gamepass / Perm')}</b> ({o_rbx:,} R$)\n"
            f"• Roblox: <code>{html.escape(o_rblx or '')}</code>\n"
            f"• Total: <code>{o_sale:,} Ks</code>\n"
            f"• Ref: <code>{o_ref}</code>"
        )
    else:
        bonus_caption = (
            f" ({max(0, o_rbx - o_bonus_val):,} + {o_bonus_val:,} 🎄 Bonus • {o_sale:,} Ks)"
            if o_bonus_val > 0
            else f" ({o_sale:,} Ks)"
        )
        dm_receipt = (
            "<b>Order Received! <tg-emoji emoji-id='5956127068314930874'>✅</tg-emoji></b>\n\n"
            f"• Username: <code>{html.escape(o_rblx or '')}</code>\n"
            f"• Amount: <b>{o_rbx:,} Robux</b>{bonus_caption}\n"
            f"• Ref: <code>{o_ref}</code>\n\n"
            f"{render_custom_emojis(received_note)}"
        )

    shop_name = await get_shop_name()
    banner_png = await generate_order_receipt_image(
        o_ref, o_rblx, o_rbx, o_sale, status=o_status, method=o_method, shop_name=shop_name, bot=bot,
        bf_title=o_bf_title or "", warranty_label=w_label_rc, item_label=o_item_label or "",
        promo_tag=o_promo_tag or "", bonus_robux=o_bonus_val,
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
            await notify_ops_error(bot, "DM_DELIVERY", f"Manual receipt send failed for {o_ref}", str(e))

    fallback_dest = reply_chat_id or await get_ops_chat_id()
    banner_png.seek(0)
    await bot.send_photo(
        chat_id=fallback_dest,
        photo=banner_png,
        caption=(
            f"{dm_receipt}\n\n"
            "⚠️ <i>Customer DM not linked to this order yet. Save/forward this receipt directly to them.</i>"
        ),
        parse_mode="HTML"
    )
    return True, f"📤 Generated receipt for <code>{o_ref}</code> (customer DM wasn't linked)."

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
    promo_flag = False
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
        elif t_low in ("x", "xm", "xmas", "christmas", "--xmas"):
            promo_flag = True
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
        "promo_flag": promo_flag,
    }

async def generate_and_send_test_receipt(
    bot,
    chat_id: int,
    b_conn_id: str | None,
    method: str,
    robux_amount: int,
    roblox_user: str,
    status: str = "PENDING",
    promo_flag: bool = False,
):
    sale_price, rate_used = await calculate_robux_price(robux_amount, method)
    ref_id = f"#TEST-{random.randint(1000, 9999)}"
    promo_tag = ""
    bonus_robux = 0
    display_robux = robux_amount
    if promo_flag and method == "PLUS":
        promo_info = await compute_xmas_promo_bonus(robux_amount)
        bonus_robux = promo_info["raw_bonus"]
        promo_tag = promo_info["promo_code"]
        display_robux = robux_amount + bonus_robux
        roblox_user = _apply_bonus_to_multi_accounts(roblox_user, robux_amount, bonus_robux)

    shop_name = await get_shop_name()
    img_bytes = await generate_order_receipt_image(
        ref_id=ref_id,
        roblox_user=roblox_user,
        robux_amount=display_robux,
        sale_price=sale_price,
        status=status,
        method=method,
        shop_name=shop_name,
        bot=bot,
        promo_tag=promo_tag,
        bonus_robux=bonus_robux,
    )
    img_bytes.seek(0)

    bonus_line = f" ({robux_amount:,} + {bonus_robux:,} 🎄 Bonus)" if bonus_robux > 0 else ""
    caption = (
        f"🧪 <b>Test Receipt Preview</b> (Not saved in DB)\n\n"
        f"• Status: <b>{status}</b>\n"
        f"• Method: <b>{method}</b> ({rate_used:g} Ks/R$)\n"
        f"• Roblox: <code>{html.escape(roblox_user)}</code>\n"
        f"• Amount: <b>{display_robux:,} R$</b>{bonus_line} | <b>{sale_price:,} MMK</b>\n"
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
            status=test_data["status"],
            promo_flag=test_data.get("promo_flag", False),
        )
        return

    ref_arg = context.args[0] if context.args else None
    _, status_msg = await send_order_receipt_to_customer(
        context.bot,
        ref_id=ref_arg,
        reply_chat_id=update.effective_chat.id,
    )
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
    w_bal = int(prof.get("wallet_balance_mmk", 0) or 0)

    if v_count > 0 or int(prof.get("has_vouched", 0)) == 1:
        star_icons = "⭐" * max(1, min(5, v_stars or 5))
        vouch_line = f"{star_icons} ({v_count}x • last: {last_v or 'N/A'})"
        if v_text:
            short_q = v_text[:90] + ("..." if len(v_text) > 90 else "")
            vouch_line += f'\n  <i>"{html.escape(short_q)}"</i>'
    else:
        vouch_line = "No review yet"

    m_bd = prof.get("method_breakdown") or {}
    m_labels = [
        ("PLUS", "🟣 PLUS"),
        ("GROUP", "🟠 GROUP"),
        ("GIFTCARD", "🎁 GIFTCARD"),
        ("BF_GAMEPASS", "🎮 BF PASS/PERM"),
        ("BLOXFRUIT", "🍎 BLOXFRUIT"),
    ]
    m_lines = []
    for m_key, m_lbl in m_labels:
        info = m_bd.get(m_key)
        if info and int(info.get("count", 0)) > 0:
            rbx_part = f" · {int(info['robux']):,} R$" if m_key not in ("GIFTCARD", "BLOXFRUIT", "BF_GAMEPASS") else ""
            m_lines.append(f"  {m_lbl}: {int(info['count'])} ord{rbx_part} · <code>{int(info['spent_mmk']):,} Ks</code>")
    m_section = ("\n\n📦 <b>By Method:</b>\n" + "\n".join(m_lines)) if m_lines else ""

    r_bd = prof.get("roblox_breakdown") or []
    r_lines = []
    for item in r_bd[:10]:
        methods_s = ", ".join(item.get("methods") or [])
        rbx_v = int(item.get("robux", 0))
        rbx_part = f"{rbx_v:,} R$ | " if rbx_v > 0 else ""
        r_lines.append(
            f"  • <code>{html.escape(str(item.get('username') or ''))}</code> — {rbx_part}{int(item.get('spent_mmk', 0)):,} Ks ({html.escape(methods_s)})"
        )
    r_section = ("\n\n🎮 <b>By Roblox User:</b>\n" + "\n".join(r_lines)) if r_lines else ""

    return (
        f"👤 <b>Customer Profile</b>\n\n"
        f"• <b>Tier:</b> {tier_badge}\n"
        f"• <b>Telegram:</b> {ident_line}\n"
        f"• <b>TG ID:</b> {uid_str}\n"
        f"• <b>Wallet:</b> <code>{w_bal:,} MMK</code>\n"
        f"• <b>Roblox Accs:</b> <code>{rblx_str}</code>\n\n"
        f"📊 <b>Purchase Stats:</b>\n"
        f"• <b>Orders:</b> {tot_ord:,} completed\n"
        f"• <b>Total Robux:</b> {tot_rbx:,} R$\n"
        f"• <b>Total Spent:</b> {tot_mmk:,} MMK (Avg: {avg_mmk:,} Ks)\n"
        f"• <b>Active:</b> {first_dt} → {last_dt}"
        f"{m_section}{r_section}\n\n"
        f"🌟 <b>Review Status:</b> {vouch_line}"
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
    shop_name = await get_shop_name()
    dm_url = await get_admin_dm_url()
    t1_f = float(await get_config('tier1_rate', '59'))
    t2_f = float(await get_config('tier2_rate', '58'))
    t3_f = float(await get_config('tier3_rate', '57'))
    t2_5_f = (t2_f + t3_f) / 2.0
    gp_sell = await get_config('gp_sell_rate', '46')

    if mode == "PLUS_PRICES":
        p100 = int(round(100 * t1_f))
        p200 = int(round(200 * t2_f))
        p300 = int(round(300 * t2_f))
        p400 = int(round(400 * t2_5_f))
        p500 = int(round(500 * t3_f))
        p1000 = int(round(1000 * t3_f))

        text = (
            "⚡ <b>Roblox Plus Transfer ဈေးနှုန်းများ</b>\n\n"
            f"• 100 R$ = <b>{p100:,} Ks</b>\n"
            f"• 200 R$ = <b>{p200:,} Ks</b>\n"
            f"• 300 R$ = <b>{p300:,} Ks</b>\n"
            f"• 400 R$ = <b>{p400:,} Ks</b>\n"
            f"• 500 R$ = <b>{p500:,} Ks</b>\n"
            f"• 1,000 R$ = <b>{p1000:,} Ks</b>\n\n"
            "💡 <i>စိတ်ကြိုက် Robux ပမာဏ (100+ R$) လည်း ဝယ်ယူရရှိနိုင်ပါသည်။</i>"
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
            f"<b>{html.escape(shop_name)} Robux Service</b>\n\n"
            "ဈေးနှုန်းနဲ့ ဝယ်ယူပုံ အသေးစိတ်ကို အောက်ကခလုတ်လေးတွေနှိပ်ပြီး ကြည့်ရှုနိုင်ပါတယ်ဗျ 👇"
        )

    row2 = [InlineKeyboardButton("👥 Group ဈေးနှုန်း", callback_data="dmmenu:GROUP_PRICES")]
    if is_valid_http_url(dm_url):
        row2.append(InlineKeyboardButton("🛒 Buy Now", url=dm_url))

    buttons = [
        [
            InlineKeyboardButton("⚡ Plus ဈေးနှုန်း", callback_data="dmmenu:PLUS_PRICES"),
            InlineKeyboardButton("📖 Plus Guide", callback_data="dmmenu:PLUS_GUIDE")
        ],
        row2,
    ]
    return text, InlineKeyboardMarkup(buttons)

async def handle_business_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.business_message
    if not msg:
        return

    b_conn_id = msg.business_connection_id
    f_id = await get_friend_id()

    if msg.chat and f_id > 0 and msg.chat.id == f_id and b_conn_id:
        await set_config('friend_business_conn_id', b_conn_id)

    sender_id = msg.from_user.id if msg.from_user else 0
    text = (msg.text or msg.caption or "").strip()

    collab_uid_str = (await get_config('collab_dm_user_id', '')).strip()
    if msg.chat and collab_uid_str.isdigit() and msg.chat.id == int(collab_uid_str):
        if b_conn_id:
            await set_config('collab_business_conn_id', b_conn_id)
        body_text = text
        if not body_text:
            if msg.document:
                body_text = f"[Document: {msg.document.file_name or 'file'}]"
            elif msg.photo:
                body_text = "[Photo]"
            elif msg.voice:
                body_text = "[Voice]"
            else:
                body_text = "[Message]"
        collab_uid = int(collab_uid_str)
        direction = "IN" if sender_id == collab_uid else "OUT"
        if msg.from_user:
            s_name = (
                f"@{msg.from_user.username}"
                if msg.from_user.username
                else f"{msg.from_user.first_name or ''} {msg.from_user.last_name or ''}".strip() or str(sender_id)
            )
        else:
            s_name = str(sender_id)
        now_iso = datetime.datetime.now(MMT_TZ).isoformat()
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                """
                INSERT INTO collab_dm_messages (
                    chat_id, sender_id, sender_name, direction, text, message_id, business_connection_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (msg.chat.id, sender_id, s_name, direction, body_text, int(msg.message_id or 0), b_conn_id or "", now_iso),
            )
            await db.commit()
        return

    # Intercept customer's review / low-rating feedback text
    if msg.chat and msg.chat.id in pending_vouch_reviews and not is_admin(sender_id) and sender_id != f_id and msg.text:
        v_state = pending_vouch_reviews.get(msg.chat.id)
        if v_state and time.time() > v_state.get("expires_at", 0):
            pending_vouch_reviews.pop(msg.chat.id, None)
            _cancel_vouch_timer(msg.chat.id)
        elif v_state and not v_state.get("submitted") and not (text.startswith(".") or text.startswith("/")):
            stars = int(v_state.get("stars", 5))
            is_low = bool(v_state.get("is_low_rating")) or stars <= 3
            ref_id = v_state.get("ref_id") or "NONE"
            review_key = v_state.get("review_key")

            if msg.from_user.username:
                v_state["buyer_username"] = msg.from_user.username
            fn = f"{msg.from_user.first_name or ''} {msg.from_user.last_name or ''}".strip()
            if fn:
                v_state["buyer_name"] = fn
            v_state["draft_text"] = text
            v_state["expires_at"] = time.time() + (1800 if is_low else 900)

            if is_low:
                # 1-3 stars: NO timer, confirm before sending privately to Admin / Noti Group
                _cancel_vouch_timer(msg.chat.id)
                confirm_text = (
                    f"🛟 <b>Private Feedback ({stars}/5 ★)</b>\n\n"
                    f'<blockquote>"{html.escape(text)}"</blockquote>\n\n'
                    "ဒီအကြောင်းအရာကို Admin ထံ တိုက်ရိုက်ပေးပို့ပေးရမလားဗျ? 👇"
                )
                confirm_markup = build_low_rating_confirm_keyboard(stars, ref_id)
            else:
                if review_key:
                    _cancel_vouch_timer(msg.chat.id)
                    vouch_timeout_tasks[msg.chat.id] = asyncio.create_task(
                        _auto_submit_star_only_worker(context.bot, msg.chat.id, review_key, delay_seconds=900)
                    )
                star_premium = _render_premium_stars(stars)
                confirm_text = (
                    f"{star_premium} ({stars}/5)\n\n"
                    f'<blockquote>"{html.escape(text)}"</blockquote>\n\n'
                    "ဒီ Review လေးကို Channel မှာ တင်ပေးရမလားဗျ? အောက်ကခလုတ်ကို နှိပ်ပြီး အတည်ပြုပေးပါ 👇"
                )
                confirm_markup = build_vouch_confirm_keyboard(stars, ref_id)

            existing_confirm_mid = v_state.get("confirm_msg_id")
            if existing_confirm_mid:
                try:
                    await context.bot.edit_message_text(
                        chat_id=msg.chat.id,
                        message_id=existing_confirm_mid,
                        text=confirm_text,
                        parse_mode="HTML",
                        reply_markup=confirm_markup,
                        business_connection_id=b_conn_id,
                        disable_web_page_preview=True,
                    )
                    return
                except Exception:
                    pass

            try:
                sent_confirm = await context.bot.send_message(
                    chat_id=msg.chat.id,
                    text=confirm_text,
                    parse_mode="HTML",
                    reply_markup=confirm_markup,
                    business_connection_id=b_conn_id,
                    disable_web_page_preview=True,
                )
                v_state["confirm_msg_id"] = sent_confirm.message_id
            except Exception:
                pass
            return

    # Record recent customer photos for 2nd KPay receipt attach (.addkpay)
    if msg.chat and not is_admin(sender_id) and sender_id != f_id:
        if msg.photo:
            _record_dm_customer_photo(msg.chat.id, msg.photo[-1].file_id)
        return

    if not text or not (text.startswith(".") or text.startswith("/")):
        return

    parts = text.split()
    raw_cmd = parts[0].lower()
    if "@" in raw_cmd:
        raw_cmd = raw_cmd.split("@", 1)[0]
    cmd = "." + raw_cmd[1:]
    args = parts[1:]

    partner_name = await get_partner_name()
    admin_name = await get_admin_name()

    # 1. Partner Permission Check: Friend can use .pending, .done, .doneall, .completeall, .ping
    if f_id > 0 and sender_id == f_id and not is_admin(sender_id):
        if cmd == ".ping":
            ping_report = await build_ping_report(context.bot)
            await context.bot.send_message(
                chat_id=msg.chat.id,
                text=ping_report,
                parse_mode="HTML",
                business_connection_id=b_conn_id
            )
            return

        if cmd == ".pending":
            if not await is_partner_fulfill_enabled():
                await context.bot.send_message(
                    chat_id=msg.chat.id,
                    text="🔒 Order completion permission is currently turned OFF by Admin.",
                    parse_mode="HTML",
                    business_connection_id=b_conn_id
                )
                return
            show_all = bool(args and args[0].strip().lower() == "all")
            text_view, markup_view = await render_pending_orders_view(show_all=show_all)
            await context.bot.send_message(
                chat_id=msg.chat.id,
                text=text_view,
                parse_mode="HTML",
                reply_markup=markup_view,
                business_connection_id=b_conn_id
            )
            return

        if cmd in (".doneall", ".completeall") or (cmd == ".done" and args and args[0].lower() == "all"):
            if not await is_partner_fulfill_enabled():
                await context.bot.send_message(
                    chat_id=msg.chat.id,
                    text="🔒 Order completion permission is currently turned OFF by Admin.",
                    parse_mode="HTML",
                    business_connection_id=b_conn_id
                )
                return
            count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=partner_name)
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
            ops_chat = await get_ops_chat_id()
            if ops_chat:
                try:
                    await context.bot.send_message(
                        chat_id=ops_chat,
                        text=f"⚡ <b>{html.escape(partner_name)} completed all {count} pending order(s)!</b>",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
            return

        if cmd == ".done":
            if not await is_partner_fulfill_enabled():
                await context.bot.send_message(
                    chat_id=msg.chat.id,
                    text="🔒 Order completion permission is currently turned OFF by Admin.",
                    parse_mode="HTML",
                    business_connection_id=b_conn_id
                )
                return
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

            ok, msg_out, order_row = await complete_order_by_ref(context.bot, target_ref, triggered_by=partner_name, partial_amount=partial_amount)
            await context.bot.send_message(
                chat_id=msg.chat.id,
                text=msg_out,
                parse_mode="HTML",
                business_connection_id=b_conn_id
            )
            ops_chat = await get_ops_chat_id()
            if ok and ops_chat:
                try:
                    usr_label = order_row[2] if order_row else "Order"
                    amt_label = f"{order_row[3]:,} R$" if order_row else ""
                    status_tag = "partially fulfilled" if (order_row and order_row[10] == 'PARTIAL') else "completed"
                    await context.bot.send_message(
                        chat_id=ops_chat,
                        text=f"⚡ <b>{html.escape(partner_name)} {status_tag} {html.escape(target_ref)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
            return

        return

    if not is_admin(sender_id):
        return

    ops_chat_id = await get_ops_chat_id()
    order_chat_id = await get_order_chat_id()
    customer_chat = msg.chat
    customer_full_name = f"{customer_chat.first_name or ''} {customer_chat.last_name or ''}".strip()
    customer_handle = customer_chat.username or (customer_full_name or str(customer_chat.id)).replace(" ", "_")

    async def _del_trigger():
        try:
            await msg.delete()
        except Exception:
            pass

    async def _send_in_dm(reply_text: str, reply_markup=None):
        try:
            await context.bot.send_message(
                chat_id=customer_chat.id,
                text=reply_text,
                parse_mode="HTML",
                reply_markup=reply_markup,
                business_connection_id=b_conn_id
            )
        except Exception as e_dm:
            print(f"[BUSINESS DM SEND ERR] {e_dm}")
            await notify_ops_error(context.bot, "DM_DELIVERY", f"Business DM send failed (chat {customer_chat.id})", str(e_dm))

    if cmd == ".ping":
        await _del_trigger()
        ping_report = await build_ping_report(context.bot)
        await context.bot.send_message(chat_id=ops_chat_id, text=ping_report, parse_mode="HTML")
        return

    # ------------------------------------------
    # A. Instant Price Quote Shorthand: .p200, .p 100, .p 100 x, .g500, .g 500
    # ------------------------------------------
    m_quote = re.match(r"^\.(p|plus|g|gp)(\d+)$", cmd)
    quote_method = None
    quote_amt = 0
    quote_promo_flag = False
    if m_quote and (not args or (len(args) == 1 and args[0].strip().lower() in ("x", "xm", "xmas", "christmas", "--xmas"))):
        quote_method = "PLUS" if m_quote.group(1).startswith("p") else "GROUP"
        quote_amt = int(m_quote.group(2))
        quote_promo_flag = bool(args)
    elif cmd in (".p", ".plus", ".g", ".gp") and args:
        q_rem, q_xmas = _pop_xmas_promo_flag(args, allow_solo_xmas=True)
        if len(q_rem) == 1 and q_rem[0].replace(",", "").isdigit() and int(q_rem[0].replace(",", "")) > 0:
            quote_method = "PLUS" if cmd.startswith(".p") else "GROUP"
            quote_amt = int(q_rem[0].replace(",", ""))
            quote_promo_flag = q_xmas

    if quote_method and quote_amt > 0:
        await _del_trigger()
        tot_mmk, rate_used = await calculate_robux_price(quote_amt, quote_method)
        if quote_method == "GROUP":
            quote_text = (
                "Group Payout Method <tg-emoji emoji-id='5282843764451195532'>🖥</tg-emoji>\n\n"
                f"- Amount: \n{quote_amt:,} Robux ( {rate_used:g}Ks / Unit)\n"
                f"- Total: \n{tot_mmk:,} MMK"
            )
        else:
            promo_info = await compute_xmas_promo_bonus(quote_amt)
            if (quote_promo_flag or promo_info["enabled"]) and promo_info["bonus_robux"] > 0:
                b_amt = promo_info["bonus_robux"]
                t_amt = promo_info["total_robux"]
                cap_note = (
                    f"\n<i>(Pool cap reached: {promo_info['pool_remaining']:,} R$ left)</i>"
                    if promo_info["capped_by_pool"]
                    else ""
                )
                quote_text = (
                    "Roblox Plus Transfer <tg-emoji emoji-id='5456140674028019486'>⚡️</tg-emoji> 🎄 Christmas Promo\n\n"
                    f"- Paid Amount: \n{quote_amt:,} Robux ( {rate_used:g}Ks / Unit)\n"
                    f"- Bonus (+{promo_info['pct']}%, max {promo_info['max_per_order']}): \n+{b_amt:,} Robux 🎄\n"
                    f"- You Get: \n<b>{t_amt:,} Robux</b>\n"
                    f"- Total: \n<b>{tot_mmk:,} MMK</b>{cap_note}"
                )
            else:
                cap_note = (
                    f"\n\n<i>ℹ️ Christmas promo pool ({promo_info['pool_cap']:,} R$) has been reached.</i>"
                    if quote_promo_flag and promo_info["pool_remaining"] <= 0
                    else ""
                )
                quote_text = (
                    "Roblox Plus Transfer <tg-emoji emoji-id='5456140674028019486'>⚡️</tg-emoji>\n\n"
                    f"- Amount: \n{quote_amt:,} Robux ( {rate_used:g}Ks / Unit)\n"
                    f"- Total: {tot_mmk:,}\n MMK{cap_note}"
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
                chat_id=ops_chat_id,
                text=f"👤 <b>New / Unrecorded Customer</b>\n• Name: {html.escape(customer_full_name or customer_handle)}\n• TG ID: <code>{customer_chat.id}</code>\n• Completed Orders: <code>0</code>",
                parse_mode="HTML"
            )
            return

        await context.bot.send_message(
            chat_id=ops_chat_id,
            text=format_customer_profile_html(prof),
            parse_mode="HTML"
        )
        return

    if cmd == ".scan":
        await _del_trigger()
        replied_pid = _get_replied_photo_id(msg)
        if not replied_pid:
            await context.bot.send_message(
                chat_id=ops_chat_id,
                text="⚠️ Reply <code>.scan</code> directly to a KPay screenshot.",
                parse_mode="HTML"
            )
            return

        ocr_res, dup_err = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label=".scan")
        if ocr_res is None:
            await context.bot.send_message(chat_id=ops_chat_id, text="❌ OCR error downloading/scanning image.", parse_mode="HTML")
            return

        amt = ocr_res.get("amount_mmk") or 0
        txn_val = ocr_res.get("txn_id")
        dup_status = "✅ Unused"
        if dup_err and txn_val:
            is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_val)
            if is_dup:
                dup_status = f"🚨 DUPLICATE ({dup_ref} - @{html.escape(dup_cust or 'Unknown')})"

        est_plus = await estimate_robux_from_mmk(amt, "PLUS") if amt > 0 else 0
        est_gp = await estimate_robux_from_mmk(amt, "GROUP") if amt > 0 else 0
        est_line = f"• Est. Robux: <b>~{est_plus:,} R$</b> (Plus) | <b>~{est_gp:,} R$</b> (Group)" if amt > 0 else ""
        summary_body = format_kpay_scan_summary_html(ocr_res, dup_status=dup_status, est_line=est_line)
        scan_qr_key = ocr_res.get("qr_cache_key") or ""
        scan_kb = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🔍 Clean QR", callback_data=f"kpay_clean_qr:{scan_qr_key}")]])
            if scan_qr_key
            else None
        )

        await context.bot.send_message(
            chat_id=ops_chat_id,
            text=f"🔍 <b>KPay OCR + QR Scan</b>\n{summary_body}",
            parse_mode="HTML",
            reply_markup=scan_kb,
        )
        return

    if cmd == ".enhance":
        await _del_trigger()
        await run_enhance_receipt_action(context.bot, msg, ops_chat_id)
        return

    # ------------------------------------------
    # D. Full Admin Suite Inside Any DM
    # ------------------------------------------
    if cmd == ".promo":
        await _del_trigger()
        if args:
            sub = args[0].strip().lower()
            if sub in ("on", "enable", "1"):
                await set_config("toggle_xmas_promo", "1")
            elif sub in ("off", "disable", "0"):
                await set_config("toggle_xmas_promo", "0")
            elif sub == "cap" and len(args) >= 2 and args[1].replace(",", "").isdigit():
                await set_config("promo_xmas_pool_cap", str(int(args[1].replace(",", ""))))
            else:
                await context.bot.send_message(
                    chat_id=ops_chat_id,
                    text="⚠️ <b>Usage:</b> <code>.promo</code> | <code>.promo on|off</code> | <code>.promo cap 5000</code>",
                    parse_mode="HTML",
                )
                return
        await context.bot.send_message(chat_id=ops_chat_id, text=await build_promo_status_text(), parse_mode="HTML")
        return

    if cmd == ".ownstock":
        await _del_trigger()
        status_text = await toggle_own_stock_status()
        await context.bot.send_message(chat_id=ops_chat_id, text=status_text, parse_mode="HTML")
        return

    if cmd == ".kpay":
        await _del_trigger()
        curr = await get_config('default_payment_collector', 'FRIEND')
        new_col = 'ME' if curr == 'FRIEND' else 'FRIEND'
        await set_config('default_payment_collector', new_col)
        k_label = await get_kpay_label(new_col)
        await context.bot.send_message(chat_id=ops_chat_id, text=f"💳 Default KPay switched to: <b>kpay - {html.escape(k_label)}</b>", parse_mode="HTML")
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
            cur_d = await get_current_partner_debt()
            await _send_in_dm(
                f"⚠️ <b>Usage:</b> <code>.setdebt 900k [optional note]</code>\n"
                f"• Current Balance: <code>{cur_d:,} MMK</code>"
            )
            return
        int_val = parse_debt_amount(args[0], allow_negative=True, allow_zero=True)
        if int_val is None:
            await _send_in_dm("❌ Invalid number (e.g. <code>.setdebt 900k</code>, <code>.setdebt -15k</code>, <code>.setdebt 0</code>).")
            return
        note = " ".join(args[1:]).strip()
        res = await set_exact_partner_debt(int_val, actor_id=sender_id, note=note)
        p_name = await get_partner_name()
        m_name = await get_kpay_label("ME")
        await _send_in_dm(format_debt_change_reply("Exact Partner Balance Set", res, p_name, m_name, note=note))
        return

    if cmd == ".adddebt":
        await _del_trigger()
        if not args:
            await _send_in_dm("⚠️ <b>Usage:</b> <code>.adddebt &lt;amount&gt; [optional note]</code>")
            return
        int_val = parse_debt_amount(args[0], allow_negative=False, allow_zero=False)
        if int_val is None:
            await _send_in_dm("❌ Enter a positive amount (e.g. <code>.adddebt 50k [note]</code>).")
            return
        note = " ".join(args[1:]).strip()
        res = await adjust_partner_debt(int_val, "MANUAL_ADD", actor_id=sender_id, note=note)
        p_name = await get_partner_name()
        m_name = await get_kpay_label("ME")
        await _send_in_dm(format_debt_change_reply("Added to Partner Balance", res, p_name, m_name, note=note))
        return

    if cmd == ".subdebt":
        await _del_trigger()
        if not args:
            await _send_in_dm("⚠️ <b>Usage:</b> <code>.subdebt &lt;amount&gt; [optional note]</code>\n<i>Example:</i> <code>.subdebt 500k buy robux</code>")
            return
        int_val = parse_debt_amount(args[0], allow_negative=False, allow_zero=False)
        if int_val is None:
            await _send_in_dm("❌ Enter a positive amount (e.g. <code>.subdebt 500k buy robux</code>).")
            return
        note = " ".join(args[1:]).strip()
        res = await adjust_partner_debt(-int_val, "MANUAL_SUB", actor_id=sender_id, note=note)
        p_name = await get_partner_name()
        m_name = await get_kpay_label("ME")
        await _send_in_dm(format_debt_change_reply("Subtracted from Partner Balance", res, p_name, m_name, note=note))
        return

    if cmd == ".debtlog":
        await _del_trigger()
        limit = 15
        if args:
            try:
                limit = max(1, min(50, int(args[0])))
            except ValueError:
                await _send_in_dm("⚠️ <b>Usage:</b> <code>.debtlog [limit 1-50]</code>")
                return
        await _send_in_dm(await render_debt_ledger_log(limit))
        return

    if cmd == ".pending":
        await _del_trigger()
        show_all = bool(args and args[0].strip().lower() == "all")
        text_view, markup_view = await render_pending_orders_view(show_all=show_all)
        await context.bot.send_message(chat_id=ops_chat_id, text=text_view, parse_mode="HTML", reply_markup=markup_view)
        return

    if cmd == ".pause":
        await _del_trigger()
        ref_arg = args[0] if args else None
        _, p_msg = await pause_order_timer_by_ref(ref_arg, customer_chat_id=customer_chat.id, actor_id=sender_id)
        await context.bot.send_message(chat_id=order_chat_id, text=p_msg, parse_mode="HTML")
        return

    if cmd == ".resume":
        await _del_trigger()
        ref_arg = args[0] if args else None
        _, r_msg = await resume_order_timer_by_ref(ref_arg, customer_chat_id=customer_chat.id, actor_id=sender_id)
        await context.bot.send_message(chat_id=order_chat_id, text=r_msg, parse_mode="HTML")
        return

    if cmd == ".addkpay":
        replied_pid = _get_replied_photo_id(msg)
        await _del_trigger()
        ref_arg = args[0] if args else None
        if not replied_pid:
            await context.bot.send_message(chat_id=ops_chat_id, text="⚠️ Reply to the 2nd KPay screenshot with <code>.addkpay [#ORD-ID]</code>.", parse_mode="HTML")
            return
        _, ak_msg = await attach_second_kpay_receipt(context.bot, replied_pid, ref_id=ref_arg, customer_chat_id=customer_chat.id, actor_id=sender_id)
        await context.bot.send_message(chat_id=ops_chat_id, text=ak_msg, parse_mode="HTML")
        return

    if cmd in (".holds", ".onholds"):
        await _del_trigger()
        text_view, markup_view = await render_holds_orders_view()
        await context.bot.send_message(chat_id=order_chat_id, text=text_view, parse_mode="HTML", reply_markup=markup_view)
        return

    if cmd in (".doneall", ".completeall") or (cmd == ".done" and args and args[0].lower() == "all"):
        await _del_trigger()
        count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=admin_name)
        if count == 0:
            await context.bot.send_message(
                chat_id=order_chat_id,
                text="✨ <b>No pending orders to complete.</b>",
                parse_mode="HTML",
            )
        else:
            refs_prev = ", ".join(completed_refs[:5])
            more_str = "..." if count > 5 else ""
            await context.bot.send_message(
                chat_id=order_chat_id,
                text=f"⚡ <b>All {count} pending order(s) completed!</b>\n<code>{refs_prev}{more_str}</code>",
                parse_mode="HTML",
            )
        return

    if cmd in (".orders", ".table"):
        await _del_trigger()
        class _DummyTarget:
            async def reply_text(self, t, parse_mode=None, reply_markup=None):
                await context.bot.send_message(chat_id=ops_chat_id, text=t, parse_mode=parse_mode or "HTML", reply_markup=reply_markup)
        await render_orders_table(_DummyTarget(), filter_mode="ALL", page=1, is_edit=False)
        return

    if cmd in (".settings", ".rates"):
        await _del_trigger()
        class _DummyTarget:
            async def reply_text(self, t, parse_mode=None, reply_markup=None):
                await context.bot.send_message(chat_id=ops_chat_id, text=t, parse_mode=parse_mode or "HTML", reply_markup=reply_markup)
        await render_admin_settings(_DummyTarget(), is_edit=False)
        return

    if cmd == ".setrate":
        await _del_trigger()
        if len(args) < 3:
            await context.bot.send_message(chat_id=ops_chat_id, text="⚠️ <b>Usage:</b> <code>.setrate 59 58 57 [buy_cost]</code>", parse_mode="HTML")
            return
        try:
            r1, r2, r3 = float(args[0]), float(args[1]), float(args[2])
            if not (0 < r1 <= 10000 and 0 < r2 <= 10000 and 0 < r3 <= 10000):
                raise ValueError
            bc = float(args[3]) if len(args) >= 4 else None
            if bc is not None and not (0 < bc <= 10000):
                raise ValueError
        except ValueError:
            await context.bot.send_message(chat_id=ops_chat_id, text="❌ Rates must be valid positive numbers.", parse_mode="HTML")
            return
        await set_config('tier1_rate', str(r1))
        await set_config('tier2_rate', str(r2))
        await set_config('tier3_rate', str(r3))
        cost_str = ""
        if bc is not None:
            await set_config('plus_buy_rate', str(bc))
            cost_str = f" | Buy Cost: {bc:g} Ks"
        await context.bot.send_message(chat_id=ops_chat_id, text=f"✅ Plus Tiers: {r1:g} / {r2:g} / {r3:g} Ks{cost_str}", parse_mode="HTML")
        return

    if cmd == ".setplus":
        await _del_trigger()
        if not args:
            await context.bot.send_message(chat_id=ops_chat_id, text="⚠️ <b>Usage:</b> <code>.setplus &lt;buy_cost&gt;</code> (or <code>.setplus &lt;base_rate&gt; &lt;buy_cost&gt;</code>)", parse_mode="HTML")
            return
        try:
            if len(args) == 1:
                v0 = float(args[0])
                if not (0 < v0 <= 10000):
                    raise ValueError
                await set_config('plus_buy_rate', str(v0))
                await context.bot.send_message(chat_id=ops_chat_id, text=f"✅ Plus Buy Cost: {v0:g} Ks", parse_mode="HTML")
            else:
                v0, v1 = float(args[0]), float(args[1])
                if not (0 < v0 <= 10000 and 0 < v1 <= 10000):
                    raise ValueError
                await set_config('tier3_rate', str(v0))
                await set_config('plus_buy_rate', str(v1))
                await context.bot.send_message(chat_id=ops_chat_id, text=f"✅ Plus Base: {v0:g} Ks | Buy Cost: {v1:g} Ks", parse_mode="HTML")
        except ValueError:
            await context.bot.send_message(chat_id=ops_chat_id, text="❌ Rates must be valid positive numbers.", parse_mode="HTML")
        return

    if cmd == ".setgp" and len(args) >= 2:
        await _del_trigger()
        try:
            gs, gb = float(args[0]), float(args[1])
            if not (0 < gs <= 10000 and 0 < gb <= 10000):
                raise ValueError
        except ValueError:
            await context.bot.send_message(chat_id=ops_chat_id, text="❌ Group rates must be valid positive numbers.", parse_mode="HTML")
            return
        await set_config('gp_sell_rate', str(gs))
        await set_config('gp_buy_rate', str(gb))
        await context.bot.send_message(chat_id=ops_chat_id, text=f"✅ Group Sell: {gs:g} Ks | Buy Cost: {gb:g} Ks", parse_mode="HTML")
        return

    if cmd == ".setgc":
        await _del_trigger()
        if not args or not args[0].replace(",", "").isdigit():
            await context.bot.send_message(chat_id=order_chat_id, text="⚠️ <b>Usage:</b> <code>.setgc &lt;sell_mmk&gt; [buy_mmk]</code>", parse_mode="HTML")
            return
        sell_v = args[0].replace(",", "")
        await set_config('gc_10_sell', sell_v)
        buy_txt = ""
        if len(args) >= 2 and args[1].replace(",", "").isdigit():
            buy_v = args[1].replace(",", "")
            await set_config('gc_10_buy', buy_v)
            buy_txt = f" | Buy Cost: {int(buy_v):,} Ks"
        await context.bot.send_message(chat_id=order_chat_id, text=f"✅ $10 Gift Card Sell: {int(sell_v):,} Ks{buy_txt}", parse_mode="HTML")
        return

    if cmd in (".notime", ".nt"):
        await _del_trigger()
        ref_arg = args[0] if args else None
        ok, nt_msg = await mark_order_exclude_timer(ref_arg, customer_chat_id=customer_chat.id)
        await context.bot.send_message(chat_id=order_chat_id, text=nt_msg, parse_mode="HTML")
        return

    if cmd == ".today":
        await _del_trigger()
        stats_data = await fetch_period_stats_data("TODAY")
        shop_name = await get_shop_name()
        try:
            card_buf = await generate_stats_card_image(stats_data, shop_name=shop_name)
        except Exception as e_st:
            await notify_ops_error(context.bot, "RECEIPT_GEN", "Stats card render failed (.today)", str(e_st))
            await context.bot.send_message(chat_id=ops_chat_id, text=f"❌ Failed to render stats card: <code>{html.escape(str(e_st))}</code>", parse_mode="HTML")
            return
        markup = build_stats_keyboard("TODAY")
        await context.bot.send_photo(
            chat_id=ops_chat_id,
            photo=card_buf,
            caption=format_stats_breakdown_caption(stats_data),
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if cmd == ".monthly":
        await _del_trigger()
        m_arg = args[0].strip() if args else None
        stats_data = await fetch_period_stats_data("MONTH", month_str=m_arg)
        shop_name = await get_shop_name()
        try:
            card_buf = await generate_stats_card_image(stats_data, shop_name=shop_name)
        except Exception as e_st:
            await notify_ops_error(context.bot, "RECEIPT_GEN", "Stats card render failed (.monthly)", str(e_st))
            await context.bot.send_message(chat_id=ops_chat_id, text=f"❌ Failed to render monthly stats card: <code>{html.escape(str(e_st))}</code>", parse_mode="HTML")
            return
        markup = build_stats_keyboard("MONTH")
        await context.bot.send_photo(
            chat_id=ops_chat_id,
            photo=card_buf,
            caption=format_stats_breakdown_caption(stats_data),
            parse_mode="HTML",
            reply_markup=markup,
        )
        return

    if cmd == ".stats":
        await _del_trigger()
        await context.bot.send_message(chat_id=ops_chat_id, text=await build_command_directory_text(), parse_mode="HTML")
        return

    if cmd == ".check" and args:
        await _del_trigger()
        ref_arg = args[0].strip()
        ref_id = ref_arg if ref_arg.startswith("#") else f"#{ref_arg}"
        async with open_db() as db:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, status, COALESCE(paid_to, 'ME'), COALESCE(method, 'PLUS'), kpay_txn_id, COALESCE(source, 'TELEGRAM'), COALESCE(bf_title, ''), COALESCE(item_label, ''), COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?)",
                (ref_id, ref_arg)
            )
            order = await cursor.fetchone()
        if not order:
            await context.bot.send_message(chat_id=ops_chat_id, text="❌ Order not found.", parse_mode="HTML")
            return
        kpay_lbl = await get_kpay_label(order[8])
        profit = order[6] if order[6] is not None else (order[4] - order[5])
        txn_line = f" | Txn: <code>{html.escape(str(order[10]))}</code>" if order[10] else ""
        src_lbl = order[11] or "TELEGRAM"
        promo_line = (
            f"\n🎄 Promo: <b>{html.escape(order[14] or 'PROMO')}</b> (+{int(order[15] or 0):,} R$)"
            if (order[14] or int(order[15] or 0) > 0)
            else ""
        )
        if order[9] == "BLOXFRUIT":
            item_disp = f"🍎 {html.escape(order[12] or order[2])}"
        elif order[9] == "BF_GAMEPASS":
            item_disp = f"🎮 {html.escape(order[13] or 'Blox Fruits Pass/Perm')} → <code>{html.escape(order[2])}</code> ({order[3]:,} R$)"
        else:
            item_disp = f"<code>{html.escape(order[2])}</code> — <b>{order[3]:,} R$</b>"
        pay_line_ord = (
            "Paid: AShop Wallet"
            if str(order[8] or "").strip().upper() == "WALLET"
            else f"KPay: {html.escape(kpay_lbl)}"
        )
        await context.bot.send_message(
            chat_id=ops_chat_id,
            text=(
                f"{item_disp} [{html.escape(src_lbl)}]{promo_line}\n"
                f"{pay_line_ord} | {order[4]:,} - {order[5]:,} = {profit:,} Ks\n"
                f"Customer: @{html.escape(order[1])} | Status: <b>{order[7]}</b>\n"
                f"Ref: <code>{html.escape(order[0])}</code>{txn_line}"
            ),
            parse_mode="HTML",
        )
        return

    if cmd == ".edit":
        await _del_trigger()
        if len(args) < 3:
            await context.bot.send_message(
                chat_id=order_chat_id,
                text="⚠️ <b>Usage:</b> <code>.edit #REF &lt;user|rbx|sale|cost|kpay&gt; &lt;value&gt;</code>",
                parse_mode="HTML"
            )
            return
        _, out_msg = await edit_order_field(args[0], args[1], " ".join(args[2:]))
        await context.bot.send_message(chat_id=order_chat_id, text=out_msg, parse_mode="HTML")
        return

    if cmd == ".refund":
        await _del_trigger()
        ref_arg = None
        refund_mmk = None
        for a in args:
            tok = a.strip()
            if not tok:
                continue
            parsed_m = _parse_mmk_token(tok)
            if parsed_m is not None and not tok.startswith("#") and not tok.upper().startswith(("ORD", "PRE")):
                refund_mmk = parsed_m
            elif ref_arg is None:
                ref_arg = tok

        _, out_msg = await close_partial_order_with_refund(
            context.bot,
            ref_id=ref_arg,
            refund_mmk_override=refund_mmk,
            target_chat_id=customer_chat.id,
            target_bconn_id=b_conn_id,
        )
        await context.bot.send_message(chat_id=order_chat_id, text=out_msg, parse_mode="HTML")
        return

    if cmd == ".delete" and args:
        await _del_trigger()
        ok_del, del_msg = await delete_order_by_ref(args[0], actor_id=sender_id, source_tag=".delete")
        await context.bot.send_message(chat_id=ops_chat_id, text=del_msg, parse_mode="HTML")
        return

    if cmd == ".undo":
        await _del_trigger()
        _, out_msg = await undo_order_by_ref(args, actor_id=sender_id)
        await context.bot.send_message(chat_id=order_chat_id, text=out_msg, parse_mode="HTML")
        return

    if cmd == ".bshop":
        await _del_trigger()
        text_view, markup_view = await render_bshop_status_view()
        await context.bot.send_message(chat_id=order_chat_id, text=text_view, parse_mode="HTML", reply_markup=markup_view)
        return

    if cmd == ".bshopsend":
        await _del_trigger()
        target_ref, partial_amount = parse_done_args(args)
        if not target_ref:
            await context.bot.send_message(
                chat_id=order_chat_id,
                text="⚠️ <b>Usage:</b> <code>.bshopsend #ORD-REF [amount]</code>\n<i>Example:</i> <code>.bshopsend #ORD-20261128-1234 500</code>",
                parse_mode="HTML",
            )
            return
        _, res_msg = await submit_order_to_bshop(context.bot, target_ref, partial_amount=partial_amount)
        await context.bot.send_message(chat_id=order_chat_id, text=res_msg, parse_mode="HTML")
        return

    if cmd in (".export", ".backup"):
        await _del_trigger()
        class _DummyMsg:
            async def reply_text(self, t, parse_mode=None):
                await context.bot.send_message(chat_id=ops_chat_id, text=t, parse_mode=parse_mode)
            async def reply_document(self, document, filename=None, caption=None, parse_mode=None):
                await context.bot.send_document(chat_id=ops_chat_id, document=document, filename=filename, caption=caption, parse_mode=parse_mode)
        dummy_upd = type("DummyUpd", (), {"effective_user": msg.from_user, "effective_chat": msg.chat, "message": _DummyMsg()})()
        if cmd == ".export":
            await cmd_export(dummy_upd, context)
        else:
            await cmd_backup(dummy_upd, context)
        return

    if cmd in (".receipt", ".rec"):
        await _del_trigger()
        if args and args[0].lower() in ("bf", "bfgp"):
            bf_args = args[1:]
            rblx_u = "Roblox"
            item_toks = bf_args
            if len(bf_args) >= 2 and not resolve_bf_gp_token(bf_args[0]):
                rblx_u = bf_args[0].strip().lstrip("@")
                item_toks = bf_args[1:]
            parsed_bf = _parse_bf_item_tokens(item_toks)
            if parsed_bf:
                item_lbl, total_rbx, icon_csv = format_bf_multi_items(parsed_bf)
                sell_r = await get_bf_gp_rate_mmk()
                buy_r_raw = await get_config("bf_gp_buy_rate", str(DEFAULT_BF_GP_BUY_RATE_MMK))
                buy_r = int(round(float(buy_r_raw or DEFAULT_BF_GP_BUY_RATE_MMK))) if str(buy_r_raw or "").strip() not in ("", "0") else DEFAULT_BF_GP_BUY_RATE_MMK
                sale_p = sum(calc_bf_item_prices(it, q, sell_r, buy_r)[0] for it, q in parsed_bf)
                ref_id = f"#TEST-{random.randint(1000, 9999)}"
                img_buf = await generate_order_receipt_image(
                    ref_id=ref_id,
                    roblox_user=rblx_u,
                    robux_amount=total_rbx,
                    sale_price=sale_p,
                    status="PENDING",
                    method="BF_GAMEPASS",
                    shop_name=await get_shop_name(),
                    bot=context.bot,
                    item_label=item_lbl,
                    item_icons=icon_csv,
                )
                img_buf.seek(0)
                cap = (
                    f"🧪 <b>BF Receipt Preview</b> (Not saved in DB)\n\n"
                    f"• Item: <b>{html.escape(item_lbl)}</b>\n"
                    f"• Roblox: <code>{html.escape(rblx_u)}</code>\n"
                    f"• Total: <b>{sale_p:,} MMK</b> ({total_rbx:,} R$)\n"
                    f"• Ref: <code>{ref_id}</code>"
                )
                send_kw = {"chat_id": customer_chat.id, "photo": img_buf, "caption": cap, "parse_mode": "HTML"}
                if b_conn_id:
                    send_kw["business_connection_id"] = b_conn_id
                await context.bot.send_photo(**send_kw)
                return
        test_data = parse_receipt_test_args(args)
        if test_data:
            await generate_and_send_test_receipt(
                context.bot,
                chat_id=customer_chat.id,
                b_conn_id=b_conn_id,
                method=test_data["method"],
                robux_amount=test_data["robux_amount"],
                roblox_user=test_data["roblox_user"],
                status=test_data["status"],
                promo_flag=test_data.get("promo_flag", False),
            )
            return

        ref_arg = args[0] if args else None
        _, status_msg = await send_order_receipt_to_customer(
            context.bot,
            ref_id=ref_arg,
            override_chat_id=customer_chat.id,
            override_bconn_id=b_conn_id,
            reply_chat_id=order_chat_id,
        )
        await context.bot.send_message(chat_id=order_chat_id, text=status_msg, parse_mode="HTML")
        return

    if cmd == ".giftdone":
        await _del_trigger()
        if not args:
            await context.bot.send_message(
                chat_id=order_chat_id,
                text="⚠️ <b>Usage:</b> <code>.giftdone [#ORD-ID] &lt;giftcard_code&gt;</code>",
                parse_mode="HTML",
            )
            return
        first_tok = args[0].strip()
        if first_tok.startswith("#") or re.match(r"^(?:ORD|SAL|PRE)-", first_tok, re.IGNORECASE):
            target_ref = first_tok
            raw_code = " ".join(args[1:])
        else:
            raw_code = " ".join(args)
            async with aiosqlite.connect(DB_PATH) as db:
                cur_gc = await db.execute(
                    "SELECT ref_id FROM orders WHERE (customer_chat_id = ? OR customer = ?) AND COALESCE(method, 'GROUP') = 'GIFTCARD' AND status IN ('PENDING', 'PARTIAL', 'ON_HOLD') ORDER BY start_time ASC LIMIT 1",
                    (customer_chat.id, customer_handle),
                )
                row_gc = await cur_gc.fetchone()
            target_ref = row_gc[0] if row_gc else ""
        if not target_ref or not raw_code.strip():
            await context.bot.send_message(
                chat_id=order_chat_id,
                text="❌ No active pending Gift Card order found or missing gift card code.",
                parse_mode="HTML",
            )
            return
        _, msg_out, _ = await complete_giftcard_order_by_ref(
            context.bot,
            target_ref,
            raw_code,
            triggered_by=admin_name,
            reply_chat_id=order_chat_id,
            fallback_chat_id=customer_chat.id,
            fallback_bconn_id=b_conn_id,
        )
        await context.bot.send_message(chat_id=order_chat_id, text=msg_out, parse_mode="HTML")
        return

    if cmd == ".done":
        await _del_trigger()
        target_ref, partial_amount, raw_extra = parse_done_command_args(args)
        if target_ref:
            found_ref, found_method, found_status = await _resolve_order_method_by_ref(target_ref)
            if found_ref and found_method == "GIFTCARD":
                if found_status == "COMPLETED":
                    await context.bot.send_message(
                        chat_id=order_chat_id,
                        text=f"❌ Order <code>{html.escape(found_ref)}</code> is already completed.",
                        parse_mode="HTML",
                    )
                    return
                clean_gc = clean_giftcard_code(raw_extra)
                if sum(1 for c in clean_gc if c.isalnum()) < 4:
                    await context.bot.send_message(
                        chat_id=order_chat_id,
                        text=(
                            f"❌ <b>Gift Card Code Required!</b>\n\n"
                            f"Order <code>{html.escape(found_ref)}</code> is a Gift Card order and cannot be completed without the code.\n"
                            f"Please rerun with the code:\n<code>/done {html.escape(found_ref)} &lt;giftcard_code&gt;</code>"
                        ),
                        parse_mode="HTML",
                    )
                    return
                _, msg_out, _ = await complete_giftcard_order_by_ref(
                    context.bot,
                    found_ref,
                    raw_extra,
                    triggered_by=admin_name,
                    reply_chat_id=order_chat_id,
                    fallback_chat_id=customer_chat.id,
                    fallback_bconn_id=b_conn_id,
                )
                await context.bot.send_message(chat_id=order_chat_id, text=msg_out, parse_mode="HTML")
                return

            ok, msg_out, _ = await complete_order_by_ref(context.bot, target_ref, triggered_by=admin_name, fallback_chat_id=customer_chat.id, fallback_bconn_id=b_conn_id, partial_amount=partial_amount)
            await context.bot.send_message(chat_id=order_chat_id, text=msg_out, parse_mode="HTML")
            return

        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute(
                "SELECT ref_id, COALESCE(method, 'GROUP') FROM orders WHERE (customer_chat_id = ? OR customer = ?) AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC LIMIT 1",
                (customer_chat.id, customer_handle)
            )
            row = await cursor.fetchone()
        if row:
            ord_ref, ord_method = row[0], str(row[1] or "GROUP").upper().strip()
            if ord_method == "GIFTCARD":
                raw_code = " ".join(args).strip()
                clean_gc = clean_giftcard_code(raw_code)
                if sum(1 for c in clean_gc if c.isalnum()) < 4:
                    await context.bot.send_message(
                        chat_id=order_chat_id,
                        text=(
                            f"❌ <b>Gift Card Code Required!</b>\n\n"
                            f"Order <code>{html.escape(ord_ref)}</code> is a Gift Card order and cannot be completed without the code.\n"
                            f"Please rerun with the code:\n<code>.done {html.escape(ord_ref)} &lt;giftcard_code&gt;</code>"
                        ),
                        parse_mode="HTML",
                    )
                    return
                _, msg_out, _ = await complete_giftcard_order_by_ref(
                    context.bot,
                    ord_ref,
                    raw_code,
                    triggered_by=admin_name,
                    reply_chat_id=order_chat_id,
                    fallback_chat_id=customer_chat.id,
                    fallback_bconn_id=b_conn_id,
                )
                await context.bot.send_message(chat_id=order_chat_id, text=msg_out, parse_mode="HTML")
                return
            if args and partial_amount is None:
                await context.bot.send_message(
                    chat_id=order_chat_id,
                    text=f"❌ Order <code>#{html.escape(args[0].lstrip('#'))}</code> not found.",
                    parse_mode="HTML",
                )
                return
            ok, msg_out, _ = await complete_order_by_ref(context.bot, ord_ref, triggered_by=admin_name, fallback_chat_id=customer_chat.id, fallback_bconn_id=b_conn_id, partial_amount=partial_amount)
            await context.bot.send_message(chat_id=order_chat_id, text=msg_out, parse_mode="HTML")
        else:
            if partial_amount is not None:
                await context.bot.send_message(
                    chat_id=order_chat_id,
                    text="❌ No active pending or partial order found for this customer.",
                    parse_mode="HTML",
                )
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
        try:
            profile = await fetch_roblox_profile(username, raise_on_api_error=True)
        except Exception as e_rblx:
            err_detail = f"{type(e_rblx).__name__}: {e_rblx!r}"
            await notify_ops_error(context.bot, "ROBLOX_API", f"Roblox lookup failed for @{username} (.user)", err_detail)
            await _send_in_dm(f"⚠️ Roblox API error looking up <code>@{html.escape(username)}</code> ({html.escape(str(e_rblx) or type(e_rblx).__name__)}).")
            return
        if not profile:
            await _send_in_dm(f"❌ Roblox user <code>@{html.escape(username)}</code> not found.")
            return
        if profile.get("warnings"):
            await notify_ops_error(
                context.bot,
                "ROBLOX_API",
                f"Roblox partial lookup warning for @{username} (.user)",
                "\n".join(profile["warnings"]),
            )

        shop_name = await get_shop_name()
        try:
            card_buf = await generate_user_card_image(profile, shop_name=shop_name)
        except Exception as e_card:
            await notify_ops_error(context.bot, "RECEIPT_GEN", f"User card render failed for @{username}", str(e_card))
            await _send_in_dm(f"❌ Failed to render profile card for <code>@{html.escape(username)}</code>.")
            return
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
            custom_note=note_str,
            reply_chat_id=order_chat_id,
        )
        await context.bot.send_message(chat_id=order_chat_id, text=msg_out, parse_mode="HTML")
        return

    # ------------------------------------------
    # E0. Blox Fruits Gamepass / Perm / Limited Items (.bf, .bfs)
    # ------------------------------------------
    if cmd in (".bf", ".bfs"):
        replied_pid = _get_replied_photo_id(msg)
        await _del_trigger()
        await _handle_bf_dm_command(
            update, context,
            customer_chat=customer_chat,
            b_conn_id=b_conn_id,
            ops_chat_id=ops_chat_id,
            order_chat_id=order_chat_id,
            args=args,
            is_silent=(cmd == ".bfs"),
            replied_pid=replied_pid,
        )
        return

    # ------------------------------------------
    # E. Order Logging inside Customer DM (.p, .g, .ps, .gs, .gc, .gcs, .giftcard)
    # ------------------------------------------
    if cmd in (".p", ".plus", ".g", ".gp", ".ps", ".gs", ".gc", ".gcs", ".giftcard"):
        # Read replied photo ID in memory and delete admin's trigger command immediately before slow OCR/downloads
        replied_pid = _get_replied_photo_id(msg)
        await _del_trigger()

        is_giftcard = cmd in (".gc", ".gcs", ".giftcard")
        method = "GIFTCARD" if is_giftcard else ("PLUS" if cmd.startswith(".p") else "GROUP")
        is_silent = cmd in (".ps", ".gs", ".gcs")
        default_col = await get_config('default_payment_collector', 'FRIEND')
        clean_args, exclude_timer = _pop_notime_flag(args)
        has_xmas_promo = False
        if method == "PLUS":
            clean_args, has_xmas_promo = _pop_xmas_promo_flag(clean_args)

        explicit_paid_to = False
        if cmd == ".giftcard":
            parsed_gc = parse_giftcard_order_args(
                ["__DM__"] + clean_args,
                default_col,
                default_sale=int(round(float(await get_config('gc_10_sell', str(DEFAULT_GIFTCARD_SALE))))),
                default_cost=int(round(float(await get_config('gc_10_buy', str(DEFAULT_GIFTCARD_COST))))),
            )
            if parsed_gc:
                robux_amount = parsed_gc["robux_amount"]
                custom_sale = parsed_gc["sale_price"]
                custom_cost = parsed_gc["cost_price"]
                paid_to = parsed_gc["paid_to"]
                explicit_paid_to = bool(parsed_gc.get("explicit_paid_to"))
                exclude_timer = exclude_timer or parsed_gc["exclude_timer"]
            else:
                robux_amount = DEFAULT_GIFTCARD_ROBUX
                custom_sale = None
                custom_cost = None
                paid_to = default_col
            roblox_user = "GIFT_CARD"
        elif is_giftcard:
            rem_gc = list(clean_args)
            paid_to = default_col
            if rem_gc and rem_gc[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner"):
                tok = rem_gc.pop(-1).lower()
                paid_to = "ME" if tok in ("me", "my", "admin") else "FRIEND"
                explicit_paid_to = True
            qty = 1
            custom_sale = None
            custom_cost = None
            if rem_gc and rem_gc[0].isdigit() and 1 <= int(rem_gc[0]) <= 20:
                qty = int(rem_gc.pop(0))
            if len(rem_gc) >= 1:
                custom_sale = _parse_mmk_token(rem_gc[0])
            if len(rem_gc) >= 2:
                custom_cost = _parse_mmk_token(rem_gc[1])
            robux_amount = qty * 1000
            roblox_user = "GIFT_CARD"
        else:
            robux_amount, roblox_user, custom_sale, custom_cost, paid_to, explicit_paid_to = _parse_dm_order_args_ex(clean_args, default_col)

        # Strictly OCR & attach ONLY the photo message being replied to (never recent DM history)
        dm_photo_ids = [replied_pid] if replied_pid else []

        # Run KPay photo download + OCR/QR in PARALLEL with Roblox user/avatar prefetch!
        kpay_task = (
            _download_and_scan_kpay_photo(context.bot, replied_pid, err_label=f"DM {cmd}")
            if replied_pid
            else asyncio.sleep(0, result=(None, None))
        )
        prefetch_task = (
            prefetch_roblox_accounts(roblox_user)
            if (not is_giftcard and roblox_user and roblox_user != "N/A")
            else asyncio.sleep(0, result=None)
        )
        (ocr_res, dup_err), _ = await asyncio.gather(kpay_task, prefetch_task)

        kpay_txn_id = None
        ocr_mmk = None
        kpay_warn_html = ""
        kpay_meta_html = ""
        if dup_err:
            await context.bot.send_message(chat_id=ops_chat_id, text=dup_err, parse_mode="HTML")
            return
        if ocr_res:
            ocr_mmk = ocr_res.get("amount_mmk")
            kpay_txn_id = ocr_res.get("txn_id")
            if not explicit_paid_to and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
                paid_to = ocr_res["detected_collector"]
            kpay_meta_html = format_kpay_scan_summary_html(ocr_res, compact=True, include_warnings=False)
            kpay_warn_html = format_kpay_warnings_html(ocr_res)

        joined_photo_ids = replied_pid if replied_pid else None

        if not is_giftcard and robux_amount <= 0:
            est_source_mmk = custom_sale or ocr_mmk
            if est_source_mmk:
                robux_amount = await estimate_robux_from_mmk(est_source_mmk, method)

        if robux_amount <= 0:
            await context.bot.send_message(
                chat_id=ops_chat_id,
                text="⚠️ <b>Invalid DM Order Format:</b>\nUse <code>.p 100 username [paid_mmk]</code> or <code>.gc [qty]</code>.",
                parse_mode="HTML"
            )
            return

        if not is_silent and not is_giftcard and (not roblox_user or roblox_user == "N/A"):
            await context.bot.send_message(
                chat_id=ops_chat_id,
                text="⚠️ <b>Roblox Username Required!</b>\nPending orders must include a username.\nExample: <code>.p 100 coolguy123</code>",
                parse_mode="HTML"
            )
            return

        base_robux = robux_amount
        raw_roblox_user = roblox_user
        promo_tag = ""
        bonus_robux = 0
        promo_warn_html = ""

        sell_rate, buy_rate = await get_method_rates(method, base_robux)
        await ensure_promo_columns()
        if has_xmas_promo and method == "PLUS":
            promo_info = await compute_xmas_promo_bonus(base_robux)
            bonus_robux = promo_info["bonus_robux"]
            if bonus_robux > 0:
                promo_tag = promo_info["promo_code"]
                robux_amount = base_robux + bonus_robux
                roblox_user = _apply_bonus_to_multi_accounts(raw_roblox_user, base_robux, bonus_robux)
                if promo_info["capped_by_pool"]:
                    promo_warn_html = (
                        f"\n🎄 <b>PROMO POOL CAP:</b> Gave +{bonus_robux:,} R$ "
                        f"(pool {promo_info['pool_used'] + bonus_robux:,}/{promo_info['pool_cap']:,} R$)."
                    )
            else:
                promo_warn_html = (
                    f"\n⚠️ <b>PROMO POOL FULL:</b> {promo_info['promo_code']} pool "
                    f"({promo_info['pool_cap']:,} R$) exhausted — logged without bonus."
                )

        if is_giftcard:
            gc_scale = get_giftcard_robux_equiv(robux_amount) / 1000.0
            sale_price = custom_sale if custom_sale is not None else int(round(gc_scale * sell_rate))
            base_cost_price = custom_cost if custom_cost is not None else int(round(gc_scale * buy_rate))
        else:
            sale_price = custom_sale if custom_sale is not None else int(round(base_robux * sell_rate))
            base_cost_price = custom_cost if custom_cost is not None else int(round(robux_amount * buy_rate))
        cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)

        mistake_warn = (
            await build_order_mistake_warnings(robux_amount, sale_price, cost_price, method, ocr_mmk=ocr_mmk, bonus_robux=bonus_robux)
        ) + kpay_warn_html + promo_warn_html

        now_dt = now_mmt()
        today_str = now_dt.strftime("%Y%m%d")
        now_iso = now_dt.isoformat()

        own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
        has_second_photo_hint = _has_other_recent_dm_photo(customer_chat.id, replied_pid, within_sec=300.0)
        second_photo_note = (
            "\n💡 <i>Another recent photo detected in this DM — reply <code>.addkpay</code> to attach it as Slip 2.</i>"
            if has_second_photo_hint
            else ""
        )
        await ensure_kpay_column()

        if is_silent:
            ref_id = f"#SAL-{today_str}-{random.randint(1000, 9999)}"
            depleted_sal: list[str] = []
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute("BEGIN IMMEDIATE")
                try:
                    if has_xmas_promo and method == "PLUS":
                        p_tx = await compute_xmas_promo_bonus(base_robux, db=db)
                        if p_tx["bonus_robux"] != bonus_robux:
                            bonus_robux = p_tx["bonus_robux"]
                            promo_tag = p_tx["promo_code"] if bonus_robux > 0 else ""
                            robux_amount = base_robux + bonus_robux
                            roblox_user = _apply_bonus_to_multi_accounts(raw_roblox_user, base_robux, bonus_robux)
                            base_cost_price = custom_cost if custom_cost is not None else int(round(robux_amount * buy_rate))
                            cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
                            promo_warn_html = (
                                f"\n🎄 <b>PROMO POOL CAP:</b> Gave +{bonus_robux:,} R$ (pool {p_tx['pool_used'] + bonus_robux:,}/{p_tx['pool_cap']:,} R$)."
                                if bonus_robux > 0
                                else f"\n⚠️ <b>PROMO POOL FULL:</b> {p_tx['promo_code']} pool ({p_tx['pool_cap']:,} R$) exhausted — logged without bonus."
                            )
                            mistake_warn = (
                                await build_order_mistake_warnings(robux_amount, sale_price, cost_price, method, ocr_mmk=ocr_mmk, bonus_robux=bonus_robux)
                            ) + kpay_warn_html + promo_warn_html
                    await db.execute('''
                        INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock, source, exclude_timer, promo_tag, bonus_robux)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', ?, ?, ?, ?, ?, ?, ?, ?, 'TELEGRAM', ?, ?, ?)
                    ''', (ref_id, customer_handle, roblox_user, robux_amount, sale_price, cost_price, profit, now_iso, now_iso, method, paid_to, settled_val, joined_photo_ids, customer_chat.id, b_conn_id, kpay_txn_id, own_stock_val, exclude_timer, promo_tag, bonus_robux))
                    st_res = await adjust_method_stock_qty(db, method, -normalize_stock_units(method, robux_amount))
                    if st_res and st_res[0] > 0 and st_res[1] == 0:
                        depleted_sal.append(method)
                    await db.commit()
                except Exception:
                    await db.rollback()
                    raise
            if depleted_sal:
                await _notify_stock_zero(context.bot, depleted_sal)
            await log_order_debt_add(
                ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
                actor_id=sender_id, note=f"{method} {roblox_user}",
            )

            await record_customer_completed_order(
                tg_user_id=customer_chat.id,
                username=customer_chat.username or customer_handle,
                full_name=customer_full_name,
                roblox_user=roblox_user,
                robux_amount=0 if is_giftcard else robux_amount,
                sale_price=sale_price,
                order_time=now_iso,
                order_ref_id=ref_id,
            )

            own_note = ""
            if paid_to == "FRIEND" and settled_val == 0:
                kpay_fwd = await forward_kpay_receipt_to_friend(
                    context.bot, ref_id, sale_price, paid_to, dm_photo_ids, kpay_txn_id,
                    cost_price=cost_price, profit=profit, own_stock=own_stock_on,
                    method=method, roblox_user=roblox_user, robux_amount=robux_amount,
                    settled=settled_val, kpay_meta_html=kpay_meta_html,
                    qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
                )
                if own_stock_on:
                    own_note = (
                        "\n📦 <i>Own Stock — KPay verify sent</i>"
                        if kpay_fwd
                        else "\n📦 <i>Own Stock — KPay verify failed/unconfigured</i>"
                    )
            elif own_stock_on:
                own_note = "\n📦 <i>Own Stock Mode</i>"

            card_preview = await build_friend_dispatch_text(
                ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id,
                own_stock=own_stock_on, method=method,
                promo_tag=promo_tag, bonus_robux=bonus_robux,
            )
            kpay_blk = f"\n{kpay_meta_html}" if kpay_meta_html else ""
            await context.bot.send_message(
                chat_id=order_chat_id,
                text=f"✅ <b>Silent Sale</b>\n{card_preview}{own_note}{kpay_blk}{mistake_warn}",
                parse_mode="HTML"
            )
            return

        ref_id = await _generate_unique_ref_id("ORD", today_str)
        depleted_ord: list[str] = []
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                if has_xmas_promo and method == "PLUS":
                    p_tx = await compute_xmas_promo_bonus(base_robux, db=db)
                    if p_tx["bonus_robux"] != bonus_robux:
                        bonus_robux = p_tx["bonus_robux"]
                        promo_tag = p_tx["promo_code"] if bonus_robux > 0 else ""
                        robux_amount = base_robux + bonus_robux
                        roblox_user = _apply_bonus_to_multi_accounts(raw_roblox_user, base_robux, bonus_robux)
                        base_cost_price = custom_cost if custom_cost is not None else int(round(robux_amount * buy_rate))
                        cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
                        promo_warn_html = (
                            f"\n🎄 <b>PROMO POOL CAP:</b> Gave +{bonus_robux:,} R$ (pool {p_tx['pool_used'] + bonus_robux:,}/{p_tx['pool_cap']:,} R$)."
                            if bonus_robux > 0
                            else f"\n⚠️ <b>PROMO POOL FULL:</b> {p_tx['promo_code']} pool ({p_tx['pool_cap']:,} R$) exhausted — logged without bonus."
                        )
                        mistake_warn = (
                            await build_order_mistake_warnings(robux_amount, sale_price, cost_price, method, ocr_mmk=ocr_mmk, bonus_robux=bonus_robux)
                        ) + kpay_warn_html + promo_warn_html
                await db.execute('''
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, status, method, paid_to, settled, receipt_file_id, customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock, source, exclude_timer, supplier, promo_tag, bonus_robux)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?, 'TELEGRAM', ?, 'LOCAL', ?, ?)
                ''', (ref_id, customer_handle, roblox_user, robux_amount, sale_price, cost_price, profit, now_iso, method, paid_to, settled_val, joined_photo_ids, customer_chat.id, b_conn_id, kpay_txn_id, own_stock_val, exclude_timer, promo_tag, bonus_robux))
                st_res = await adjust_method_stock_qty(db, method, -normalize_stock_units(method, robux_amount))
                if st_res and st_res[0] > 0 and st_res[1] == 0:
                    depleted_ord.append(method)
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        if depleted_ord:
            await _notify_stock_zero(context.bot, depleted_ord)
        await log_order_debt_add(
            ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
            actor_id=sender_id, note=f"{method} {roblox_user}",
        )

        # Pre-resolve non-blocking flags and run Customer Receipt || KPay/Partner Dispatch || Order Group Card CONCURRENTLY!
        dm_receipt_on, will_dispatch_gp, friend_uid, shop_name, received_note, card_preview, use_kpay_grp = await asyncio.gather(
            is_feature_enabled('toggle_dm_order_receipt', default='1'),
            should_dispatch_method_to_friend("GROUP"),
            get_friend_id(),
            get_shop_name(),
            get_config('dm_order_received_text', DEFAULT_ORDER_RECEIVED_NOTE),
            build_friend_dispatch_text(
                ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id,
                own_stock=own_stock_on, method=method,
                promo_tag=promo_tag, bonus_robux=bonus_robux,
            ),
            is_feature_enabled('toggle_kpay_group', default='0'),
        )

        async def _send_customer_receipt_task():
            if not dm_receipt_on:
                return
            if is_giftcard:
                item_disp = f"• Item: <b>{html.escape(format_giftcard_item_label(robux_amount, short=True))}</b> ({sale_price:,} Ks)\n"
            elif bonus_robux > 0:
                item_disp = (
                    f"• Username: <code>{html.escape(roblox_user)}</code>\n"
                    f"• Amount: <b>{robux_amount:,} Robux</b> ({base_robux:,} + {bonus_robux:,} 🎄 Bonus • {sale_price:,} Ks)\n"
                )
            else:
                item_disp = f"• Username: <code>{html.escape(roblox_user)}</code>\n• Amount: <b>{robux_amount:,} Robux</b> ({sale_price:,} Ks)\n"
            dm_receipt = (
                "<b>Order Received! <tg-emoji emoji-id='5956127068314930874'>✅</tg-emoji></b>\n\n"
                f"{item_disp}"
                f"• Ref: <code>{ref_id}</code>\n\n"
                f"{render_custom_emojis(received_note)}"
            )
            try:
                banner_png = await generate_order_receipt_image(
                    ref_id, roblox_user, robux_amount, sale_price, status="PENDING", method=method, shop_name=shop_name, bot=context.bot,
                    promo_tag=promo_tag, bonus_robux=bonus_robux,
                )
                banner_png.seek(0)
                await context.bot.send_photo(
                    chat_id=customer_chat.id,
                    photo=banner_png,
                    caption=dm_receipt,
                    parse_mode="HTML",
                    business_connection_id=b_conn_id
                )
            except Exception as e_dm:
                print(f"[BUSINESS DM PHOTO SEND ERR - FALLING BACK TO TEXT] {e_dm}")
                await notify_ops_error(context.bot, "RECEIPT_GEN", f"Order receipt send/gen failed for {ref_id}", str(e_dm))
                try:
                    await context.bot.send_message(
                        chat_id=customer_chat.id,
                        text=dm_receipt,
                        parse_mode="HTML",
                        business_connection_id=b_conn_id
                    )
                except Exception as e_fb:
                    await notify_ops_error(context.bot, "DM_DELIVERY", f"Fallback text receipt DM failed for {ref_id}", str(e_fb))

        async def _dispatch_friend_task():
            await dispatch_order_to_friend(
                context.bot, ref_id, customer_handle, roblox_user, robux_amount, sale_price, cost_price, profit, method, paid_to, dm_photo_ids, kpay_txn_id,
                settled=settled_val, source="TELEGRAM", kpay_meta_html=kpay_meta_html,
                qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
                promo_tag=promo_tag, bonus_robux=bonus_robux,
            )

        async def _send_order_card_task():
            nt_note = "\n⏱️ <i>Timer Paused (Excluded from median)</i>" if exclude_timer else ""
            if is_giftcard:
                kpay_grp_active = use_kpay_grp and (await get_kpay_group_id() != 0)
                kpay_note = " | 🧾 KPay logged" if (paid_to == "FRIEND" and kpay_grp_active and replied_pid) else ""
                gp_note = (
                    f"\n🎁 <i>Gift Card ({html.escape(admin_name)} fulfills{kpay_note})</i>"
                    f"\nComplete: <code>/done {html.escape(ref_id)} CODE</code>"
                )
            elif own_stock_on:
                if paid_to == "FRIEND" and settled_val == 0:
                    gp_note = f"\n📦 <i>Own Stock ({html.escape(admin_name)} fulfills — KPay verify sent)</i>"
                else:
                    gp_note = f"\n📦 <i>Own Stock ({html.escape(admin_name)} fulfills)</i>"
            elif method == "GROUP" and not (will_dispatch_gp and bool(friend_uid)):
                gp_note = f"\n👤 <i>Group Payout ({html.escape(admin_name)} fulfills)</i>"
            else:
                gp_note = ""

            kpay_blk = f"\n{kpay_meta_html}" if kpay_meta_html else ""
            btn_amt = format_giftcard_item_label(robux_amount, short=True) if is_giftcard else f"{robux_amount:,} R$"
            admin_btn = build_order_card_keyboard(ref_id, method, roblox_user, btn_amt)
            await context.bot.send_message(
                chat_id=order_chat_id,
                text=f"{card_preview}{gp_note}{nt_note}{kpay_blk}{mistake_warn}",
                parse_mode="HTML",
                reply_markup=admin_btn
            )

        await asyncio.gather(
            _send_customer_receipt_task(),
            _dispatch_friend_task(),
            _send_order_card_task(),
        )

async def handle_forwarded_customer_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not update.effective_chat:
        return
    # Strictly DM-only: NEVER trigger forward-sale-tracking in groups or supergroups
    if update.effective_chat.type != "private":
        return
    if not await is_feature_enabled('toggle_forward_to_log', default='1'):
        return
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not is_admin(user_id, chat_id):
        return
    if not await ensure_order_group_allowed(update):
        return

    meta = extract_forward_metadata(msg)
    if not meta:
        return

    ocr_lines = ""
    if meta.get("photo_id"):
        ocr_res, dup_err = await _download_and_scan_kpay_photo(
            context.bot, meta["photo_id"], err_label="Forwarded KPay", reference_dt=meta.get("timestamp_dt")
        )
        if ocr_res:
            mmk_val = ocr_res.get("amount_mmk")
            txn_val = ocr_res.get("txn_id")
            meta["kpay_mmk"] = mmk_val
            meta["kpay_txn_id"] = txn_val
            if ocr_res.get("detected_collector") in ("ME", "FRIEND"):
                meta["kpay_collector"] = ocr_res["detected_collector"]

            est_rbx = await estimate_robux_from_mmk(mmk_val, "PLUS") if mmk_val else 0
            dup_str = "✅ Unused"
            if dup_err and txn_val:
                is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_val)
                if is_dup:
                    dup_str = f"🚨 <b>DUPLICATE (Used on {dup_ref} by @{html.escape(dup_cust or '')})</b>"
            est_line = f"• Est. Plus: ≈ <b>{est_rbx:,} R$</b>" if est_rbx else ""
            ocr_lines = "\n🧾 <b>KPay OCR + QR Scan:</b>\n" + format_kpay_scan_summary_html(
                ocr_res, dup_status=dup_str, est_line=est_line
            ) + "\n"

    admin_forward_cache[user_id] = meta
    admin_forward_cache[f"msg_{msg.message_id}"] = meta

    rblx_disp = f"<code>{html.escape(meta['roblox_user'])}</code>" if meta["roblox_user"] != "N/A" else "<i>None (Include username in reply)</i>"
    def_col = meta.get("kpay_collector") or await get_config('default_payment_collector', 'FRIEND')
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
    ref_id, amount, _ = parse_done_command_args(args)
    return ref_id, amount


def parse_done_command_args(args: list[str]) -> tuple[str | None, int | None, str]:
    """Parses /done & .done args into (ref_id, partial_robux, raw_extra_text)."""
    ref_id = None
    rest_tokens: list[str] = []
    for a in (args or []):
        val = a.strip()
        if not val:
            continue
        if ref_id is None and (val.startswith("#") or re.match(r"^(?:ORD|SAL|PRE|TEST)-", val, re.IGNORECASE)):
            ref_id = val if val.startswith("#") else f"#{val}"
            continue
        rest_tokens.append(val)

    raw_extra = " ".join(rest_tokens).strip()
    amount = None
    if len(rest_tokens) == 1:
        tok = rest_tokens[0]
        clean_num = tok.replace(",", "").replace("_", "").lower().replace("r$", "").replace("rbx", "").replace("r", "")
        if clean_num.isdigit() and 0 < int(clean_num) <= 100000:
            amount = int(clean_num)

    # Fallback: if no explicit # or ORD- prefix, allow single bare token as ref_id when not a partial Robux integer
    if ref_id is None and len(rest_tokens) == 1 and amount is None:
        # Leave ref_id None when caller may be passing a standalone voucher code in DM;
        # callers in bot chat can resolve bare refs via _resolve_order_method_by_ref.
        pass

    return ref_id, amount, raw_extra


async def _resolve_order_method_by_ref(ref_arg: str) -> tuple[str | None, str | None, str | None]:
    """Resolves (canonical_ref_id, method, status) case-insensitively with or without # prefix."""
    clean = (ref_arg or "").strip()
    if not clean:
        return None, None, None
    norm = clean if clean.startswith("#") else f"#{clean}"
    no_hash = norm.lstrip("#")
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT ref_id, COALESCE(method, 'GROUP'), status FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
            (norm, no_hash),
        )
        row = await cur.fetchone()
    if not row:
        return None, None, None
    return row[0], str(row[1] or "GROUP").upper().strip(), str(row[2] or "").upper().strip()

async def mark_order_exclude_timer(ref_id: str | None = None, customer_chat_id: int | None = None) -> tuple[bool, str]:
    """Marks an active pending/partial order with exclude_timer=1 without placing it on hold."""
    target = (ref_id or "").strip()
    if target and not target.startswith("#"):
        target = f"#{target}"

    async with open_db() as db:
        if target:
            cur = await db.execute(
                "SELECT ref_id, status FROM orders WHERE UPPER(ref_id) = UPPER(?) LIMIT 1",
                (target,),
            )
            row = await cur.fetchone()
        elif customer_chat_id:
            cur = await db.execute(
                "SELECT ref_id, status FROM orders WHERE customer_chat_id = ? AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1",
                (customer_chat_id,),
            )
            row = await cur.fetchone()
        else:
            cur = await db.execute(
                "SELECT ref_id, status FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
            )
            row = await cur.fetchone()

        if not row:
            return False, "❌ No matching active order found."
        found_ref, found_status = row[0], str(row[1] or "").upper()
        if found_status == "COMPLETED":
            return False, f"⚠️ <code>{html.escape(found_ref)}</code> is already <b>COMPLETED</b> — timer cannot be excluded."
        await db.execute(
            "UPDATE orders SET exclude_timer = 1, duration_seconds = NULL WHERE ref_id = ? AND status != 'COMPLETED'",
            (found_ref,),
        )
        await db.commit()
    return True, f"⏱️ <b>Timer Excluded:</b> <code>{html.escape(found_ref)}</code> remains <b>{html.escape(found_status)}</b> and is excluded from median delivery time."


async def pause_order_timer_by_ref(
    ref_id: str | None = None,
    customer_chat_id: int | None = None,
    actor_id: int = 0,
) -> tuple[bool, str]:
    """Manually pauses an active order's fulfillment timer without changing order status."""
    target = (ref_id or "").strip()
    if target and not target.startswith("#"):
        target = f"#{target}"
    now_iso = now_mmt_iso()
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        if target:
            row = await (await db.execute(
                "SELECT ref_id, status, paused_at FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
                (target, target.lstrip("#")),
            )).fetchone()
        elif customer_chat_id:
            row = await (await db.execute(
                "SELECT ref_id, status, paused_at FROM orders WHERE customer_chat_id = ? AND status IN ('PENDING', 'PARTIAL', 'ON_HOLD') ORDER BY start_time DESC LIMIT 1",
                (customer_chat_id,),
            )).fetchone()
        else:
            row = await (await db.execute(
                "SELECT ref_id, status, paused_at FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
            )).fetchone()
        if not row:
            await db.rollback()
            return False, "❌ No matching active order found to pause."
        found_ref, found_status, cur_paused = row[0], str(row[1] or "").upper(), row[2]
        if found_status == "COMPLETED":
            await db.rollback()
            return False, f"⚠️ <code>{html.escape(found_ref)}</code> is already COMPLETED."
        if cur_paused:
            await db.rollback()
            return True, f"⏸️ Timer for <code>{html.escape(found_ref)}</code> is already paused."
        await db.execute(
            "UPDATE orders SET paused_at = ? WHERE ref_id = ? AND status != 'COMPLETED'",
            (now_iso, found_ref),
        )
        await db.commit()
    return True, f"⏸️ <b>Timer Paused:</b> <code>{html.escape(found_ref)}</code> ({html.escape(found_status)}). Use <code>/resume {html.escape(found_ref)}</code> when ready."


async def resume_order_timer_by_ref(
    ref_id: str | None = None,
    customer_chat_id: int | None = None,
    actor_id: int = 0,
) -> tuple[bool, str]:
    """Resumes a manually paused order timer and banks elapsed pause time into paused_seconds."""
    target = (ref_id or "").strip()
    if target and not target.startswith("#"):
        target = f"#{target}"
    now_dt = now_mmt()
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        if target:
            row = await (await db.execute(
                "SELECT ref_id, status, paused_at, COALESCE(paused_seconds, 0) FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
                (target, target.lstrip("#")),
            )).fetchone()
        elif customer_chat_id:
            row = await (await db.execute(
                "SELECT ref_id, status, paused_at, COALESCE(paused_seconds, 0) FROM orders WHERE customer_chat_id = ? AND paused_at IS NOT NULL ORDER BY start_time DESC LIMIT 1",
                (customer_chat_id,),
            )).fetchone()
        else:
            row = await (await db.execute(
                "SELECT ref_id, status, paused_at, COALESCE(paused_seconds, 0) FROM orders WHERE paused_at IS NOT NULL ORDER BY start_time DESC LIMIT 1"
            )).fetchone()
        if not row:
            await db.rollback()
            return False, "ℹ️ No paused order timer found."
        found_ref, found_status, cur_paused, prev_psec = row[0], str(row[1] or "").upper(), row[2], int(row[3] or 0)
        if not cur_paused:
            await db.rollback()
            return True, f"▶️ Timer for <code>{html.escape(found_ref)}</code> is already running."
        p_dt = parse_mmt(cur_paused)
        added = max(0, int((now_dt - p_dt).total_seconds())) if p_dt is not None else 0
        total_p = prev_psec + added
        await db.execute(
            "UPDATE orders SET paused_at = NULL, paused_seconds = ? WHERE ref_id = ?",
            (total_p, found_ref),
        )
        await db.commit()
    return True, f"▶️ <b>Timer Resumed:</b> <code>{html.escape(found_ref)}</code> (total paused: {format_duration(total_p)})."


async def complete_order_by_ref(
    bot,
    ref_id: str,
    triggered_by: str = "Admin",
    fallback_chat_id: int = None,
    fallback_bconn_id: str = None,
    partial_amount: int | None = None
) -> tuple[bool, str, tuple | None]:
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, COALESCE(method, 'GROUP'), COALESCE(paid_to, 'ME'), COALESCE(settled, 1), customer_chat_id, customer_bconn_id, kpay_txn_id, COALESCE(delivered_robux, 0), first_done_time, COALESCE(own_stock, 0), COALESCE(source, 'TELEGRAM'), COALESCE(exclude_timer, 0), COALESCE(paused_seconds, 0), paused_at, COALESCE(item_label, ''), COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0), COALESCE(supplier, '') FROM orders WHERE ref_id = ?",
                (ref_id,)
            )
            order = await cursor.fetchone()

            if not order or order[10] == "COMPLETED":
                await db.rollback()
                return False, "❌ Order not found or already completed.", None

            m_up = str(order[11] or "").upper().strip()
            if m_up == "GIFTCARD":
                await db.rollback()
                return False, (
                    f"❌ <b>Gift Card Code Required!</b>\n\n"
                    f"Order <code>{html.escape(order[0])}</code> is a Gift Card order and cannot be completed without the code.\n"
                    f"Please rerun with the code(s):\n<code>/done {html.escape(order[0])} &lt;giftcard_code&gt;</code>"
                ), order
            if m_up == "BLOXFRUIT":
                await db.rollback()
                return False, f"ℹ️ <code>{html.escape(order[0])}</code> is a Blox Fruits Vault order and is fulfilled automatically on approval.", order

            if partial_amount is not None and partial_amount <= 0:
                await db.rollback()
                return False, "❌ Invalid partial Robux amount.", order

            total_robux = order[3]
            cur_delivered = order[17] or 0
            rem = max(0, total_robux - cur_delivered)

            is_preorder = order[0].startswith("#PRE") or order[10] == "PREORDER"
            is_timer_excluded = bool(order[21])
            p_secs = int(order[22] or 0)
            p_at = order[23]
            now_dt = now_mmt()
            now_iso = now_dt.isoformat()
            was_on_hold = order[10] == "ON_HOLD"

            if partial_amount is not None and partial_amount < rem:
                new_delivered = cur_delivered + partial_amount
                rem_after = total_robux - new_delivered

                if not order[18]:
                    first_done_iso = now_iso
                    if is_preorder:
                        duration_seconds = None
                        duration_str = "Pre-Order"
                    elif is_timer_excluded:
                        duration_seconds = None
                        duration_str = "Paused"
                    else:
                        duration_seconds = _calc_active_duration_seconds(order[7], now_dt, paused_seconds=p_secs, paused_at_str=p_at)
                        duration_str = format_duration(duration_seconds)
                else:
                    first_done_iso = order[18]
                    duration_seconds = None if is_timer_excluded else order[9]
                    duration_str = "Paused" if is_timer_excluded else (format_duration(duration_seconds) if duration_seconds else "N/A")

                upd_p = await db.execute('''
                    UPDATE orders
                    SET prev_status = ?, prev_delivered_robux = ?, status = 'PARTIAL',
                        delivered_robux = ?, first_done_time = COALESCE(first_done_time, ?),
                        duration_seconds = COALESCE(duration_seconds, ?),
                        paused_at = COALESCE(paused_at, ?)
                    WHERE ref_id = ? AND status != 'COMPLETED'
                ''', (order[10], cur_delivered, new_delivered, first_done_iso, duration_seconds, now_iso, ref_id))
                if upd_p.rowcount != 1:
                    await db.rollback()
                    return False, "❌ Order was already updated concurrently.", None
                p_uid_notif = int(order[14] or fallback_chat_id or 0)
                if p_uid_notif > 0:
                    await add_user_notification(
                        p_uid_notif, "ORDER_PARTIAL", ref_id,
                        f"Partial Delivery ({ref_id})",
                        f"တစ်စိတ်တစ်ပိုင်း ပို့ဆောင်ပြီး ({ref_id})",
                        f"{new_delivered:,} / {total_robux:,} R$ delivered to @{order[2]}. {rem_after:,} R$ remaining (Roblox Plus 500/day or 1,000/month limit). Open the order for options.",
                        f"@{order[2]} သို့ {new_delivered:,} / {total_robux:,} R$ ပို့ပြီးပါပြီ။ {rem_after:,} R$ ကျန်နေပါသည် (Roblox Plus limit ကြောင့်)။ အသေးစိတ်ကြည့်ရန် နှိပ်ပါ။",
                        deep_link_type="order", deep_link_id=ref_id, db=db,
                    )
                await db.commit()
                is_partial_done = True
            else:
                is_partial_done = False

                # Full completion
                end_time_dt = now_dt
                if is_timer_excluded:
                    duration_seconds = None
                    duration_str = "Paused"
                    first_done_iso = order[18] or end_time_dt.isoformat()
                elif order[18] and order[9] is not None:
                    duration_seconds = order[9]
                    duration_str = format_duration(duration_seconds)
                    first_done_iso = order[18]
                elif is_preorder:
                    duration_seconds = None
                    duration_str = "Pre-Order"
                    first_done_iso = end_time_dt.isoformat()
                else:
                    duration_seconds = _calc_active_duration_seconds(order[7], now_dt, paused_seconds=p_secs, paused_at_str=p_at)
                    duration_str = format_duration(duration_seconds)
                    first_done_iso = end_time_dt.isoformat()

                profit = order[4] - order[5]
                order_method = order[11]
                paid_to = order[12]
                cust_chat_id = order[14] or fallback_chat_id
                cust_bconn_id = order[15] or fallback_bconn_id
                kpay_txn_id = order[16]

                upd_c = await db.execute('''
                    UPDATE orders
                    SET prev_status = ?, prev_delivered_robux = ?, end_time = ?,
                        duration_seconds = CASE WHEN COALESCE(exclude_timer, 0) = 1 THEN NULL ELSE COALESCE(duration_seconds, ?) END,
                        first_done_time = COALESCE(first_done_time, ?), delivered_robux = ?, profit = ?,
                        paused_at = NULL, status = 'COMPLETED'
                    WHERE ref_id = ? AND status != 'COMPLETED'
                ''', (order[10], cur_delivered, end_time_dt.isoformat(), duration_seconds, first_done_iso, total_robux, profit, ref_id))
                if upd_c.rowcount != 1:
                    await db.rollback()
                    return False, "❌ Order was already completed concurrently.", None
                c_uid_notif = int(order[14] or fallback_chat_id or 0)
                if c_uid_notif > 0:
                    i_lbl_n = str(order[24] or "").strip() if len(order) > 24 else ""
                    item_n = i_lbl_n if str(order[11] or "").upper() == "BF_GAMEPASS" and i_lbl_n else f"{int(total_robux):,} R$"
                    await add_user_notification(
                        c_uid_notif, "ORDER_COMPLETED", ref_id,
                        f"Order Delivered ({ref_id})",
                        f"အော်ဒါ ပို့ဆောင်ပြီးပါပြီ ({ref_id})",
                        f"{item_n} for @{order[2]} is completed! Tap to view your receipt.",
                        f"@{order[2]} အတွက် {item_n} ပို့ဆောင်ပြီးပါပြီ။ ဘောက်ချာကြည့်ရန် နှိပ်ပါ။",
                        deep_link_type="order", deep_link_id=ref_id, db=db,
                    )
                await db.commit()
        except Exception:
            await db.rollback()
            raise

    if is_partial_done:
        cust_chat_id = order[14] or fallback_chat_id
        cust_bconn_id = order[15] or fallback_bconn_id
        order_method = order[11]
        order_promo_tag = str(order[25] or "").strip() if len(order) > 25 else ""
        order_bonus_robux = max(0, int(order[26] or 0)) if len(order) > 26 else 0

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
                method=order_method,
                promo_tag=order_promo_tag,
                bonus_robux=order_bonus_robux,
            )

        safe_customer = html.escape(order[1] or "")
        safe_ref = html.escape(ref_id)
        censored_roblox = html.escape(censor_roblox_name(order[2]))

        partial_log = (
            f"🔹 <b>PARTIAL DELIVERY • {format_method_badge(order_method)}</b> ({safe_ref})\n\n"
            f"👤 Customer: @{safe_customer}\n"
            f"🎮 Roblox: <code>{censored_roblox}</code>\n"
            f"📦 Delivered: <b>{new_delivered:,} / {total_robux:,} R$</b> (+{partial_amount:,} R$)\n"
            f"⏳ Remaining: <b>{rem_after:,} R$</b>\n"
            f"⏱️ Turnaround: {duration_str}\n"
            f"⚡ <b>Partially fulfilled by {html.escape(triggered_by)}</b>"
        )

        shop_name = await get_shop_name()
        p_order_source = str(order[20] if len(order) > 20 else "TELEGRAM").upper()
        if p_order_source == "MINIAPP":
            done_chat = (await get_app_order_chat_id()) or (await get_order_chat_id()) or (await get_ops_chat_id())
        else:
            done_chat = (await get_order_chat_id()) or (await get_ops_chat_id())
        if done_chat:
            try:
                partial_banner = await generate_order_receipt_image(
                    ref_id, order[2], new_delivered, order[4], status="PARTIAL", method=order_method, shop_name=shop_name, bot=bot,
                    promo_tag=order_promo_tag, bonus_robux=order_bonus_robux,
                )
                partial_banner.seek(0)
                await bot.send_photo(
                    chat_id=done_chat,
                    photo=partial_banner,
                    caption=partial_log,
                    parse_mode="HTML"
                )
            except Exception as e_adm:
                print(f"[ORDERS PARTIAL BANNER ERR] {e_adm}")
                await notify_ops_error(bot, "RECEIPT_GEN", f"Orders partial banner failed for {ref_id}", str(e_adm))
                try:
                    await bot.send_message(chat_id=done_chat, text=partial_log, parse_mode="HTML")
                except Exception:
                    pass

        # Manual partial order reminder: let admin decide whether to unlock buyer self-refund, close now, or keep waiting
        order_supplier = str(order[27] or "").upper().strip() if len(order) > 27 else ""
        is_bshop_partial = str(triggered_by or "").startswith("BShop") or order_supplier == "BSHOP"
        if not is_bshop_partial and order_method == "PLUS" and rem_after > 0:
            act_chat = (await get_action_chat_id()) or done_chat
            if act_chat:
                paid_base = max(1, int(total_robux) - order_bonus_robux)
                est_refund = min(int(order[4] or 0), max(0, int(round(rem_after * (int(order[4] or 0) / float(paid_base))))))
                rem_kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton(f"🔓 Enable Buyer Self-Refund (+{est_refund:,} Ks)", callback_data=f"part_allow_refund:{ref_id}")],
                    [InlineKeyboardButton(f"💸 Close & Credit +{est_refund:,} Ks Now", callback_data=f"part_close_wallet:{ref_id}:{est_refund}")],
                    [InlineKeyboardButton("⏳ Keep Waiting", callback_data=f"part_keep_wait:{ref_id}")],
                ])
                try:
                    await bot.send_message(
                        chat_id=act_chat,
                        text=(
                            f"⏳ <b>Manual Partial Order — Choose Next Step</b>\n\n"
                            f"• <b>Ref:</b> <code>{safe_ref}</code> (@{safe_customer})\n"
                            f"• <b>Delivered:</b> <b>{new_delivered:,} / {total_robux:,} R$</b>\n"
                            f"• <b>Remaining:</b> <b>{rem_after:,} R$</b> (est. <code>{est_refund:,} Ks</code>)\n\n"
                            f"<i>If this account hit its Roblox monthly limit, tap below to let the buyer claim a Wallet refund themselves or close it now.</i>"
                        ),
                        parse_mode="HTML",
                        reply_markup=rem_kb,
                    )
                except Exception as exc_rem:
                    print(f"[MANUAL PARTIAL REMINDER ERR] {exc_rem}")

        return True, f"🔹 Partial Done: <code>{safe_ref}</code> ({new_delivered:,}/{total_robux:,} R$ delivered, {rem_after:,} R$ left)", order

    cust_profile = None
    order_item_label = str(order[24] or "").strip() if len(order) > 24 else ""
    order_promo_tag = str(order[25] or "").strip() if len(order) > 25 else ""
    order_bonus_robux = max(0, int(order[26] or 0)) if len(order) > 26 else 0
    order_source = str(order[20] if len(order) > 20 else "TELEGRAM").upper()
    if cust_chat_id:
        is_non_rbx_order = str(order_method or "").upper().strip() in ("GIFTCARD", "BLOXFRUIT", "BF_GAMEPASS")
        cust_profile = await record_customer_completed_order(
            tg_user_id=cust_chat_id,
            username=order[1],
            roblox_user=order[2],
            robux_amount=0 if is_non_rbx_order else order[3],
            sale_price=order[4],
            order_time=end_time_dt.isoformat(),
            order_ref_id=ref_id,
        )
        await _notify_referral_awarded(bot, cust_profile)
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
            item_label=order_item_label,
            source=order_source,
            promo_tag=order_promo_tag,
            bonus_robux=order_bonus_robux,
        )

    safe_customer = html.escape(order[1] or "")
    safe_ref = html.escape(ref_id)
    censored_roblox = html.escape(censor_roblox_name(order[2]))
    order_own_stock = bool(order[19]) if len(order) > 19 else False

    if str(order_method or "").upper().strip() == "BF_GAMEPASS":
        private_log = (
            f"<b>{format_method_badge(order_method)}</b>\n"
            f"Item: <b>{html.escape(order_item_label or 'Blox Fruits Pass/Perm')}</b> ({order[3]:,} R$)\n"
            f"Roblox: <code>{html.escape(order[2] or '')}</code>\n"
            f"Total: <code>{order[4]:,} Ks</code> | Cost: <code>{order[5]:,}</code> | Profit: <b>{profit:,} Ks</b>\n"
            f"Buyer: @{safe_customer} | Ref: <code>{safe_ref}</code>"
        )
    else:
        private_log = await build_friend_dispatch_text(
            ref_id, order[2], order[3], order[4], order[5], profit, paid_to, kpay_txn_id,
            own_stock=order_own_stock, source=order_source, method=order_method,
            promo_tag=order_promo_tag, bonus_robux=order_bonus_robux,
        )
    private_log += f"\n✅ <b>Completed by {html.escape(triggered_by)} ({duration_str})</b>"

    shop_name = await get_shop_name()
    if str(order_source or "").upper() == "MINIAPP":
        done_chat = (await get_app_order_chat_id()) or (await get_order_chat_id()) or (await get_ops_chat_id())
    else:
        done_chat = (await get_order_chat_id()) or (await get_ops_chat_id())
    if done_chat:
        try:
            admin_done_banner = await generate_order_receipt_image(
                ref_id, order[2], order[3], order[4], status="COMPLETED", method=order_method, shop_name=shop_name, bot=bot, item_label=order_item_label,
                promo_tag=order_promo_tag, bonus_robux=order_bonus_robux,
            )
            admin_done_banner.seek(0)
            await bot.send_photo(
                chat_id=done_chat,
                photo=admin_done_banner,
                caption=private_log,
                parse_mode="HTML"
            )
        except Exception as e_adm:
            print(f"[ORDERS DONE BANNER ERR] {e_adm}")
            await notify_ops_error(bot, "RECEIPT_GEN", f"Orders done banner failed for {ref_id}", str(e_adm))
            try:
                await bot.send_message(chat_id=done_chat, text=private_log, parse_mode="HTML")
            except Exception:
                pass

    if await is_feature_enabled('toggle_public_receipts') and PUBLIC_RECEIPT_CHANNEL_ID:
        header = (
            "<tg-emoji emoji-id='5958332478186851994'>✅</tg-emoji> <b>PRE-ORDER ပြီးမြောက်ပါပြီ!</b>"
            if is_preorder
            else "<tg-emoji emoji-id='5958332478186851994'>✅</tg-emoji> <b>ORDER ပြီးမြောက်ပါပြီ!</b>"
        )
        roblox_line = (
            ""
            if (order[2] == "N/A" or str(order_method or "").upper() == "GIFTCARD")
            else f"<tg-emoji emoji-id='5879719754737913980'>👥</tg-emoji> Roblox: <code>{censored_roblox}</code>\n"
        )
        duration_line = (
            ""
            if (is_preorder or is_timer_excluded)
            else f"<tg-emoji emoji-id='5213349767672769194'>⏰</tg-emoji> ကြာချိန်: {duration_str}\n"
        )
        if order_source == "TIKTOK":
            buyer_disp = "TikTok Buyer" if order[1].lower() == "tiktok" else f"TikTok ({safe_customer})"
        else:
            buyer_disp = f"@{safe_customer}"

        if str(order_method or "").upper() == "GIFTCARD":
            item_disp = f"{format_giftcard_item_label(order[3], short=True)} ({order[4]:,} MMK)"
        elif str(order_method or "").upper() == "BF_GAMEPASS":
            item_disp = f"{order_item_label or 'Blox Fruits Pass/Perm'} ({order[4]:,} MMK)"
        else:
            bonus_note = f" (incl. +{order_bonus_robux:,} 🎁 Bonus)" if order_bonus_robux > 0 else ""
            item_disp = f"{order[3]:,} Robux{bonus_note} ({order[4]:,} MMK)"
        public_receipt = (
            f"{header}\n\n"
            f"<tg-emoji emoji-id='5879682959753088509'>👤</tg-emoji> Buyer: {buyer_disp}\n"
            f"<tg-emoji emoji-id='5458649351540712147'>💵</tg-emoji> Item: {item_disp}\n"
            f"{roblox_line}"
            f"{duration_line}"
            f"<tg-emoji emoji-id='5956502869363396895'>🖥</tg-emoji> Ref: <code>{safe_ref}</code>"
        )
        buy_app_url = _get_public_buy_app_url(bot)
        public_markup = InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Buy Robux", url=buy_app_url)]]) if is_valid_http_url(buy_app_url) else None
        try:
            public_banner = await generate_order_receipt_image(
                ref_id,
                order[2],
                order[3],
                order[4],
                status="COMPLETED",
                method=order_method,
                censor=True,
                shop_name=shop_name,
                bot=bot,
                item_label=order_item_label,
                promo_tag=order_promo_tag,
                bonus_robux=order_bonus_robux,
            )
            public_banner.seek(0)
            await bot.send_photo(
                chat_id=PUBLIC_RECEIPT_CHANNEL_ID,
                photo=public_banner,
                caption=public_receipt,
                parse_mode="HTML",
                reply_markup=public_markup,
            )
        except Exception as e:
            print(f"[PUBLIC RECEIPT BANNER ERR] {e}")
            await notify_ops_error(bot, "RECEIPT_GEN", f"Public receipt failed for {ref_id}", str(e))
            try:
                await bot.send_message(
                    chat_id=PUBLIC_RECEIPT_CHANNEL_ID,
                    text=public_receipt,
                    parse_mode="HTML",
                    reply_markup=public_markup,
                )
            except Exception as e2:
                print(f"[PUBLIC RECEIPT ERR] {e2}")

    return True, (
        f"✅ Done: <code>{safe_ref}</code> ({html.escape(order_item_label)})"
        if str(order_method or "").upper() == "BF_GAMEPASS" and order_item_label
        else f"✅ Done: <code>{safe_ref}</code> ({order[3]:,} R$)"
    ), order

async def hold_order_by_ref(
    bot,
    ref_id: str = None,
    customer_handle: str = None,
    target_chat_id: int = None,
    target_bconn_id: str = None,
    custom_note: str = "",
    reply_chat_id: int = None,
) -> tuple[bool, str]:
    await ensure_kpay_column()
    await ensure_promo_columns()
    async with aiosqlite.connect(DB_PATH) as db:
        if ref_id:
            clean_ref = ref_id.strip()
            if not clean_ref.startswith("#"):
                clean_ref = f"#{clean_ref}"
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE ref_id = ? OR ref_id = ?",
                (clean_ref, ref_id.strip())
            )
            order = await cursor.fetchone()
        elif customer_handle:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE customer = ? AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1",
                (customer_handle,)
            )
            order = await cursor.fetchone()
        elif target_chat_id:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE customer_chat_id = ? AND status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1",
                (target_chat_id,)
            )
            order = await cursor.fetchone()
        else:
            cursor = await db.execute(
                "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, COALESCE(method, 'PLUS'), customer_chat_id, customer_bconn_id, COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0) "
                "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time DESC LIMIT 1"
            )
            order = await cursor.fetchone()

        if not order:
            return False, "❌ No pending order found to put on hold."

        o_ref, o_cust, o_rblx, o_rbx, o_sale, o_status, o_method, db_chat_id, db_bconn_id, o_promo_tag, o_bonus_robux = order
        if str(o_status or "").upper() not in ("PENDING", "PARTIAL"):
            return False, f"⚠️ Order <code>{html.escape(o_ref)}</code> is <b>{html.escape(str(o_status))}</b> and cannot be put on hold."
        dest_chat_id = target_chat_id or db_chat_id
        dest_bconn_id = target_bconn_id or db_bconn_id

        now_hold_iso = now_mmt_iso()
        await db.execute(
            "UPDATE orders SET status = 'ON_HOLD', paused_at = COALESCE(paused_at, ?) WHERE ref_id = ? AND status IN ('PENDING', 'PARTIAL')",
            (now_hold_iso, o_ref)
        )
        await db.commit()

    shop_name = await get_shop_name()
    banner_png = await generate_order_receipt_image(
        o_ref, o_rblx, o_rbx, o_sale, status="ON_HOLD", method=o_method, shop_name=shop_name, bot=bot,
        promo_tag=o_promo_tag or "", bonus_robux=int(o_bonus_robux or 0),
    )
    banner_png.seek(0)

    hold_note_tpl = await get_config('dm_order_hold_text', DEFAULT_ORDER_HOLD_NOTE)
    note_text = f"\n\n📝 <b>Note:</b> {html.escape(custom_note)}" if custom_note else ""
    hold_caption = (
        "⏸️ <b>Order ခေတ္တ On-Hold ထားရှိပါတယ်ဗျ</b>\n\n"
        f"• Ref: <code>{o_ref}</code>\n"
        f"• Username: <code>{html.escape(o_rblx)}</code> ({o_rbx:,} R$)\n\n"
        f"{render_custom_emojis(hold_note_tpl)}"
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
            return True, f"⚠️ Order <code>{o_ref}</code> put ON HOLD and notice sent to @{html.escape(o_cust or '')}."
        except Exception as e:
            print(f"[HOLD DM SEND ERR] {e}")
            await notify_ops_error(bot, "DM_DELIVERY", f"Hold DM send failed for {o_ref}", str(e))

    fallback_dest = reply_chat_id or await get_ops_chat_id()
    banner_png.seek(0)
    await bot.send_photo(
        chat_id=fallback_dest,
        photo=banner_png,
        caption=f"{hold_caption}\n\n⚠️ <i>Customer DM was not linked. Please forward this card to them.</i>",
        parse_mode="HTML"
    )
    return True, f"⚠️ Order <code>{o_ref}</code> marked ON HOLD."

async def complete_all_pending_orders(bot, triggered_by: str = "Admin") -> tuple[int, list[str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ref_id FROM orders "
            "WHERE status IN ('PENDING', 'PARTIAL') "
            "AND COALESCE(method, 'GROUP') != 'GIFTCARD' "
            "ORDER BY start_time ASC"
        )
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

def _is_order_today_mmt(ts_str: str | None, today_mmt_str: str) -> bool:
    s = (ts_str or "").strip()
    if not s:
        return False
    try:
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(MMT_TZ).strftime("%Y-%m-%d") == today_mmt_str
    except ValueError:
        pass
    return s[:10] == today_mmt_str


async def render_pending_orders_view(show_all: bool = False) -> tuple[str, InlineKeyboardMarkup | None]:
    async with open_db() as db:
        cursor = await db.execute(
            "SELECT ref_id, roblox_user, robux_amount, COALESCE(method, 'GROUP'), status, COALESCE(delivered_robux, 0), customer, start_time, paused_at, COALESCE(item_label, '') "
            "FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC"
        )
        all_rows = await cursor.fetchall()

    if not all_rows:
        return "✨ <b>No pending orders.</b> All caught up!", None

    today_mmt_str = datetime.datetime.now(MMT_TZ).strftime("%Y-%m-%d")
    today_rows = [r for r in all_rows if _is_order_today_mmt(r[7], today_mmt_str)]
    older_rows = [r for r in all_rows if not _is_order_today_mmt(r[7], today_mmt_str)]

    if not show_all and not today_rows:
        hidden_note = (
            f"✨ <b>No pending orders for today.</b>\n"
            f"<i>({len(older_rows)} pending order(s) from previous days hidden)</i>"
        )
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(f"📋 View All ({len(all_rows)})", callback_data="pending_view:ALL"),
            InlineKeyboardButton("🔄 Refresh", callback_data="pending_view:TODAY"),
        ]])
        return hidden_note, markup

    rows = all_rows if show_all else today_rows
    plus_rows = [r for r in rows if str(r[3] or "PLUS").upper() == "PLUS"]
    gp_rows = [r for r in rows if str(r[3] or "PLUS").upper() == "GROUP"]
    gc_rows = [r for r in rows if str(r[3] or "PLUS").upper() == "GIFTCARD"]
    bfgp_rows = [r for r in rows if str(r[3] or "PLUS").upper() == "BF_GAMEPASS"]

    header_txt = (
        f"⏳ <b>All Pending / Partial Orders ({len(all_rows)}):</b>"
        if show_all
        else f"⏳ <b>Today's Pending Orders ({len(today_rows)}):</b>"
    )
    lines = [header_txt]
    buttons = []
    pend_cb_prefix = "fulfill_pend_all_" if show_all else "fulfill_pend_"

    def _append_section(section_title: str, section_rows: list):
        if not section_rows:
            return
        lines.append(f"\n<b>{section_title} ({len(section_rows)})</b>")
        for r in section_rows:
            ref_id, r_user, r_amt, r_meth, r_stat, r_deliv, r_cust, r_time, r_paused = r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7], r[8]
            r_item_lbl = str(r[9] or "").strip() if len(r) > 9 else ""
            dot = format_method_dot(r_meth)
            age_tag = _format_order_age_label(r_time, r_paused)
            age_s = f" <i>({age_tag})</i>" if age_tag else ""
            date_tag = f"[{str(r_time)[5:10]}] " if (show_all and r_time and len(str(r_time)) >= 10) else ""
            if str(r_meth or "").upper() == "GIFTCARD":
                gc_lbl = format_giftcard_item_label(r_amt, short=True)
                lines.append(
                    f"• {dot} {date_tag}@{html.escape(r_cust or 'Buyer')} — <b>{html.escape(gc_lbl)}</b>{age_s} · "
                    f"<code>{html.escape(ref_id)}</code> (use <code>/done {html.escape(ref_id)} CODE</code>)"
                )
                continue
            if str(r_meth or "").upper() == "BF_GAMEPASS":
                lbl_disp = r_item_lbl or "Blox Fruits Pass/Perm"
                lines.append(
                    f"• {dot} {date_tag}<b>{html.escape(lbl_disp)}</b> → <code>{html.escape(r_user)}</code> ({r_amt:,} R$){age_s} · <code>{html.escape(ref_id)}</code>"
                )
                buttons.append([InlineKeyboardButton(
                    f"✅ {dot} {_short_btn_user(lbl_disp, 16)} ({_short_btn_user(r_user, 12)})",
                    callback_data=f"{pend_cb_prefix}{ref_id}"
                )])
                continue
            btn_user = _short_btn_user(r_user)
            if r_stat == "PARTIAL":
                rem = max(0, r_amt - r_deliv)
                lines.append(
                    f"• {dot} {date_tag}<code>{html.escape(r_user)}</code> — <b>{r_deliv:,}/{r_amt:,} R$</b> "
                    f"(left {rem:,} R$) <i>[PARTIAL]</i>{age_s} · <code>{ref_id}</code>"
                )
                buttons.append([InlineKeyboardButton(
                    f"✅ {dot} {btn_user} (left {rem:,} R$)",
                    callback_data=f"{pend_cb_prefix}{ref_id}"
                )])
            else:
                lines.append(
                    f"• {dot} {date_tag}<code>{html.escape(r_user)}</code> — <b>{r_amt:,} R$</b>{age_s} · <code>{ref_id}</code>"
                )
                buttons.append([InlineKeyboardButton(
                    f"✅ {dot} {btn_user} ({r_amt:,} R$)",
                    callback_data=f"{pend_cb_prefix}{ref_id}"
                )])

    _append_section("🟣 PLUS ORDERS", plus_rows)
    _append_section("🟠 GROUP PAYOUT ORDERS", gp_rows)
    _append_section("🎮 BF GAMEPASS & PERM ORDERS", bfgp_rows)
    _append_section("🎁 GIFT CARD ORDERS", gc_rows)

    if not show_all and older_rows:
        lines.append(f"\n<i>({len(older_rows)} pending order(s) from previous days hidden)</i>")

    if show_all:
        action_row = [
            InlineKeyboardButton(f"📅 Today Only ({len(today_rows)})", callback_data="pending_view:TODAY"),
            InlineKeyboardButton("🔄 Refresh", callback_data="pending_view:ALL"),
        ]
    else:
        action_row = [
            InlineKeyboardButton(f"📋 View All ({len(all_rows)})", callback_data="pending_view:ALL"),
            InlineKeyboardButton("🔄 Refresh", callback_data="pending_view:TODAY"),
        ]
    buttons.append(action_row)

    return "\n".join(lines), InlineKeyboardMarkup(buttons)


async def resume_held_order_by_ref(ref_id: str, actor_id: int = 0) -> tuple[bool, str]:
    """Resumes an ON_HOLD order back to PENDING (or PARTIAL), banking elapsed hold time into paused_seconds."""
    clean_ref = ref_id.strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    now_dt = now_mmt()
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT ref_id, roblox_user, robux_amount, COALESCE(delivered_robux, 0), status, paused_at, COALESCE(paused_seconds, 0) "
            "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?)",
            (clean_ref, ref_id.strip()),
        )
        row = await cur.fetchone()
        if not row:
            await db.rollback()
            return False, f"❌ Order <code>{html.escape(clean_ref)}</code> not found."
        o_ref, r_user, r_amt, deliv, o_stat, cur_paused, prev_psec = row
        if o_stat != "ON_HOLD":
            await db.rollback()
            return False, f"ℹ️ <code>{html.escape(o_ref)}</code> is not on hold (status: {o_stat})."

        new_status = "PARTIAL" if int(deliv or 0) > 0 else "PENDING"
        added_p = 0
        if cur_paused:
            p_dt = parse_mmt(cur_paused)
            if p_dt is not None and now_dt > p_dt:
                added_p = int((now_dt - p_dt).total_seconds())
        await db.execute(
            "UPDATE orders SET status = ?, paused_at = NULL, paused_seconds = ? WHERE ref_id = ?",
            (new_status, int(prev_psec or 0) + added_p, o_ref),
        )
        await db.commit()

    return True, f"▶️ Resumed <code>{html.escape(r_user)}</code> ({r_amt:,} R$) → <b>{new_status}</b>."


async def render_holds_orders_view() -> tuple[str, InlineKeyboardMarkup | None]:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ref_id, customer, roblox_user, robux_amount, COALESCE(method, 'GROUP'), COALESCE(delivered_robux, 0) "
            "FROM orders WHERE status = 'ON_HOLD' ORDER BY start_time ASC"
        )
        rows = await cursor.fetchall()

    if not rows:
        return "✨ <b>No orders on hold.</b>", None

    plus_rows = [r for r in rows if str(r[4] or "PLUS").upper() == "PLUS"]
    gp_rows = [r for r in rows if str(r[4] or "PLUS").upper() == "GROUP"]
    gc_rows = [r for r in rows if str(r[4] or "PLUS").upper() == "GIFTCARD"]

    lines = [f"⏸️ <b>On-Hold Orders ({len(rows)}):</b>"]
    buttons = []

    def _append_section(section_title: str, section_rows: list):
        if not section_rows:
            return
        lines.append(f"\n<b>{section_title} ({len(section_rows)})</b>")
        for r in section_rows:
            ref_id, cust, r_user, r_amt, r_meth, r_deliv = r
            dot = format_method_dot(r_meth)
            if str(r_meth or "").upper() == "GIFTCARD":
                gc_lbl = format_giftcard_item_label(r_amt, short=True)
                lines.append(
                    f"• {dot} <b>{html.escape(gc_lbl)}</b> "
                    f"(@{html.escape(cust or 'Unknown')}) · <code>{ref_id}</code>"
                )
                buttons.append([
                    InlineKeyboardButton("▶️ Resume", callback_data=f"hold_resume_{ref_id}"),
                ])
                continue
            btn_user = _short_btn_user(r_user, max_len=14)
            rem = max(0, r_amt - int(r_deliv or 0))
            if int(r_deliv or 0) > 0:
                lines.append(
                    f"• {dot} <code>{html.escape(r_user)}</code> — <b>{r_deliv:,}/{r_amt:,} R$</b> "
                    f"(@{html.escape(cust or 'Unknown')}) · <code>{ref_id}</code>"
                )
                done_lbl = f"✅ {dot} {btn_user} (left {rem:,})"
            else:
                lines.append(
                    f"• {dot} <code>{html.escape(r_user)}</code> — <b>{r_amt:,} R$</b> "
                    f"(@{html.escape(cust or 'Unknown')}) · <code>{ref_id}</code>"
                )
                done_lbl = f"✅ {dot} {btn_user} ({r_amt:,} R$)"
            buttons.append([
                InlineKeyboardButton(done_lbl, callback_data=f"hold_done_{ref_id}"),
                InlineKeyboardButton("▶️ Resume", callback_data=f"hold_resume_{ref_id}"),
            ])

    _append_section("🟣 PLUS ON-HOLD", plus_rows)
    _append_section("🟠 GROUP PAYOUT ON-HOLD", gp_rows)
    _append_section("🎁 GIFT CARD ON-HOLD", gc_rows)

    buttons.append([InlineKeyboardButton("🔄 Refresh", callback_data="holds_refresh")])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)

async def cmd_doneall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await can_fulfill_orders(update.effective_user.id, update.effective_chat.id):
        return

    partner_name = await get_partner_name()
    admin_name = await get_admin_name()
    is_partner = update.effective_user.id == await get_friend_id() and not is_admin(update.effective_user.id)
    who = partner_name if is_partner else admin_name
    count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=who)
    if count == 0:
        await update.message.reply_text("✨ <b>No pending orders to complete.</b>", parse_mode="HTML")
    else:
        refs_preview = ", ".join(completed_refs[:5])
        more_str = "..." if count > 5 else ""
        await update.message.reply_text(
            f"⚡ <b>All {count} pending order(s) completed by {html.escape(who)}!</b>\n<code>{refs_preview}{more_str}</code>",
            parse_mode="HTML"
        )
        if is_partner:
            ops_chat = await get_ops_chat_id()
            if ops_chat:
                try:
                    await context.bot.send_message(
                        chat_id=ops_chat,
                        text=f"⚡ <b>{html.escape(partner_name)} completed all {count} pending order(s)!</b>",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass

# ==========================================
# ORDER / SALE / TIKTOK COMMAND HANDLERS
# ==========================================
async def _create_pending_order(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    method: str,
    cmd_name: str,
    source: str = "TELEGRAM",
):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
        return

    is_tiktok = source.upper() == "TIKTOK"
    clean_args, exclude_timer = _pop_notime_flag(context.args or [])
    parsed = await parse_order_args_async(
        clean_args,
        method,
        allow_no_customer=is_tiktok,
        default_customer="TikTok",
    )
    if not parsed:
        if is_tiktok:
            await update.message.reply_text(
                f"⚠️ <b>TikTok Order Format ({method}):</b>\n"
                f"• Single: <code>/{cmd_name} roblox_user 500 [paid] [cost] [me|fr]</code>\n"
                f"• With buyer tag: <code>/{cmd_name} @tt_user 500 roblox_user [me|fr]</code>\n"
                f"• Multi-Acc: <code>/{cmd_name} u1:200 u2:300 [me|fr]</code>",
                parse_mode="HTML"
            )
        else:
            await update.message.reply_text(
                f"⚠️ <b>Format ({method}):</b>\n"
                f"• Single: <code>/{cmd_name} @tg_user 100 roblox_user [me|fr]</code>\n"
                f"• Custom Sale/Cost: <code>/{cmd_name} @tg_user roblox_user 100 6000 4600 [me|fr]</code>\n"
                f"• Multi-Acc: <code>/{cmd_name} @tg_user u1:200 u2:300 [me|fr]</code>",
                parse_mode="HTML"
            )
        return

    customer, roblox_user, robux_amount, sale_price, base_cost_price, paid_to = parsed
    explicit_paid_to = (
        len(clean_args) >= 2 and clean_args[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner")
    )
    if not roblox_user or roblox_user == "N/A":
        await update.message.reply_text(
            f"⚠️ <b>Roblox Username Required!</b>\n"
            f"Pending orders must include a username.\n"
            f"👉 <code>/{cmd_name} {'' if is_tiktok else '@' + html.escape(customer) + ' '}{robux_amount} roblox_username</code>",
            parse_mode="HTML"
        )
        return

    replied_pid = _get_replied_photo_id(update.message)
    photo_list = [replied_pid] if replied_pid else []
    kpay_res, _ = await asyncio.gather(
        _download_and_scan_kpay_photo(context.bot, replied_pid, err_label=f"/{cmd_name}") if replied_pid else asyncio.sleep(0, result=(None, None)),
        prefetch_roblox_accounts(roblox_user),
    )
    ocr_res, dup_html = kpay_res
    if dup_html:
        await update.message.reply_text(dup_html, parse_mode="HTML")
        return
    kpay_txn_id = ocr_res.get("txn_id") if ocr_res else None
    ocr_mmk = ocr_res.get("amount_mmk") if ocr_res else None
    if ocr_res and not explicit_paid_to and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
        paid_to = ocr_res["detected_collector"]
    kpay_meta_html = format_kpay_scan_summary_html(ocr_res, compact=True, include_warnings=False) if ocr_res else ""
    kpay_warn_html = format_kpay_warnings_html(ocr_res) if ocr_res else ""

    cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
    mistake_warn = (await build_order_mistake_warnings(robux_amount, sale_price, cost_price, method, ocr_mmk=ocr_mmk)) + kpay_warn_html
    today_str = now_mmt().strftime("%Y%m%d")
    ref_id = f"#ORD-{today_str}-{random.randint(1000, 9999)}"
    start_time = now_mmt_iso()

    depleted_cmd_ord: list[str] = []
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, receipt_file_id, kpay_txn_id, own_stock, source, exclude_timer)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, method, paid_to, settled_val, replied_pid, kpay_txn_id, own_stock_val, source.upper(), exclude_timer))
        st_res = await adjust_method_stock_qty(db, method, -normalize_stock_units(method, robux_amount))
        if st_res and st_res[0] > 0 and st_res[1] == 0:
            depleted_cmd_ord.append(method)
        await db.commit()
    if depleted_cmd_ord:
        await _notify_stock_zero(context.bot, depleted_cmd_ord)
    await log_order_debt_add(
        ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
        actor_id=update.effective_user.id, note=f"{method} {roblox_user}",
    )

    await dispatch_order_to_friend(
        context.bot, ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, method, paid_to,
        photo_ids=photo_list, kpay_txn_id=kpay_txn_id, settled=settled_val, source=source.upper(),
        kpay_meta_html=kpay_meta_html,
        qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
    )

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    admin_name = await get_admin_name()
    if own_stock_on:
        own_note = (
            f"\n📦 <i>Own Stock ({html.escape(admin_name)} fulfills — KPay verify sent)</i>"
            if (paid_to == "FRIEND" and settled_val == 0)
            else f"\n📦 <i>Own Stock ({html.escape(admin_name)} fulfills)</i>"
        )
    else:
        own_note = ""
    card_text = await build_friend_dispatch_text(
        ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to,
        kpay_txn_id=kpay_txn_id, own_stock=own_stock_on, source=source.upper(), method=method,
    )
    btn = build_order_card_keyboard(ref_id, method, roblox_user, f"{robux_amount:,} R$")
    kpay_blk = f"\n{kpay_meta_html}" if kpay_meta_html else ""
    if is_tiktok:
        shop_name = await get_shop_name()
        try:
            tt_banner = await generate_order_receipt_image(
                ref_id, roblox_user, robux_amount, sale_price, status="PENDING", method=method, shop_name=shop_name, bot=context.bot
            )
            tt_banner.seek(0)
            await update.message.reply_photo(
                photo=tt_banner,
                caption=f"{card_text}{own_note}{kpay_blk}{mistake_warn}",
                parse_mode="HTML",
                reply_markup=btn,
            )
            return
        except Exception as e_tt:
            await notify_ops_error(context.bot, "RECEIPT_GEN", f"TikTok pending receipt render failed for {ref_id}", str(e_tt))
    await update.message.reply_text(f"{card_text}{own_note}{kpay_blk}{mistake_warn}", parse_mode="HTML", reply_markup=btn)


async def _create_silent_sale(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    method: str,
    cmd_name: str,
    source: str = "TELEGRAM",
):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
        return

    is_tiktok = source.upper() == "TIKTOK"
    clean_args, exclude_timer = _pop_notime_flag(context.args or [])
    parsed = await parse_order_args_async(
        clean_args,
        method,
        allow_no_customer=is_tiktok,
        default_customer="TikTok",
    )
    if not parsed:
        if is_tiktok:
            await update.message.reply_text(
                f"⚠️ <b>TikTok Silent Sale Format ({method}):</b>\n"
                f"• Normal: <code>/{cmd_name} roblox_user 500 [paid] [cost] [me|fr]</code>\n"
                f"• With buyer tag: <code>/{cmd_name} @tt_user 500 [roblox_user] [me|fr]</code>",
                parse_mode="HTML"
            )
        else:
            await update.message.reply_text(
                f"⚠️ <b>Silent Sale Format ({method}):</b>\n"
                f"• Normal: <code>/{cmd_name} @tg_user 100 [roblox_user] [me|fr]</code>\n"
                f"• Custom Sale/Cost: <code>/{cmd_name} @tg_user roblox_user 100 6000 4500 [me|fr]</code>",
                parse_mode="HTML"
            )
        return

    customer, roblox_user, robux_amount, sale_price, base_cost_price, paid_to = parsed
    explicit_paid_to = (
        len(clean_args) >= 2 and clean_args[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner")
    )
    replied_pid = _get_replied_photo_id(update.message)
    photo_list = [replied_pid] if replied_pid else []
    ocr_res, dup_html = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label=f"/{cmd_name}")
    if dup_html:
        await update.message.reply_text(dup_html, parse_mode="HTML")
        return
    kpay_txn_id = ocr_res.get("txn_id") if ocr_res else None
    ocr_mmk = ocr_res.get("amount_mmk") if ocr_res else None
    if ocr_res and not explicit_paid_to and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
        paid_to = ocr_res["detected_collector"]
    kpay_meta_html = format_kpay_scan_summary_html(ocr_res, compact=True, include_warnings=False) if ocr_res else ""
    kpay_warn_html = format_kpay_warnings_html(ocr_res) if ocr_res else ""

    cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
    mistake_warn = (await build_order_mistake_warnings(robux_amount, sale_price, cost_price, method, ocr_mmk=ocr_mmk)) + kpay_warn_html
    today_str = now_mmt().strftime("%Y%m%d")
    ref_id = f"#SAL-{today_str}-{random.randint(1000, 9999)}"
    now_iso = now_mmt_iso()

    depleted_cmd_sal: list[str] = []
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, kpay_txn_id, own_stock, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', ?, ?, ?, ?, ?, ?, ?)
        ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, now_iso, now_iso, method, paid_to, settled_val, replied_pid, kpay_txn_id, own_stock_val, source.upper()))
        st_res = await adjust_method_stock_qty(db, method, -normalize_stock_units(method, robux_amount))
        if st_res and st_res[0] > 0 and st_res[1] == 0:
            depleted_cmd_sal.append(method)
        await db.commit()
    if depleted_cmd_sal:
        await _notify_stock_zero(context.bot, depleted_cmd_sal)
    await log_order_debt_add(
        ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
        actor_id=update.effective_user.id, note=f"{method} {roblox_user}",
    )

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    own_note = ""
    if paid_to == "FRIEND" and settled_val == 0:
        kpay_fwd = await forward_kpay_receipt_to_friend(
            context.bot, ref_id, sale_price, paid_to, photo_list, kpay_txn_id,
            cost_price=cost_price, profit=profit, own_stock=own_stock_on,
            method=method, roblox_user=roblox_user, robux_amount=robux_amount,
            settled=settled_val, kpay_meta_html=kpay_meta_html,
            qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
        )
        if own_stock_on:
            own_note = "\n📦 <i>Own Stock — KPay verify sent</i>" if kpay_fwd else "\n📦 <i>Own Stock — KPay verify failed/unconfigured</i>"
    elif own_stock_on:
        own_note = "\n📦 <i>Own Stock Mode</i>"

    card_text = await build_friend_dispatch_text(
        ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to,
        kpay_txn_id=kpay_txn_id, own_stock=own_stock_on, source=source.upper(), method=method,
    )
    src_hdr = " [TikTok]" if is_tiktok else ""
    if is_tiktok:
        shop_name = await get_shop_name()
        try:
            tt_banner = await generate_order_receipt_image(
                ref_id, roblox_user, robux_amount, sale_price, status="COMPLETED", method=method, shop_name=shop_name, bot=context.bot
            )
            tt_banner.seek(0)
            await update.message.reply_photo(
                photo=tt_banner,
                caption=f"✅ <b>Silent Sale Logged{src_hdr}</b>\n{card_text}{own_note}{mistake_warn}",
                parse_mode="HTML",
            )
            return
        except Exception as e_tt:
            await notify_ops_error(context.bot, "RECEIPT_GEN", f"TikTok completed receipt render failed for {ref_id}", str(e_tt))
    await update.message.reply_text(f"✅ <b>Silent Sale Logged{src_hdr}</b>\n{card_text}{own_note}{mistake_warn}", parse_mode="HTML")


async def cmd_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_pending_order(update, context, method="PLUS", cmd_name="order", source="TELEGRAM")

async def cmd_sale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_silent_sale(update, context, method="PLUS", cmd_name="sale", source="TELEGRAM")

async def cmd_gporder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_pending_order(update, context, method="GROUP", cmd_name="gporder", source="TELEGRAM")

async def cmd_gpsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_silent_sale(update, context, method="GROUP", cmd_name="gpsale", source="TELEGRAM")


async def _handle_group_giftcard_order(update: Update, context: ContextTypes.DEFAULT_TYPE, is_silent: bool):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
        return

    clean_args, exclude_timer = _pop_notime_flag(context.args or [])
    if not clean_args:
        cmd_lbl = "gcsale" if is_silent else "gcorder"
        await update.message.reply_text(
            f"⚠️ <b>Gift Card Format:</b>\n"
            f"<code>/{cmd_lbl} @tg_user [qty] [sale_mmk] [cost_mmk] [me|fr] [nt]</code>",
            parse_mode="HTML",
        )
        return

    rem = list(clean_args)
    default_col = await get_config('default_payment_collector', 'FRIEND')
    paid_to = default_col
    explicit_paid_to = False
    if len(rem) >= 2 and rem[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner"):
        tok = rem.pop(-1).lower()
        paid_to = "ME" if tok in ("me", "my", "admin") else "FRIEND"
        explicit_paid_to = True

    customer = rem.pop(0).lstrip("@").strip() or "Customer"
    qty = 1
    if rem and rem[0].isdigit() and 1 <= int(rem[0]) <= 20:
        qty = int(rem.pop(0))

    sell_rate, buy_rate = await get_method_rates("GIFTCARD", qty)
    sale_price = int(round(qty * sell_rate))
    base_cost_price = int(round(qty * buy_rate))
    if len(rem) >= 1:
        cs = _parse_mmk_token(rem[0])
        if cs is not None:
            sale_price = cs
    if len(rem) >= 2:
        cc = _parse_mmk_token(rem[1])
        if cc is not None:
            base_cost_price = cc

    roblox_user = "$10 Gift Card" if qty == 1 else f"$10 Gift Card x{qty}"
    replied_pid = _get_replied_photo_id(update.message)
    photo_list = [replied_pid] if replied_pid else []
    ocr_res, dup_html = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label="Gift Card")
    if dup_html:
        await update.message.reply_text(dup_html, parse_mode="HTML")
        return
    kpay_txn_id = ocr_res.get("txn_id") if ocr_res else None
    ocr_mmk = ocr_res.get("amount_mmk") if ocr_res else None
    if ocr_res and not explicit_paid_to and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
        paid_to = ocr_res["detected_collector"]
    kpay_warn_html = format_kpay_warnings_html(ocr_res) if ocr_res else ""

    cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields("GIFTCARD", sale_price, base_cost_price, paid_to)
    mistake_warn = (await build_order_mistake_warnings(qty, sale_price, cost_price, "GIFTCARD", ocr_mmk=ocr_mmk)) + kpay_warn_html
    today_str = now_mmt().strftime("%Y%m%d")
    now_iso = now_mmt_iso()
    gc_rbx_equiv = qty * 1000

    depleted_gc_legacy: list[str] = []
    if is_silent:
        ref_id = f"#SAL-{today_str}-{random.randint(1000, 9999)}"
        async with open_db() as db:
            await db.execute('''
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, kpay_txn_id, own_stock, source, exclude_timer)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', 'GIFTCARD', ?, ?, ?, ?, ?, 'TELEGRAM', ?)
            ''', (ref_id, customer, roblox_user, gc_rbx_equiv, sale_price, cost_price, profit, now_iso, now_iso, paid_to, settled_val, replied_pid, kpay_txn_id, own_stock_val, exclude_timer))
            st_res = await adjust_method_stock_qty(db, "GIFTCARD", -qty)
            if st_res and st_res[0] > 0 and st_res[1] == 0:
                depleted_gc_legacy.append("GIFTCARD")
            await db.commit()
    else:
        ref_id = f"#ORD-{today_str}-{random.randint(1000, 9999)}"
        async with open_db() as db:
            await db.execute('''
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, receipt_file_id, kpay_txn_id, own_stock, source, exclude_timer)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', 'GIFTCARD', ?, ?, ?, ?, ?, 'TELEGRAM', ?)
            ''', (ref_id, customer, roblox_user, gc_rbx_equiv, sale_price, cost_price, now_iso, paid_to, settled_val, replied_pid, kpay_txn_id, own_stock_val, exclude_timer))
            st_res = await adjust_method_stock_qty(db, "GIFTCARD", -qty)
            if st_res and st_res[0] > 0 and st_res[1] == 0:
                depleted_gc_legacy.append("GIFTCARD")
            await db.commit()
    if depleted_gc_legacy:
        await _notify_stock_zero(context.bot, depleted_gc_legacy)
    await log_order_debt_add(
        ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
        actor_id=update.effective_user.id, note=f"GIFTCARD {roblox_user}",
    )

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    if paid_to == "FRIEND" and settled_val == 0:
        await forward_kpay_receipt_to_friend(
            context.bot, ref_id, sale_price, paid_to, photo_list, kpay_txn_id,
            cost_price=cost_price, profit=profit, own_stock=own_stock_on,
            method="GIFTCARD", roblox_user=roblox_user, robux_amount=gc_rbx_equiv, settled=settled_val,
        )

    card_text = await build_friend_dispatch_text(
        ref_id, roblox_user, gc_rbx_equiv, sale_price, cost_price, profit, paid_to,
        kpay_txn_id=kpay_txn_id, own_stock=own_stock_on, source="TELEGRAM", method="GIFTCARD",
    )
    if is_silent:
        await update.message.reply_text(f"✅ <b>Gift Card Silent Sale Logged</b>\n{card_text}{mistake_warn}", parse_mode="HTML")
    else:
        nt_note = "\n⏱️ <i>Timer Paused</i>" if exclude_timer else ""
        gc_hint = f"\n<i>Complete with: <code>/done {html.escape(ref_id)} &lt;{qty} code(s)&gt;</code></i>"
        await update.message.reply_text(f"{card_text}{nt_note}{gc_hint}{mistake_warn}", parse_mode="HTML")


async def cmd_gcorder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _handle_group_giftcard_order(update, context, is_silent=False)


async def cmd_gcsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _handle_group_giftcard_order(update, context, is_silent=True)


def _get_public_buy_app_url(bot) -> str:
    """Returns the Telegram bot/app deep link for public review channel 'Buy Robux' CTAs."""
    bot_uname = str(getattr(bot, "username", None) or "").strip().lstrip("@")
    if not bot_uname:
        bot_uname = "ashopautobot"
    return f"https://t.me/{bot_uname}?start=reviews"


def build_giftcard_redemption_reminder(robux_amount: int = DEFAULT_GIFTCARD_ROBUX) -> str:
    """Builds a clean Burmese Global direct-Robux gift card redemption guide."""
    rbx_equiv = get_giftcard_robux_equiv(robux_amount)
    return (
        "🎁 <b>Gift Card Redeem လုပ်နည်း (Global)</b>\n\n"
        "1. ဖုန်း Browser (Chrome / Safari) မှ <b>roblox.com/redeem</b> သို့ဝင်ပြီး မိမိ Roblox Account ဖြင့် Login ဝင်ပါ။\n"
        "2. အပေါ်က PIN Code ကို Copy ယူပြီး Redeem နှိပ်ပါ။\n"
        f"3. <b>{rbx_equiv:,} Robux</b> သည် မိမိ Robux Balance ထဲသို့ <b>တိုက်ရိုက်</b> ဝင်ရောက်သွားပါမည် (Global Code ဖြစ်၍ မည်သည့် Region မဆို သုံးနိုင်ပြီး Credit မှ Robux ပြောင်းစရာ မလိုပါ)။\n\n"
        "ဝယ်ယူအားပေးမှုအတွက် ကျေးဇူးတင်ပါတယ်ဗျ 🙏"
    )


async def _generate_unique_ref_id(prefix: str, date_compact: str) -> str:
    """Generates a unique order reference ID such as #ORD-YYYYMMDD-XXXX."""
    async with aiosqlite.connect(DB_PATH) as db:
        for _ in range(12):
            candidate = f"#{prefix}-{date_compact}-{random.randint(1000, 9999)}"
            cur = await db.execute("SELECT 1 FROM orders WHERE ref_id = ? LIMIT 1", (candidate,))
            if not await cur.fetchone():
                return candidate
    return f"#{prefix}-{date_compact}-{random.randint(10000, 99999)}"


def _parse_dollar_tier_token(tok: str) -> int | None:
    """Parses dollar tier tokens like '$10', '20$', or 'tier=25' into USD integer."""
    s = (tok or "").strip().lower()
    m = re.match(r"^(?:tier=)?\$(\d{1,4})$", s) or re.match(r"^(\d{1,4})\$$", s)
    if not m:
        return None
    usd = int(m.group(1))
    return usd if usd > 0 else None


def parse_giftcard_order_args(
    args: list[str],
    default_collector: str,
    default_sale: int = DEFAULT_GIFTCARD_SALE,
    default_cost: int = DEFAULT_GIFTCARD_COST,
) -> dict | None:
    """Parses /giftcard arguments with optional price, cost, tier, collector, and notime overrides."""
    clean_args, exclude_timer = _pop_notime_flag(args or [])
    if not clean_args:
        return None

    rem = list(clean_args)
    paid_to = default_collector
    explicit_paid_to = False
    if rem and rem[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner"):
        tok = rem.pop(-1).lower()
        paid_to = "ME" if tok in ("me", "my", "admin") else "FRIEND"
        explicit_paid_to = True

    if not rem:
        return None

    customer = rem.pop(0).lstrip("@").strip() or "Customer"
    robux_amount = DEFAULT_GIFTCARD_ROBUX
    scale = 1.0
    numeric_vals: list[int] = []

    for tok in rem:
        t_low = tok.strip().lower()
        if t_low in ("me", "my", "admin"):
            paid_to = "ME"
            explicit_paid_to = True
            continue
        if t_low in ("fr", "friend", "partner"):
            paid_to = "FRIEND"
            explicit_paid_to = True
            continue

        # Multi-giftcard quantity token: e.g. '2', '2x', '3x' (1..20)
        m_qty = re.match(r"^(\d{1,2})x?$", t_low)
        if m_qty and 1 <= int(m_qty.group(1)) <= 20 and not numeric_vals:
            qty_v = int(m_qty.group(1))
            robux_amount = qty_v * 1000
            scale = float(qty_v)
            continue

        usd_val = _parse_dollar_tier_token(tok)
        if usd_val is not None:
            robux_amount = usd_val * 100
            scale = usd_val / 10.0
            continue

        m_rbx = re.match(r"^(?:robux=|rbx=)?(\d[\d,]*)(?:r\$|r|rbx)$", t_low)
        if m_rbx:
            val_r = int(m_rbx.group(1).replace(",", ""))
            if val_r > 0:
                robux_amount = val_r
                scale = val_r / 1000.0
            continue
        if t_low.startswith("robux=") or t_low.startswith("rbx="):
            num_part = t_low.split("=", 1)[1].replace(",", "").strip()
            if num_part.isdigit() and int(num_part) > 0:
                robux_amount = int(num_part)
                scale = robux_amount / 1000.0
                continue

        parsed_mmk = _parse_mmk_token(tok)
        if parsed_mmk is not None:
            numeric_vals.append(parsed_mmk)
        else:
            return None

    sale_price = int(round(default_sale * scale))
    cost_price = int(round(default_cost * scale))

    if len(numeric_vals) == 1:
        sale_price = numeric_vals[0]
    elif len(numeric_vals) == 2:
        sale_price = numeric_vals[0]
        cost_price = numeric_vals[1]
    elif len(numeric_vals) >= 3:
        robux_amount = numeric_vals[0] if numeric_vals[0] > 0 else robux_amount
        sale_price = numeric_vals[1]
        cost_price = numeric_vals[2]

    return {
        "customer": customer,
        "robux_amount": robux_amount,
        "sale_price": sale_price,
        "cost_price": cost_price,
        "paid_to": paid_to,
        "explicit_paid_to": explicit_paid_to,
        "exclude_timer": exclude_timer,
    }


def parse_giftlog_args(
    args: list[str],
    default_collector: str,
    default_sale: int = DEFAULT_GIFTCARD_SALE,
    default_cost: int = DEFAULT_GIFTCARD_COST,
) -> dict | None:
    """Parses /giftlog arguments for back-logging completed historical gift card sales."""
    if not args or len(args) < 2:
        return None

    rem = [a.strip() for a in args if a.strip()]
    date_str = None
    date_idx = -1
    for i, tok in enumerate(rem[:2]):
        if re.match(r"^\d{4}-\d{2}-\d{2}$", tok):
            try:
                datetime.date.fromisoformat(tok)
                date_str = tok
                date_idx = i
                break
            except ValueError:
                return None

    if date_str is None:
        return None
    rem.pop(date_idx)
    if not rem:
        return None

    customer = rem.pop(0).lstrip("@").strip() or "Customer"
    paid_to = default_collector
    settled = 1
    explicit_settled = False
    robux_amount = DEFAULT_GIFTCARD_ROBUX
    scale = 1.0
    giftcard_code = ""
    numeric_vals: list[int] = []

    for tok in rem:
        t_low = tok.lower()
        if t_low in ("me", "my", "admin"):
            paid_to = "ME"
            continue
        if t_low in ("fr", "friend", "partner"):
            paid_to = "FRIEND"
            continue
        if t_low in ("settled", "paid", "s1", "yes", "true"):
            settled = 1
            explicit_settled = True
            continue
        if t_low in ("unsettled", "unpaid", "s0", "no", "false"):
            settled = 0
            explicit_settled = True
            continue
        if t_low in ("0", "1") and len(numeric_vals) >= 2:
            settled = int(t_low)
            explicit_settled = True
            continue
        if t_low.startswith("settled="):
            s_v = t_low.split("=", 1)[1].strip()
            if s_v in ("0", "false", "no", "unsettled"):
                settled = 0
                explicit_settled = True
                continue
            if s_v in ("1", "true", "yes", "settled"):
                settled = 1
                explicit_settled = True
                continue
        if t_low.startswith("code="):
            giftcard_code = clean_giftcard_code(tok.split("=", 1)[1])
            continue

        usd_val = _parse_dollar_tier_token(tok)
        if usd_val is not None:
            robux_amount = usd_val * 100
            scale = usd_val / 10.0
            continue

        m_rbx = re.match(r"^(?:robux=|rbx=)?(\d[\d,]*)(?:r\$|r|rbx)$", t_low)
        if m_rbx:
            val_r = int(m_rbx.group(1).replace(",", ""))
            if val_r > 0:
                robux_amount = val_r
                scale = val_r / 1000.0
            continue

        parsed_mmk = _parse_mmk_token(tok)
        if parsed_mmk is not None:
            numeric_vals.append(parsed_mmk)
        else:
            return None

    sale_price = int(round(default_sale * scale))
    cost_price = int(round(default_cost * scale))
    if len(numeric_vals) == 1:
        sale_price = numeric_vals[0]
    elif len(numeric_vals) == 2:
        sale_price = numeric_vals[0]
        cost_price = numeric_vals[1]
    elif len(numeric_vals) >= 3:
        robux_amount = numeric_vals[0] if numeric_vals[0] > 0 else robux_amount
        sale_price = numeric_vals[1]
        cost_price = numeric_vals[2]

    if not explicit_settled:
        settled = 0 if paid_to == "FRIEND" else 1

    return {
        "date_str": date_str,
        "customer": customer,
        "robux_amount": robux_amount,
        "sale_price": sale_price,
        "cost_price": cost_price,
        "paid_to": paid_to,
        "settled": settled,
        "giftcard_code": giftcard_code,
    }


async def cmd_giftcard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Creates a pending GIFTCARD order (#ORD-YYYYMMDD-XXXX) without Roblox avatar lookup or supplier dispatch."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
        return

    args = context.args or []
    try:
        default_sale = int(round(float(await get_config("gc_10_sell", str(DEFAULT_GIFTCARD_SALE)))))
    except (TypeError, ValueError):
        default_sale = DEFAULT_GIFTCARD_SALE
    try:
        default_cost = int(round(float(await get_config("gc_10_buy", str(DEFAULT_GIFTCARD_COST)))))
    except (TypeError, ValueError):
        default_cost = DEFAULT_GIFTCARD_COST
    default_col = await get_config("default_payment_collector", "FRIEND")

    parsed = parse_giftcard_order_args(args, default_col, default_sale=default_sale, default_cost=default_cost)
    if not parsed:
        await update.message.reply_text(
            "🎁 <b>Gift Card Order Usage</b>\n\n"
            "• <code>/giftcard &lt;customer&gt; [sale_mmk] [cost_mmk] [me|fr]</code>\n"
            "• <code>/giftcard @buyer</code> (defaults: 1,000 R$, 62,000 sale, 53,900 cost)\n"
            "• <code>/giftcard @buyer 65000 54000 me</code>\n"
            "• <code>/giftcard @buyer $20 124000 107800 fr</code>",
            parse_mode="HTML",
        )
        return

    customer = parsed["customer"]
    robux_amount = parsed["robux_amount"]
    sale_price = parsed["sale_price"]
    base_cost_price = parsed["cost_price"]
    paid_to = parsed["paid_to"]
    explicit_paid_to = bool(parsed.get("explicit_paid_to"))
    exclude_timer = parsed["exclude_timer"]
    roblox_user = "GIFT_CARD"

    replied_pid = _get_replied_photo_id(update.message)
    photo_list = [replied_pid] if replied_pid else []
    ocr_res, dup_html = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label="/giftcard")
    if dup_html:
        await update.message.reply_text(dup_html, parse_mode="HTML")
        return
    kpay_txn_id = ocr_res.get("txn_id") if ocr_res else None
    ocr_mmk = ocr_res.get("amount_mmk") if ocr_res else None
    if ocr_res and not explicit_paid_to and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
        paid_to = ocr_res["detected_collector"]
    kpay_meta_html = format_kpay_scan_summary_html(ocr_res, compact=True, include_warnings=False) if ocr_res else ""
    kpay_warn_html = format_kpay_warnings_html(ocr_res) if ocr_res else ""

    cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(
        "GIFTCARD", sale_price, base_cost_price, paid_to
    )
    mistake_warn = (await build_order_mistake_warnings(robux_amount, sale_price, cost_price, "GIFTCARD", ocr_mmk=ocr_mmk)) + kpay_warn_html

    now_dt = now_mmt()
    today_str = now_dt.strftime("%Y%m%d")
    now_iso = now_dt.isoformat()
    await ensure_kpay_column()
    ref_id = await _generate_unique_ref_id("ORD", today_str)

    depleted_gc_ord: list[str] = []
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO orders (
                ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
                start_time, status, method, paid_to, settled, receipt_file_id, kpay_txn_id,
                own_stock, source, exclude_timer, supplier
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', 'GIFTCARD', ?, ?, ?, ?, ?, 'TELEGRAM', ?, 'LOCAL')
            """,
            (
                ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
                now_iso, paid_to, settled_val, replied_pid, kpay_txn_id,
                own_stock_val, exclude_timer,
            ),
        )
        st_res = await adjust_method_stock_qty(db, "GIFTCARD", -normalize_stock_units("GIFTCARD", robux_amount))
        if st_res and st_res[0] > 0 and st_res[1] == 0:
            depleted_gc_ord.append("GIFTCARD")
        await db.commit()
    if depleted_gc_ord:
        await _notify_stock_zero(context.bot, depleted_gc_ord)

    await log_order_debt_add(
        ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
        actor_id=update.effective_user.id, note=f"GIFTCARD @{customer}",
    )

    own_stock_on = await is_feature_enabled("toggle_own_stock", default="0")
    await dispatch_order_to_friend(
        context.bot, ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
        "GIFTCARD", paid_to, photo_list, kpay_txn_id, settled=settled_val, source="TELEGRAM",
        kpay_meta_html=kpay_meta_html,
        qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
    )

    item_lbl = format_giftcard_item_label(robux_amount, short=False)
    kpay_lbl = await get_kpay_label(paid_to)
    settled_lbl = "Settled" if settled_val == 1 else "Unsettled"
    nt_note = "\n⏱️ <i>Timer Paused</i>" if exclude_timer else ""
    kpay_blk = f"\n{kpay_meta_html}" if kpay_meta_html else ""
    await update.message.reply_text(
        f"🎁 <b>Gift Card Order Created (PENDING)</b>\n\n"
        f"• <b>Order ID:</b> <code>{html.escape(ref_id)}</code>\n"
        f"• <b>Customer:</b> @{html.escape(customer)}\n"
        f"• <b>Item:</b> {html.escape(item_lbl)}\n"
        f"• <b>Amount:</b> <code>{sale_price:,} MMK</code> | Cost: <code>{cost_price:,} MMK</code> | Profit: <b>{profit:,} MMK</b>\n"
        f"• <b>Collected By:</b> {html.escape(kpay_lbl)} ({paid_to}, {settled_lbl})"
        f"{nt_note}{kpay_blk}{mistake_warn}\n\n"
        f"Complete with:\n<code>/done {html.escape(ref_id)} GIFTCARD_CODE</code>",
        parse_mode="HTML",
    )


async def cmd_giftlog(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Back-logs a completed historical gift card sale without notifications or timer skew."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    args = context.args or []
    default_col = await get_config("default_payment_collector", "FRIEND")
    parsed = parse_giftlog_args(args, default_collector=default_col)
    if not parsed:
        await update.message.reply_text(
            "🗂️ <b>Historical Gift Card Log Usage</b>\n\n"
            "<code>/giftlog &lt;YYYY-MM-DD&gt; &lt;customer&gt; [sale_mmk] [cost_mmk] [me|fr] [settled|unsettled] [$tier] [code=...]</code>\n\n"
            "<b>Examples:</b>\n"
            "• <code>/giftlog 2026-12-01 @buyer1</code>\n"
            "• <code>/giftlog 2026-12-02 @buyer2 62000 53900 me settled</code>\n"
            "• <code>/giftlog 2026-12-03 @buyer3 62000 53900 fr unsettled</code>",
            parse_mode="HTML",
        )
        return

    date_str = parsed["date_str"]
    date_compact = date_str.replace("-", "")
    ts_iso = f"{date_str}T12:00:00"
    customer = parsed["customer"]
    robux_amount = parsed["robux_amount"]
    sale_price = parsed["sale_price"]
    cost_price = parsed["cost_price"]
    profit = sale_price - cost_price
    paid_to = parsed["paid_to"]
    settled_val = parsed["settled"]
    giftcard_code = parsed["giftcard_code"] or None
    own_stock_val = 1 if await is_feature_enabled("toggle_own_stock", default="0") else 0

    await ensure_kpay_column()
    ref_id = await _generate_unique_ref_id("SAL", date_compact)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO orders (
                ref_id, customer, roblox_user, robux_amount, delivered_robux,
                sale_price, cost_price, profit, start_time, end_time, first_done_time,
                duration_seconds, status, method, paid_to, settled, own_stock,
                source, exclude_timer, supplier, giftcard_code
            ) VALUES (?, ?, 'GIFT_CARD', ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'COMPLETED', 'GIFTCARD', ?, ?, ?, 'TELEGRAM', 1, 'LOCAL', ?)
            """,
            (
                ref_id, customer, robux_amount, robux_amount,
                sale_price, cost_price, profit, ts_iso, ts_iso, ts_iso,
                paid_to, settled_val, own_stock_val, giftcard_code,
            ),
        )
        await db.commit()

    if settled_val == 0:
        await log_order_debt_add(
            ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
            actor_id=update.effective_user.id, note=f"GIFTLOG @{customer} ({date_str})",
        )

    gl_warn = await build_order_mistake_warnings(robux_amount, sale_price, cost_price, "GIFTCARD")
    item_lbl = format_giftcard_item_label(robux_amount, short=True)
    settled_lbl = "Settled (1)" if settled_val == 1 else "Unsettled (0)"
    code_note = f"\n• <b>Code:</b> <code>{html.escape(mask_giftcard_code(giftcard_code))}</code>" if giftcard_code else ""
    await update.message.reply_text(
        f"✅ <b>Historical Gift Card Sale Logged</b>\n\n"
        f"• <b>Ref ID:</b> <code>{html.escape(ref_id)}</code>\n"
        f"• <b>Date:</b> <code>{html.escape(date_str)}</code> (excluded from live speed metrics)\n"
        f"• <b>Customer:</b> @{html.escape(customer)}\n"
        f"• <b>Item:</b> {html.escape(item_lbl)}\n"
        f"• <b>Sale / Cost / Profit:</b> <code>{sale_price:,}</code> / <code>{cost_price:,}</code> / <b>{profit:,} MMK</b>\n"
        f"• <b>Collected By:</b> {html.escape(paid_to)} | <b>{settled_lbl}</b>"
        f"{code_note}{gl_warn}",
        parse_mode="HTML",
    )


async def complete_giftcard_order_by_ref(
    bot,
    ref_arg: str,
    raw_code: str,
    triggered_by: str = "Admin",
    reply_chat_id: int | None = None,
    fallback_chat_id: int | None = None,
    fallback_bconn_id: str | None = None,
) -> tuple[bool, str, dict | None]:
    """Completes a GIFTCARD order (supports multiple $10 codes in one order), saves codes, sends masked voucher PNG + single-message codes spaced by blank line."""
    codes_list = parse_giftcard_codes(raw_code)
    if not codes_list:
        return False, "❌ Invalid gift card code(s). Provide the full voucher code(s).", None

    clean_ref = (ref_arg or "").strip()
    if not clean_ref:
        return False, "❌ Missing order ID.", None
    norm_ref = clean_ref if clean_ref.startswith("#") else f"#{clean_ref}"
    no_hash_ref = norm_ref.lstrip("#")

    joined_clean_codes = "\n".join(codes_list)
    masked_lines = mask_giftcard_codes_list(codes_list)
    masked_code_display = "\n".join(masked_lines)

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute(
                """
                SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
                       start_time, duration_seconds, status, COALESCE(method, 'GROUP'),
                       COALESCE(paid_to, 'ME'), COALESCE(settled, 1), customer_chat_id,
                       customer_bconn_id, kpay_txn_id, COALESCE(delivered_robux, 0),
                       first_done_time, COALESCE(own_stock, 0), COALESCE(source, 'TELEGRAM'),
                       COALESCE(exclude_timer, 0), COALESCE(paused_seconds, 0), paused_at,
                       COALESCE(item_label, '')
                FROM orders
                WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?)
                LIMIT 1
                """,
                (norm_ref, no_hash_ref),
            )
            order = await cur.fetchone()

            if not order:
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(norm_ref)}</code> not found.", None

            (
                ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, _,
                start_time_str, prev_dur, cur_status, order_method,
                paid_to, cur_settled, cust_chat_id,
                cust_bconn_id, kpay_txn_id, cur_delivered,
                first_done_time, order_own_stock, order_source,
                is_timer_excluded, p_secs, p_at, order_item_lbl,
            ) = order

            if str(order_method or "").upper().strip() != "GIFTCARD":
                await db.rollback()
                return False, (
                    f"⚠️ <code>{html.escape(ref_id)}</code> is a <b>{html.escape(order_method)}</b> order. "
                    "Use <code>/done</code> without a gift card code."
                ), None

            if cur_status == "COMPLETED":
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(ref_id)}</code> is already completed.", None

            o_bucket = resolve_stock_bucket("GIFTCARD", item_label=order_item_lbl, robux_amount=int(robux_amount or 0))
            expected_qty = max(1, normalize_stock_units(o_bucket, int(robux_amount or 0)))
            gc_denom_lbl = "500 R$" if o_bucket == "GIFTCARD_500" else "1,000 R$"
            if len(codes_list) != expected_qty:
                await db.rollback()
                return False, (
                    f"⚠️ This order expects <b>{expected_qty}x</b> {gc_denom_lbl} Gift Card code(s), "
                    f"but you sent <b>{len(codes_list)}</b>.\n"
                    f"Send all {expected_qty} code(s) separated by space/comma/newline:\n"
                    f"<code>/done {html.escape(ref_id)} CODE1 CODE2</code>"
                ), None

            now_dt = now_mmt()
            if bool(is_timer_excluded):
                duration_seconds = None
                duration_str = "Paused"
            else:
                duration_seconds = _calc_active_duration_seconds(start_time_str, now_dt, paused_seconds=p_secs, paused_at_str=p_at)
                duration_str = format_duration(duration_seconds)

            profit = int(sale_price or 0) - int(cost_price or 0)
            end_iso = now_dt.isoformat()
            first_done_iso = first_done_time or end_iso

            upd = await db.execute(
                """
                UPDATE orders
                SET prev_status = ?, prev_delivered_robux = ?, end_time = ?,
                    duration_seconds = CASE WHEN COALESCE(exclude_timer, 0) = 1 THEN NULL ELSE ? END,
                    first_done_time = COALESCE(first_done_time, ?),
                    delivered_robux = ?, profit = ?, status = 'COMPLETED',
                    paused_at = NULL, giftcard_code = ?
                WHERE ref_id = ? AND status != 'COMPLETED'
                """,
                (cur_status, cur_delivered, end_iso, duration_seconds, first_done_iso, robux_amount, profit, joined_clean_codes, ref_id),
            )
            if upd.rowcount != 1:
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(ref_id)}</code> was already completed concurrently.", None
            await db.commit()
        except Exception:
            await db.rollback()
            raise

    dest_chat_id = cust_chat_id or fallback_chat_id
    dest_bconn_id = cust_bconn_id or fallback_bconn_id

    if dest_chat_id:
        await record_customer_completed_order(
            tg_user_id=dest_chat_id,
            username=customer,
            roblox_user=roblox_user,
            robux_amount=0,
            sale_price=sale_price,
            order_time=end_iso,
            order_ref_id=ref_id,
        )
        try:
            await add_user_notification(
                int(dest_chat_id), "ORDER_COMPLETED", ref_id,
                f"Gift Card Delivered ({ref_id})",
                f"Gift Card ပို့ဆောင်ပြီးပါပြီ ({ref_id})",
                f"Your {format_giftcard_item_label(robux_amount, short=True)} PIN is ready! Tap to view.",
                f"သင့် {format_giftcard_item_label(robux_amount, short=True)} PIN အဆင်သင့်ဖြစ်ပါပြီ။ ကြည့်ရန် နှိပ်ပါ။",
                deep_link_type="order", deep_link_id=ref_id,
            )
        except Exception:
            pass

    now_mmt_dt = now_mmt()
    ts_display = now_mmt_dt.strftime("%b %d, %Y  •  %I:%M %p").replace("  0", "  ")
    shop_name = await get_shop_name()

    voucher_buf = await generate_giftcard_voucher_image(
        ref_id=ref_id,
        robux_amount=robux_amount,
        sale_price=sale_price,
        masked_code=masked_code_display,
        status="DELIVERED",
        timestamp_str=ts_display,
        shop_name=shop_name,
    )
    voucher_bytes = voucher_buf.getvalue()

    # Single message containing ALL codes separated by one blank line
    code_html = "\n\n".join(f"<code>{html.escape(c)}</code>" for c in codes_list)
    masked_code = masked_lines[0] if len(masked_lines) == 1 else f"{masked_lines[0]} (+{len(masked_lines) - 1} more)"
    clean_code = joined_clean_codes
    reminder_html = build_giftcard_redemption_reminder(robux_amount)

    async def _send_buyer_bundle(target_id: int, b_conn: str | None = None, with_review: bool = False):
        kw_base: dict = {"chat_id": target_id}
        if b_conn:
            kw_base["business_connection_id"] = b_conn

        await bot.send_photo(photo=io.BytesIO(voucher_bytes), **kw_base)
        await bot.send_message(text=code_html, parse_mode="HTML", **kw_base)

        rem_kw = {
            **kw_base,
            "text": reminder_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if with_review:
            review_url = await get_config("vouch_post_url", REVIEW_POST_URL) or REVIEW_POST_URL
            rem_kw["reply_markup"] = build_vouch_star_keyboard(ref_id, review_url)
        await bot.send_message(**rem_kw)

    delivered_to_dm = False
    if dest_chat_id:
        dm_dest = await resolve_telegram_dm_chat_id(int(dest_chat_id))
        if is_telegram_uid(dm_dest):
            try:
                await _send_buyer_bundle(dm_dest, b_conn=dest_bconn_id, with_review=True)
                delivered_to_dm = True
            except Exception as e_dm:
                print(f"[GIFTDONE DM ERR] {e_dm}")
                await notify_ops_error(bot, "DM_DELIVERY", f"Gift Card delivery DM failed for {ref_id}", str(e_dm))

    if not delivered_to_dm and reply_chat_id:
        await _send_buyer_bundle(reply_chat_id, b_conn=None, with_review=False)

    if str(order_source or "").upper() == "MINIAPP":
        done_chat = (await get_app_order_chat_id()) or (await get_order_chat_id()) or (await get_ops_chat_id())
    else:
        done_chat = (await get_order_chat_id()) or (await get_ops_chat_id())
    if done_chat and (delivered_to_dm or done_chat != reply_chat_id):
        private_log = await build_friend_dispatch_text(
            ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to,
            kpay_txn_id=kpay_txn_id, own_stock=bool(order_own_stock), source=order_source, method="GIFTCARD",
        )
        private_log += f"\n🔑 Masked Code: <code>{html.escape(masked_code)}</code>"
        private_log += f"\n✅ <b>Completed by {html.escape(triggered_by)} ({duration_str})</b>"
        try:
            await bot.send_photo(
                chat_id=done_chat,
                photo=io.BytesIO(voucher_bytes),
                caption=private_log,
                parse_mode="HTML",
            )
        except Exception as e_ops:
            print(f"[ORDERS GIFTDONE ERR] {e_ops}")

    if await is_feature_enabled("toggle_public_receipts") and PUBLIC_RECEIPT_CHANNEL_ID:
        safe_customer = html.escape(customer or "Buyer")
        safe_ref = html.escape(ref_id)
        item_disp = f"{format_giftcard_item_label(robux_amount, short=True)} ({sale_price:,} MMK)"
        duration_line = "" if is_timer_excluded else f"<tg-emoji emoji-id='5213349767672769194'>⏰</tg-emoji> ကြာချိန်: {duration_str}\n"
        buyer_disp = "TikTok Buyer" if str(order_source or "").upper() == "TIKTOK" and safe_customer.lower() == "tiktok" else f"@{safe_customer}"
        public_receipt = (
            "<tg-emoji emoji-id='5958332478186851994'>✅</tg-emoji> <b>ORDER ပြီးမြောက်ပါပြီ!</b>\n\n"
            f"<tg-emoji emoji-id='5879682959753088509'>👤</tg-emoji> Buyer: {buyer_disp}\n"
            f"<tg-emoji emoji-id='5458649351540712147'>💵</tg-emoji> Item: {html.escape(item_disp)}\n"
            f"{duration_line}"
            f"<tg-emoji emoji-id='5956502869363396895'>🖥</tg-emoji> Ref: <code>{safe_ref}</code>"
        )
        buy_app_url = _get_public_buy_app_url(bot)
        public_markup = InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Buy Robux", url=buy_app_url)]]) if is_valid_http_url(buy_app_url) else None
        try:
            await bot.send_photo(
                chat_id=PUBLIC_RECEIPT_CHANNEL_ID,
                photo=io.BytesIO(voucher_bytes),
                caption=public_receipt,
                parse_mode="HTML",
                reply_markup=public_markup,
            )
        except Exception as e_pub:
            print(f"[PUBLIC GIFTDONE ERR] {e_pub}")

    delivery_note = "Sent directly to buyer DM." if delivered_to_dm else "Buyer bundle sent above for forwarding."
    summary = (
        f"✅ <b>Gift Card Delivered:</b> <code>{html.escape(ref_id)}</code>\n"
        f"• <b>Customer:</b> @{html.escape(customer or 'Buyer')}\n"
        f"• <b>Masked Code:</b> <code>{html.escape(masked_code)}</code>\n"
        f"• <b>Duration:</b> {html.escape(duration_str)} | <b>Profit:</b> {profit:,} MMK\n"
        f"<i>{delivery_note}</i>"
    )
    return True, summary, {
        "ref_id": ref_id,
        "masked_code": masked_code,
        "clean_code": clean_code,
        "duration_seconds": duration_seconds,
        "profit": profit,
    }


async def cmd_giftdone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Completes a pending GIFTCARD order with its redeemed voucher code and sends the voucher receipt."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    args = context.args or []
    raw_text = (update.message.text or "").strip() if update.message else ""
    if len(args) < 2 and "\n" in raw_text:
        parts = raw_text.split(None, 2)
        if len(parts) >= 3:
            args = [parts[1], parts[2]]

    if len(args) < 2:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/giftdone &lt;#ORD-ID&gt; &lt;giftcard_code&gt;</code>\n"
            "<i>Example:</i> <code>/giftdone ORD-20261207-1234 RI7-1234-5678-9K2</code>",
            parse_mode="HTML",
        )
        return

    ref_arg = args[0].strip()
    raw_code = " ".join(args[1:])
    admin_name = await get_admin_name()

    _, summary, _ = await complete_giftcard_order_by_ref(
        context.bot,
        ref_arg,
        raw_code,
        triggered_by=admin_name,
        reply_chat_id=update.effective_chat.id,
    )
    await update.message.reply_text(summary, parse_mode="HTML")


async def cmd_notime(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    ref_arg = context.args[0] if context.args else None
    _, out_msg = await mark_order_exclude_timer(ref_arg)
    await update.message.reply_text(out_msg, parse_mode="HTML")


async def cmd_setgc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args or not args[0].replace(",", "").isdigit():
        curr_s = await get_config('gc_10_sell', str(DEFAULT_GIFTCARD_SALE))
        curr_b = await get_config('gc_10_buy', str(DEFAULT_GIFTCARD_COST))
        await update.message.reply_text(
            f"⚠️ <b>Usage:</b> <code>/setgc &lt;sell_mmk&gt; [buy_mmk]</code>\nCurrent $10 Card: Sell <code>{int(float(curr_s)):,} Ks</code> | Buy <code>{int(float(curr_b)):,} Ks</code>",
            parse_mode="HTML",
        )
        return
    sell_v = args[0].replace(",", "")
    await set_config('gc_10_sell', sell_v)
    buy_txt = ""
    if len(args) >= 2 and args[1].replace(",", "").isdigit():
        buy_v = args[1].replace(",", "")
        await set_config('gc_10_buy', buy_v)
        buy_txt = f" | Buy Cost: <code>{int(buy_v):,} Ks</code>"
    await update.message.reply_text(f"✅ <b>$10 Gift Card Rate:</b> Sell <code>{int(sell_v):,} Ks</code>{buy_txt}", parse_mode="HTML")


async def cmd_setvouchcount(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args or not args[0].isdigit():
        curr = await get_config('vouch_comment_count', '400')
        await update.message.reply_text(f"⚠️ <b>Usage:</b> <code>/setvouchcount &lt;number&gt;</code> (Current: <code>{curr}</code>)", parse_mode="HTML")
        return
    await set_config('vouch_comment_count', str(int(args[0])))
    await update.message.reply_text(f"✅ Telegram vouch comment counter set to <code>{int(args[0])}</code>.", parse_mode="HTML")


async def handle_vouch_comment_counter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Passively increments vouch_comment_count when a user replies under the linked vouch post."""
    msg = update.message
    if not msg or not update.effective_chat or (msg.from_user and msg.from_user.is_bot):
        return
    raw_gid = await get_config('vouch_group_id', '0')
    raw_mid = await get_config('vouch_post_msg_id', '0')
    try:
        v_gid = int(raw_gid)
        v_mid = int(raw_mid)
    except ValueError:
        return
    if v_gid == 0 or v_mid == 0 or update.effective_chat.id != v_gid:
        return
    thread_id = getattr(msg, "message_thread_id", None)
    rep = msg.reply_to_message
    if thread_id == v_mid or (rep and rep.message_id == v_mid):
        curr = await get_config('vouch_comment_count', '400')
        try:
            nxt = int(curr) + 1
        except ValueError:
            nxt = 401
        await set_config('vouch_comment_count', str(nxt))

async def cmd_ttorder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_pending_order(update, context, method="PLUS", cmd_name="ttorder", source="TIKTOK")

async def cmd_ttsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_silent_sale(update, context, method="PLUS", cmd_name="ttsale", source="TIKTOK")

async def cmd_ttgporder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_pending_order(update, context, method="GROUP", cmd_name="ttgporder", source="TIKTOK")

async def cmd_ttgpsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _create_silent_sale(update, context, method="GROUP", cmd_name="ttgpsale", source="TIKTOK")

async def cmd_batchsale(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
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

    header_parts = [p.lower() for p in raw_lines[0].split()[1:]]
    method = "GROUP" if any(p in ("group", "gp") for p in header_parts) else "PLUS"
    source = "TIKTOK" if any(p in ("tt", "tiktok") for p in header_parts) else "TELEGRAM"

    now_dt = now_mmt()

    records_to_insert = []
    failed_lines = []
    total_robux = 0
    total_sale = 0
    total_cost = 0
    total_profit = 0
    friend_debt_sale_sum = 0
    friend_debt_cost_sum = 0
    friend_debt_profit_sum = 0
    friend_debt_count = 0

    for idx, line in enumerate(raw_lines[1:], start=1):
        parts = line.split()
        if len(parts) < 2:
            failed_lines.append(f"Line {idx}: <code>{html.escape(line)}</code>")
            continue

        custom_date_str = None
        if len(parts) >= 3 and re.match(r"^\d{4}-\d{2}-\d{2}$", parts[-1]):
            custom_date_str = parts.pop(-1)

        parsed = await parse_order_args_async(
            parts, method, allow_no_customer=(source == "TIKTOK"), default_customer="TikTok"
        )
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
            (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, ts_iso, ts_iso, 0, "COMPLETED", method, paid_to, settled_val, None, own_stock_val, source)
        )

        total_robux += robux_amount
        total_sale += sale_price
        total_cost += cost_price
        total_profit += profit
        if paid_to == "FRIEND" and settled_val == 0:
            friend_debt_sale_sum += sale_price
            friend_debt_cost_sum += cost_price
            friend_debt_profit_sum += profit
            friend_debt_count += 1

    if records_to_insert:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.executemany('''
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, own_stock, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', records_to_insert)
            await db.commit()
        for rec in records_to_insert:
            await log_order_debt_add(
                rec[0], rec[4], rec[5], rec[12], rec[15], rec[13],
                actor_id=update.effective_user.id, note=f"BATCH {method} {rec[2]}",
            )

    own_stock_on = await is_feature_enabled('toggle_own_stock', default='0')
    if friend_debt_count > 0:
        await forward_kpay_receipt_to_friend(
            context.bot,
            f"BATCH ({friend_debt_count} sales)",
            friend_debt_sale_sum,
            "FRIEND",
            photo_ids=None,
            cost_price=friend_debt_cost_sum,
            profit=friend_debt_profit_sum,
            own_stock=own_stock_on,
            method=method,
            settled=0,
        )

    own_note = "\n📦 <i>Own Stock Mode</i>" if own_stock_on else ""
    src_tag = " | TikTok" if source == "TIKTOK" else ""
    summary = (
        f"✅ <b>Batch Logged ({len(records_to_insert)} sales | {method}{src_tag})</b>\n"
        f"• Robux: {total_robux:,} R$\n"
        f"• Collected: {total_sale:,} - {total_cost:,} = <b>+{total_profit:,} Ks</b>{own_note}"
    )
    if failed_lines:
        summary += "\n\n⚠️ Skipped:\n" + "\n".join(failed_lines)

    await update.message.reply_text(summary, parse_mode="HTML")

async def cmd_preorder(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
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
    today_str = now_mmt().strftime("%Y%m%d")
    ref_id = f"#PRE-{today_str}-{random.randint(1000, 9999)}"
    start_time = now_mmt_iso()
    settled_val = 1

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'PREORDER', 'GROUP', ?, ?)
        ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, paid_to, settled_val))
        await db.commit()

    card_text = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, method="GROUP")
    await update.message.reply_text(f"📌 <b>Pre-Order Logged</b>\n\n{card_text}", parse_mode="HTML")

async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await can_fulfill_orders(update.effective_user.id, update.effective_chat.id):
        return

    partner_name = await get_partner_name()
    admin_name = await get_admin_name()
    is_partner = update.effective_user.id == await get_friend_id() and not is_admin(update.effective_user.id)
    who = partner_name if is_partner else admin_name

    if context.args and context.args[0].lower() == "all":
        count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=who)
        if count == 0:
            await update.message.reply_text("✨ <b>No pending orders to complete.</b>", parse_mode="HTML")
        else:
            refs_prev = ", ".join(completed_refs[:5])
            more_str = "..." if count > 5 else ""
            await update.message.reply_text(
                f"⚡ <b>All {count} pending order(s) completed by {html.escape(who)}!</b>\n<code>{refs_prev}{more_str}</code>",
                parse_mode="HTML"
            )
            if is_partner:
                ops_chat = await get_ops_chat_id()
                if ops_chat:
                    try:
                        await context.bot.send_message(
                            chat_id=ops_chat,
                            text=f"⚡ <b>{html.escape(partner_name)} completed all {count} pending order(s)!</b>",
                            parse_mode="HTML"
                        )
                    except Exception:
                        pass
        return

    target_ref, partial_amount, raw_extra = parse_done_command_args(context.args or [])
    if not target_ref and (context.args or []):
        # Check if first arg is an explicit order ref without # or ORD- prefix
        cand_ref, _, _ = await _resolve_order_method_by_ref(context.args[0])
        if cand_ref:
            target_ref = cand_ref
            raw_extra = " ".join((context.args or [])[1:]).strip()
            partial_amount = None
        elif partial_amount is None:
            await update.message.reply_text(
                f"❌ Order <code>#{html.escape(context.args[0].lstrip('#'))}</code> not found.",
                parse_mode="HTML",
            )
            return

    if not target_ref:
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("SELECT ref_id FROM orders WHERE status IN ('PENDING', 'PARTIAL') ORDER BY start_time ASC LIMIT 1")
            row = await cursor.fetchone()
            if row:
                target_ref = row[0]

    if not target_ref:
        await update.message.reply_text("❌ No active pending or partial orders found.", parse_mode="HTML")
        return

    found_ref, found_method, found_status = await _resolve_order_method_by_ref(target_ref)
    if found_ref and found_method == "GIFTCARD":
        if found_status == "COMPLETED":
            await update.message.reply_text(
                f"❌ Order <code>{html.escape(found_ref)}</code> is already completed.",
                parse_mode="HTML",
            )
            return
        clean_gc = clean_giftcard_code(raw_extra)
        if sum(1 for c in clean_gc if c.isalnum()) < 4:
            await update.message.reply_text(
                f"❌ <b>Gift Card Code Required!</b>\n\n"
                f"Order <code>{html.escape(found_ref)}</code> is a Gift Card order and cannot be completed without the code.\n"
                f"Please rerun with the code:\n"
                f"<code>/done {html.escape(found_ref)} &lt;giftcard_code&gt;</code>",
                parse_mode="HTML",
            )
            return
        _, msg_out, _ = await complete_giftcard_order_by_ref(
            context.bot,
            found_ref,
            raw_extra,
            triggered_by=who,
            reply_chat_id=update.effective_chat.id,
        )
        await update.message.reply_text(msg_out, parse_mode="HTML")
        return

    ok, msg_out, order_row = await complete_order_by_ref(context.bot, found_ref or target_ref, triggered_by=who, partial_amount=partial_amount)
    await update.message.reply_text(msg_out, parse_mode="HTML")
    if ok and is_partner:
        ops_chat = await get_ops_chat_id()
        if ops_chat:
            try:
                usr_label = order_row[2] if order_row else "Order"
                amt_label = f"{order_row[3]:,} R$" if order_row else ""
                m_dot = format_method_dot(order_row[11] if (order_row and len(order_row) > 11) else "PLUS")
                status_tag = "partially fulfilled" if (order_row and order_row[10] == 'PARTIAL') else "completed"
                await context.bot.send_message(
                    chat_id=ops_chat,
                    text=f"⚡ {m_dot} <b>{html.escape(partner_name)} {status_tag} {html.escape(target_ref)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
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

    try:
        profile = await fetch_roblox_profile(username, raise_on_api_error=True)
    except Exception as e_rblx:
        err_detail = f"{type(e_rblx).__name__}: {e_rblx!r}"
        await notify_ops_error(context.bot, "ROBLOX_API", f"Roblox lookup failed for @{username} (/user)", err_detail)
        await wait_msg.edit_text(
            f"⚠️ Roblox API error looking up <code>@{html.escape(username)}</code> ({html.escape(str(e_rblx) or type(e_rblx).__name__)}).",
            parse_mode="HTML",
        )
        return

    if not profile:
        await wait_msg.edit_text(f"❌ Roblox user <code>@{html.escape(username)}</code> not found.", parse_mode="HTML")
        return

    if profile.get("warnings"):
        await notify_ops_error(
            context.bot,
            "ROBLOX_API",
            f"Roblox partial lookup warning for @{username} (/user)",
            "\n".join(profile["warnings"]),
        )

    shop_name = await get_shop_name()
    try:
        card_buf = await generate_user_card_image(profile, shop_name=shop_name)
    except Exception as e_card:
        await notify_ops_error(context.bot, "RECEIPT_GEN", f"User card render failed for @{username}", str(e_card))
        await wait_msg.edit_text(f"❌ Failed to render user card: <code>{html.escape(str(e_card))}</code>", parse_mode="HTML")
        return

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
    ok, msg_out = await hold_order_by_ref(
        context.bot,
        ref_id=ref_arg,
        custom_note=note_str,
        reply_chat_id=update.effective_chat.id,
    )
    await update.message.reply_text(msg_out, parse_mode="HTML")

def _parse_undo_args(args: list[str] | None) -> tuple[str | None, int | None, str | None]:
    """Parses optional #REF, delivered Robux count, and mode ('hold'|'reset'|'partial') for /undo & .undo."""
    target_ref = None
    partial_amt = None
    mode = None

    for raw in (args or []):
        tok = raw.strip()
        if not tok:
            continue
        low = tok.lower()
        if low in ("hold", "onhold", "on_hold"):
            mode = "hold"
            continue
        if low in ("reset", "full", "pending"):
            mode = "reset"
            continue
        if low == "partial":
            if mode is None:
                mode = "partial"
            continue

        num_cand = low.rstrip("r$rbx").replace(",", "")
        if num_cand.isdigit() and not tok.startswith("#"):
            partial_amt = int(num_cand)
            continue

        if target_ref is None:
            target_ref = tok if tok.startswith("#") else f"#{tok}"

    return target_ref, partial_amt, mode


async def undo_order_by_ref(args: list[str] | None = None, actor_id: int = 0) -> tuple[bool, str]:
    """
    Reverts a COMPLETED or PARTIAL order back to PARTIAL, ON_HOLD, PENDING, or PREORDER.
    Usage examples:
      - undo_order_by_ref([])                 -> auto-reverts latest COMPLETED/PARTIAL order
      - undo_order_by_ref(["#ORD-...", "200"])-> reverts to PARTIAL with 200 R$ delivered
      - undo_order_by_ref(["#ORD-...", "hold"])-> moves directly to ON_HOLD
      - undo_order_by_ref(["#ORD-...", "reset"])-> resets delivered=0 back to PENDING/PREORDER
    """
    await ensure_kpay_column()
    target_ref, partial_amt, mode = _parse_undo_args(args)

    async with aiosqlite.connect(DB_PATH) as db:
        if not target_ref:
            cursor = await db.execute(
                "SELECT ref_id FROM orders WHERE status IN ('COMPLETED', 'PARTIAL') "
                "ORDER BY COALESCE(end_time, first_done_time, start_time) DESC LIMIT 1"
            )
            row = await cursor.fetchone()
            if row:
                target_ref = row[0]

        if not target_ref:
            return False, "❌ No completed or partial orders found to undo."

        clean_no_hash = target_ref.lstrip("#")
        cursor = await db.execute(
            "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, status, "
            "COALESCE(method, 'GROUP'), COALESCE(paid_to, 'ME'), COALESCE(settled, 1), customer_chat_id, "
            "COALESCE(delivered_robux, 0), first_done_time, end_time, start_time, duration_seconds, "
            "COALESCE(own_stock, 0), prev_status, prev_delivered_robux, "
            "COALESCE(supplier, 'LOCAL'), supplier_order_number "
            "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
            (target_ref, clean_no_hash)
        )
        order = await cursor.fetchone()
        if not order:
            return False, f"❌ Order <code>{html.escape(target_ref)}</code> not found."

        (
            ref_id, customer, roblox_user, total_robux, sale_price, cost_price, _, cur_status,
            order_method, paid_to, cur_settled, cust_chat_id,
            cur_delivered, first_done_time, end_time, start_time, duration_seconds,
            order_own_stock, prev_status, prev_delivered,
            order_supplier, order_supplier_no
        ) = order

        is_gc = str(order_method or "").upper().strip() == "GIFTCARD"
        if partial_amt is not None:
            if is_gc:
                return False, "❌ Partial Robux amounts cannot be used on Gift Card orders."
            if partial_amt <= 0 or partial_amt >= int(total_robux or 0):
                return False, (
                    f"❌ Partial delivered amount must be between <code>1</code> and "
                    f"<code>{max(0, int(total_robux or 0) - 1):,}</code> R$."
                )

        if mode != "hold" and cur_status in ("PENDING", "PREORDER", "ON_HOLD"):
            return False, f"⚠️ <code>{html.escape(ref_id)}</code> is already <b>{html.escape(cur_status)}</b>."

        _, _, restored_settled, _ = await resolve_order_debt_fields(
            order_method, int(sale_price or 0), int(cost_price or 0), paid_to
        )
        if bool(order_own_stock):
            debt_on = await is_feature_enabled('toggle_partner_ledger', default='1')
            restored_settled = 0 if (debt_on and paid_to == "FRIEND") else 1

        auto_restore_partial = (
            mode != "reset"
            and cur_status == "COMPLETED"
            and prev_status == "PARTIAL"
            and prev_delivered is not None
            and 0 < int(prev_delivered) < int(total_robux or 0)
        )
        auto_restore_hold = (
            mode != "reset"
            and cur_status == "COMPLETED"
            and prev_status == "ON_HOLD"
        )

        bal_before = await get_current_partner_debt()
        update_settled = False
        new_settled = int(cur_settled if cur_settled is not None else 1)

        if mode == "hold":
            new_status = "ON_HOLD"
            if partial_amt is not None:
                new_delivered = partial_amt
            elif auto_restore_partial:
                new_delivered = int(prev_delivered)
            elif cur_status == "PARTIAL":
                new_delivered = int(cur_delivered or 0)
            else:
                new_delivered = 0
            new_first_done = (first_done_time or end_time or start_time) if new_delivered > 0 else None
            new_duration = duration_seconds if new_delivered > 0 else None
            if cur_status != "ON_HOLD":
                update_settled = True
                new_settled = 1
        elif partial_amt is not None or auto_restore_partial or mode == "partial":
            if partial_amt is not None:
                new_delivered = partial_amt
            elif auto_restore_partial:
                new_delivered = int(prev_delivered)
            else:
                return False, (
                    f"⚠️ Previous partial amount wasn't recorded for <code>{html.escape(ref_id)}</code>.\n"
                    f"Run <code>/undo {html.escape(ref_id)} &lt;delivered_robux&gt;</code> (e.g. <code>200</code>) or omit for full reset."
                )
            new_status = "PARTIAL"
            new_first_done = first_done_time or end_time or start_time
            new_duration = duration_seconds
            if cur_status == "ON_HOLD":
                update_settled = True
                new_settled = restored_settled
        elif auto_restore_hold:
            new_status = "ON_HOLD"
            new_delivered = max(0, int(prev_delivered or 0))
            new_first_done = first_done_time if new_delivered > 0 else None
            new_duration = duration_seconds if new_delivered > 0 else None
            if cur_status != "ON_HOLD":
                update_settled = True
                new_settled = 1
        else:
            new_status = "PREORDER" if (ref_id.startswith("#PRE") or prev_status == "PREORDER") else "PENDING"
            new_delivered = 0
            new_first_done = None
            new_duration = None
            if cur_status == "ON_HOLD":
                update_settled = True
                new_settled = restored_settled

        if update_settled:
            await db.execute('''
                UPDATE orders
                SET status = ?,
                    end_time = NULL,
                    duration_seconds = ?,
                    profit = NULL,
                    delivered_robux = ?,
                    first_done_time = ?,
                    settled = ?,
                    prev_status = NULL,
                    prev_delivered_robux = NULL
                WHERE ref_id = ?
            ''', (new_status, new_duration, new_delivered, new_first_done, new_settled, ref_id))
        else:
            await db.execute('''
                UPDATE orders
                SET status = ?,
                    end_time = NULL,
                    duration_seconds = ?,
                    profit = NULL,
                    delivered_robux = ?,
                    first_done_time = ?,
                    prev_status = NULL,
                    prev_delivered_robux = NULL
                WHERE ref_id = ?
            ''', (new_status, new_duration, new_delivered, new_first_done, ref_id))
        await db.commit()

    bal_after = await get_current_partner_debt()
    if bal_after != bal_before:
        ev = "HOLD" if new_status == "ON_HOLD" else ("RESUME" if cur_status == "ON_HOLD" else "RESUME")
        await append_debt_ledger(
            ev,
            bal_after - bal_before,
            bal_before,
            bal_after,
            actor_id=actor_id,
            ref_id=ref_id,
            note=f"Undo {cur_status} -> {new_status}",
        )

    if cur_status == "COMPLETED" and cust_chat_id and int(cust_chat_id) > 0:
        await revert_customer_completed_order(
            tg_user_id=int(cust_chat_id),
            robux_amount=0 if is_gc else int(total_robux or 0),
            sale_price=int(sale_price or 0),
        )

    rem = max(0, int(total_robux or 0) - new_delivered)
    if new_status == "PARTIAL":
        state_desc = f"<b>PARTIAL</b> ({new_delivered:,}/{total_robux:,} R$, {rem:,} R$ left)"
    elif new_status == "ON_HOLD" and new_delivered > 0:
        state_desc = f"<b>ON_HOLD</b> ({new_delivered:,}/{total_robux:,} R$ delivered)"
    else:
        state_desc = f"<b>{new_status}</b>"

    dm_note = (
        "\n<i>Note: If a Completed/Review DM or public vouch was already sent, delete that message manually in chat/channel if needed.</i>"
        if cur_status == "COMPLETED"
        else ""
    )
    bshop_note = (
        f"\n⚠️ <i>Submitted to BShop (<code>{html.escape(str(order_supplier_no))}</code>) — local undo does NOT cancel BShop's transfer.</i>"
        if (order_supplier == "BSHOP" and order_supplier_no)
        else ""
    )
    return True, (
        f"↩️ Reverted <code>{html.escape(ref_id)}</code> (<code>{html.escape(roblox_user or '')}</code>): "
        f"<b>{html.escape(cur_status)}</b> → {state_desc}{dm_note}{bshop_note}"
    )


async def cmd_undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    _, out_msg = await undo_order_by_ref(context.args or [], actor_id=update.effective_user.id)
    await update.message.reply_text(out_msg, parse_mode="HTML")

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
            "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, COALESCE(method, 'GROUP'), COALESCE(paid_to, 'ME'), COALESCE(settled, 1), kpay_txn_id, COALESCE(source, 'TELEGRAM'), COALESCE(supplier, 'LOCAL'), supplier_order_number, supplier_status, giftcard_code FROM orders WHERE ref_id = ? OR ref_id = ?",
            (ref_id, ref_arg)
        )
        order = await cursor.fetchone()

    if not order:
        await update.message.reply_text("❌ Order not found.", parse_mode="HTML")
        return

    kpay_lbl = await get_kpay_label(order[12])
    settled_str = "Settled" if order[13] == 1 else "Unsettled"
    profit = order[6] if order[6] is not None else (order[4] - order[5])
    txn_line = f" | Txn: <code>{html.escape(str(order[14]))}</code>" if order[14] else ""
    src_lbl = order[15] or "TELEGRAM"
    bshop_line = ""
    if len(order) >= 19 and order[16] == "BSHOP" and order[17]:
        bshop_line = f"\nSupplier: 🤖 BShop (<code>{html.escape(str(order[17]))}</code> · {html.escape(str(order[18] or 'queued'))})"

    o_method = str(order[11] or "GROUP").upper()
    if o_method == "GIFTCARD":
        item_head = f"🎁 <b>{html.escape(format_giftcard_item_label(order[3], short=True))}</b> [{html.escape(src_lbl)}]"
        gc_code_raw = order[19] if len(order) > 19 else None
        gc_line = f"\nCode: <code>{html.escape(mask_giftcard_code(gc_code_raw))}</code>" if gc_code_raw else ""
    else:
        item_head = f"<code>{html.escape(order[2])}</code> — <b>{order[3]:,} R$</b> [{html.escape(src_lbl)}]"
        gc_line = ""

    pay_lbl_srch = (
        f"Paid: AShop Wallet ({settled_str})"
        if str(order[8] or "").strip().upper() == "WALLET"
        else f"KPay: {html.escape(kpay_lbl)} ({settled_str})"
    )
    msg = (
        f"{item_head}\n"
        f"{pay_lbl_srch} | {order[4]:,} - {order[5]:,} = {profit:,} Ks\n"
        f"Customer: @{html.escape(order[1])} | Status: <b>{order[10]}</b>\n"
        f"Ref: <code>{html.escape(order[0])}</code>{txn_line}{gc_line}{bshop_line}"
    )
    await update.message.reply_text(msg, parse_mode="HTML")

async def delete_order_by_ref(ref_arg: str, actor_id: int = 0, source_tag: str = "/delete") -> tuple[bool, str]:
    """Deletes an order safely (case-insensitive, rowcount-checked), reversing partner balance and customer stats if completed."""
    clean = (ref_arg or "").strip()
    if not clean:
        return False, "⚠️ Missing order ID."
    norm_ref = clean if clean.startswith("#") else f"#{clean}"
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            row = await (await db.execute(
                """
                SELECT ref_id, status, COALESCE(method, 'PLUS'), robux_amount, sale_price, cost_price,
                       COALESCE(paid_to, 'ME'), COALESCE(own_stock, 0), COALESCE(customer_chat_id, 0),
                       COALESCE(delivered_robux, 0), COALESCE(item_label, '')
                FROM orders
                WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?)
                LIMIT 1
                """,
                (norm_ref, clean),
            )).fetchone()
            if not row:
                await db.rollback()
                return False, f"❌ Order <code>{html.escape(norm_ref)}</code> not found."
            o_ref, o_stat, o_meth, o_rbx, o_sale, o_cost, o_paid, o_own, o_cid, o_deliv, o_item_lbl = row
            cur = await db.execute("DELETE FROM orders WHERE ref_id = ?", (o_ref,))
            if cur.rowcount != 1:
                await db.rollback()
                return False, f"❌ Could not delete <code>{html.escape(o_ref)}</code>."
            # Auto-restock finite inventory when deleting an unfulfilled order
            if str(o_stat or "").upper() in ("PENDING", "PARTIAL", "ON_HOLD"):
                o_bucket = resolve_stock_bucket(o_meth, item_label=o_item_lbl, robux_amount=int(o_rbx or 0))
                if str(o_meth or "").upper() == "GIFTCARD":
                    restock_u = normalize_stock_units(o_bucket, int(o_rbx or 0))
                else:
                    restock_u = max(0, int(o_rbx or 0) - int(o_deliv or 0))
                if restock_u > 0:
                    await adjust_method_stock_qty(db, o_bucket, +restock_u)
            # Reverse running partner balance delta if ledger tracking is enabled
            if await is_feature_enabled("toggle_partner_ledger", default="1"):
                if o_paid == "FRIEND":
                    orig_delta = int(o_sale or 0) if bool(o_own) else (int(o_sale or 0) - int(o_cost or 0))
                elif o_paid == "ME":
                    orig_delta = 0 if bool(o_own) else -int(o_cost or 0)
                else:
                    orig_delta = 0
                if orig_delta != 0:
                    await apply_partner_debt_delta(-orig_delta, "CANCEL", actor_id=actor_id, ref_id=o_ref, note=f"Order deleted ({source_tag})", db=db)
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    invalidate_config_cache()

    if o_cid and str(o_stat).upper() == "COMPLETED":
        try:
            await revert_customer_completed_order(o_cid, 0 if str(o_meth).upper() in ("GIFTCARD", "BLOXFRUIT") else int(o_rbx or 0), int(o_sale or 0))
        except Exception:
            pass
    return True, f"🗑️ Deleted <code>{html.escape(o_ref)}</code>."


async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/delete #REF-ID</code>", parse_mode="HTML")
        return
    _, out_msg = await delete_order_by_ref(context.args[0], actor_id=update.effective_user.id, source_tag="/delete")
    await update.message.reply_text(out_msg, parse_mode="HTML")

async def cmd_pending(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await can_fulfill_orders(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    show_all = bool(args and args[0].strip().lower() == "all")
    text_view, markup_view = await render_pending_orders_view(show_all=show_all)
    await update.message.reply_text(text_view, parse_mode="HTML", reply_markup=markup_view)


async def cmd_holds(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await can_fulfill_orders(update.effective_user.id, update.effective_chat.id):
        return
    text_view, markup_view = await render_holds_orders_view()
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
    elif filter_mode == "ON_HOLD":
        where_clauses.append("status = 'ON_HOLD'")
    elif filter_mode == "PLUS":
        where_clauses.append("COALESCE(method, 'GROUP') = 'PLUS'")
    elif filter_mode == "GROUP":
        where_clauses.append("COALESCE(method, 'GROUP') = 'GROUP'")
    elif filter_mode == "GIFTCARD":
        where_clauses.append("COALESCE(method, 'GROUP') = 'GIFTCARD'")
    elif filter_mode == "BLOXFRUIT":
        where_clauses.append("COALESCE(method, 'GROUP') IN ('BLOXFRUIT', 'BF_GAMEPASS')")
    elif filter_mode == "MINIAPP":
        where_clauses.append("UPPER(COALESCE(source, 'TELEGRAM')) = 'MINIAPP'")
    elif filter_mode == "TIKTOK":
        where_clauses.append("COALESCE(source, 'TELEGRAM') = 'TIKTOK'")

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    async with aiosqlite.connect(DB_PATH) as db:
        count_cur = await db.execute(f"SELECT COUNT(*) FROM orders {where_sql}")
        total_rows = (await count_cur.fetchone())[0]
        total_pages = max(1, (total_rows + page_size - 1) // page_size)
        page = max(1, min(page, total_pages))
        offset = (page - 1) * page_size

        cursor = await db.execute(f'''
            SELECT ref_id, COALESCE(method, 'GROUP'), customer, roblox_user, robux_amount, sale_price, COALESCE(profit, sale_price - cost_price), status, start_time, COALESCE(paid_to, 'ME'), COALESCE(settled, 1), COALESCE(source, 'TELEGRAM')
            FROM orders
            {where_sql}
            ORDER BY start_time DESC
            LIMIT ? OFFSET ?
        ''', (page_size, offset))
        rows = await cursor.fetchall()

    table_lines = [
        f"🗂️ <b>Orders [{filter_mode}]</b> ({page}/{total_pages} • {total_rows} total)",
        "<pre>Date |M|S|R$   |Sale  |Prf   |K|Roblox</pre>"
    ]

    if not rows:
        table_lines.append("<i>No matching records found.</i>")
    else:
        mono_rows = []
        for r in rows:
            ref_id, mth, cust, rblx, rbx, sale, prf, st, st_time, paid_to, settled, src = r
            dt_short = st_time[5:10] if len(st_time) >= 10 else "N/A  "
            m_up = str(mth or "GROUP").upper().strip()
            m_char = "P" if m_up == "PLUS" else ("C" if m_up == "GIFTCARD" else ("B" if m_up == "BLOXFRUIT" else ("F" if m_up == "BF_GAMEPASS" else "G")))
            if st != "COMPLETED":
                m_char = "⏳"
            s_char = "T" if str(src).upper() == "TIKTOK" else ("A" if str(src).upper() == "MINIAPP" else "G")
            col_tag = "P" if paid_to == "FRIEND" else "M"
            disp_rbx = get_giftcard_robux_equiv(rbx) if m_up == "GIFTCARD" else rbx
            rblx_short = (rblx[:8] + "…") if len(rblx) > 9 else rblx.ljust(9)
            mono_rows.append(f"{dt_short}|{m_char}|{s_char}|{disp_rbx:<5}|{sale:<6}|{prf:<6}|{col_tag:<2}|{html.escape(rblx_short)}")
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
        InlineKeyboardButton("🎁 Gift" + (" ✅" if filter_mode == "GIFTCARD" else ""), callback_data="ordtbl:GIFTCARD:1"),
    ]
    filter_row_2 = [
        InlineKeyboardButton("⏳ Pending" + (" ✅" if filter_mode == "PENDING" else ""), callback_data="ordtbl:PENDING:1"),
        InlineKeyboardButton("⏸ Hold" + (" ✅" if filter_mode == "ON_HOLD" else ""), callback_data="ordtbl:ON_HOLD:1"),
        InlineKeyboardButton("📱 App" + (" ✅" if filter_mode == "MINIAPP" else ""), callback_data="ordtbl:MINIAPP:1"),
        InlineKeyboardButton("🍎 BF" + (" ✅" if filter_mode == "BLOXFRUIT" else ""), callback_data="ordtbl:BLOXFRUIT:1"),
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
    f_name = await get_partner_name()
    m_name = await get_kpay_label("ME")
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

    net_balance = await get_current_partner_debt()

    if net_balance >= 0:
        verdict = f"<b>{html.escape(f_name)} holds {net_balance:,} Ks</b>"
    else:
        verdict = f"<b>{html.escape(m_name)} owes {abs(net_balance):,} Ks</b>"

    banner_line = f"<i>{html.escape(banner)}</i>\n\n" if banner else ""
    msg = (
        f"🤝 <b>Partner Running Balance</b>\n"
        f"{banner_line}"
        f"• Running Balance: {verdict}\n"
        f"<i>Debt Tracking: {'ON 🟢' if debt_on else 'OFF 🔴'} | Own Stock: {'ON 🟢' if own_on else 'OFF 🔴'} | Active KPay: {html.escape(active_kpay)}</i>\n\n"
        f"<i>Tip: Deduct stock buys with <code>/subdebt 500k buy robux</code></i>"
    )

    buttons = [
        [
            InlineKeyboardButton("➕ Add Balance", callback_data="cfg_prompt:ADD_DEBT"),
            InlineKeyboardButton("➖ Sub (Stock Buy)", callback_data="cfg_prompt:SUB_DEBT"),
        ],
        [
            InlineKeyboardButton("✏️ Set Exact Balance", callback_data="cfg_prompt:DEBT"),
            InlineKeyboardButton("📜 Debt Log", callback_data="partner_debt_log"),
        ],
        [
            InlineKeyboardButton(f"📦 Own Stock: {t_own_stock}", callback_data="partner_toggle_own_stock"),
            InlineKeyboardButton("🔄 Refresh", callback_data="partner_refresh"),
        ],
    ]
    if is_edit:
        await target.edit_message_text(msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))
    else:
        await target.reply_text(msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))


def format_debt_change_reply(
    title: str,
    res: dict,
    partner_name: str,
    admin_name: str,
    note: str = "",
) -> str:
    """Formats a clear reply showing previous balance, delta, note, and new live balance."""
    prev_bal = int(res.get("balance_before", 0))
    new_bal = int(res.get("balance_after", 0))
    delta = int(res.get("delta", 0))
    delta_str = f"+{delta:,} MMK" if delta >= 0 else f"-{abs(delta):,} MMK"

    if new_bal >= 0:
        verdict = f"{html.escape(partner_name)} owes <b>{new_bal:,} MMK</b>"
    else:
        verdict = f"{html.escape(admin_name)} owes <b>{abs(new_bal):,} MMK</b>"

    note_line = f"\n• <b>Note:</b> {html.escape(note)}" if note else ""
    return (
        f"💰 <b>{html.escape(title)}</b>\n"
        f"• <b>Previous:</b> <code>{prev_bal:,} MMK</code>\n"
        f"• <b>Change:</b> <code>{delta_str}</code>"
        f"{note_line}\n"
        f"• <b>New Balance:</b> {verdict}"
    )


async def render_debt_ledger_log(limit: int = 15) -> str:
    """Renders recent entries from debt_ledger newest-first for fast auditing."""
    clamped = max(1, min(50, int(limit or 15)))
    entries = await get_debt_ledger_entries(clamped)
    curr_debt = await get_current_partner_debt()
    p_name = await get_partner_name()
    m_name = await get_kpay_label("ME")
    bal_label = (
        f"{html.escape(p_name)} owes <b>{curr_debt:,} Ks</b>"
        if curr_debt >= 0
        else f"{html.escape(m_name)} owes <b>{abs(curr_debt):,} Ks</b>"
    )
    if not entries:
        return (
            f"📜 <b>Partner Debt Ledger Log</b>\n"
            f"• Current Balance: {bal_label}\n\n"
            f"<i>No ledger entries recorded yet.</i>"
        )

    lines = [
        f"📜 <b>Partner Debt Ledger (Last {len(entries)})</b>",
        f"• Current Balance: {bal_label}\n",
    ]
    for _, ts, _actor, ev_type, ref_id, delta, _b_prev, b_after, note in entries:
        short_ts = (ts or "")[5:16] or (ts or "")
        sign_d = f"+{int(delta):,}" if int(delta) >= 0 else f"-{abs(int(delta)):,}"
        extra_parts = []
        if ref_id:
            extra_parts.append(f"<code>{html.escape(ref_id)}</code>")
        if note:
            extra_parts.append(html.escape(note))
        extra_str = f" — {' | '.join(extra_parts)}" if extra_parts else ""
        lines.append(
            f"• <code>{html.escape(short_ts)}</code> <b>{html.escape(ev_type)}</b> "
            f"<code>{sign_d}</code> → <b>{int(b_after):,} Ks</b>{extra_str}"
        )
    return "\n".join(lines)


async def cmd_partner(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_partner_ledger(update.message, is_edit=False)


async def cmd_setdebt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        cur_d = await get_current_partner_debt()
        await update.message.reply_text(
            f"⚠️ <b>Usage:</b> <code>/setdebt 900k [optional note]</code>\n"
            f"• Current Live Debt: <code>{cur_d:,} MMK</code>\n"
            f"<i>Sets exact live total debt (supports negatives like <code>-15k</code>) without touching unsettled orders.</i>",
            parse_mode="HTML",
        )
        return

    int_val = parse_debt_amount(context.args[0], allow_negative=True, allow_zero=True)
    if int_val is None:
        await update.message.reply_text(
            "❌ Enter a valid number (e.g. <code>/setdebt 900k</code>, <code>/setdebt -15k</code>, or <code>/setdebt 0</code>).",
            parse_mode="HTML",
        )
        return

    note = " ".join(context.args[1:]).strip()
    res = await set_exact_partner_debt(int_val, actor_id=update.effective_user.id, note=note)
    p_name = await get_partner_name()
    m_name = await get_kpay_label("ME")
    await update.message.reply_text(
        format_debt_change_reply("Exact Partner Debt Set", res, p_name, m_name, note=note),
        parse_mode="HTML",
    )


async def cmd_adddebt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/adddebt &lt;amount&gt; [optional note]</code>\n"
            "<i>Example:</i> <code>/adddebt 50k cash correction</code>",
            parse_mode="HTML",
        )
        return

    int_val = parse_debt_amount(context.args[0], allow_negative=False, allow_zero=False)
    if int_val is None:
        await update.message.reply_text(
            "❌ Enter a positive amount (e.g. <code>/adddebt 50k</code> or <code>/adddebt 12.5k note</code>).",
            parse_mode="HTML",
        )
        return

    note = " ".join(context.args[1:]).strip()
    res = await adjust_partner_debt(int_val, "MANUAL_ADD", actor_id=update.effective_user.id, note=note)
    p_name = await get_partner_name()
    m_name = await get_kpay_label("ME")
    await update.message.reply_text(
        format_debt_change_reply("Added to Partner Debt", res, p_name, m_name, note=note),
        parse_mode="HTML",
    )


async def cmd_subdebt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/subdebt &lt;amount&gt; [optional note]</code>\n"
            "<i>Example:</i> <code>/subdebt 200k KPay partial cash received</code>",
            parse_mode="HTML",
        )
        return

    int_val = parse_debt_amount(context.args[0], allow_negative=False, allow_zero=False)
    if int_val is None:
        await update.message.reply_text(
            "❌ Enter a positive amount (e.g. <code>/subdebt 200k</code> or <code>/subdebt 50,000 note</code>).",
            parse_mode="HTML",
        )
        return

    note = " ".join(context.args[1:]).strip()
    res = await adjust_partner_debt(-int_val, "MANUAL_SUB", actor_id=update.effective_user.id, note=note)
    p_name = await get_partner_name()
    m_name = await get_kpay_label("ME")
    await update.message.reply_text(
        format_debt_change_reply("Subtracted from Partner Debt", res, p_name, m_name, note=note),
        parse_mode="HTML",
    )


async def cmd_debtlog(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    limit = 15
    if context.args:
        try:
            limit = max(1, min(50, int(context.args[0])))
        except ValueError:
            await update.message.reply_text("⚠️ <b>Usage:</b> <code>/debtlog [limit 1-50]</code>", parse_mode="HTML")
            return
    await update.message.reply_text(await render_debt_ledger_log(limit), parse_mode="HTML")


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
            InlineKeyboardButton(_lbl("MONTH", "This Month"), callback_data="stats_view:MONTH"),
            InlineKeyboardButton(_lbl("ALL", "All-Time"), callback_data="stats_view:ALL"),
        ],
    ])


async def fetch_period_stats_data(period: str = "TODAY", month_str: str | None = None) -> dict:
    """Aggregates completed/pending order metrics from SQLite using MMT_TZ."""
    now_dt = now_mmt()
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
    elif p_key == "MONTH":
        m_prefix = (month_str or "").strip()
        if not re.match(r"^\d{4}-\d{2}$", m_prefix):
            m_prefix = now_dt.strftime("%Y-%m")
        try:
            m_dt = datetime.datetime.strptime(m_prefix, "%Y-%m")
            date_label = m_dt.strftime("%B %Y")
        except ValueError:
            m_prefix = now_dt.strftime("%Y-%m")
            date_label = now_dt.strftime("%B %Y")
        period_title = "MONTHLY SUMMARY"
        where_date = "start_time LIKE ?"
        params = (f"{m_prefix}%",)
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

    async with open_db() as db:
        cur_comp = await db.execute(
            f"""
            SELECT
                COUNT(*),
                COALESCE(SUM(CASE WHEN COALESCE(method, 'GROUP') NOT IN ('GIFTCARD', 'BLOXFRUIT', 'BF_GAMEPASS') THEN robux_amount ELSE 0 END), 0),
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
            SELECT
                UPPER(COALESCE(method, 'GROUP')),
                COUNT(*),
                COALESCE(SUM(robux_amount), 0),
                COALESCE(SUM(sale_price), 0),
                COALESCE(SUM(cost_price), 0),
                COALESCE(SUM(COALESCE(profit, sale_price - cost_price)), 0)
            FROM orders
            WHERE status = 'COMPLETED' AND {where_date}
            GROUP BY UPPER(COALESCE(method, 'GROUP'))
            """,
            params,
        )
        split_rows = await cur_split.fetchall()

        cur_src = await db.execute(
            f"""
            SELECT UPPER(COALESCE(source, 'TELEGRAM')), COUNT(*), COALESCE(SUM(sale_price), 0)
            FROM orders
            WHERE status = 'COMPLETED' AND {where_date}
            GROUP BY UPPER(COALESCE(source, 'TELEGRAM'))
            """,
            params,
        )
        source_rows = await cur_src.fetchall()

        cur_dur = await db.execute(
            f"""
            SELECT duration_seconds FROM orders
            WHERE status = 'COMPLETED' AND duration_seconds > 0 AND duration_seconds < 86400
              AND COALESCE(exclude_timer, 0) = 0 AND {where_date}
            """,
            params,
        )
        dur_vals = [int(r[0]) for r in await cur_dur.fetchall() if r[0]]
        median_mins = int(round(statistics.median(dur_vals) / 60.0)) if dur_vals else 0

    breakdown: dict[str, dict[str, int]] = {
        "PLUS": {"count": 0, "robux": 0, "revenue": 0, "cost": 0, "profit": 0},
        "GROUP": {"count": 0, "robux": 0, "revenue": 0, "cost": 0, "profit": 0},
        "GIFTCARD": {"count": 0, "robux": 0, "revenue": 0, "cost": 0, "profit": 0},
        "BLOXFRUIT": {"count": 0, "robux": 0, "revenue": 0, "cost": 0, "profit": 0},
        "BF_GAMEPASS": {"count": 0, "robux": 0, "revenue": 0, "cost": 0, "profit": 0},
    }
    source_split: dict[str, int] = {}
    for s_raw, s_cnt, _ in source_rows:
        source_split[str(s_raw or "TELEGRAM").upper()] = int(s_cnt or 0)
    for m_raw, m_cnt, m_rbx, m_rev, m_cost, m_prof in split_rows:
        m_key = str(m_raw or "GROUP").upper().strip()
        if m_key not in breakdown:
            breakdown[m_key] = {"count": 0, "robux": 0, "revenue": 0, "cost": 0, "profit": 0}
        breakdown[m_key]["count"] += int(m_cnt or 0)
        breakdown[m_key]["robux"] += int(m_rbx or 0)
        breakdown[m_key]["revenue"] += int(m_rev or 0)
        breakdown[m_key]["cost"] += int(m_cost or 0)
        breakdown[m_key]["profit"] += int(m_prof or 0)

    return {
        "period_key": p_key,
        "period_title": period_title,
        "date_label": date_label,
        "completed_count": comp_cnt or 0,
        "pending_count": pend_cnt or 0,
        "robux_sold": rbx_sold or 0,
        "gross_revenue": gross_rev or 0,
        "net_profit": net_profit or 0,
        "group_robux": breakdown["GROUP"]["robux"],
        "plus_robux": breakdown["PLUS"]["robux"],
        "plus_count": breakdown["PLUS"]["count"],
        "plus_revenue": breakdown["PLUS"]["revenue"],
        "plus_profit": breakdown["PLUS"]["profit"],
        "group_count": breakdown["GROUP"]["count"],
        "group_revenue": breakdown["GROUP"]["revenue"],
        "group_profit": breakdown["GROUP"]["profit"],
        "giftcard_count": breakdown["GIFTCARD"]["count"],
        "giftcard_robux": breakdown["GIFTCARD"]["robux"],
        "giftcard_revenue": breakdown["GIFTCARD"]["revenue"],
        "giftcard_profit": breakdown["GIFTCARD"]["profit"],
        "bf_count": breakdown["BLOXFRUIT"]["count"],
        "bf_revenue": breakdown["BLOXFRUIT"]["revenue"],
        "bf_profit": breakdown["BLOXFRUIT"]["profit"],
        "bfgp_count": breakdown["BF_GAMEPASS"]["count"],
        "bfgp_revenue": breakdown["BF_GAMEPASS"]["revenue"],
        "bfgp_profit": breakdown["BF_GAMEPASS"]["profit"],
        "source_split": source_split,
        "median_minutes": median_mins,
        "breakdown": breakdown,
        "refreshed_at": now_dt.strftime("%I:%M %p").lstrip("0"),
    }


def format_stats_breakdown_caption(stats: dict) -> str:
    """Formats a method-by-method breakdown caption (PLUS, GROUP, GIFTCARD) for summary messages."""
    title = str(stats.get("period_title") or "SUMMARY")
    date_lbl = str(stats.get("date_label") or "")
    p_cnt = int(stats.get("plus_count", 0))
    p_rbx = int(stats.get("plus_robux", 0))
    p_rev = int(stats.get("plus_revenue", 0))
    p_prf = int(stats.get("plus_profit", 0))

    g_cnt = int(stats.get("group_count", 0))
    g_rbx = int(stats.get("group_robux", 0))
    g_rev = int(stats.get("group_revenue", 0))
    g_prf = int(stats.get("group_profit", 0))

    gc_cnt = int(stats.get("giftcard_count", 0))
    gc_rev = int(stats.get("giftcard_revenue", 0))
    gc_prf = int(stats.get("giftcard_profit", 0))
    bf_cnt = int(stats.get("bf_count", 0))
    bf_rev = int(stats.get("bf_revenue", 0))
    bf_prf = int(stats.get("bf_profit", 0))
    bfgp_cnt = int(stats.get("bfgp_count", 0))
    bfgp_rev = int(stats.get("bfgp_revenue", 0))
    bfgp_prf = int(stats.get("bfgp_profit", 0))
    src_map = stats.get("source_split") or {}
    src_line = f"\n• <b>Sources:</b> TG {src_map.get('TELEGRAM', 0)} · App {src_map.get('MINIAPP', 0)} · TT {src_map.get('TIKTOK', 0)}"
    med_m = int(stats.get("median_minutes", 0) or 0)
    med_line = f" · Median <b>{med_m}m</b>" if med_m > 0 else ""

    tot_cnt = int(stats.get("completed_count", 0))
    tot_rev = int(stats.get("gross_revenue", 0))
    tot_prf = int(stats.get("net_profit", 0))
    pend_cnt = int(stats.get("pending_count", 0))

    bf_line = f"\n• 🍎 <b>BLOX FRUITS:</b> {bf_cnt} orders | Rev <code>{bf_rev:,}</code> | Profit <b>{bf_prf:,} MMK</b>" if bf_cnt > 0 else ""
    bfgp_line = f"\n• 🎮 <b>BF PASS/PERM:</b> {bfgp_cnt} orders | Rev <code>{bfgp_rev:,}</code> | Profit <b>{bfgp_prf:,} MMK</b>" if bfgp_cnt > 0 else ""
    return (
        f"📊 <b>{html.escape(title)}</b> ({html.escape(date_lbl)})\n\n"
        f"• 🟣 <b>PLUS:</b> {p_cnt} orders ({p_rbx:,} R$) | Rev <code>{p_rev:,}</code> | Profit <b>{p_prf:,} MMK</b>\n"
        f"• 🟠 <b>GROUP:</b> {g_cnt} orders ({g_rbx:,} R$) | Rev <code>{g_rev:,}</code> | Profit <b>{g_prf:,} MMK</b>\n"
        f"• 🎁 <b>GIFTCARD:</b> {gc_cnt} orders | Rev <code>{gc_rev:,}</code> | Profit <b>{gc_prf:,} MMK</b>{bf_line}{bfgp_line}{src_line}\n\n"
        f"<b>Total Completed:</b> {tot_cnt} (Pending: {pend_cnt}){med_line} | "
        f"Rev <code>{tot_rev:,} MMK</code> | Profit <b>{tot_prf:,} MMK</b>"
    )

async def build_command_directory_text() -> str:
    """Clean categorized reference of all active bot commands."""
    shop_name = await get_shop_name()
    return (
        f"📖 <b>{html.escape(shop_name)} Bot Command Directory</b>\n\n"
        "<b>1. Reports, Health &amp; Lookup:</b>\n"
        "• <code>/today</code> (or <code>.today</code>) — Visual performance dashboard\n"
        "• <code>/monthly [YYYY-MM]</code> (or <code>/summary</code>) — Monthly breakdown by method\n"
        "• <code>/ping</code> (or <code>.ping</code>) — Latency, Roblox API, uptime &amp; RAM status\n"
        "• <code>/user &lt;username&gt;</code> (or <code>.user</code>) — Roblox player profile card\n"
        "• <code>/cust &lt;user|id|roblox&gt;</code> (or <code>.cust</code>) — Customer purchase profile\n"
        "• <code>/orders</code> | <code>/pending</code> | <code>/holds</code> | <code>/preorders</code> — Browse &amp; filter orders\n"
        "• <code>/check #REF</code> — Inspect full order &amp; KPay receipt details\n\n"
        "<b>2. Logging Orders (Telegram DM <code>.cmd</code> or Bot Chat <code>/cmd</code>):</b>\n"
        "• <code>.p200</code> / <code>.g500</code> / <code>/calc 500</code> — Instant price calculator\n"
        "• <code>.p 100 user [paid] [cost] [me|fr] [nt]</code> — Pending Plus order (add <code>nt</code> to exclude timer)\n"
        "• <code>.g 100 user [paid] [cost] [me|fr] [nt]</code> — Pending Group order\n"
        "• <code>.gc [qty] [paid] [cost] [me|fr] [nt]</code> / <code>.gcs</code> — $10 Gift Card order / silent sale\n"
        "• <code>.giftcard [sale] [cost] [me|fr] [$tier]</code> — Reply to KPay slip in DM to log Gift Card &amp; KPay receipt\n"
        "• <code>/gcorder</code> | <code>/gcsale</code> — Gift Card commands in Order group\n"
        "• <code>/giftcard @user [sale] [cost]</code> — Create pending $10 Gift Card order\n"
        "• <code>/done &lt;#ORD-ID&gt; &lt;code&gt;</code> — Complete Gift Card (code required) &amp; send voucher receipt\n"
        "• <code>/giftlog &lt;YYYY-MM-DD&gt; &lt;customer&gt; [sale] [cost] [me|fr] [settled|unsettled]</code> — Back-log past Gift Card sale\n"
        "• <code>.p u1:200 u2:300</code> — Multi-account order\n"
        "• <code>.ps 100 user</code> / <code>.gs 100 user</code> — Silent completed sale\n"
        "• <code>/ttorder</code> | <code>/ttsale</code> | <code>/ttgporder</code> | <code>/ttgpsale</code> — Unified TikTok orders\n"
        "• <code>/batchsale [plus|gp] [tt]</code> — Multi-line bulk sale logger\n"
        "• <code>/preorder @tg 500 user</code> — Log Group pre-order\n\n"
        "<b>3. Order Status, Edits &amp; Refunds:</b>\n"
        "• <code>.done [#REF] [amount]</code> / <code>/doneall</code> — Complete order (full or partial R$)\n"
        "• <code>.refund [#REF] [refund_mmk]</code> — Close partial order &amp; refund remainder\n"
        "• <code>.edit #REF &lt;user|rbx|sale|cost|kpay&gt; &lt;val&gt;</code> — Edit active order\n"
        '• <code>.hold [#REF] [note]</code> | <code>.notime [#REF]</code> — Hold or pause timer without hold\n'
        "• <code>.receipt [#REF]</code> — Send/preview receipt card\n"
        "• <code>.undo [#REF] [amt|hold|reset]</code> | <code>.delete #REF</code> — Revert or delete order\n\n"
        "<b>4. Partner Debt &amp; 3-Group Routing:</b>\n"
        "• <code>/partner</code> (or <code>/debt</code>) — Partner debt ledger &amp; settle controls\n"
        "• <code>/ownstock</code> (or <code>.ownstock</code>) — Toggle Own Stock mode\n"
        "• <code>/setordergroup</code> — Run inside Order group to lock orders &amp; route placed-order cards there\n"
        "• <code>/setkpaygp</code> — Run inside private KPay group to bind/toggle KPay receipt logs\n"
        "• <code>/setnotigroup</code> — Run inside Noti group to bind/toggle merged Errors + Orders Done alerts\n"
        "• <code>.kpay</code> — Switch active KPay collector (Partner / Admin)\n"
        "• <code>/setdebt 900k</code> | <code>/adddebt 50k</code> | <code>/subdebt 200k</code> | <code>/debtlog</code> — Running partner balance &amp; ledger\n\n"
        "<b>5. Rates, Admins, Settings &amp; Tools:</b>\n"
        "• <code>/settings</code> — Admin Control Center (toggles, rates, names, templates)\n"
        "• <code>/admins</code> | <code>/addadmin &lt;id&gt; [label]</code> | <code>/removeadmin &lt;id&gt;</code> — Live admin manager\n"
        "• <code>/pause [#REF]</code> | <code>/resume [#REF]</code> — Pause/resume order fulfillment timer\n"
        "• <code>/addkpay [#REF]</code> (or <code>.addkpay</code>) — Attach 2nd KPay receipt to an order\n"
        "• <code>/search &lt;query&gt;</code> — Search orders by ref, Roblox user, or customer\n"
        "• <code>/togglefwd</code> — Toggle bot-DM forward-to-log capture on/off\n"
        "• <code>/bshop</code> (or <code>.bshop</code>) | <code>/bshopsend #REF [amount]</code> — BShop Plus online check &amp; auto-send\n"
        "• <code>/scan</code> (or <code>.scan</code>) — Reply to a KPay screenshot to OCR &amp; check duplicate Txn ID\n"
        "• <code>/enhance</code> (or <code>.enhance</code>) — Reply to a blurry photo to upscale &amp; sharpen + unlock QR\n"
        "• <code>/setvouchpost</code> | <code>/setvouchcount 400</code> — Link review thread &amp; set count\n"
        "• <code>/setkpayphone &lt;friend|me&gt; &lt;phone&gt;</code> | <code>/setkpayqr &lt;friend|me&gt;</code> — Mini App KPay phone &amp; QR\n"
        "• <code>/setstock &lt;plus|gp|gc500|gc1000&gt; &lt;on|off|preorder|unlimited|NUMBER&gt;</code> | <code>/setbfmarkup &lt;mmk&gt;</code> | <code>/setminiapp &lt;url|off&gt;</code>\n"
        "• <code>/autobackup [on|off|hours N|keep N|now]</code> — Automated WAL-safe DB backups\n"
        "• <code>/setrate 59 58 57 [cost]</code> | <code>/setplus 49</code> | <code>/setgp 46 36</code> | <code>/setgc 58000 50000</code>\n"
        "• <code>/post</code> | <code>/buttons</code> | <code>/emoji</code> | <code>/export</code> | <code>/backup</code>"
    )

async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await cmd_today(update, context)

async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    stats_data = await fetch_period_stats_data("TODAY")
    shop_name = await get_shop_name()
    try:
        card_buf = await generate_stats_card_image(stats_data, shop_name=shop_name)
    except Exception as e_st:
        await notify_ops_error(context.bot, "RECEIPT_GEN", "Stats card render failed (/today)", str(e_st))
        await update.message.reply_text(f"❌ Failed to render stats card: <code>{html.escape(str(e_st))}</code>", parse_mode="HTML")
        return
    markup = build_stats_keyboard("TODAY")
    await update.message.reply_photo(
        photo=card_buf,
        caption=format_stats_breakdown_caption(stats_data),
        parse_mode="HTML",
        reply_markup=markup,
    )


async def cmd_monthly(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Displays the monthly sales summary card and PLUS/GROUP/GIFTCARD breakdown."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    month_arg = None
    if args:
        cand = args[0].strip()
        if not re.match(r"^\d{4}-\d{2}$", cand):
            await update.message.reply_text(
                "⚠️ <b>Usage:</b> <code>/monthly [YYYY-MM]</code>\n<i>Example:</i> <code>/monthly 2026-12</code>",
                parse_mode="HTML",
            )
            return
        month_arg = cand

    stats_data = await fetch_period_stats_data("MONTH", month_str=month_arg)
    shop_name = await get_shop_name()
    try:
        card_buf = await generate_stats_card_image(stats_data, shop_name=shop_name)
    except Exception as e_st:
        await notify_ops_error(context.bot, "RECEIPT_GEN", "Monthly stats card render failed (/monthly)", str(e_st))
        await update.message.reply_text(f"❌ Failed to render monthly stats card: <code>{html.escape(str(e_st))}</code>", parse_mode="HTML")
        return
    markup = build_stats_keyboard("MONTH")
    await update.message.reply_photo(
        photo=card_buf,
        caption=format_stats_breakdown_caption(stats_data),
        parse_mode="HTML",
        reply_markup=markup,
    )


async def cmd_export(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    args = context.args or []
    where_extra = ""
    params: tuple = ()
    period_label = "All Completed"
    if args:
        arg0 = args[0].strip()
        if arg0.lower() == "today":
            day_str = today_mmt_str()
            where_extra = " AND start_time LIKE ?"
            params = (f"{day_str}%",)
            period_label = f"Today ({day_str})"
        elif re.match(r"^\d{4}-\d{2}$", arg0) or re.match(r"^\d{4}-\d{2}-\d{2}$", arg0):
            where_extra = " AND start_time LIKE ?"
            params = (f"{arg0}%",)
            period_label = arg0

    await ensure_promo_columns()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(f'''
            SELECT ref_id, COALESCE(source, 'TELEGRAM'), COALESCE(method, 'GROUP'), customer, roblox_user, robux_amount, sale_price, cost_price, COALESCE(profit, sale_price - cost_price), COALESCE(paid_to, 'ME'), COALESCE(settled, 1), duration_seconds, start_time, COALESCE(promo_tag, ''), COALESCE(bonus_robux, 0)
            FROM orders WHERE status = 'COMPLETED'{where_extra} ORDER BY start_time ASC
        ''', params)
        rows = await cursor.fetchall()

    if not rows:
        await update.message.reply_text("✨ No completed records found.", parse_mode="HTML")
        return

    method_totals = {
        "PLUS": {"count": 0, "rev": 0, "profit": 0},
        "GROUP": {"count": 0, "rev": 0, "profit": 0},
        "GIFTCARD": {"count": 0, "rev": 0, "profit": 0},
        "BLOXFRUIT": {"count": 0, "rev": 0, "profit": 0},
        "BF_GAMEPASS": {"count": 0, "rev": 0, "profit": 0},
    }
    tsv_lines = ["Ref\tSource\tMethod\tCustomer\tRoblox\tRobux\tSale_MMK\tCost_MMK\tProfit_MMK\tCollected_By\tSettled\tSeconds\tDate\tPromo_Tag\tBonus_Robux"]
    for r in rows:
        st_raw = r[12] or ""
        date_str = st_raw.split("T")[0] if "T" in st_raw else st_raw[:10]
        sec_val = r[11] if r[11] is not None else ""
        m_up = str(r[2] or "GROUP").upper().strip()
        if m_up not in method_totals:
            method_totals[m_up] = {"count": 0, "rev": 0, "profit": 0}
        method_totals[m_up]["count"] += 1
        method_totals[m_up]["rev"] += int(r[6] or 0)
        method_totals[m_up]["profit"] += int(r[8] or 0)
        tsv_lines.append(
            f"{r[0]}\t{r[1]}\t{m_up}\t{r[3]}\t{r[4]}\t{r[5]}\t{r[6]}\t{r[7]}\t{r[8]}\t{r[9]}\t{r[10]}\t{sec_val}\t{date_str}\t{r[13]}\t{int(r[14] or 0)}"
        )

    tsv_data = "\n".join(tsv_lines) + "\n"
    file_bytes = io.BytesIO(tsv_data.encode("utf-8"))
    file_bytes.name = f"sales_export_{datetime.date.today().strftime('%Y%m%d')}.tsv"

    p_m = method_totals["PLUS"]
    g_m = method_totals["GROUP"]
    gc_m = method_totals["GIFTCARD"]
    bf_m = method_totals["BLOXFRUIT"]
    bfgp_m = method_totals["BF_GAMEPASS"]
    tot_rev = sum(v["rev"] for v in method_totals.values())
    tot_prf = sum(v["profit"] for v in method_totals.values())
    bf_line = f"• BLOXFRUIT: {bf_m['count']} | Rev <code>{bf_m['rev']:,}</code> | Profit <b>{bf_m['profit']:,}</b>\n" if bf_m['count'] else ""
    bfgp_line = f"• BF_GAMEPASS: {bfgp_m['count']} | Rev <code>{bfgp_m['rev']:,}</code> | Profit <b>{bfgp_m['profit']:,}</b>\n" if bfgp_m['count'] else ""
    caption = (
        f"📋 <b>Sales Export (.tsv)</b> ({html.escape(period_label)})\n"
        f"• PLUS: {p_m['count']} | Rev <code>{p_m['rev']:,}</code> | Profit <b>{p_m['profit']:,}</b>\n"
        f"• GROUP: {g_m['count']} | Rev <code>{g_m['rev']:,}</code> | Profit <b>{g_m['profit']:,}</b>\n"
        f"• GIFTCARD: {gc_m['count']} | Rev <code>{gc_m['rev']:,}</code> | Profit <b>{gc_m['profit']:,}</b>\n"
        f"{bf_line}{bfgp_line}"
        f"<b>Total ({len(rows)}):</b> Rev <code>{tot_rev:,} MMK</code> | Profit <b>{tot_prf:,} MMK</b>"
    )

    await update.message.reply_document(
        document=file_bytes,
        caption=caption,
        parse_mode="HTML"
    )

async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    if not os.path.exists(DB_PATH):
        await update.message.reply_text("❌ Database file not found.")
        return

    try:
        backup_path, size_bytes = await create_online_db_backup()
        bdir = os.path.dirname(backup_path)
        keep_n = max(1, int(await get_config("auto_backup_keep_count", "14") or 14))
        prune_old_backups(bdir, keep_count=keep_n)
        ts_lbl = now_mmt().strftime("%Y-%m-%d %H:%M:%S MMT")
        with open(backup_path, "rb") as f:
            await update.message.reply_document(
                document=f,
                filename=os.path.basename(backup_path),
                caption=f"🗄️ <b>AShop Database Backed Up</b>\n🕒 Time: <code>{ts_lbl}</code>\n📦 Size: <code>{size_bytes / 1024:.1f} KB</code>",
                parse_mode="HTML",
            )
    except Exception as exc:
        await update.message.reply_text(f"❌ Backup failed: <code>{html.escape(str(exc))}</code>", parse_mode="HTML")

# ==========================================
# OPS HEALTH CHECK (/ping), NOTI GROUP & KPAY GROUP
# ==========================================
def _get_process_ram_mb() -> str:
    """Returns process RSS memory in MB using OS-native interfaces (zero extra deps)."""
    try:
        if sys.platform.startswith("linux") and os.path.exists("/proc/self/status"):
            with open("/proc/self/status", "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        kb = int(line.split()[1])
                        return f"{kb / 1024:.1f} MB"
        if sys.platform == "win32":
            class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]
            counters = _PROCESS_MEMORY_COUNTERS()
            counters.cb = ctypes.sizeof(counters)
            h_proc = ctypes.windll.kernel32.GetCurrentProcess()
            if ctypes.windll.psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(counters), counters.cb):
                return f"{counters.WorkingSetSize / (1024 * 1024):.1f} MB"
        else:
            import resource
            rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            mb = rss / (1024 * 1024) if sys.platform == "darwin" else rss / 1024
            return f"{mb:.1f} MB"
    except Exception:
        pass
    return "N/A"


def _format_uptime(seconds: float) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hrs, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hrs or days:
        parts.append(f"{hrs}h")
    if mins or hrs or days:
        parts.append(f"{mins}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


async def build_ping_report(bot) -> str:
    """Measures Telegram API RTT, Roblox API reachability/latency, uptime, and RAM/DB health."""
    t_tg0 = time.perf_counter()
    try:
        await bot.get_me()
        tg_ms = int(round((time.perf_counter() - t_tg0) * 1000))
        tg_status = f"🟢 <code>{tg_ms} ms</code>"
    except Exception as e:
        tg_status = f"🔴 Error ({html.escape(str(e)[:40])})"

    t_rb0 = time.perf_counter()
    try:
        rb_code, _ = await roblox_http_request("GET", "https://users.roblox.com/v1/users/1", timeout=6)
        rb_ms = int(round((time.perf_counter() - t_rb0) * 1000))
        if rb_code == 200:
            rb_status = f"🟢 <code>{rb_ms} ms</code>"
        else:
            rb_status = f"🟡 HTTP {rb_code} (<code>{rb_ms} ms</code>)"
    except Exception as e:
        rb_status = f"🔴 Unreachable (<code>{html.escape(type(e).__name__)}</code>)"

    uptime_str = _format_uptime(time.monotonic() - BOT_START_TIME)
    ram_str = _get_process_ram_mb()
    db_size_str = f"{os.path.getsize(DB_PATH) / 1024:.1f} KB" if os.path.exists(DB_PATH) else "N/A"
    av_cached = get_avatar_cache_size()

    noti_id = await get_noti_group_id()
    noti_on = await is_feature_enabled("toggle_noti_alerts", "1")
    kpay_id = await get_kpay_group_id()
    kpay_on = await is_feature_enabled("toggle_kpay_group", "0")

    noti_str = f"🟢 <code>{noti_id}</code>" if (noti_on and noti_id) else ("🔴 OFF" if noti_id else "⚪ Unset")
    kpay_str = f"🟢 <code>{kpay_id}</code>" if (kpay_on and kpay_id) else ("🔴 OFF (Partner DM)" if kpay_id else "⚪ Partner DM")

    shop_name = await get_shop_name()
    return (
        f"🏓 <b>{html.escape(shop_name)} Bot Health</b>\n\n"
        f"• <b>Telegram API:</b> {tg_status}\n"
        f"• <b>Roblox API:</b> {rb_status}\n"
        f"• <b>Uptime:</b> <code>{uptime_str}</code>\n"
        f"• <b>RAM (RSS):</b> <code>{ram_str}</code> | <b>DB:</b> <code>{db_size_str}</code> | <b>Avatars:</b> <code>{av_cached}</code>\n"
        f"• <b>Noti Group:</b> {noti_str}\n"
        f"• <b>KPay Group:</b> {kpay_str}"
    )


async def cmd_ping(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return
    report = await build_ping_report(context.bot)
    await update.message.reply_text(report, parse_mode="HTML")


async def cmd_setnotigroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Run inside the Ops Noti group to bind/toggle it, or pass <group_id|on|off> from private chat."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    chat = update.effective_chat
    args = context.args or []
    curr_id = await get_noti_group_id()
    curr_on = await is_feature_enabled("toggle_noti_alerts", "1")

    if chat.type in ("group", "supergroup") and not args:
        if curr_id == chat.id and curr_on:
            await set_config("toggle_noti_alerts", "0")
            await update.message.reply_text("🔴 <b>Ops Notification Group alerts turned OFF</b> for this group.", parse_mode="HTML")
        else:
            await set_config("noti_group_id", str(chat.id))
            await set_config("toggle_noti_alerts", "1")
            await update.message.reply_text(
                f"🟢 <b>Ops Notification Group bound &amp; ON!</b>\n• Group ID: <code>{chat.id}</code>",
                parse_mode="HTML"
            )
        return

    if args:
        tok = args[0].strip().lower()
        if tok in ("off", "0", "disable"):
            await set_config("toggle_noti_alerts", "0")
            await update.message.reply_text("🔴 <b>Ops Notification Alerts turned OFF.</b>", parse_mode="HTML")
            return
        if tok in ("on", "1", "enable"):
            await set_config("toggle_noti_alerts", "1")
            await update.message.reply_text(f"🟢 <b>Ops Notification Alerts turned ON</b> (Group: <code>{curr_id or 'Admin DM'}</code>).", parse_mode="HTML")
            return
        norm_id = normalize_channel_id(args[0])
        await set_config("noti_group_id", str(norm_id))
        await set_config("toggle_noti_alerts", "1")
        await update.message.reply_text(f"🟢 <b>Ops Notification Group set to:</b> <code>{norm_id}</code>", parse_mode="HTML")
        return

    await update.message.reply_text(
        "🔔 <b>Ops Notification Group Status</b>\n"
        f"• Group ID: <code>{curr_id or 'Not set (falls back to Admin DM)'}</code>\n"
        f"• Alerts: {'🟢 ON' if curr_on else '🔴 OFF'}\n\n"
        "<i>Run <code>/setnotigroup</code> inside your notification group to bind/toggle, or use <code>/setnotigroup &lt;id|on|off&gt;</code>.</i>",
        parse_mode="HTML"
    )


async def cmd_setkpaygp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Run inside the private KPay group to bind/toggle KPay receipt logging, or pass <id|on|off>."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    chat = update.effective_chat
    args = context.args or []
    curr_id = await get_kpay_group_id()
    curr_on = await is_feature_enabled("toggle_kpay_group", "0")

    if chat.type in ("group", "supergroup") and not args:
        if curr_id == chat.id and curr_on:
            await set_config("toggle_kpay_group", "0")
            await update.message.reply_text(
                "🔴 <b>KPay Receipt Group toggled OFF.</b>\nFriend-KPay receipts will go to Partner DM instead.",
                parse_mode="HTML"
            )
        else:
            await set_config("kpay_group_id", str(chat.id))
            await set_config("toggle_kpay_group", "1")
            await update.message.reply_text(
                f"🟢 <b>KPay Receipt Group bound &amp; ON!</b>\n"
                f"• Group ID: <code>{chat.id}</code>\n"
                "All orders using Partner's KPay will log receipts &amp; debt tracking here.",
                parse_mode="HTML"
            )
        return

    if args:
        tok = args[0].strip().lower()
        if tok in ("off", "0", "disable"):
            await set_config("toggle_kpay_group", "0")
            await update.message.reply_text("🔴 <b>KPay Receipt Group turned OFF</b> (using Partner DM).", parse_mode="HTML")
            return
        if tok in ("on", "1", "enable"):
            if not curr_id:
                await update.message.reply_text("⚠️ No KPay group ID set yet. Run <code>/setkpaygp</code> inside your KPay group first.", parse_mode="HTML")
                return
            await set_config("toggle_kpay_group", "1")
            await update.message.reply_text(f"🟢 <b>KPay Receipt Group turned ON</b> (<code>{curr_id}</code>).", parse_mode="HTML")
            return
        norm_id = normalize_channel_id(args[0])
        await set_config("kpay_group_id", str(norm_id))
        await set_config("toggle_kpay_group", "1")
        await update.message.reply_text(f"🟢 <b>KPay Receipt Group set &amp; ON:</b> <code>{norm_id}</code>", parse_mode="HTML")
        return

    await update.message.reply_text(
        "💳 <b>KPay Receipt Group Status</b>\n"
        f"• Group ID: <code>{curr_id or 'Not set'}</code>\n"
        f"• Routing: {'🟢 Private KPay Group' if (curr_on and curr_id) else '🔴 Partner DM'}\n\n"
        "<i>Run <code>/setkpaygp</code> inside your private KPay group to bind/toggle, or use <code>/setkpaygp &lt;id|on|off&gt;</code>.</i>",
        parse_mode="HTML"
    )


async def cmd_setordergroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Run inside the dedicated Order group to bind/toggle Order Group lock, or pass <id|on|off>."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    chat = update.effective_chat
    args = context.args or []
    curr_id = await get_order_group_id()
    curr_title = (await get_config("order_group_title", "")).strip()
    curr_on = await is_feature_enabled("toggle_order_group", "0")

    if chat.type in ("group", "supergroup") and not args:
        if curr_id == chat.id and curr_on:
            await set_config("toggle_order_group", "0")
            await update.message.reply_text(
                "🔴 <b>Order Group lock turned OFF.</b>\n"
                "Orders can now be placed in Bot DM or groups again.",
                parse_mode="HTML"
            )
        else:
            title_val = (chat.title or "").strip()
            await set_config("order_group_id", str(chat.id))
            if title_val:
                await set_config("order_group_title", title_val)
            await set_config("toggle_order_group", "1")
            title_line = f"• Group: <b>{html.escape(title_val)}</b>\n" if title_val else ""
            await update.message.reply_text(
                "🟢 <b>Order Group bound &amp; ON!</b>\n"
                f"{title_line}"
                f"• Group ID: <code>{chat.id}</code>\n\n"
                "📦 All slash-command order placements are now locked to this group (Bot DM orders will redirect here), "
                "and Business DM placed-order cards will be sent here.",
                parse_mode="HTML"
            )
        return

    if args:
        tok = args[0].strip().lower()
        if tok in ("off", "0", "disable"):
            await set_config("toggle_order_group", "0")
            await update.message.reply_text("🔴 <b>Order Group lock turned OFF.</b>", parse_mode="HTML")
            return
        if tok in ("on", "1", "enable"):
            if not curr_id:
                await update.message.reply_text(
                    "⚠️ No Order Group ID set yet. Run <code>/setordergroup</code> inside your Order Group first.",
                    parse_mode="HTML"
                )
                return
            await set_config("toggle_order_group", "1")
            disp = f"<b>{html.escape(curr_title)}</b> (<code>{curr_id}</code>)" if curr_title else f"<code>{curr_id}</code>"
            await update.message.reply_text(f"🟢 <b>Order Group lock turned ON</b> ({disp}).", parse_mode="HTML")
            return
        norm_id = normalize_channel_id(args[0])
        await set_config("order_group_id", str(norm_id))
        await set_config("toggle_order_group", "1")
        await update.message.reply_text(f"🟢 <b>Order Group set &amp; ON:</b> <code>{norm_id}</code>", parse_mode="HTML")
        return

    disp_title = f" ({html.escape(curr_title)})" if curr_title else ""
    await update.message.reply_text(
        "📦 <b>Order Group Status</b>\n"
        f"• Group ID: <code>{curr_id or 'Not set'}</code>{disp_title}\n"
        f"• Lock &amp; Routing: {'🟢 ON (Orders locked to group)' if (curr_on and curr_id) else '🔴 OFF'}\n\n"
        "<i>Run <code>/setordergroup</code> inside your Order Group to bind/toggle, or use <code>/setordergroup &lt;id|on|off&gt;</code>.</i>",
        parse_mode="HTML"
    )


async def cmd_scan(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply /scan to any KPay screenshot in Ops Group or bot DM to extract amount, Txn ID & duplicate check."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    replied_pid = _get_replied_photo_id(update.message)
    if not replied_pid:
        await update.message.reply_text(
            "⚠️ Reply <code>/scan</code> directly to a KPay receipt photo.",
            parse_mode="HTML"
        )
        return

    ocr_res, dup_err = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label="/scan")
    if ocr_res is None:
        await update.message.reply_text("❌ OCR error downloading or scanning receipt.", parse_mode="HTML")
        return

    amt = ocr_res.get("amount_mmk") or 0
    txn_val = ocr_res.get("txn_id")
    est_plus = await estimate_robux_from_mmk(amt, "PLUS") if amt > 0 else 0
    est_gp = await estimate_robux_from_mmk(amt, "GROUP") if amt > 0 else 0

    dup_status = "✅ Unused"
    if dup_err and txn_val:
        is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_val)
        if is_dup:
            dup_status = f"🚨 DUPLICATE ({dup_ref} - @{html.escape(dup_cust or 'Unknown')})"

    est_line = f"• Est. Robux: <b>~{est_plus:,} R$</b> (Plus) | <b>~{est_gp:,} R$</b> (Group)" if amt > 0 else ""
    summary_body = format_kpay_scan_summary_html(ocr_res, dup_status=dup_status, est_line=est_line)
    scan_qr_key = ocr_res.get("qr_cache_key") or ""
    scan_kb = (
        InlineKeyboardMarkup([[InlineKeyboardButton("🔍 Clean QR", callback_data=f"kpay_clean_qr:{scan_qr_key}")]])
        if scan_qr_key
        else None
    )
    await update.message.reply_text(
        f"🔍 <b>KPay OCR + QR Scan</b>\n{summary_body}",
        parse_mode="HTML",
        reply_markup=scan_kb,
    )


async def run_enhance_receipt_action(bot, source_msg, dest_chat_id: int) -> None:
    """Shared handler to upscale, denoise, contrast-enhance, and scan any replied receipt photo."""
    file_id = _get_replied_photo_id(source_msg)
    if not file_id:
        await bot.send_message(
            chat_id=dest_chat_id,
            text="⚠️ Reply <code>/enhance</code> (or <code>.enhance</code>) directly to a receipt photo.",
            parse_mode="HTML",
        )
        return

    try:
        tg_file = await bot.get_file(file_id)
        raw_bytes = bytes(await tg_file.download_as_bytearray())
        enh = await enhance_kpay_receipt_photo_async(raw_bytes)
    except Exception as exc:
        await bot.send_message(
            chat_id=dest_chat_id,
            text=f"❌ Failed to enhance photo: <code>{html.escape(str(exc))}</code>",
            parse_mode="HTML",
        )
        return

    if not enh.get("ok") or not enh.get("enhanced_bytes"):
        await bot.send_message(
            chat_id=dest_chat_id,
            text=f"❌ Image enhancement error: <code>{html.escape(str(enh.get('error') or 'Unknown'))}</code>",
            parse_mode="HTML",
        )
        return

    enh_bytes = enh["enhanced_bytes"]
    clean_qr_bytes = enh.get("clean_qr_bytes")
    ew = int(enh.get("width") or 0)
    eh = int(enh.get("height") or 0)

    ocr_res = await scan_kpay_receipt_bytes_async(enh_bytes)
    txn_val = ocr_res.get("txn_id")
    dup_status = "✅ Unused"
    if txn_val:
        is_dup, dup_ref, dup_cust = await check_duplicate_txn_id(txn_val)
        if is_dup:
            dup_status = f"🚨 DUPLICATE ({dup_ref} - @{html.escape(dup_cust or 'Unknown')})"
    summary_body = format_kpay_scan_summary_html(ocr_res, dup_status=dup_status)

    qr_note = (
        "\n✅ <i>QR decoded from enhanced photo (Slide 2)</i>"
        if clean_qr_bytes
        else "\n📷 <i>No QR auto-decoded — point KBZPay camera directly at the sharper QR above</i>"
    )
    caption = f"✨ <b>Enhanced Receipt</b> (<code>{ew}×{eh}</code>)\n{summary_body}{qr_note}"
    reply_kw = {}
    if source_msg.chat and int(source_msg.chat.id) == int(dest_chat_id):
        rep_mid = getattr(getattr(source_msg, "reply_to_message", None), "message_id", None) or source_msg.message_id
        if rep_mid:
            reply_kw["reply_to_message_id"] = rep_mid

    if clean_qr_bytes:
        media = [
            InputMediaPhoto(media=io.BytesIO(enh_bytes), caption=caption[:1020], parse_mode="HTML"),
            InputMediaPhoto(media=io.BytesIO(clean_qr_bytes)),
        ]
        await bot.send_media_group(chat_id=dest_chat_id, media=media, **reply_kw)
    else:
        await bot.send_photo(
            chat_id=dest_chat_id,
            photo=io.BytesIO(enh_bytes),
            caption=caption[:1020],
            parse_mode="HTML",
            **reply_kw,
        )


async def cmd_enhance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply /enhance to any blurry receipt photo (works for Admin & Partner in groups or DM)."""
    if not await is_friend_or_admin(update.effective_user.id, update.effective_chat.id):
        return
    await run_enhance_receipt_action(context.bot, update.message, update.effective_chat.id)


async def cmd_togglefwd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Toggles DM-only forward-to-log capture ON/OFF (groups are always disabled)."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    curr = await get_config('toggle_forward_to_log', '1')
    new_val = '0' if curr == '1' else '1'
    await set_config('toggle_forward_to_log', new_val)
    state_lbl = "🟢 ON (Bot DM only)" if new_val == '1' else "🔴 OFF"
    await update.message.reply_text(
        f"📥 <b>DM Forward-to-Log:</b> {state_lbl}\n"
        "<i>(Group forwards are always ignored.)</i>",
        parse_mode="HTML"
    )


# ==========================================
# DYNAMIC ADMIN MANAGEMENT COMMANDS (/admins, /addadmin, /removeadmin)
# ==========================================
async def render_admins_panel(target, is_edit: bool = False):
    db_rows = await list_db_admins()
    revoked = get_revoked_admin_ids()
    lines = ["🛡️ <b>Admin Access Control</b>\n", "<b>Primary Owner (locked):</b>"]
    if ADMIN_USER_ID:
        lines.append(f"• 👑 <code>{ADMIN_USER_ID}</code>")

    sec_env = sorted(uid for uid in ADMIN_USER_IDS if uid != ADMIN_USER_ID)
    buttons = []
    if sec_env:
        lines.append("\n<b>Secondary .env Admins (revocable):</b>")
        for uid in sec_env:
            is_rev = uid in revoked
            st_icon = "🚫" if is_rev else "🟢"
            lines.append(f"• {st_icon} <code>{uid}</code>{' (revoked)' if is_rev else ''}")
            buttons.append([
                InlineKeyboardButton(
                    f"♻️ Restore {uid}" if is_rev else f"🚫 Revoke {uid}",
                    callback_data=f"adm_env_res:{uid}" if is_rev else f"adm_env_rev:{uid}",
                )
            ])

    lines.append("\n<b>Dynamic Admins (SQLite):</b>")
    if not db_rows:
        lines.append("<i>None added yet. Use <code>/addadmin &lt;user_id&gt; [label]</code>.</i>")
    else:
        for uid, lbl, enabled, _, _ in db_rows:
            st_icon = "🟢" if int(enabled or 0) == 1 else "🔴"
            lbl_str = f" ({html.escape(lbl)})" if lbl else ""
            lines.append(f"• {st_icon} <code>{uid}</code>{lbl_str}")
            short_lbl = lbl[:14] if lbl else str(uid)
            buttons.append([
                InlineKeyboardButton(f"{st_icon} {short_lbl}", callback_data=f"adm_tgl:{uid}"),
                InlineKeyboardButton("🗑️ Remove", callback_data=f"adm_del:{uid}"),
            ])

    buttons.append([
        InlineKeyboardButton("🔄 Refresh", callback_data="adm_refresh"),
        InlineKeyboardButton("⬅️ Back to Admin", callback_data="adm_settings_open"),
    ])
    text_out = "\n".join(lines)
    markup = InlineKeyboardMarkup(buttons)
    if is_edit:
        await target.edit_message_text(text_out, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text_out, parse_mode="HTML", reply_markup=markup)


async def cmd_admins(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_admins_panel(update.message, is_edit=False)


async def cmd_addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    args = context.args or []
    target_uid = None
    label = ""

    if args and args[0].lstrip("-").isdigit():
        target_uid = int(args[0])
        label = " ".join(args[1:]).strip()
    elif update.message.reply_to_message and update.message.reply_to_message.from_user:
        rep_u = update.message.reply_to_message.from_user
        target_uid = rep_u.id
        label = " ".join(args).strip() or rep_u.username or (rep_u.first_name or "")

    if not target_uid or target_uid <= 0:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/addadmin &lt;tg_user_id&gt; [label]</code>\n"
            "<i>Or reply <code>/addadmin [label]</code> to a user's message.</i>",
            parse_mode="HTML"
        )
        return

    _, res_msg = await add_db_admin(target_uid, label=label, added_by=update.effective_user.id)
    await update.message.reply_text(res_msg, parse_mode="HTML")


async def cmd_removeadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    args = context.args or []
    target_uid = None
    if args and args[0].isdigit():
        target_uid = int(args[0])
    elif update.message.reply_to_message and update.message.reply_to_message.from_user:
        target_uid = update.message.reply_to_message.from_user.id

    if not target_uid:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/removeadmin &lt;tg_user_id&gt;</code>",
            parse_mode="HTML"
        )
        return

    _, res_msg = await remove_db_admin(target_uid)
    await update.message.reply_text(res_msg, parse_mode="HTML")


# ==========================================
# BUTTON-DRIVEN ADMIN SETTINGS CONTROL CENTER
# ==========================================
async def render_admin_settings(target, is_edit=False):
    shop_name = await get_shop_name()
    t_maint = "🟢" if await get_config('toggle_maintenance', '0') == '1' else "🔴"
    t_tiered = "🟢" if await get_config('toggle_plus_tiered', '1') == '1' else "🔴"
    t_gc = "🟢" if await get_config('toggle_gc_available', '1') == '1' else "🔴"
    t_gc500 = "🟢" if await get_config('toggle_gc_500_available', '1') == '1' else "🔴"
    t_ledger = "🟢" if await get_config('toggle_partner_ledger', '1') == '1' else "🔴"
    t_own_stock = "🟢" if await get_config('toggle_own_stock', '0') == '1' else "🔴"
    t_noti = "🟢" if await get_config('toggle_noti_alerts', '1') == '1' else "🔴"
    t_kpay_gp = "🟢" if await get_config('toggle_kpay_group', '0') == '1' else "🔴"
    t_kpay_app = "🟢" if await get_config('toggle_kpay_enabled', '1') == '1' else "🔴"

    def_col = await get_config('default_payment_collector', 'FRIEND')
    kpay_label = await get_kpay_label(def_col)
    curr_debt = await get_current_partner_debt()
    kpay_gid = await get_kpay_group_id()
    ord_gid = await get_order_group_id()
    app_ord_gid = await get_app_orders_group_id()
    noti_gid = await get_noti_group_id()
    sup_gid = await get_support_group_id()
    act_gid = await get_action_group_id()
    bkp_gid = await get_backup_group_id()

    t1 = await get_config('tier1_rate', '59')
    t2 = await get_config('tier2_rate', '58')
    t3 = await get_config('tier3_rate', '57')
    plus_buy = await get_config('plus_buy_rate', '46')
    gp_sell = await get_config('gp_sell_rate', '46')
    gp_buy = await get_config('gp_buy_rate', '36')
    gc_sell = await get_config('gc_10_sell', '58000')
    gc_buy = await get_config('gc_10_buy', '50000')
    gc500_sell = await get_config('gc_500_sell', '35000')
    gc500_buy = await get_config('gc_500_buy', '29500')
    bf_gp_rate = await get_bf_gp_rate_mmk()

    msg = (
        f"⚙️ <b>{html.escape(shop_name)} Admin Control Center</b>\n\n"
        f"• <b>Active KPay:</b> <code>kpay - {html.escape(kpay_label)}</code> (App KPay {t_kpay_app}) | <b>Debt:</b> <code>{curr_debt:,} Ks</code>\n"
        f"• <b>Groups:</b> Ord <code>{ord_gid or '—'}</code> | AppOrd <code>{app_ord_gid or '—'}</code> | KPay {t_kpay_gp} <code>{kpay_gid or '—'}</code>\n"
        f"  Noti {t_noti} <code>{noti_gid or '—'}</code> | Sup <code>{sup_gid or '—'}</code> | Act <code>{act_gid or '—'}</code> | Bkp <code>{bkp_gid or '—'}</code>\n"
        f"• <b>Plus (100/200/500+):</b> {t1}/{t2}/{t3} Ks (Cost {plus_buy})\n"
        f"• <b>Group:</b> {gp_sell}/{gp_buy} Ks | <b>GC 1k:</b> {int(float(gc_sell)):,}/{int(float(gc_buy)):,} Ks ({t_gc}) | <b>GC 500:</b> {int(float(gc500_sell)):,}/{int(float(gc500_buy)):,} Ks ({t_gc500})\n"
        f"• <b>BF Gamepass/Perm:</b> {bf_gp_rate} Ks/R$ (<code>/setbfgprate</code>)"
    )

    t_rev_cb = "🟢" if await get_config('toggle_review_cashback', '0') == '1' else "🔴"
    t_ref_cb = "🟢" if await get_config('toggle_referral_reward', '0') == '1' else "🔴"
    rev_amt = await get_config('review_reward_coins', '300')
    ref_mode = (await get_config('referral_reward_mode', 'percent')).strip().lower()
    ref_pct = await get_config('referral_reward_pct', '2')
    ref_amt = await get_config('referral_reward_coins', '500')
    ref_desc = f"{ref_pct}%" if ref_mode == "percent" else f"{int(float(ref_amt or 0)):,} Ks"
    msg += f"\n• <b>Cashback:</b> Review {t_rev_cb} ({rev_amt} Ks, 1×/user) | Referral {t_ref_cb} ({ref_desc})"

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📱 App Hub", callback_data="apphub:main"),
            InlineKeyboardButton("📊 Stats", callback_data="stats_refresh:TODAY"),
            InlineKeyboardButton("⏳ Pending", callback_data="pending_view:TODAY"),
        ],
        [
            InlineKeyboardButton(f"💳 kpay - {kpay_label}", callback_data="switch_collector_default"),
            InlineKeyboardButton("🛠️ KPay Setup", callback_data="kpay_center:open"),
            InlineKeyboardButton(f"🤝 Debt: {t_ledger}", callback_data="tgl_toggle_partner_ledger"),
        ],
        [
            InlineKeyboardButton(f"📦 OwnStk: {t_own_stock}", callback_data="tgl_toggle_own_stock"),
            InlineKeyboardButton(f"🛠️ Maint: {t_maint}", callback_data="tgl_toggle_maintenance"),
            InlineKeyboardButton(f"⚡ Tiered: {t_tiered}", callback_data="tgl_toggle_plus_tiered"),
        ],
        [
            InlineKeyboardButton(f"🎁 GC: {t_gc}", callback_data="tgl_toggle_gc_available"),
            InlineKeyboardButton(f"⭐ RevCB: {t_rev_cb}", callback_data="tgl_toggle_review_cashback"),
            InlineKeyboardButton(f"🔗 RefRW: {t_ref_cb}", callback_data="tgl_toggle_referral_reward"),
        ],
        [
            InlineKeyboardButton("✏️ Plus Tiers", callback_data="cfg_prompt:PLUS_TIERS"),
            InlineKeyboardButton("✏️ Group Rates", callback_data="cfg_prompt:GP_RATES"),
            InlineKeyboardButton("🎁 GC Price", callback_data="cfg_prompt:GC_RATES"),
        ],
        [
            InlineKeyboardButton("📦 Stock", callback_data="adm_stock_view"),
            InlineKeyboardButton("🛡️ Admins", callback_data="adm_refresh"),
            InlineKeyboardButton("👥 App Users", callback_data="appusers:1:"),
        ],
        [
            InlineKeyboardButton("🎬 Creators", callback_data="adm_creators_view"),
            InlineKeyboardButton("📖 Help", callback_data="help_cat:main"),
        ],
    ])

    if is_edit:
        await target.edit_message_text(msg, parse_mode="HTML", reply_markup=keyboard)
    else:
        await target.reply_text(msg, parse_mode="HTML", reply_markup=keyboard)


async def render_app_hub(target, section: str = "main", is_edit: bool = False):
    async with open_db() as db:
        chk_cnt = int((await (await db.execute("SELECT COUNT(*) FROM miniapp_checkouts WHERE status IN ('PENDING_REVIEW', 'AWAITING_PAYMENT', 'REUPLOAD_REQUESTED')")).fetchone())[0] or 0)
        chk_rev_cnt = int((await (await db.execute("SELECT COUNT(*) FROM miniapp_checkouts WHERE status = 'PENDING_REVIEW'")).fetchone())[0] or 0)
        top_cnt = int((await (await db.execute("SELECT COUNT(*) FROM wallet_topups WHERE status = 'PENDING_REVIEW'")).fetchone())[0] or 0)
        usr_row = await (await db.execute("SELECT COUNT(*), COALESCE(SUM(wallet_balance_mmk), 0) FROM customers")).fetchone()
        legacy_total_cnt = int(usr_row[0] or 0)
        wallet_tot = int(usr_row[1] or 0)
        app_launch_at = (await get_config("app_launch_at", "2027-01-01T00:00:00+06:30")).strip() or "2027-01-01T00:00:00+06:30"
        app_version = (await get_config("app_version", "v1.0")).strip() or "v1.0"
        all_app_cnt = int((await (await db.execute(
            """
            SELECT COUNT(DISTINCT uid) FROM (
                SELECT tg_user_id AS uid FROM customers
                    WHERE tg_user_id >= 900000000000
                       OR COALESCE(app_first_seen_at, '') != ''
                       OR COALESCE(heard_about, '') != ''
                       OR COALESCE(email, '') != ''
                       OR COALESCE(referral_code, '') != ''
                UNION SELECT tg_user_id FROM miniapp_checkouts
                UNION SELECT tg_user_id FROM wallet_topups
                UNION SELECT tg_user_id FROM miniapp_saved_roblox
                UNION SELECT customer_chat_id FROM orders WHERE source = 'MINIAPP' AND customer_chat_id > 0
            )
            """
        )).fetchone())[0] or 0)
        since_launch_cnt = int((await (await db.execute(
            """
            SELECT COUNT(DISTINCT uid) FROM (
                SELECT tg_user_id AS uid FROM customers WHERE COALESCE(app_first_seen_at, '') >= ?
                UNION SELECT tg_user_id FROM customers WHERE tg_user_id >= 900000000000 AND COALESCE(created_at, '') >= ?
                UNION SELECT tg_user_id FROM miniapp_checkouts WHERE COALESCE(created_at, '') >= ?
                UNION SELECT tg_user_id FROM wallet_topups WHERE COALESCE(created_at, '') >= ?
            )
            """,
            (app_launch_at, app_launch_at, app_launch_at, app_launch_at),
        )).fetchone())[0] or 0)
        legacy_tg_cnt = max(0, legacy_total_cnt - all_app_cnt)

        if section == "checkouts":
            rows = await (await db.execute(
                """
                SELECT checkout_id, COALESCE(tg_username, ''), COALESCE(tg_full_name, ''), quoted_total_mmk, status, created_at
                FROM miniapp_checkouts
                WHERE status IN ('PENDING_REVIEW', 'AWAITING_PAYMENT', 'REUPLOAD_REQUESTED')
                ORDER BY (status = 'PENDING_REVIEW') DESC, created_at DESC LIMIT 10
                """
            )).fetchall()
            lines = [f"🧾 <b>Pending App Checkouts ({len(rows)})</b>\n"]
            btns = []
            if not rows:
                lines.append("<i>No active checkouts waiting right now.</i>")
            else:
                for cid, un, fn, amt, st, _ in rows:
                    u_lbl = f"@{html.escape(un)}" if un else html.escape((fn or "User")[:16])
                    lines.append(f"• <code>{html.escape(cid)}</code> [{html.escape(st)}] — {u_lbl} | <code>{int(amt or 0):,} Ks</code>")
                    if st == "PENDING_REVIEW":
                        btns.append([
                            InlineKeyboardButton(f"✅ {cid[-4:]} ({int(amt or 0):,})", callback_data=f"ma_approve:{cid}"),
                            InlineKeyboardButton("❌ Reject", callback_data=f"ma_reject:{cid}"),
                        ])
            btns.append([InlineKeyboardButton("⬅️ Back to App Hub", callback_data="apphub:main")])
            markup = InlineKeyboardMarkup(btns)
            text_out = "\n".join(lines)
        elif section == "topups":
            rows = await (await db.execute(
                """
                SELECT wt.topup_id, COALESCE(c.username, ''), COALESCE(c.full_name, ''), wt.amount_mmk, wt.status
                FROM wallet_topups wt
                LEFT JOIN customers c ON c.tg_user_id = wt.tg_user_id
                WHERE wt.status IN ('PENDING_REVIEW', 'AWAITING_PAYMENT')
                ORDER BY (wt.status = 'PENDING_REVIEW') DESC, wt.created_at DESC LIMIT 10
                """
            )).fetchall()
            lines = [f"💳 <b>Pending Wallet Top-Ups ({len(rows)})</b>\n"]
            btns = []
            if not rows:
                lines.append("<i>No pending wallet top-ups right now.</i>")
            else:
                for tid, un, fn, amt, st in rows:
                    u_lbl = f"@{html.escape(un)}" if un else html.escape((fn or "User")[:16])
                    lines.append(f"• <code>{html.escape(tid)}</code> [{html.escape(st)}] — {u_lbl} | <code>{int(amt or 0):,} Ks</code>")
                    if st == "PENDING_REVIEW":
                        btns.append([
                            InlineKeyboardButton(f"✅ {tid[-4:]} (+{int(amt or 0):,})", callback_data=f"wt_approve:{tid}"),
                            InlineKeyboardButton("❌ Reject", callback_data=f"wt_reject:{tid}"),
                        ])
            btns.append([InlineKeyboardButton("⬅️ Back to App Hub", callback_data="apphub:main")])
            markup = InlineKeyboardMarkup(btns)
            text_out = "\n".join(lines)
        else:
            bf_rate = await get_bf_gp_rate_mmk()
            text_out = (
                f"📱 <b>AShop Mini App Hub</b> <code>{html.escape(app_version)}</code>\n\n"
                f"• <b>Checkouts Waiting:</b> {chk_cnt} ({chk_rev_cnt} in review)\n"
                f"• <b>Wallet Top-Ups:</b> {top_cnt} pending review\n"
                f"• <b>Joined Since Launch:</b> <b>{since_launch_cnt:,}</b> ({all_app_cnt:,} total app · {legacy_tg_cnt:,} legacy TG)\n"
                f"• <b>Wallet Total:</b> <code>{wallet_tot:,} Ks</code> | <b>BF GP Rate:</b> {bf_rate} Ks/R$"
            )
            markup = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(f"🧾 Checkouts ({chk_rev_cnt}/{chk_cnt})", callback_data="apphub:checkouts"),
                    InlineKeyboardButton(f"💳 Top-Ups ({top_cnt})", callback_data="apphub:topups"),
                ],
                [
                    InlineKeyboardButton("👥 Users & Balances", callback_data="appusers:1:"),
                    InlineKeyboardButton("💳 KPay Setup", callback_data="kpay_center:open"),
                ],
                [
                    InlineKeyboardButton("🤖 BShop Status", callback_data="bshop_refresh"),
                    InlineKeyboardButton("🔄 Refresh", callback_data="apphub:main"),
                ],
                [
                    InlineKeyboardButton("⚙️ Control Center", callback_data="adm_settings_open"),
                ],
            ])

    if is_edit:
        await target.edit_message_text(text_out, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text_out, parse_mode="HTML", reply_markup=markup)


async def cmd_app(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_app_hub(update.message, section="main", is_edit=False)


async def cmd_setversion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        cur_v = await get_config("app_version", "v1.0")
        await update.message.reply_text(
            f"📱 Current app version: <code>{html.escape(cur_v)}</code>\nUsage: <code>/setversion v1.1</code>",
            parse_mode="HTML",
        )
        return
    new_v = " ".join(args).strip()[:24]
    await set_config("app_version", new_v)
    await update.message.reply_text(
        f"✅ App version updated to <code>{html.escape(new_v)}</code>.",
        parse_mode="HTML",
    )


async def enable_buyer_partial_refund_by_ref(bot, ref_id: str, actor_id: int = 0) -> tuple[bool, str]:
    """Unlocks buyer self-refund-to-wallet button on a manual (or any) PARTIAL Plus order and notifies the buyer."""
    clean_ref = (ref_id or "").strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute(
            "SELECT ref_id, customer_chat_id, customer_bconn_id, robux_amount, COALESCE(delivered_robux, 0), COALESCE(bonus_robux, 0), sale_price, status, method "
            "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
            (clean_ref, clean_ref.lstrip("#")),
        )).fetchone()
        if not row:
            await db.rollback()
            return False, f"❌ Order <code>{html.escape(clean_ref)}</code> not found."
        o_ref, c_uid, c_bconn, total_rbx, deliv_rbx, bonus_rbx, sale_p, o_st, o_method = row
        if str(o_st or "").upper() != "PARTIAL" or str(o_method or "").upper() != "PLUS":
            await db.rollback()
            return False, f"⚠️ Only PARTIAL Plus orders can unlock buyer self-refund ({html.escape(o_ref)} is {html.escape(str(o_st))})."
        rem_rbx = max(0, int(total_rbx or 0) - int(deliv_rbx or 0))
        if rem_rbx <= 0:
            await db.rollback()
            return False, f"ℹ️ <code>{html.escape(o_ref)}</code> has 0 remaining Robux."
        paid_base = max(1, int(total_rbx or 0) - int(bonus_rbx or 0))
        refund_mmk = min(int(sale_p or 0), max(0, int(round(rem_rbx * (int(sale_p or 0) / float(paid_base))))))
        await db.execute("UPDATE orders SET allow_buyer_partial_refund = 1 WHERE ref_id = ?", (o_ref,))
        if c_uid and int(c_uid) > 0:
            await add_user_notification(
                int(c_uid), "ORDER_PARTIAL", o_ref,
                f"Refund Option Unlocked ({o_ref})",
                f"Wallet ပြန်အမ်းရန် ဖွင့်ပေးပြီး ({o_ref})",
                f"You can now cancel the remaining {rem_rbx:,} R$ on {o_ref} and claim +{refund_mmk:,} Ks to your AShop Wallet anytime.",
                f"{o_ref} ၏ ကျန် {rem_rbx:,} R$ ကို ပယ်ဖျက်ပြီး +{refund_mmk:,} Ks ကို AShop Wallet သို့ ပြန်ယူနိုင်ပါပြီ။",
                deep_link_type="order", deep_link_id=o_ref, db=db,
            )
        await db.commit()
    try:
        await log_app_event("partial_self_refund_unlocked", tg_user_id=int(c_uid or 0), ref_id=o_ref, detail={"actor_id": int(actor_id or 0), "est_refund_mmk": refund_mmk})
    except Exception:
        pass
    if bot is not None and c_uid and int(c_uid) > 0:
        dm_dest = await resolve_telegram_dm_chat_id(int(c_uid))
        if is_telegram_uid(dm_dest):
            try:
                kw = {
                    "chat_id": dm_dest,
                    "text": (
                        f"🔓 <b>Self-Refund Unlocked for {html.escape(o_ref)}</b>\n\n"
                        f"If you don't want to wait for your Roblox limit reset, open your order in the AShop app to cancel the remaining <b>{rem_rbx:,} R$</b> and receive <b>+{refund_mmk:,} Ks</b> instantly in your AShop Wallet."
                    ),
                    "parse_mode": "HTML",
                }
                if c_bconn:
                    kw["business_connection_id"] = c_bconn
                await bot.send_message(**kw)
            except Exception:
                pass
    return True, f"🔓 Buyer self-refund unlocked for <code>{html.escape(o_ref)}</code> (+{refund_mmk:,} Ks eligible)."


async def render_help_menu(target, category: str = "main", is_edit: bool = False):
    back_row = [InlineKeyboardButton("⬅️ All Categories", callback_data="help_cat:main")]
    if category == "orders":
        text_out = (
            "📦 <b>Orders &amp; Delivery Commands</b>\n\n"
            "• <code>/pending</code> | <code>/orders</code> | <code>/holds</code>\n"
            "• <code>/done #REF [giftcard_code]</code> — Complete order\n"
            "• <code>/pause #REF</code> | <code>/resume #REF</code> — Pause/resume timer\n"
            "• <code>/search &lt;ref|user|item&gt;</code> — Find orders\n"
            "• <code>/receipt #REF</code> — Resend receipt PNG\n"
            "• <code>/today</code> | <code>/monthly</code> | <code>/export</code> — Stats &amp; TSV"
        )
        markup = InlineKeyboardMarkup([back_row])
    elif category == "app":
        text_out = (
            "📱 <b>Mini App &amp; Wallet Commands</b>\n\n"
            "• <code>/app</code> — Visual hub (Checkouts, Top-Ups, Users)\n"
            "• <code>/appusers [page|search]</code> — All users &amp; balances\n"
            "• <code>/cust &lt;@user|tg_id|roblox&gt;</code> — Full buyer stats\n"
            "• <code>/addbal &lt;@user|tg_id&gt; &lt;+/-mmk&gt; [note]</code>\n"
            "• <code>/setbal &lt;@user|tg_id&gt; &lt;exact_mmk&gt; [note]</code>\n"
            "• <code>/checkouts</code> — Raw pending checkouts list"
        )
        markup = InlineKeyboardMarkup([back_row])
    elif category == "rates":
        text_out = (
            "⚙️ <b>Rates, Stock &amp; BShop</b>\n\n"
            "• <code>/setrate 59 58 57 [buy]</code> — Plus tiers\n"
            "• <code>/setgp 46 36</code> — Group sell/buy rates\n"
            "• <code>/setbfgprate &lt;mmk&gt;</code> — Gamepass/Perm rate\n"
            "• <code>/setbfmarkup &lt;mmk&gt;</code> — BF Account markup\n"
            "• <code>/setstock &lt;plus|gp|gc500|gc1000&gt; &lt;qty|inf|preorder|off&gt;</code>\n"
            "• <code>/bshop</code> | <code>/bshopsend #REF</code> | <code>/bshoplimit &lt;mmk&gt;</code>"
        )
        markup = InlineKeyboardMarkup([back_row])
    elif category == "admin":
        text_out = (
            "🛡️ <b>Admin, Groups &amp; Backups</b>\n\n"
            "• <code>/admin</code> (or <code>/settings</code>) — Control center\n"
            "• <code>/admins</code> | <code>/addadmin</code> | <code>/removeadmin</code>\n"
            "• <code>/setkpaygroup</code> | <code>/setnotigroup</code> | <code>/setsupportgp</code>\n"
            "• <code>/setactiongroup</code> | <code>/setordergroup</code>\n"
            "• <code>/partner</code> | <code>/adddebt</code> | <code>/subdebt</code> | <code>/setdebt</code>\n"
            "• <code>/backup</code> | <code>/autobackup</code>"
        )
        markup = InlineKeyboardMarkup([back_row])
    else:
        text_out = "📖 <b>AShop Command Directory</b>\n\nChoose a category below:"
        markup = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("📦 Orders", callback_data="help_cat:orders"),
                InlineKeyboardButton("📱 App & Wallet", callback_data="help_cat:app"),
            ],
            [
                InlineKeyboardButton("⚙️ Rates & Stock", callback_data="help_cat:rates"),
                InlineKeyboardButton("🛡️ Admin & Groups", callback_data="help_cat:admin"),
            ],
            [InlineKeyboardButton("⚙️ Open Control Center", callback_data="adm_settings_open")],
        ])
    if is_edit:
        await target.edit_message_text(text_out, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text_out, parse_mode="HTML", reply_markup=markup)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await render_help_menu(update.message, category="main", is_edit=False)


async def render_kpay_center(target, is_edit: bool = False):
    """Button-driven KPay setup & swap panel inside Admin Settings / App Hub."""
    kpay_on = await get_config('toggle_kpay_enabled', '1') == '1'
    def_col = (await get_config('default_payment_collector', 'FRIEND')).strip().upper()
    if def_col not in ("FRIEND", "ME"):
        def_col = "FRIEND"

    f_name = (await get_config('friend_kpay_name', 'Partner')).strip() or 'Partner'
    f_phone = (await get_config('friend_kpay_phone', '')).strip() or 'Not set'
    f_qr = "✅" if (await get_config('friend_kpay_qr_file_id', '')).strip() else "❌"
    m_name = (await get_config('my_kpay_name', 'Admin')).strip() or 'Admin'
    m_phone = (await get_config('my_kpay_phone', '')).strip() or 'Not set'
    m_qr = "✅" if (await get_config('my_kpay_qr_file_id', '')).strip() else "❌"

    active_name = f_name if def_col == "FRIEND" else m_name
    other_name = m_name if def_col == "FRIEND" else f_name
    active_badge = "Partner (adds to debt)" if def_col == "FRIEND" else "Owner (0 debt added)"
    state_line = "🟢 <b>ON</b> — Buyers see KPay in app" if kpay_on else "🔴 <b>OFF</b> — Hidden in app (buyers ask on Telegram or use Wallet)"

    text_out = (
        f"💳 <b>AShop KPay Setup &amp; Swap Center</b>\n\n"
        f"• <b>App KPay Checkout:</b> {state_line}\n"
        f"• <b>Active Collector:</b> <b>{html.escape(active_name)}</b> ({active_badge})\n\n"
        f"{'▶️ ' if def_col == 'FRIEND' else ''}<b>Partner KPay (FRIEND):</b>\n"
        f"   Name: <code>{html.escape(f_name)}</code> | Phone: <code>{html.escape(f_phone)}</code> | QR: {f_qr}\n\n"
        f"{'▶️ ' if def_col == 'ME' else ''}<b>Owner KPay (ME):</b>\n"
        f"   Name: <code>{html.escape(m_name)}</code> | Phone: <code>{html.escape(m_phone)}</code> | QR: {m_qr}\n\n"
        f"<i>Debt rule: Partner KPay adds to partner debt. Owner KPay adds 0 debt.</i>\n"
        f"<i>To replace a QR image anytime, reply to the photo with <code>/setkpayqr friend</code> or <code>/setkpayqr me</code>.</i>"
    )
    markup = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(f"🔄 Swap → {other_name[:18]}", callback_data="kpay_center:swap"),
        ],
        [
            InlineKeyboardButton(
                "🟢 App KPay: ON (tap to turn OFF)" if kpay_on else "🔴 App KPay: OFF (tap to turn ON)",
                callback_data="kpay_center:toggle",
            ),
        ],
        [
            InlineKeyboardButton("✏️ Partner Phone", callback_data="cfg_prompt:FRIEND_KPAY_PHONE"),
            InlineKeyboardButton("✏️ My Phone", callback_data="cfg_prompt:MY_KPAY_PHONE"),
        ],
        [
            InlineKeyboardButton("✏️ Edit Names", callback_data="cfg_prompt:KPAY_NAMES"),
        ],
        [
            InlineKeyboardButton("⬅️ App Hub", callback_data="apphub:main"),
            InlineKeyboardButton("⚙️ Control Center", callback_data="adm_settings_open"),
        ],
    ])
    if is_edit:
        await target.edit_message_text(text_out, parse_mode="HTML", reply_markup=markup)
    else:
        await target.reply_text(text_out, parse_mode="HTML", reply_markup=markup)


async def cmd_setappordergroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        target_id = update.effective_chat.id
    elif args[0].lower() in ("off", "0", "clear"):
        await set_config("app_orders_group_id", "0")
        await update.message.reply_text("✅ App Orders group cleared (falls back to Orders group).", parse_mode="HTML")
        return
    else:
        norm = normalize_channel_id(args[0])
        target_id = int(norm) if str(norm).lstrip("-").isdigit() else 0
    if not target_id:
        await update.message.reply_text("⚠️ Usage: <code>/setappordergroup [chat_id|off]</code>", parse_mode="HTML")
        return
    await set_config("app_orders_group_id", str(target_id))
    await update.message.reply_text(f"✅ <b>App Orders Group</b> set to <code>{target_id}</code>.", parse_mode="HTML")


async def cmd_setbackupgroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        target_id = update.effective_chat.id
    elif args[0].lower() in ("off", "0", "clear"):
        await set_config("backup_group_id", "0")
        await update.message.reply_text("✅ Data Backup group cleared (falls back to Noti group).", parse_mode="HTML")
        return
    else:
        norm = normalize_channel_id(args[0])
        target_id = int(norm) if str(norm).lstrip("-").isdigit() else 0
    if not target_id:
        await update.message.reply_text("⚠️ Usage: <code>/setbackupgroup [chat_id|off]</code>", parse_mode="HTML")
        return
    await set_config("backup_group_id", str(target_id))
    await update.message.reply_text(f"✅ <b>Data Backup Group</b> set to <code>{target_id}</code>.", parse_mode="HTML")


async def cmd_setactiongroup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        target_id = update.effective_chat.id
    elif args[0].lower() in ("off", "0", "clear"):
        await set_config("action_group_id", "0")
        await update.message.reply_text("✅ Action Needed group cleared (falls back to Noti group).", parse_mode="HTML")
        return
    else:
        norm = normalize_channel_id(args[0])
        target_id = int(norm) if str(norm).lstrip("-").isdigit() else 0
    if not target_id:
        await update.message.reply_text("⚠️ Usage: <code>/setactiongroup [chat_id|off]</code>", parse_mode="HTML")
        return
    await set_config("action_group_id", str(target_id))
    await update.message.reply_text(f"✅ <b>Action Needed Group</b> set to <code>{target_id}</code>.", parse_mode="HTML")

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

async def build_promo_status_text() -> str:
    await ensure_promo_columns()
    cfg = await get_xmas_promo_config()
    code = cfg["promo_code"]
    async with open_db() as db:
        row = await (
            await db.execute(
                """
                SELECT
                    COUNT(*),
                    COALESCE(SUM(COALESCE(robux_amount, 0)), 0),
                    COALESCE(SUM(COALESCE(bonus_robux, 0)), 0),
                    COALESCE(SUM(COALESCE(sale_price, 0)), 0),
                    COALESCE(SUM(COALESCE(cost_price, 0)), 0),
                    COALESCE(SUM(COALESCE(profit, sale_price - cost_price)), 0)
                FROM orders
                WHERE UPPER(COALESCE(promo_tag, '')) = UPPER(?)
                  AND UPPER(COALESCE(status, '')) NOT IN ('CANCELLED', 'REFUNDED')
                """,
                (code,),
            )
        ).fetchone()
    cnt = int(row[0] or 0) if row else 0
    total_rbx = int(row[1] or 0) if row else 0
    used_bonus = int(row[2] or 0) if row else 0
    paid_rbx = max(0, total_rbx - used_bonus)
    rev = int(row[3] or 0) if row else 0
    cost = int(row[4] or 0) if row else 0
    prof = int(row[5] or 0) if row else 0
    pool_cap = cfg["pool_cap"]
    rem = max(0, pool_cap - used_bonus)
    pct_used = min(100.0, (used_bonus / pool_cap * 100.0)) if pool_cap > 0 else 0.0
    filled = int(round(pct_used / 10.0))
    bar = "█" * filled + "░" * (10 - filled)
    status_str = "ON" if cfg["enabled"] else "OFF"

    return (
        f"🎄 <b>Christmas Promo ({html.escape(code)}) — {status_str}</b>\n\n"
        f"• Rule: <b>+{cfg['pct']}%</b> (max <b>{cfg['max_per_order']:,} R$</b> / order)\n"
        f"• Pool: <code>[{bar}]</code> <b>{used_bonus:,} / {pool_cap:,} R$</b> ({rem:,} R$ left)\n\n"
        f"📊 <b>Totals ({cnt:,} orders)</b>\n"
        f"• Paid Robux: <code>{paid_rbx:,} R$</code>\n"
        f"• Bonus Given: <code>{used_bonus:,} R$</code>\n"
        f"• Revenue: <code>{rev:,} MMK</code>\n"
        f"• Cost: <code>{cost:,} MMK</code>\n"
        f"• Profit: <b>{prof:,} MMK</b>\n\n"
        "<i>Commands:</i> <code>.promo on|off</code> | <code>.promo cap 5000</code>"
    )


async def cmd_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if args:
        sub = args[0].strip().lower()
        if sub in ("on", "enable", "1"):
            await set_config("toggle_xmas_promo", "1")
        elif sub in ("off", "disable", "0"):
            await set_config("toggle_xmas_promo", "0")
        elif sub == "cap" and len(args) >= 2 and args[1].replace(",", "").isdigit():
            await set_config("promo_xmas_pool_cap", str(int(args[1].replace(",", ""))))
        else:
            await update.message.reply_text(
                "⚠️ <b>Usage:</b> <code>/promo</code> | <code>/promo on|off</code> | <code>/promo cap 5000</code>",
                parse_mode="HTML",
            )
            return
    await update.message.reply_text(await build_promo_status_text(), parse_mode="HTML")


async def cmd_setplus(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args or len(context.args) < 1:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setplus &lt;buy_cost&gt;</code> (or <code>/setplus &lt;base_rate&gt; &lt;buy_cost&gt;</code>)", parse_mode="HTML")
        return
    if len(context.args) == 1:
        await set_config('plus_buy_rate', str(context.args[0]))
        await update.message.reply_text(f"✅ Plus Buy Cost: {context.args[0]} Ks", parse_mode="HTML")
    else:
        await set_config('tier3_rate', str(context.args[0]))
        await set_config('plus_buy_rate', str(context.args[1]))
        await update.message.reply_text(f"✅ Plus Base: {context.args[0]} Ks | Buy Cost: {context.args[1]} Ks", parse_mode="HTML")

async def cmd_setgp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setgp 46 36</code>", parse_mode="HTML")
        return
    await set_config('gp_sell_rate', str(context.args[0]))
    await set_config('gp_buy_rate', str(context.args[1]))
    await update.message.reply_text(f"✅ Group Sell: {context.args[0]} Ks | Buy Cost: {context.args[1]} Ks", parse_mode="HTML")

async def cmd_setrate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if len(context.args) < 3:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setrate 59 58 57 [buy_cost]</code>", parse_mode="HTML")
        return
    await set_config('tier1_rate', str(context.args[0]))
    await set_config('tier2_rate', str(context.args[1]))
    await set_config('tier3_rate', str(context.args[2]))
    cost_str = ""
    if len(context.args) >= 4:
        await set_config('plus_buy_rate', str(context.args[3]))
        cost_str = f" | Buy Cost: {context.args[3]} Ks"
    await update.message.reply_text(f"✅ Plus Tiers: {context.args[0]} / {context.args[1]} / {context.args[2]} Ks{cost_str}", parse_mode="HTML")

async def cmd_setfriend(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        f_id = await get_friend_id()
        p_done = "🟢 ON" if await is_partner_fulfill_enabled() else "🔴 OFF"
        await update.message.reply_text(
            f"⚠️ <b>Usage:</b> <code>/setfriend &lt;tg_id | off&gt;</code>\n"
            f"• Current Partner TG ID: <code>{f_id}</code>\n"
            f"• Partner Order Completion: <b>{p_done}</b> <i>(toggle in /settings)</i>",
            parse_mode="HTML"
        )
        return
    arg = context.args[0].strip().lower()
    if arg in ("0", "off", "clear", "none"):
        await set_config('friend_tg_id', '0')
        await set_config('friend_business_conn_id', '')
        await set_config('toggle_partner_can_complete', '0')
        await update.message.reply_text("🔒 Partner TG ID cleared (<code>0</code>) &amp; Partner completion turned OFF.", parse_mode="HTML")
        return
    if not arg.isdigit():
        await update.message.reply_text("⚠️ Send a numeric Telegram user ID or <code>off</code>.", parse_mode="HTML")
        return
    await set_config('friend_tg_id', arg)
    p_done = "🟢 ON" if await is_partner_fulfill_enabled() else "🔴 OFF"
    await update.message.reply_text(
        f"✅ Partner ID updated to: <code>{arg}</code>\n"
        f"• Partner Order Completion: <b>{p_done}</b> <i>(change in /settings)</i>",
        parse_mode="HTML"
    )


# ==========================================
# BSHOP WHOLESALE PLUS AUTO-SEND & POLLER
# ==========================================
_notified_bshop_cross_day: set[str] = set()
_notified_bshop_failure_sigs: dict[str, str] = {}
_bshop_slow_poll_ts: dict[str, float] = {}
_bshop_low_bal_alert_ts: float = 0.0


def build_order_card_keyboard(
    ref_id: str,
    method: str,
    roblox_user: str,
    btn_amt: str,
    robux_amount: int = 0,
) -> InlineKeyboardMarkup | None:
    """Builds the Ops/Order group action buttons; adds 1-click BShop send on PLUS and GROUP (>= 1,000 R$), Enter PIN(s) on GIFTCARD & Pause Timer."""
    m_up = str(method or "").upper().strip()
    if m_up == "BLOXFRUIT":
        return None
    if m_up == "GIFTCARD":
        return InlineKeyboardMarkup([[
            InlineKeyboardButton("🎁 Enter PIN(s)", callback_data=f"gc_enter_pin:{ref_id}"),
            InlineKeyboardButton("⏸ Pause", callback_data=f"order_pause_{ref_id}"),
        ]])
    rows = [[
        InlineKeyboardButton(
            f"✅ {format_method_dot(method)} {_short_btn_user(roblox_user)} ({btn_amt})",
            callback_data=f"fulfill_{ref_id}",
        ),
        InlineKeyboardButton("⏸ Pause", callback_data=f"order_pause_{ref_id}"),
    ]]
    show_bshop = False
    if is_bshop_configured(require_secret=True):
        if m_up == "PLUS":
            show_bshop = True
        elif m_up == "GROUP":
            amt_num = int(robux_amount or 0)
            if amt_num <= 0:
                m_digits = re.search(r"([\d,]+)\s*R\$", str(btn_amt or ""))
                if m_digits:
                    try:
                        amt_num = int(m_digits.group(1).replace(",", ""))
                    except ValueError:
                        amt_num = 0
            show_bshop = amt_num >= 1000
    if show_bshop:
        rows.append([
            InlineKeyboardButton("🤖 Send via BShop", callback_data=f"bshop_send_{ref_id}")
        ])
    return InlineKeyboardMarkup(rows)


async def render_bshop_status_view() -> tuple[str, InlineKeyboardMarkup]:
    """Fetches BShop live laptop agent status, Plus stock, rate, and dealer wallet balance."""
    refresh_kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Refresh", callback_data="bshop_refresh"),
            InlineKeyboardButton("🔁 Sync Orders", callback_data="bshop_sync_now"),
        ],
        [
            InlineKeyboardButton("📜 Recent Orders", callback_data="bshop_recent_orders"),
            InlineKeyboardButton("💳 Wallet Ledger", callback_data="bshop_ledger"),
        ],
    ])
    if not is_bshop_configured(require_secret=False):
        return (
            "🤖 <b>BShop Plus Auto-Send (Not Configured)</b>\n\n"
            "Add these variables to your VPS <code>.env</code> and restart <code>ashop-bot</code>:\n"
            "• <code>BSHOP_API_BASE=https://api.bshopmyanmar.com</code>\n"
            "• <code>BSHOP_WHOLESALE_KEY=bshop_ws_...</code>\n"
            "• <code>BSHOP_WHOLESALE_SECRET=bshop_sec_...</code>\n\n"
            "<i>If IP allowlist is enabled in BShop MiniApp, add your VPS IP as well.</i>",
            InlineKeyboardMarkup([[
                InlineKeyboardButton("🔄 Refresh", callback_data="bshop_refresh"),
            ]]),
        )

    env_label = "🧪 Staging" if is_bshop_staging() else "🟢 Production"
    secret_ready = is_bshop_configured(require_secret=True)

    status_res, bal_res, low_thresh_raw = await asyncio.gather(
        bshop_get_status(),
        bshop_get_balance(),
        get_config("bshop_low_balance_mmk", "15000"),
        return_exceptions=True,
    )
    try:
        low_thresh = int(low_thresh_raw) if not isinstance(low_thresh_raw, Exception) else 15000
    except Exception:
        low_thresh = 15000

    if isinstance(status_res, BShopAPIError):
        return (
            f"🤖 <b>BShop Plus Status ({env_label})</b>\n\n"
            f"❌ API Error (<code>{html.escape(status_res.error_code)}</code>):\n"
            f"{html.escape(status_res.friendly_message())}",
            refresh_kb,
        )
    if isinstance(status_res, Exception):
        return (
            f"🤖 <b>BShop Plus Status ({env_label})</b>\n\n"
            f"❌ Connection Error: <code>{html.escape(str(status_res))}</code>",
            refresh_kb,
        )

    agent_online = bool(status_res.get("agent_online"))
    plus_st = status_res.get("plus") or {}
    plus_enabled = bool(plus_st.get("enabled", True))
    plus_online = bool(plus_st.get("online"))
    plus_status_str = str(plus_st.get("status") or ("available" if plus_online else "offline"))
    plus_reason = str(plus_st.get("reason") or "")
    plus_eta = str(plus_st.get("eta") or "N/A")

    gp_st = status_res.get("group_payout") or {}
    gp_enabled = bool(gp_st.get("enabled", False))
    gp_online = bool(gp_st.get("online"))
    gp_status_str = str(gp_st.get("status") or ("available" if gp_online else "offline"))
    gp_eta = str(gp_st.get("eta") or "N/A")

    bal_lines = []
    if isinstance(bal_res, dict):
        dealer = bal_res.get("dealer") or {}
        tier_obj = bal_res.get("tier") or {}
        stock_obj = bal_res.get("stock") or {}
        stock_plus = stock_obj.get("plus") or {}
        bal_mmk = float(dealer.get("balance_mmk") or 0)
        plus_rate = dealer.get("plus_unit_rate_mmk") or tier_obj.get("plus_unit_rate_mmk") or dealer.get("unit_rate_mmk")
        tier_name = dealer.get("tier_name") or tier_obj.get("name") or "Dealer"
        avail_plus_rbx = stock_plus.get("available_robux")
        min_plus_rbx = stock_plus.get("min_order_robux")
        rate_disp = f"{float(plus_rate):g} Ks/R$" if plus_rate is not None else "N/A"
        low_flag = " ⚠️ LOW" if bal_mmk < low_thresh else ""
        bal_lines.append(f"• <b>Wallet Balance:</b> <code>{bal_mmk:,.0f} MMK</code> ({html.escape(str(tier_name))}){low_flag}")
        bal_lines.append(f"• <b>Low-Balance Alert:</b> <code>{low_thresh:,} MMK</code> (<code>/bshoplimit</code>)")
        bal_lines.append(f"• <b>Plus Rate:</b> <code>{rate_disp}</code>")
        if avail_plus_rbx is not None:
            min_note = f" (min {int(min_plus_rbx):,} R$)" if min_plus_rbx else ""
            bal_lines.append(f"• <b>Plus Stock:</b> <code>{int(avail_plus_rbx):,} R$</code>{min_note}")
    elif isinstance(bal_res, BShopAPIError):
        bal_lines.append(f"• <b>Wallet Balance:</b> ⚠️ <code>{html.escape(bal_res.error_code)}</code>")

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT COUNT(*) FROM orders "
            "WHERE supplier = 'BSHOP' AND status IN ('PENDING', 'PARTIAL') "
            "AND supplier_order_number IS NOT NULL "
            "AND LOWER(COALESCE(supplier_status, '')) NOT IN ('completed', 'cancelled', 'canceled', 'refunded')"
        )
        in_flight = int((await cur.fetchone())[0] or 0)

    agent_icon = "🟢 Online" if agent_online else "🔴 Offline"
    plus_icon = "🟢 Online" if (plus_enabled and plus_online) else "🔴 Offline"
    gp_icon = "🟢 Online" if (gp_enabled and gp_online) else "🔴 Offline"
    reason_note = f" · <i>{html.escape(plus_reason)}</i>" if (plus_reason and plus_reason != plus_status_str) else ""
    secret_line = "• <b>Order Sending:</b> ✅ Key + Secret Ready" if secret_ready else "• <b>Order Sending:</b> ⚠️ Missing <code>BSHOP_WHOLESALE_SECRET</code> (read-only)"

    msg = (
        f"🤖 <b>BShop Wholesale Auto-Send ({env_label})</b>\n\n"
        f"• <b>Laptop Agent:</b> {agent_icon}\n"
        f"• <b>Plus Delivery:</b> {plus_icon} ({html.escape(plus_status_str)}, ETA: {html.escape(plus_eta)}{reason_note})\n"
        f"• <b>Group Payout:</b> {gp_icon} ({html.escape(gp_status_str)}, ETA: {html.escape(gp_eta)}, min 1,000 R$)\n"
        + ("\n".join(bal_lines) + "\n" if bal_lines else "")
        + f"{secret_line}\n"
        f"• <b>Watched BShop Orders:</b> <code>{in_flight}</code>"
    )
    return msg, refresh_kb


async def submit_order_to_bshop(
    bot,
    ref_arg: str,
    partial_amount: int | None = None,
) -> tuple[bool, str]:
    """Validates, pre-quotes, records idempotency key, and submits a Plus order (full or partial chunk) to BShop."""
    if not is_bshop_configured(require_secret=True):
        return False, "⚠️ Missing <code>BSHOP_WHOLESALE_KEY</code> or <code>BSHOP_WHOLESALE_SECRET</code> in <code>.env</code>."

    await ensure_kpay_column()
    clean_arg = (ref_arg or "").strip()
    norm_ref = clean_arg if clean_arg.startswith("#") else f"#{clean_arg}"
    clean_no_hash = norm_ref.lstrip("#")
    lock_key = norm_ref.upper()
    if lock_key in _bshop_sending_refs:
        return False, f"⏳ <code>{html.escape(norm_ref)}</code> is already being sent to BShop — please wait."
    _bshop_sending_refs.add(lock_key)
    try:
        return await _submit_order_to_bshop_inner(bot, norm_ref, clean_no_hash, partial_amount=partial_amount)
    finally:
        _bshop_sending_refs.discard(lock_key)


async def _submit_order_to_bshop_inner(
    bot,
    norm_ref: str,
    clean_no_hash: str,
    partial_amount: int | None = None,
) -> tuple[bool, str]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, status, "
            "COALESCE(method, 'GROUP'), COALESCE(delivered_robux, 0), COALESCE(supplier, 'LOCAL'), "
            "supplier_order_number, supplier_status, idempotency_key "
            "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
            (norm_ref, clean_no_hash),
        )
        row = await cur.fetchone()
        if not row:
            return False, f"❌ Order <code>{html.escape(norm_ref)}</code> not found."

        (
            ref_id, customer, roblox_user, total_robux, sale_price, cost_price, cur_status,
            order_method, cur_delivered, cur_supplier, cur_sup_no, cur_sup_status, cur_idem
        ) = row

        m_up = str(order_method or "").upper().strip()
        if m_up not in ("PLUS", "GROUP"):
            return False, f"⚠️ <code>{html.escape(ref_id)}</code> is <b>{html.escape(order_method)}</b>. BShop integration is for <b>PLUS</b> and <b>GROUP</b> orders only."
        bshop_channel = "group_payout" if m_up == "GROUP" else "plus"
        chan_label = "Group Payout" if m_up == "GROUP" else "Plus Auto-Send"

        if cur_status not in ("PENDING", "PARTIAL", "ON_HOLD"):
            return False, f"⚠️ <code>{html.escape(ref_id)}</code> is <b>{html.escape(cur_status)}</b> and cannot be dispatched."

        if cur_supplier == "BSHOP" and cur_sup_no and str(cur_sup_status or "").lower() not in ("failed", "cancelled", "canceled", "refunded"):
            return False, f"ℹ️ <code>{html.escape(ref_id)}</code> is already submitted to BShop (<code>{html.escape(cur_sup_no)}</code> · {html.escape(cur_sup_status or 'processing')})."

        try:
            recipients = parse_ashop_recipients(roblox_user or "", int(total_robux or 0))
        except ValueError as e_parse:
            return False, f"❌ Cannot build BShop recipients for <code>{html.escape(ref_id)}</code>: {html.escape(str(e_parse))}"

        send_robux = int(total_robux or 0)
        rem = max(0, int(total_robux or 0) - int(cur_delivered or 0))
        if rem <= 0:
            return False, f"⚠️ <code>{html.escape(ref_id)}</code> has 0 remaining Robux."

        if partial_amount is not None:
            if partial_amount <= 0 or partial_amount > rem:
                return False, f"❌ Send amount must be between <code>1</code> and <code>{rem:,}</code> R$."
            if partial_amount < rem or int(cur_delivered or 0) > 0:
                if len(recipients) > 1:
                    return False, f"⚠️ Partial <code>/bshopsend</code> amount is only supported on single-account orders (remaining: <code>{rem:,} R$</code>)."
                recipients[0]["amount_robux"] = partial_amount
                send_robux = partial_amount
                is_partial_chunk = (partial_amount < rem) or (int(cur_delivered or 0) > 0)
            else:
                is_partial_chunk = False
        elif cur_status == "PARTIAL" and int(cur_delivered or 0) > 0:
            if len(recipients) > 1:
                return False, f"⚠️ <code>{html.escape(ref_id)}</code> is a multi-account PARTIAL order; fulfill the remaining <code>{rem:,} R$</code> manually."
            recipients[0]["amount_robux"] = rem
            send_robux = rem
            is_partial_chunk = True
        else:
            is_partial_chunk = False

    if bshop_channel == "group_payout" and send_robux < 1000:
        return False, (
            f"⚠️ <b>Below BShop Group Payout Minimum (1,000 R$)</b>\n"
            f"Order <code>{html.escape(ref_id)}</code> is <code>{send_robux:,} R$</code>. Fulfill orders under 1,000 R$ manually from <b>AShop Group (GP 1)</b>.\n"
            f"<i>0 MMK spent — order kept {html.escape(cur_status)}.</i>"
        )

    # Pre-check live sender availability (read-only) before risking a mutating call
    try:
        st = await bshop_get_status()
    except BShopAPIError as e_st:
        return False, f"❌ BShop status check failed (<code>{html.escape(e_st.error_code)}</code>): {html.escape(e_st.friendly_message())}\n<i>0 MMK spent — order kept {cur_status}.</i>"
    except Exception as e_st:
        return False, f"❌ BShop status check failed: <code>{html.escape(str(e_st))}</code>\n<i>0 MMK spent — order kept {cur_status}.</i>"

    chan_st = st.get(bshop_channel) or {}
    if not st.get("agent_online") or not chan_st.get("enabled", True) or not chan_st.get("online"):
        reason = chan_st.get("reason") or chan_st.get("status") or "offline"
        return False, (
            f"🔴 <b>BShop {chan_label} is Offline</b> (<code>{html.escape(str(reason))}</code>).\n"
            f"<i>Rejected cleanly — 0 MMK spent. Order <code>{html.escape(ref_id)}</code> remains {html.escape(cur_status)}.</i>"
        )

    # Pre-flight Group Payout recipient eligibility check (zero MMK spent if ineligible)
    if bshop_channel == "group_payout":
        try:
            elig = await bshop_check_eligibility_batch([r["username"] for r in recipients])
        except BShopAPIError as e_el:
            return False, f"❌ BShop eligibility check failed (<code>{html.escape(e_el.error_code)}</code>): {html.escape(e_el.friendly_message())}\n<i>0 MMK spent — order kept {cur_status}.</i>"
        except Exception as e_el:
            return False, f"❌ BShop eligibility check failed: <code>{html.escape(str(e_el))}</code>\n<i>0 MMK spent — order kept {cur_status}.</i>"
        if not elig.get("all_eligible"):
            bad_lines = [
                f"• @{html.escape(str(it.get('username') or '?'))}: <code>{html.escape(str(it.get('status') or 'ineligible'))}</code>"
                + (f" ({html.escape(str(it.get('reason')))})" if it.get("reason") else "")
                for it in (elig.get("results") or [])
                if str(it.get("status") or "").lower() != "eligible"
            ]
            return False, (
                f"⛔ <b>Group Payout Eligibility Check Failed</b>\n"
                + ("\n".join(bad_lines) if bad_lines else "One or more recipients are not eligible yet.")
                + f"\n<i>0 MMK spent — order <code>{html.escape(ref_id)}</code> kept {html.escape(cur_status)}.</i>"
            )

    # Pre-check price & wallet balance sufficiency (read-only)
    try:
        q = await quote_plus_order(recipients, amount_robux=send_robux, delivery_channel=bshop_channel)
    except BShopAPIError as e_q:
        return False, f"❌ BShop quote rejected (<code>{html.escape(e_q.error_code)}</code>): {html.escape(e_q.friendly_message())}\n<i>0 MMK spent — order kept {cur_status}.</i>"
    except Exception as e_q:
        return False, f"❌ BShop quote failed: <code>{html.escape(str(e_q))}</code>\n<i>0 MMK spent — order kept {cur_status}.</i>"

    if bshop_channel == "plus" and not q.get("auto_delivery_online", True):
        return False, f"🔴 BShop Plus auto-delivery went offline before dispatch. <i>0 MMK spent — {html.escape(ref_id)} kept {html.escape(cur_status)}.</i>"
    if not q.get("can_pay_with_balance"):
        need_mmk = float(q.get("total_amount_mmk") or 0)
        bal_mmk = float(q.get("dealer_balance_mmk") or 0)
        return False, (
            f"💸 <b>Insufficient BShop Balance</b>\n"
            f"• Order Cost: <code>{need_mmk:,.0f} MMK</code>\n"
            f"• Your Wallet: <code>{bal_mmk:,.0f} MMK</code>\n"
            f"<i>0 MMK spent — top up BShop wallet or fulfill manually.</i>"
        )

    # Persist UUID v4 idempotency key BEFORE placing order (never reuse across completed/failed/new chunks)
    if (
        cur_idem
        and not cur_sup_no
        and str(cur_sup_status or "").lower() not in ("completed", "failed", "cancelled", "canceled", "refunded")
    ):
        idem_key = cur_idem
    else:
        idem_key = str(uuid.uuid4())
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE orders SET idempotency_key = ? WHERE ref_id = ?",
                (idem_key, ref_id),
            )
            await db.commit()

    try:
        if bshop_channel == "group_payout":
            res_data = await bshop_create_order(
                recipients,
                idempotency_key=idem_key,
                delivery_channel="group_payout",
                pay_with_balance=True,
                validate_eligibility=True,
                notes=f"AShop {ref_id}",
            )
        else:
            res_data = await place_plus_order(
                recipients,
                idempotency_key=idem_key,
                notes=f"AShop {ref_id}",
                require_auto_delivery=True,
            )
    except BShopAPIError as e_ord:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE orders SET supplier_status = 'failed', supplier_error = ? WHERE ref_id = ?",
                (f"{e_ord.error_code}: {e_ord.detail}"[:300], ref_id),
            )
            await db.commit()
        return False, (
            f"❌ <b>BShop Order Rejected</b> (<code>{html.escape(e_ord.error_code)}</code>)\n"
            f"{html.escape(e_ord.friendly_message())}\n"
            f"<i>Order <code>{html.escape(ref_id)}</code> kept {html.escape(cur_status)}.</i>"
        )
    except Exception as e_ord:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "UPDATE orders SET supplier_status = 'failed', supplier_error = ? WHERE ref_id = ?",
                (str(e_ord)[:300], ref_id),
            )
            await db.commit()
        return False, f"❌ <b>BShop Request Failed:</b> <code>{html.escape(str(e_ord))}</code>"

    bshop_order_no = str(res_data.get("order_number") or "")
    bshop_status = str(res_data.get("status") or "processing")
    deducted_mmk = int(round(float(res_data.get("balance_deducted_mmk") or 0)))
    new_bal_mmk = float(res_data.get("new_balance_mmk") or 0)

    new_cost = int(cost_price or 0)
    if deducted_mmk > 0 and not is_partial_chunk:
        new_cost = deducted_mmk
    new_profit = int(sale_price or 0) - new_cost
    target_local_status = "PENDING" if cur_status == "ON_HOLD" else cur_status

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE orders
            SET status = ?,
                supplier = 'BSHOP',
                supplier_order_number = ?,
                supplier_status = ?,
                supplier_sent_robux = ?,
                supplier_synced_robux = 0,
                supplier_error = NULL,
                cost_price = ?,
                profit = ?,
                own_stock = 1
            WHERE ref_id = ?
            """,
            (target_local_status, bshop_order_no, bshop_status, send_robux, new_cost, new_profit, ref_id),
        )
        await db.commit()

    rec_list = ", ".join(f"{r['username']} ({r['amount_robux']:,} R$)" for r in recipients)
    rem_after = max(0, rem - send_robux)
    chunk_line = (
        f"• <b>Chunk Sent:</b> <code>{send_robux:,} / {int(total_robux or 0):,} R$</code> (<i>{rem_after:,} R$ left for manual/next</i>)\n"
        if send_robux < rem
        else ""
    )
    return True, (
        f"🤖 <b>Sent to BShop {chan_label}!</b>\n\n"
        f"• <b>AShop Ref:</b> <code>{html.escape(ref_id)}</code>\n"
        f"• <b>BShop Ref:</b> <code>{html.escape(bshop_order_no)}</code> (<i>{html.escape(bshop_status)}</i>)\n"
        f"• <b>Targets:</b> <code>{html.escape(rec_list)}</code>\n"
        f"{chunk_line}"
        f"• <b>Debited:</b> <code>{deducted_mmk:,} MMK</code> | <b>Wallet Left:</b> <code>{new_bal_mmk:,.0f} MMK</code>\n"
        f"<i>Settlement flag preserved · Auto-completing when BShop confirms delivery.</i>"
    )


def _extract_bshop_progress(detail: dict, robux_amount: int) -> dict:
    """Normalizes BShop order detail into delivery progress, failure/review state, and recipient breakdown."""
    top_status = str(detail.get("status") or "").strip().lower()
    pt = detail.get("plus_transfer") or {}
    pt_state = str(pt.get("state") or "").strip().lower()
    remaining = pt.get("remaining_robux")
    cross_day = int(pt.get("cross_day_waits") or 0)
    final_reason = str(pt.get("final_reason") or "").strip()
    recipients = detail.get("recipients") or []

    pt_sent = int(pt.get("amount_sent") or 0)
    if pt_sent == 0 and recipients:
        pt_sent = sum(int(r.get("amount_sent") or 0) for r in recipients)

    all_rec_done = bool(recipients) and all(
        str(r.get("status") or "").strip().lower() == "completed"
        or str(r.get("plus_state") or "").strip().lower() == "delivered"
        for r in recipients
    )
    any_rec_cancelled = any(
        str(r.get("status") or "").strip().lower() in ("cancelled", "canceled", "refunded")
        or str(r.get("plus_state") or "").strip().lower() in ("cancelled", "canceled", "refunded")
        for r in recipients
    )
    any_rec_failed = any(
        str(r.get("status") or "").strip().lower() in ("failed", "manual_review", "awaiting_manual", "needs_review")
        or str(r.get("plus_state") or "").strip().lower() in ("failed", "failed_auto", "manual_review", "awaiting_manual", "needs_review")
        for r in recipients
    )

    is_completed = (
        top_status == "completed"
        or (pt_state == "delivered" and (remaining is None or int(remaining) == 0))
        or all_rec_done
    )
    is_cancelled = (
        top_status in ("cancelled", "canceled", "refunded")
        or pt_state in ("cancelled", "canceled", "refunded")
        or (any_rec_cancelled and not is_completed and top_status not in ("processing", "partial"))
    )
    is_manual_or_failed = (
        not is_completed
        and not is_cancelled
        and (
            top_status in ("failed", "failed_auto", "manual_review", "awaiting_manual", "needs_review")
            or pt_state in ("failed", "failed_auto", "manual_review", "awaiting_manual", "needs_review", "paused")
            or any_rec_failed
        )
    )

    err_parts = [final_reason] if final_reason else []
    for rec in recipients:
        r_err = rec.get("error_message") or rec.get("failure_reason")
        r_name = rec.get("recipient_username") or rec.get("username") or "user"
        if r_err:
            err_parts.append(f"@{r_name}: {r_err}")
    err_summary = " | ".join(err_parts) if err_parts else (pt_state or top_status or "needs review")

    return {
        "top_status": top_status,
        "pt": pt,
        "pt_state": pt_state,
        "pt_sent": pt_sent,
        "remaining": remaining,
        "cross_day": cross_day,
        "final_reason": final_reason,
        "recipients": recipients,
        "is_completed": is_completed,
        "is_cancelled": is_cancelled,
        "is_manual_or_failed": is_manual_or_failed,
        "err_summary": err_summary,
    }


async def sync_bshop_active_orders(bot, target_ref_id: str | None = None) -> dict[str, int]:
    """Thread/task-safe BShop order sync guarded by _bshop_sync_lock."""
    if _bshop_sync_lock.locked() and not target_ref_id:
        return {"checked": 0, "completed": 0, "partial": 0, "failed": 0, "in_progress": 0}
    async with _bshop_sync_lock:
        return await _sync_bshop_active_orders_inner(bot, target_ref_id=target_ref_id)


async def _sync_bshop_active_orders_inner(bot, target_ref_id: str | None = None) -> dict[str, int]:
    summary = {"checked": 0, "completed": 0, "partial": 0, "failed": 0, "in_progress": 0}
    if not is_bshop_configured(require_secret=False):
        return summary

    await ensure_kpay_column()
    norm_target = None
    if target_ref_id:
        clean_t = str(target_ref_id).strip()
        norm_target = clean_t if clean_t.startswith("#") else f"#{clean_t}"

    async with aiosqlite.connect(DB_PATH) as db:
        if norm_target:
            cur = await db.execute(
                """
                SELECT ref_id, roblox_user, robux_amount, supplier_order_number, COALESCE(supplier_status, ''),
                       COALESCE(delivered_robux, 0), COALESCE(supplier_sent_robux, 0),
                       COALESCE(supplier_synced_robux, 0), start_time
                FROM orders
                WHERE (UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?))
                  AND supplier = 'BSHOP'
                  AND COALESCE(supplier_order_number, '') != ''
                LIMIT 1
                """,
                (norm_target, norm_target.lstrip("#")),
            )
        else:
            cur = await db.execute(
                """
                SELECT ref_id, roblox_user, robux_amount, supplier_order_number, COALESCE(supplier_status, ''),
                       COALESCE(delivered_robux, 0), COALESCE(supplier_sent_robux, 0),
                       COALESCE(supplier_synced_robux, 0), start_time
                FROM orders
                WHERE supplier = 'BSHOP'
                  AND status IN ('PENDING', 'PARTIAL')
                  AND COALESCE(supplier_order_number, '') != ''
                  AND LOWER(COALESCE(supplier_status, '')) NOT IN ('completed', 'cancelled', 'canceled', 'refunded')
                ORDER BY start_time ASC
                """
            )
        rows = await cur.fetchall()

    if not rows:
        return summary

    ops_chat = await get_ops_chat_id()
    now_mono = time.monotonic()
    now_local = now_mmt()

    for idx, (ref_id, roblox_user, robux_amount, sup_no, prev_sup_status, cur_delivered, sup_sent, sup_synced, start_time_str) in enumerate(rows):
        prev_low = str(prev_sup_status or "").strip().lower()
        is_slow_tier = prev_low in ("failed", "failed_auto", "manual_review", "awaiting_manual", "needs_review")
        if not norm_target and is_slow_tier:
            if start_time_str:
                st_dt = parse_mmt(str(start_time_str))
                if st_dt is not None and (now_local - st_dt).total_seconds() > 48 * 3600:
                    continue
            if now_mono - _bshop_slow_poll_ts.get(ref_id, 0.0) < 60.0:
                continue

        if idx > 0 and not norm_target:
            await asyncio.sleep(0.55)

        if is_slow_tier:
            _bshop_slow_poll_ts[ref_id] = time.monotonic()

        summary["checked"] += 1
        try:
            detail = await bshop_get_order(sup_no)
        except BShopAPIError as e_get:
            if e_get.error_code == "ORDER_NOT_FOUND":
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute(
                        "UPDATE orders SET supplier_status = 'cancelled', supplier_error = ? WHERE ref_id = ?",
                        (f"{e_get.error_code}: {e_get.detail}"[:300], ref_id),
                    )
                    await db.commit()
                summary["failed"] += 1
                if ops_chat:
                    try:
                        await bot.send_message(
                            chat_id=ops_chat,
                            text=f"⚠️ BShop order <code>{html.escape(sup_no)}</code> for <code>{html.escape(ref_id)}</code> returned ORDER_NOT_FOUND.",
                            parse_mode="HTML",
                        )
                    except Exception:
                        pass
            else:
                summary["in_progress"] += 1
            continue
        except Exception:
            summary["in_progress"] += 1
            continue

        prog = _extract_bshop_progress(detail, int(robux_amount or 0))
        top_status = prog["top_status"]
        pt = prog["pt"]
        pt_state = prog["pt_state"]
        pt_sent = prog["pt_sent"]
        cross_day = prog["cross_day"]
        err_summary = prog["err_summary"]

        if prog["is_completed"]:
            _bshop_slow_poll_ts.pop(ref_id, None)
            _notified_bshop_failure_sigs.pop(ref_id, None)
            rem = max(0, int(robux_amount or 0) - int(cur_delivered or 0))
            chunk_target = int(sup_sent or rem or 0)
            unsynced_chunk = max(0, chunk_target - int(sup_synced or 0))
            trig = "BShop (Manual Review)" if is_slow_tier else "BShop Auto"

            if unsynced_chunk > 0 and unsynced_chunk < rem:
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute(
                        """
                        UPDATE orders
                        SET supplier_order_number = NULL,
                            supplier_status = NULL,
                            supplier_sent_robux = 0,
                            supplier_synced_robux = 0,
                            supplier_error = NULL,
                            idempotency_key = NULL
                        WHERE ref_id = ?
                        """,
                        (ref_id,),
                    )
                    await db.commit()
                ok_done, _, _ = await complete_order_by_ref(
                    bot, ref_id, triggered_by=trig, partial_amount=unsynced_chunk
                )
            else:
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute(
                        """
                        UPDATE orders
                        SET supplier_status = 'completed',
                            supplier_sent_robux = 0,
                            supplier_synced_robux = ?,
                            supplier_error = NULL
                        WHERE ref_id = ?
                        """,
                        (max(int(sup_synced or 0), pt_sent), ref_id),
                    )
                    await db.commit()
                ok_done, _, _ = await complete_order_by_ref(bot, ref_id, triggered_by=trig)
            if ok_done:
                summary["completed"] += 1
            continue

        order_target = int(sup_sent or robux_amount or 0)
        if pt_sent > int(sup_synced or 0) and 0 < pt_sent < order_target:
            delta_sent = pt_sent - int(sup_synced or 0)
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE orders SET supplier_status = ?, supplier_synced_robux = ?, supplier_error = NULL WHERE ref_id = ?",
                    (pt_state or "partial", pt_sent, ref_id),
                )
                await db.commit()
            ok_part, _, _ = await complete_order_by_ref(
                bot, ref_id, triggered_by="BShop Partial (Limit)", partial_amount=delta_sent
            )
            if ok_part:
                summary["partial"] += 1
            sup_synced = pt_sent
            cur_delivered = int(cur_delivered or 0) + delta_sent

        if prog["is_cancelled"]:
            _bshop_slow_poll_ts.pop(ref_id, None)
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE orders SET supplier_status = 'cancelled', supplier_error = ? WHERE ref_id = ?",
                    (err_summary[:300], ref_id),
                )
                await db.commit()
            summary["failed"] += 1
            sig = f"cancelled|{err_summary}"
            if ops_chat and _notified_bshop_failure_sigs.get(ref_id) != sig:
                _notified_bshop_failure_sigs[ref_id] = sig
                try:
                    kb = InlineKeyboardMarkup([[
                        InlineKeyboardButton("✅ Mark Done Manually", callback_data=f"fulfill_{ref_id}"),
                    ]])
                    await bot.send_message(
                        chat_id=ops_chat,
                        text=(
                            f"↩️ <b>BShop Order Cancelled / Refunded</b>\n"
                            f"• <b>AShop:</b> <code>{html.escape(ref_id)}</code> (<code>{html.escape(roblox_user or '')}</code> - {robux_amount:,} R$)\n"
                            f"• <b>BShop:</b> <code>{html.escape(sup_no)}</code> (<i>{html.escape(top_status or pt_state)}</i>)\n"
                            f"• <b>Detail:</b> {html.escape(err_summary)}\n"
                            f"<i>Delivered locally: {int(cur_delivered or 0):,}/{robux_amount:,} R$.</i>"
                        ),
                        parse_mode="HTML",
                        reply_markup=kb,
                    )
                except Exception:
                    pass
            continue

        if prog["is_manual_or_failed"]:
            _bshop_slow_poll_ts[ref_id] = time.monotonic()
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE orders SET supplier_status = 'manual_review', supplier_error = ? WHERE ref_id = ?",
                    (err_summary[:300], ref_id),
                )
                await db.commit()
            summary["failed"] += 1
            sig = f"review|{top_status}|{pt_state}|{err_summary}"
            if ops_chat and _notified_bshop_failure_sigs.get(ref_id) != sig:
                _notified_bshop_failure_sigs[ref_id] = sig
                try:
                    kb = InlineKeyboardMarkup([
                        [
                            InlineKeyboardButton("🔄 Check BShop", callback_data=f"bshop_check_{ref_id}"),
                            InlineKeyboardButton("↩️ Cancel & Refund", callback_data=f"bshop_cancel_{ref_id}"),
                        ],
                        [
                            InlineKeyboardButton("✅ Mark Done Manually", callback_data=f"fulfill_{ref_id}"),
                        ],
                    ])
                    await bot.send_message(
                        chat_id=ops_chat,
                        text=(
                            f"⚠️ <b>BShop Needs Attention / Manual Review</b>\n"
                            f"• <b>AShop:</b> <code>{html.escape(ref_id)}</code> (<code>{html.escape(roblox_user or '')}</code> - {robux_amount:,} R$)\n"
                            f"• <b>BShop:</b> <code>{html.escape(sup_no)}</code> (<i>{html.escape(top_status or pt_state)}</i>)\n"
                            f"• <b>Progress:</b> <code>{pt_sent:,} R$ sent</code> | <b>Reason:</b> {html.escape(err_summary)}\n"
                            f"<i>Bot is still watching every 60s and will auto-complete if BShop finishes manually.</i>"
                        ),
                        parse_mode="HTML",
                        reply_markup=kb,
                    )
                except Exception:
                    pass
            continue

        new_state = pt_state or top_status or prev_sup_status or "processing"
        if new_state != prev_sup_status:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "UPDATE orders SET supplier_status = ? WHERE ref_id = ?",
                    (new_state, ref_id),
                )
                await db.commit()

        if cross_day > 0 and sup_no not in _notified_bshop_cross_day:
            _notified_bshop_cross_day.add(sup_no)
            if ops_chat:
                tot_amt = int(pt.get("amount_total") or robux_amount or 0)
                try:
                    await bot.send_message(
                        chat_id=ops_chat,
                        text=(
                            f"⏳ <b>BShop Daily Limit Split</b> (<code>{html.escape(ref_id)}</code>)\n"
                            f"• Sent so far: <b>{pt_sent:,} / {tot_amt:,} R$</b>\n"
                            f"• Waiting for next Roblox limit window (<code>{html.escape(sup_no)}</code>)."
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass

        summary["in_progress"] += 1

    return summary


async def check_bshop_balance_and_ledger(bot) -> dict[str, Any]:
    """Polls BShop balance and recent wallet ledger for low-balance and top-up/refund notifications."""
    global _bshop_low_bal_alert_ts
    out: dict[str, Any] = {"ok": False, "balance_mmk": None, "low_alert_sent": False, "tx_alerts": 0}
    if not is_bshop_configured(require_secret=False):
        return out

    ops_chat = await get_ops_chat_id()
    bal_res, tx_res, thresh_raw, notified_flag, last_tx_id = await asyncio.gather(
        bshop_get_balance(),
        bshop_get_balance_transactions(limit=8),
        get_config("bshop_low_balance_mmk", "15000"),
        get_config("bshop_low_balance_notified", "0"),
        get_config("bshop_last_tx_id", ""),
        return_exceptions=True,
    )
    if isinstance(bal_res, Exception) or not isinstance(bal_res, dict):
        return out

    try:
        threshold = max(0, int(float(thresh_raw or 15000)))
    except Exception:
        threshold = 15000

    dealer = bal_res.get("dealer") or {}
    bal_mmk = float(dealer.get("balance_mmk") or 0)
    out["ok"] = True
    out["balance_mmk"] = bal_mmk

    now_mono = time.monotonic()
    if threshold > 0 and bal_mmk < threshold:
        should_notify = (str(notified_flag) != "1") or ((now_mono - _bshop_low_bal_alert_ts) >= 6 * 3600)
        act_chat = (await get_action_chat_id()) or ops_chat
        if should_notify and act_chat:
            _bshop_low_bal_alert_ts = now_mono
            await set_config("bshop_low_balance_notified", "1")
            out["low_alert_sent"] = True
            try:
                await bot.send_message(
                    chat_id=act_chat,
                    text=(
                        f"💸 <b>BShop Balance Low Warning</b>\n\n"
                        f"• <b>Current Balance:</b> <code>{bal_mmk:,.0f} MMK</code>\n"
                        f"• <b>Alert Threshold:</b> <code>{threshold:,} MMK</code>\n"
                        f"<i>Top up your BShop dealer wallet to avoid failed auto-dispatches (change via /bshoplimit).</i>"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
    elif str(notified_flag) == "1" and bal_mmk >= threshold + 5000:
        await set_config("bshop_low_balance_notified", "0")
        _bshop_low_bal_alert_ts = 0.0

    if isinstance(tx_res, dict):
        tx_list = tx_res.get("transactions") or tx_res.get("items") or tx_res.get("ledger") or []
        if isinstance(tx_list, list) and tx_list:
            def _tx_key(t: dict) -> str:
                return str(t.get("id") or t.get("tx_id") or t.get("transaction_id") or t.get("reference") or t.get("created_at") or "").strip()

            newest_id = _tx_key(tx_list[0])
            if newest_id:
                if not str(last_tx_id or "").strip():
                    await set_config("bshop_last_tx_id", newest_id)
                elif newest_id != str(last_tx_id).strip():
                    new_txs = []
                    for item in tx_list:
                        tk = _tx_key(item)
                        if not tk or tk == str(last_tx_id).strip():
                            break
                        new_txs.append(item)

                    for item in reversed(new_txs):
                        tx_type = str(item.get("type") or item.get("entry_type") or item.get("kind") or "").strip().lower()
                        amt = float(item.get("amount_mmk") or item.get("delta_mmk") or item.get("amount") or 0)
                        desc = str(item.get("description") or item.get("note") or item.get("reason") or tx_type or "Credit").strip()
                        is_credit = amt > 0 or any(k in tx_type for k in ("topup", "top_up", "deposit", "refund", "credit"))
                        if is_credit and abs(amt) > 0 and ops_chat:
                            out["tx_alerts"] += 1
                            try:
                                await bot.send_message(
                                    chat_id=ops_chat,
                                    text=(
                                        f"💰 <b>BShop Wallet Credited</b>\n\n"
                                        f"• <b>Added:</b> <code>+{abs(amt):,.0f} MMK</code>\n"
                                        f"• <b>Type:</b> <code>{html.escape(tx_type or 'credit')}</code> — {html.escape(desc[:120])}\n"
                                        f"• <b>New Balance:</b> <code>{bal_mmk:,.0f} MMK</code>"
                                    ),
                                    parse_mode="HTML",
                                )
                            except Exception:
                                pass
                    await set_config("bshop_last_tx_id", newest_id)

    return out


async def render_bshop_order_check_view(bot, ref_arg: str) -> tuple[str, InlineKeyboardMarkup | None]:
    """Fetches live BShop order detail, syncs local status if changed, and builds an admin inspect card."""
    if not is_bshop_configured(require_secret=False):
        return "⚠️ BShop API is not configured.", None

    clean_arg = (ref_arg or "").strip()
    norm_ref = clean_arg if clean_arg.startswith("#") else f"#{clean_arg}"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT ref_id, roblox_user, robux_amount, COALESCE(delivered_robux, 0), status, supplier_order_number, COALESCE(supplier_status, '') "
            "FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) OR UPPER(COALESCE(supplier_order_number, '')) = UPPER(?) LIMIT 1",
            (norm_ref, norm_ref.lstrip("#"), clean_arg),
        )
        row = await cur.fetchone()
    if not row or not row[5]:
        return f"❌ No BShop order linked to <code>{html.escape(clean_arg)}</code>.", None

    ref_id, roblox_user, robux_amount, cur_delivered, local_status, sup_no, sup_status = row
    await sync_bshop_active_orders(bot, target_ref_id=ref_id)
    try:
        detail = await bshop_get_order(sup_no)
    except BShopAPIError as e_b:
        return f"❌ BShop check failed for <code>{html.escape(sup_no)}</code>: {html.escape(e_b.friendly_message())}", None
    except Exception as e_b:
        return f"❌ BShop check error: <code>{html.escape(str(e_b))}</code>", None

    prog = _extract_bshop_progress(detail, int(robux_amount or 0))
    pt = prog["pt"]
    rec_lines = []
    for rec in prog["recipients"][:10]:
        ru = rec.get("recipient_username") or rec.get("username") or "user"
        ra = int(rec.get("amount_robux") or 0)
        rs = int(rec.get("amount_sent") or 0)
        pst = rec.get("plus_state") or rec.get("status") or "?"
        r_err = f" — {rec.get('error_message')}" if rec.get("error_message") else ""
        rec_lines.append(f"  • <code>@{html.escape(str(ru))}</code>: {rs:,}/{ra:,} R$ [<i>{html.escape(str(pst))}</i>]{html.escape(r_err)}")

    rec_blk = "\n" + "\n".join(rec_lines) if rec_lines else ""
    rem_rbx = pt.get("remaining_robux")
    rem_str = f"{int(rem_rbx):,} R$" if rem_rbx is not None else "N/A"
    msg = (
        f"🔍 <b>BShop Live Status:</b> <code>{html.escape(ref_id)}</code>\n\n"
        f"• <b>BShop Order:</b> <code>{html.escape(sup_no)}</code>\n"
        f"• <b>Status:</b> <code>{html.escape(prog['top_status'] or 'unknown')}</code> (Plus: <code>{html.escape(prog['pt_state'] or 'N/A')}</code>)\n"
        f"• <b>Sent / Total:</b> <code>{prog['pt_sent']:,} / {int(robux_amount or 0):,} R$</code> (Remaining: <code>{rem_str}</code>)\n"
        f"• <b>Local Order:</b> <code>{html.escape(local_status)}</code> ({int(cur_delivered or 0):,}/{int(robux_amount or 0):,} R$)"
        f"{rec_blk}"
    )
    if prog["err_summary"] and prog["is_manual_or_failed"]:
        msg += f"\n• <b>Note:</b> {html.escape(prog['err_summary'])}"

    kb = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔄 Refresh", callback_data=f"bshop_check_{ref_id}"),
            InlineKeyboardButton("↩️ Cancel & Refund", callback_data=f"bshop_cancel_{ref_id}"),
        ],
        [
            InlineKeyboardButton("✅ Mark Done Manually", callback_data=f"fulfill_{ref_id}"),
        ],
    ])
    return msg, kb


async def cancel_bshop_order_by_ref(bot, ref_arg: str) -> tuple[bool, str]:
    """Cancels waiting Plus recipient(s) on BShop and refunds the unsent balance, handling 409 PLUS_BEING_SENT."""
    if not is_bshop_configured(require_secret=True):
        return False, "⚠️ Missing <code>BSHOP_WHOLESALE_SECRET</code>."

    clean_arg = (ref_arg or "").strip()
    norm_ref = clean_arg if clean_arg.startswith("#") else f"#{clean_arg}"
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT ref_id, supplier_order_number FROM orders "
            "WHERE (UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) OR UPPER(COALESCE(supplier_order_number, '')) = UPPER(?)) "
            "AND supplier = 'BSHOP' AND COALESCE(supplier_order_number, '') != '' LIMIT 1",
            (norm_ref, norm_ref.lstrip("#"), clean_arg),
        )
        row = await cur.fetchone()
    if not row:
        return False, f"❌ No active BShop order found for <code>{html.escape(clean_arg)}</code>."

    ref_id, sup_no = row
    try:
        res = await bshop_cancel_order(sup_no)
    except BShopAPIError as e_c:
        if e_c.error_code == "PLUS_BEING_SENT":
            return False, (
                f"⏳ <b>Cannot Cancel <code>{html.escape(sup_no)}</code></b>\n"
                f"BShop staff have already started sending this order manually (<code>PLUS_BEING_SENT</code>).\n"
                f"<i>The bot will continue watching until it finishes.</i>"
            )
        return False, f"❌ BShop cancel rejected (<code>{html.escape(e_c.error_code)}</code>): {html.escape(e_c.friendly_message())}"
    except Exception as e_c:
        return False, f"❌ BShop cancel error: <code>{html.escape(str(e_c))}</code>"

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE orders SET supplier_status = 'cancelled', supplier_error = 'Cancelled via admin' WHERE ref_id = ?",
            (ref_id,),
        )
        await db.commit()

    refunded_mmk = float(res.get("refunded_mmk") or res.get("refund_amount_mmk") or 0)
    new_bal = float(res.get("new_balance_mmk") or 0)
    ref_line = f"• <b>Refunded:</b> <code>{refunded_mmk:,.0f} MMK</code>\n" if refunded_mmk else ""
    bal_line = f"• <b>New Balance:</b> <code>{new_bal:,.0f} MMK</code>\n" if new_bal else ""
    return True, (
        f"↩️ <b>BShop Order Cancelled:</b> <code>{html.escape(ref_id)}</code> (<code>{html.escape(sup_no)}</code>)\n"
        f"{ref_line}{bal_line}"
        f"<i>Local AShop order kept active so you can deliver manually or re-send later.</i>"
    )


async def render_bshop_recent_orders_view() -> tuple[str, InlineKeyboardMarkup]:
    back_kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("⬅️ Back to /bshop", callback_data="bshop_refresh"),
        InlineKeyboardButton("🔄 Refresh", callback_data="bshop_recent_orders"),
    ]])
    try:
        res = await bshop_list_orders(limit=10)
    except BShopAPIError as e_l:
        return f"❌ Failed to load BShop orders: {html.escape(e_l.friendly_message())}", back_kb
    orders_list = res.get("orders") or res.get("items") or []
    if not orders_list:
        return "📜 <b>Recent BShop Orders</b>\n\n<i>No recent orders found.</i>", back_kb
    lines = ["📜 <b>Recent BShop Orders (Last 10)</b>\n"]
    for o in orders_list[:10]:
        ono = o.get("order_number") or "?"
        ost = o.get("status") or "?"
        chan = o.get("delivery_channel") or "?"
        rbx = o.get("total_robux") or o.get("amount_robux") or "?"
        mmk = o.get("total_amount_mmk") or o.get("amount_mmk") or 0
        lines.append(f"• <code>{html.escape(str(ono))}</code> [{html.escape(str(chan))}] — <b>{html.escape(str(ost))}</b> ({rbx} R$ · {float(mmk):,.0f} Ks)")
    return "\n".join(lines), back_kb


async def render_bshop_ledger_view() -> tuple[str, InlineKeyboardMarkup]:
    back_kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("⬅️ Back to /bshop", callback_data="bshop_refresh"),
        InlineKeyboardButton("🔄 Refresh", callback_data="bshop_ledger"),
    ]])
    try:
        res = await bshop_get_balance_transactions(limit=10)
    except BShopAPIError as e_l:
        return f"❌ Failed to load BShop ledger: {html.escape(e_l.friendly_message())}", back_kb
    txs = res.get("transactions") or res.get("items") or res.get("ledger") or []
    if not txs:
        return "💳 <b>BShop Wallet Ledger</b>\n\n<i>No transactions found.</i>", back_kb
    lines = ["💳 <b>BShop Wallet Ledger (Last 10)</b>\n"]
    for t in txs[:10]:
        ttype = str(t.get("type") or t.get("entry_type") or "tx")
        amt = float(t.get("amount_mmk") or t.get("delta_mmk") or t.get("amount") or 0)
        sign = "+" if amt > 0 else ""
        desc = str(t.get("description") or t.get("note") or "")[:40]
        lines.append(f"• <code>{sign}{amt:,.0f} Ks</code> [<i>{html.escape(ttype)}</i>] {html.escape(desc)}")
    return "\n".join(lines), back_kb


async def cmd_bshop_check(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/bshopcheck #ORD-REF</code> (or BShop order number)",
            parse_mode="HTML",
        )
        return
    msg, kb = await render_bshop_order_check_view(context.bot, args[0])
    await update.message.reply_text(msg, parse_mode="HTML", reply_markup=kb)


async def cmd_bshop_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/bshopcancel #ORD-REF</code>",
            parse_mode="HTML",
        )
        return
    _, msg = await cancel_bshop_order_by_ref(context.bot, args[0])
    await update.message.reply_text(msg, parse_mode="HTML")


async def cmd_bshop_limit(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        cur = await get_config("bshop_low_balance_mmk", "15000")
        await update.message.reply_text(
            f"💸 <b>BShop Low-Balance Alert Threshold:</b> <code>{int(float(cur)):,} MMK</code>\n"
            f"<i>Change with:</i> <code>/bshoplimit 20000</code> (or <code>0</code> to disable)",
            parse_mode="HTML",
        )
        return
    raw_num = args[0].replace(",", "").strip()
    if not raw_num.isdigit():
        await update.message.reply_text("⚠️ Enter a valid MMK amount (e.g., <code>/bshoplimit 15000</code>).", parse_mode="HTML")
        return
    val = int(raw_num)
    await set_config("bshop_low_balance_mmk", str(val))
    await set_config("bshop_low_balance_notified", "0")
    await update.message.reply_text(
        f"✅ BShop low-balance alert threshold set to <code>{val:,} MMK</code>.",
        parse_mode="HTML",
    )


async def cmd_bshop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    text_view, markup_view = await render_bshop_status_view()
    await update.message.reply_text(text_view, parse_mode="HTML", reply_markup=markup_view)


async def cmd_bshop_send(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    target_ref, partial_amount = parse_done_args(context.args or [])
    if not target_ref:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/bshopsend #ORD-REF [amount]</code>\n<i>Example:</i> <code>/bshopsend #ORD-20261128-1234 500</code>",
            parse_mode="HTML",
        )
        return
    wait_msg = await update.message.reply_text("🤖 Checking BShop Plus availability &amp; dispatching...", parse_mode="HTML")
    _, res_msg = await submit_order_to_bshop(context.bot, target_ref, partial_amount=partial_amount)
    await wait_msg.edit_text(res_msg, parse_mode="HTML")


# ==========================================
# MINI APP ADMIN CONFIG & CHECKOUT APPROVALS
# ==========================================
async def cmd_setkpayphone(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if len(args) < 2 or args[0].lower() not in ("friend", "partner", "fr", "me", "admin"):
        f_ph = await get_config("friend_kpay_phone", "") or "Not set"
        m_ph = await get_config("my_kpay_phone", "") or "Not set"
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/setkpayphone &lt;friend|me&gt; &lt;phone&gt;</code>\n"
            f"• Partner: <code>{html.escape(f_ph)}</code>\n"
            f"• Admin: <code>{html.escape(m_ph)}</code>",
            parse_mode="HTML",
        )
        return
    who = args[0].lower()
    phone = " ".join(args[1:]).strip()
    key = "friend_kpay_phone" if who in ("friend", "partner", "fr") else "my_kpay_phone"
    lbl = await get_partner_name() if key == "friend_kpay_phone" else await get_kpay_label("ME")
    await set_config(key, phone)
    await update.message.reply_text(
        f"✅ Updated <b>{html.escape(lbl)}</b> KPay Phone to <code>{html.escape(phone)}</code>",
        parse_mode="HTML",
    )


async def cmd_setkpayqr(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args or args[0].lower() not in ("friend", "partner", "fr", "me", "admin"):
        f_qr = "SET ✅" if (await get_config("friend_kpay_qr_file_id", "")).strip() else "Missing"
        m_qr = "SET ✅" if (await get_config("my_kpay_qr_file_id", "")).strip() else "Missing"
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> Reply to a KPay QR image with <code>/setkpayqr friend</code> or <code>/setkpayqr me</code>.\n"
            f"• Partner QR: <b>{f_qr}</b>\n"
            f"• Admin QR: <b>{m_qr}</b>",
            parse_mode="HTML",
        )
        return
    photo_id = _get_replied_photo_id(update.message)
    if not photo_id:
        await update.message.reply_text("⚠️ Reply directly to a KPay QR photo message.", parse_mode="HTML")
        return
    who = args[0].lower()
    key = "friend_kpay_qr_file_id" if who in ("friend", "partner", "fr") else "my_kpay_qr_file_id"
    lbl = await get_partner_name() if key == "friend_kpay_qr_file_id" else await get_kpay_label("ME")
    await set_config(key, photo_id)
    await update.message.reply_text(
        f"✅ Saved <b>{html.escape(lbl)}</b> KPay QR image for Mini App checkout.",
        parse_mode="HTML",
    )


async def cmd_setstock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    valid_items = ("plus", "gp", "group", "gc", "gc1000", "giftcard", "1000gc", "gc500", "giftcard500", "500gc")
    if len(args) < 2 or args[0].lower() not in valid_items:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/setstock &lt;plus|gp|gc500|gc1000&gt; &lt;on|off|preorder|unlimited|NUMBER&gt;</code>\n"
            "<i>Examples:</i> <code>/setstock gc500 5</code> · <code>/setstock gc1000 9</code> (<code>gc</code> also updates 1,000 R$ cards)",
            parse_mode="HTML",
        )
        return
    item = args[0].lower()
    raw_val = args[1].lower().replace(",", "")
    if item == "plus":
        key, qty_key, mode_key, label = "toggle_plus_in_stock", "stock_qty_plus", "stock_mode_plus", "Plus Transfer"
    elif item in ("gp", "group"):
        key, qty_key, mode_key, label = "toggle_gp_in_stock", "stock_qty_gp", "stock_mode_gp", "Group Payout"
    elif item in ("gc500", "giftcard500", "500gc"):
        key, qty_key, mode_key, label = "toggle_gc_500_available", "stock_qty_gc_500", "stock_mode_gc_500", "500 R$ Gift Card"
    else:
        key, qty_key, mode_key, label = "toggle_gc_available", "stock_qty_gc", "stock_mode_gc", "1,000 R$ Gift Card"

    if raw_val == "preorder":
        await set_config(key, "1")
        await set_config(mode_key, "preorder")
        await update.message.reply_text(f"✅ <b>{label}</b> set to <b>PRE-ORDER 🟡</b>.", parse_mode="HTML")
        return
    if raw_val in ("on", "1", "unlimited", "inf"):
        await set_config(key, "1")
        await set_config(mode_key, "in_stock")
        if raw_val in ("unlimited", "inf"):
            await set_config(qty_key, "-1")
            await update.message.reply_text(f"✅ <b>{label}</b> set to <b>IN STOCK (Unlimited) 🟢</b>.", parse_mode="HTML")
        else:
            await update.message.reply_text(f"✅ <b>{label}</b> stock is now <b>IN STOCK 🟢</b>.", parse_mode="HTML")
        return
    if raw_val in ("off", "0"):
        await set_config(key, "0")
        await set_config(qty_key, "0")
        await set_config(mode_key, "out_of_stock")
        await update.message.reply_text(f"✅ <b>{label}</b> stock is now <b>OUT OF STOCK 🔴</b>.", parse_mode="HTML")
        return
    if raw_val.isdigit():
        q = int(raw_val)
        await set_config(qty_key, str(q))
        await set_config(key, "1" if q > 0 else "0")
        await set_config(mode_key, "in_stock" if q > 0 else "out_of_stock")
        status_lbl = f"IN STOCK ({q:,} units) 🟢" if q > 0 else "OUT OF STOCK 🔴"
        await update.message.reply_text(f"✅ <b>{label}</b> set to <b>{status_lbl}</b>.", parse_mode="HTML")
        return
    await update.message.reply_text("⚠️ Value must be <code>on</code>, <code>off</code>, <code>preorder</code>, <code>unlimited</code>, or a number.", parse_mode="HTML")


async def cmd_setminiapp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        cur_u = await get_config("miniapp_url", "") or "Not set"
        en = await get_config("toggle_miniapp_enabled", "1") == "1"
        await update.message.reply_text(
            f"📱 <b>Mini App Settings</b>\n"
            f"• URL: <code>{html.escape(cur_u)}</code>\n"
            f"• Status: <b>{'ENABLED 🟢' if en else 'PAUSED 🔴'}</b>\n\n"
            f"<b>Usage:</b> <code>/setminiapp https://app.ashopmyanmar.com</code> or <code>/setminiapp off</code> / <code>on</code>",
            parse_mode="HTML",
        )
        return
    arg = args[0].strip()
    if arg.lower() in ("off", "0", "disable"):
        await set_config("toggle_miniapp_enabled", "0")
        await update.message.reply_text("🔴 Mini App store paused.", parse_mode="HTML")
        return
    if arg.lower() in ("on", "1", "enable"):
        await set_config("toggle_miniapp_enabled", "1")
        await update.message.reply_text("🟢 Mini App store enabled.", parse_mode="HTML")
        return
    if not is_valid_http_url(arg) or not arg.lower().startswith("https://"):
        await update.message.reply_text("❌ Telegram Mini App URL must start with <code>https://</code>.", parse_mode="HTML")
        return
    await set_config("miniapp_url", arg)
    await set_config("toggle_miniapp_enabled", "1")
    await update.message.reply_text(f"✅ Mini App URL set to <code>{html.escape(arg)}</code> and enabled.", parse_mode="HTML")


_fallback_http_client: httpx.AsyncClient | None = None


def _get_fallback_http_client() -> httpx.AsyncClient:
    global _fallback_http_client
    if _fallback_http_client is None or _fallback_http_client.is_closed:
        _fallback_http_client = httpx.AsyncClient(
            timeout=12.0,
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )
    return _fallback_http_client


class _HttpBotFallback:
    """Minimal Bot API HTTP shim used when an order is auto-approved outside the polling Bot instance."""

    def __init__(self, token: str):
        self._base = f"https://api.telegram.org/bot{token}"

    async def _post(self, method: str, payload: dict) -> dict | None:
        if not BOT_TOKEN:
            return None
        client = _get_fallback_http_client()
        resp = await client.post(f"{self._base}/{method}", json=payload)
        if resp.status_code == 200:
            return resp.json()
        return None

    async def send_message(self, chat_id, text, parse_mode="HTML", reply_markup=None, **kwargs):
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}
        if reply_markup is not None and hasattr(reply_markup, "to_dict"):
            payload["reply_markup"] = reply_markup.to_dict()
        elif isinstance(reply_markup, dict):
            payload["reply_markup"] = reply_markup
        if kwargs.get("business_connection_id"):
            payload["business_connection_id"] = kwargs["business_connection_id"]
        if kwargs.get("disable_web_page_preview"):
            payload["disable_web_page_preview"] = True
        return await self._post("sendMessage", payload)

    async def send_photo(self, chat_id, photo, caption=None, parse_mode="HTML", reply_markup=None, **kwargs):
        if isinstance(photo, str):
            payload: dict[str, Any] = {"chat_id": chat_id, "photo": photo}
            if caption:
                payload["caption"] = caption
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if reply_markup is not None and hasattr(reply_markup, "to_dict"):
                payload["reply_markup"] = reply_markup.to_dict()
            if kwargs.get("business_connection_id"):
                payload["business_connection_id"] = kwargs["business_connection_id"]
            return await self._post("sendPhoto", payload)
        return None


def build_support_reply_dm_payload(ref_id: str, miniapp_url: str) -> tuple[str, InlineKeyboardMarkup | None]:
    """
    Returns (html_text, reply_markup) for customer support notifications without quoting
    admin reply text; tapping opens directly into the order chat inside the Mini App.
    """
    clean_ref = (ref_id or "").strip().upper()
    text = (
        f"💬 <b>AShop Support Reply · <code>{html.escape(clean_ref)}</code></b>\n\n"
        f"<i>Tap below to open this chat and view the reply inside AShop.</i>"
    )
    markup = None
    url = (miniapp_url or "").strip()
    if is_valid_http_url(url) and url.startswith("https://"):
        sep = "&" if "?" in url else "?"
        start_val = re.sub(r"[^A-Za-z0-9_-]", "", f"chat_{clean_ref.lstrip('#')}")[:64]
        deep_url = f"{url}{sep}startapp={start_val}"
        markup = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Open Chat in App", web_app=WebAppInfo(url=deep_url))]])
    return text, markup


async def _resolve_miniapp_checkout_warnings(db: aiosqlite.Connection, checkout_id: str, ver_json: str) -> list[str]:
    summary = json.loads(ver_json or "{}")
    warnings = list(summary.get("warnings") or [])
    if not warnings and int(summary.get("detected_total_mmk") or 0) == 0:
        warnings.append("AMOUNT_NOT_DETECTED")
    return warnings


async def approve_miniapp_checkout(
    bot,
    checkout_id: str,
    actor_id: int,
    actor_name: str,
    auto_bshop: bool = False,
    force_confirm: bool = False,
    overpayment_change_mmk: int = 0,
) -> dict:
    """
    Atomically approves a PENDING_REVIEW Mini App checkout, creates linked order rows,
    logs ORDER_ADD debt entries, optionally credits verified overpayment change to AShop Wallet,
    dispatches cards, and optionally submits Plus items to BShop.
    """
    cid = checkout_id.strip().upper()
    try:
        from miniapp_api import await_pending_receipt_scans
        await await_pending_receipt_scans(cid)
    except Exception:
        pass
    now_dt = datetime.datetime.now(MMT_TZ)
    now_iso = now_dt.isoformat()
    today_str = now_dt.strftime("%Y%m%d")
    active_bot = bot or (_HttpBotFallback(BOT_TOKEN) if BOT_TOKEN else None)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute(
                """
                SELECT tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                       paid_to, items_json, verification_summary_json,
                       COALESCE(business_connection_id, ''), COALESCE(source, 'MINIAPP'),
                       COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                       COALESCE(creator_code, '')
                FROM miniapp_checkouts WHERE checkout_id = ?
                """,
                (cid,),
            )
            row = await cur.fetchone()
            if not row:
                await db.rollback()
                return {"status": "not_found"}

            (
                tg_uid, tg_uname, tg_fname, st, quoted_total, paid_to,
                items_json, ver_json, b_conn_id, order_source, w_used, c_used,
                checkout_creator_code,
            ) = row
            checkout_creator_code = str(checkout_creator_code or "").strip().upper()
            order_source = (order_source or "MINIAPP").strip().upper()
            b_conn_id = (b_conn_id or "").strip()
            wallet_used = max(int(w_used or 0), int(c_used or 0))
            quoted_int = int(quoted_total or 0)

            if st != "PENDING_REVIEW":
                await db.rollback()
                return {"status": "already_handled", "current_status": st}

            is_pure_wallet = quoted_int == 0 and wallet_used > 0
            if not is_pure_wallet:
                warnings = await _resolve_miniapp_checkout_warnings(db, cid, ver_json)
                if warnings and not force_confirm:
                    await db.rollback()
                    return {"status": "needs_confirm", "warnings": warnings, "summary": json.loads(ver_json or "{}")}

            summary_obj = json.loads(ver_json or "{}")
            detected_total = int(summary_obj.get("detected_total_mmk") or 0)
            requested_change = max(0, int(overpayment_change_mmk or 0))
            actual_change = 0
            if requested_change > 0 and detected_total > quoted_int:
                max_verified_excess = max(0, detected_total - quoted_int)
                actual_change = min(requested_change, max_verified_excess, 500000)

            cur_upd = await db.execute(
                """
                UPDATE miniapp_checkouts
                SET status = 'APPROVED', reviewed_by = ?, review_note = ?, overpayment_credited_mmk = ?, updated_at = ?
                WHERE checkout_id = ? AND status = 'PENDING_REVIEW'
                """,
                (int(actor_id), f"Approved by {actor_name}", actual_change, now_iso, cid),
            )
            if cur_upd.rowcount != 1:
                await db.rollback()
                return {"status": "already_handled", "current_status": st}

            if actual_change > 0:
                await credit_wallet_mmk(
                    db, int(tg_uid), actual_change, "CHANGE_CREDIT",
                    ref_id=cid, note=f"Overpayment change for {cid}",
                )

            cur_rec = await db.execute(
                "SELECT tg_file_id, resolved_txn_id, COALESCE(qr_raw, '') FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1 ORDER BY id ASC",
                (cid,),
            )
            rec_rows = await cur_rec.fetchall()
            joined_pids = ",".join(r[0] for r in rec_rows if r[0])
            joined_txns = ",".join(dict.fromkeys(r[1] for r in rec_rows if r[1])) or None
            unique_qr_raws = list(dict.fromkeys(str(r[2]).strip() for r in rec_rows if str(r[2] or "").strip()))
            ma_qr_keys = [k for k in (cache_qr_payload(q) for q in unique_qr_raws) if k]
            ma_qr_key = ma_qr_keys[0] if ma_qr_keys else ""

            items = json.loads(items_json or "[]")
            cust_label = (tg_uname or tg_fname or str(tg_uid)).lstrip("@")
            order_paid_to = "WALLET" if is_pure_wallet else paid_to
            created_orders = []
            depleted_methods: list[str] = []
            # Deduct finite configured stock quantities atomically on approval
            for it in items:
                m_it = str(it.get("method") or "PLUS").upper()
                stock_bucket = resolve_stock_bucket(
                    m_it,
                    product_id=str(it.get("product_id") or ""),
                    gc_robux_per_card=int(it.get("gc_robux_per_card") or 0),
                    item_label=str(it.get("item_label") or it.get("title_en") or ""),
                )
                units = normalize_stock_units(stock_bucket, int(it.get("amount") or 0))
                if units > 0:
                    st_res = await adjust_method_stock_qty(db, stock_bucket, -units)
                    if st_res and st_res[0] > 0 and st_res[1] == 0:
                        dep_lbl = (
                            "500 R$ Gift Card"
                            if stock_bucket == "GIFTCARD_500"
                            else "1,000 R$ Gift Card"
                            if stock_bucket == "GIFTCARD"
                            else stock_bucket
                        )
                        depleted_methods.append(dep_lbl)

            for idx, it in enumerate(items):
                method = str(it.get("method") or "PLUS").upper()
                rblx_u = str(it.get("roblox_username") or "N/A")
                raw_amt = int(it.get("amount") or 0)
                bonus_r = 0
                promo_tag_val = ""
                if method == "GIFTCARD":
                    per_card = int(
                        it.get("gc_robux_per_card")
                        or (500 if str(it.get("product_id") or "") == "robux-giftcard-500" else DEFAULT_GIFTCARD_ROBUX)
                    )
                    amt = (raw_amt * per_card) if (0 < raw_amt <= 20) else raw_amt
                elif method == "BF_GAMEPASS":
                    amt = int(it.get("gp_robux") or 0) or raw_amt
                elif method == "BLOXFRUIT":
                    amt = 0
                else:
                    amt = raw_amt
                    # +5% First App Order Robux Bonus (PLUS ONLY, atomic anti-account-switching guard)
                    raw_bonus = max(0, int(it.get("bonus_robux") or 0))
                    raw_ptag = str(it.get("promo_tag") or "").strip().upper()
                    if method == "PLUS" and raw_bonus > 0 and raw_ptag == "APP_FIRST_5PCT":
                        r_uid_it = int(it.get("roblox_user_id") or 0) or None
                        u_low_it = rblx_u.strip().lstrip("@").lower()
                        if r_uid_it is not None:
                            dup_claim = await (await db.execute(
                                """
                                SELECT 1 FROM app_first_bonus_claims
                                WHERE (tg_user_id = ? AND UPPER(checkout_id) != ?)
                                   OR roblox_username_lower = ?
                                   OR (roblox_user_id IS NOT NULL AND roblox_user_id = ?)
                                LIMIT 1
                                """,
                                (int(tg_uid), cid, u_low_it, r_uid_it),
                            )).fetchone()
                        else:
                            dup_claim = await (await db.execute(
                                """
                                SELECT 1 FROM app_first_bonus_claims
                                WHERE (tg_user_id = ? AND UPPER(checkout_id) != ?)
                                   OR roblox_username_lower = ?
                                LIMIT 1
                                """,
                                (int(tg_uid), cid, u_low_it),
                            )).fetchone()
                        if not dup_claim:
                            bonus_r = raw_bonus
                            promo_tag_val = "APP_FIRST_5PCT"
                if method == "BF_GAMEPASS":
                    item_lbl = str(it.get("item_label") or it.get("title_en") or "").strip()
                elif method == "GIFTCARD":
                    item_lbl = str(it.get("item_label") or format_giftcard_item_label(amt, short=False)).strip()
                elif method == "BLOXFRUIT":
                    item_lbl = str(it.get("bf_title") or it.get("title_en") or "").strip()
                else:
                    item_lbl = ""
                if it.get("is_preorder"):
                    if not promo_tag_val:
                        promo_tag_val = "PREORDER"
                    if item_lbl and not item_lbl.startswith("[PRE-ORDER]"):
                        item_lbl = f"[PRE-ORDER] {item_lbl}"
                    elif not item_lbl:
                        item_lbl = f"[PRE-ORDER] {method}"
                sale_p = int(it.get("sale_price") or 0)
                cost_p = int(it.get("cost_price") or 0)
                if method == "PLUS" and int(it.get("bonus_robux") or 0) > 0 and bonus_r == 0 and raw_amt > 0:
                    # Bonus was dropped due to duplicate claim; scale cost back to base amount
                    base_ratio = raw_amt / float(raw_amt + int(it.get("bonus_robux") or 0))
                    cost_p = int(round(cost_p * base_ratio))
                delivered_amt = amt + bonus_r
                bf_aid = int(it.get("bf_account_id") or 0) if method == "BLOXFRUIT" else None
                bf_code = str(it.get("bf_account_code") or (f"BF-{bf_aid}" if bf_aid else "")) if method == "BLOXFRUIT" else ""
                bf_title = str(it.get("bf_title") or it.get("title_en") or "") if method == "BLOXFRUIT" else ""
                w_tier = str(it.get("warranty_tier") or "none") if method == "BLOXFRUIT" else "none"
                w_fee = int(it.get("warranty_fee_mmk") or 0) if method == "BLOXFRUIT" else 0
                c_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_p, cost_p, order_paid_to)
                item_txn = joined_txns if idx == 0 else None

                ref_id = ""
                for _ in range(6):
                    candidate_ref = f"#ORD-{today_str}-{random.randint(1000, 9999)}"
                    exists_cur = await db.execute("SELECT 1 FROM orders WHERE ref_id = ? LIMIT 1", (candidate_ref,))
                    if not await exists_cur.fetchone():
                        ref_id = candidate_ref
                        break
                if not ref_id:
                    ref_id = f"#ORD-{today_str}-{random.randint(10000, 99999)}"

                idem_key = str(uuid.uuid4()) if method == "BLOXFRUIT" else None
                await db.execute(
                    """
                    INSERT INTO orders (
                        ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                        start_time, status, method, paid_to, settled, receipt_file_id,
                        customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock, source, checkout_id,
                        bf_account_id, bf_account_code, bf_title, warranty_tier, warranty_fee_mmk, idempotency_key,
                        item_label, creator_code, bonus_robux, promo_tag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ref_id, cust_label, rblx_u, delivered_amt, sale_p, c_price,
                        now_iso, method, order_paid_to, settled_val, joined_pids,
                        int(tg_uid), b_conn_id or None, item_txn, own_stock_val, order_source, cid,
                        bf_aid, bf_code, bf_title, w_tier, w_fee, idem_key,
                        item_lbl, checkout_creator_code, bonus_r, promo_tag_val,
                    ),
                )
                if method == "PLUS" and bonus_r > 0 and promo_tag_val == "APP_FIRST_5PCT":
                    await db.execute(
                        """
                        INSERT INTO app_first_bonus_claims (
                            tg_user_id, roblox_user_id, roblox_username_lower,
                            checkout_id, ref_id, base_robux, bonus_robux, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(tg_uid),
                            int(it.get("roblox_user_id") or 0) or None,
                            rblx_u.strip().lstrip("@").lower(),
                            cid, ref_id, amt, bonus_r, now_iso,
                        ),
                    )
                created_orders.append({
                    "ref_id": ref_id,
                    "method": method,
                    "roblox_user": rblx_u,
                    "amount": delivered_amt,
                    "bonus_robux": bonus_r,
                    "promo_tag": promo_tag_val,
                    "sale_price": sale_p,
                    "cost_price": c_price,
                    "profit": profit,
                    "settled": settled_val,
                    "own_stock": own_stock_val,
                    "txn_id": item_txn,
                    "bf_account_id": bf_aid,
                    "bf_account_code": bf_code,
                    "bf_title": bf_title,
                    "warranty_tier": w_tier,
                    "warranty_fee_mmk": w_fee,
                    "idempotency_key": idem_key,
                    "item_label": item_lbl,
                })
            await db.commit()
        except Exception:
            await db.rollback()
            raise

    bshop_results = []
    photo_list = [p for p in joined_pids.split(",") if p]
    for co in created_orders:
        if co["method"] == "BLOXFRUIT" and co.get("bf_account_id"):
            # Fulfill 1-of-1 Blox Fruits account from BShop wholesale API with persisted idempotency key
            bf_aid = int(co["bf_account_id"])
            w_tier = co.get("warranty_tier") or "none"
            try:
                bf_res = await bshop_bf_create_order(bf_aid, idempotency_key=co["idempotency_key"] or str(uuid.uuid4()), notes=f"AShop {co['ref_id']}")
                creds_obj = bf_res.get("credentials") or (bf_res.get("account") or {}).get("credentials") or {}
                sup_no = str(bf_res.get("order_number") or "")
                w_hours = 168 if w_tier == "full_7d" else (24 if w_tier == "basic_24h" else 0)
                w_exp_iso = (now_dt + datetime.timedelta(hours=w_hours)).isoformat() if w_hours > 0 else ""
                w_label = "7-Day Full Warranty (+30%)" if w_tier == "full_7d" else ("24h Basic Warranty (+10%)" if w_tier == "basic_24h" else "No Warranty")
                end_iso = now_mmt_iso()
                async with open_db() as db_bf:
                    await db_bf.execute(
                        """
                        UPDATE orders
                        SET status = 'COMPLETED', end_time = ?, duration_seconds = 1,
                            supplier = 'BSHOP', supplier_order_number = ?, supplier_status = 'completed',
                            profit = ?, bf_credentials_json = ?, warranty_expires_at = ?
                        WHERE ref_id = ?
                        """,
                        (end_iso, sup_no, co["sale_price"] - co["cost_price"], json.dumps(creds_obj), w_exp_iso, co["ref_id"]),
                    )
                    await db_bf.commit()
                await log_order_debt_add(
                    co["ref_id"], co["sale_price"], co["cost_price"], order_paid_to,
                    co["own_stock"], co["settled"], actor_id=actor_id,
                    note=f"BLOXFRUIT {co['bf_account_code']}",
                )
                await add_user_notification(
                    int(tg_uid), "ORDER_COMPLETED", co["ref_id"],
                    f"Blox Fruits Account Delivered ({co['ref_id']})",
                    f"Blox Fruits အကောင့် ပို့ဆောင်ပြီး ({co['ref_id']})",
                    f"{co['bf_title'] or co['bf_account_code']} credentials are ready in your order detail.",
                    f"{co['bf_title'] or co['bf_account_code']} အကောင့်အချက်အလက်များ အော်ဒါထဲတွင် ကြည့်နိုင်ပါပြီ။",
                    deep_link_type="order", deep_link_id=co["ref_id"],
                )
                await record_customer_completed_order(
                    tg_user_id=int(tg_uid), username=cust_label, roblox_user=co["bf_account_code"],
                    robux_amount=0, sale_price=co["sale_price"], order_time=end_iso,
                    order_ref_id=co["ref_id"],
                )
                if active_bot is not None:
                    # Send vouch-safe PNG voucher (ZERO credentials in PNG!) + private DM credentials
                    v_buf = await generate_bf_voucher_image(
                        ref_id=co["ref_id"],
                        account_title=co["bf_title"] or co["bf_account_code"],
                        sale_price=co["sale_price"],
                        warranty_label=w_label,
                        status="DELIVERED",
                        shop_name=await get_shop_name(),
                    )
                    v_bytes = v_buf.getvalue()
                    dm_bf_uid = await resolve_telegram_dm_chat_id(int(tg_uid))
                    if is_telegram_uid(dm_bf_uid):
                        try:
                            await active_bot.send_photo(chat_id=dm_bf_uid, photo=io.BytesIO(v_bytes), caption=f"🍎 <b>Blox Fruits Account Delivered · <code>{html.escape(co['ref_id'])}</code></b>\n🛡️ {html.escape(w_label)}", parse_mode="HTML")
                            from bf_delivery import send_bf_credentials_dm
                            ma_url_cfg = (await get_config("miniapp_url", "")).strip()
                            await send_bf_credentials_dm(
                                active_bot,
                                dm_bf_uid,
                                {
                                    "ref_id": co["ref_id"],
                                    "bf_title": co["bf_title"] or co["bf_account_code"],
                                    "bf_account_code": co["bf_account_code"],
                                    "warranty_tier": w_tier,
                                    "warranty_label": w_label,
                                    "warranty_expires_at": w_exp_iso,
                                },
                                creds_obj,
                                miniapp_url=ma_url_cfg,
                            )
                        except Exception as exc_dm_bf:
                            print(f"[BF BUYER DM ERR] {co['ref_id']}: {type(exc_dm_bf).__name__}")
                            await log_app_event(
                                "bf_dm_error", level="error", tg_user_id=int(tg_uid), ref_id=co["ref_id"],
                                detail={"error_type": type(exc_dm_bf).__name__, "error": str(exc_dm_bf)[:200]},
                            )
                    # Ops log (NO credentials!)
                    ops_c = (await get_app_order_chat_id()) if order_source == "MINIAPP" else (await get_order_chat_id())
                    ops_c = ops_c or (await get_ops_chat_id())
                    if ops_c:
                        try:
                            await active_bot.send_photo(
                                chat_id=ops_c, photo=io.BytesIO(v_bytes),
                                caption=f"🍎 <b>Blox Fruits Sold:</b> <code>{html.escape(co['ref_id'])}</code>\n• {html.escape(co['bf_title'] or co['bf_account_code'])}\n• Sale: <code>{co['sale_price']:,} Ks</code> | Profit: <b>{co['sale_price'] - co['cost_price']:,} Ks</b>\n• Warranty: {html.escape(w_label)}",
                                parse_mode="HTML",
                            )
                        except Exception:
                            pass
                bshop_results.append((co["ref_id"], True, f"Purchased BF #{bf_aid}"))
                await log_app_event(
                    "bf_buy_ok", tg_user_id=int(tg_uid), ref_id=co["ref_id"],
                    detail={"bf_account_id": bf_aid, "sale_price": co["sale_price"], "checkout_id": cid},
                )
                try:
                    from miniapp_api import invalidate_bf_catalog_cache
                    invalidate_bf_catalog_cache(bf_aid)
                except Exception:
                    pass
            except Exception as exc_bf:
                err_txt = exc_bf.friendly_message() if isinstance(exc_bf, BShopAPIError) else str(exc_bf)
                print(f"[BF CREATE ORDER FAIL] {co['ref_id']} (aid={bf_aid}): {err_txt}")
                async with open_db() as db_bf:
                    if is_pure_wallet:
                        await db_bf.execute(
                            "UPDATE orders SET status = 'CANCELLED', supplier = 'BSHOP', supplier_status = 'bf_refunded', supplier_error = ? WHERE ref_id = ?",
                            (err_txt[:300], co["ref_id"]),
                        )
                        await credit_wallet_mmk(
                            db_bf, int(tg_uid), int(co["sale_price"]), "CHECKOUT_BF_FAILED_REFUND",
                            ref_id=f"{cid}:BF:{bf_aid}", note=f"Auto-refund: BF #{bf_aid} unavailable", reverse_spent=True,
                        )
                    else:
                        await db_bf.execute(
                            "UPDATE orders SET status = 'ON_HOLD', supplier = 'BSHOP', supplier_status = 'bf_failed', supplier_error = ? WHERE ref_id = ?",
                            (err_txt[:300], co["ref_id"]),
                        )
                    await db_bf.commit()
                if active_bot is not None:
                    ops_c = (await get_action_chat_id()) or (await get_order_chat_id())
                    if ops_c:
                        kb_fail = None if is_pure_wallet else InlineKeyboardMarkup([[
                            InlineKeyboardButton("🔄 Retry BShop Buy", callback_data=f"ma_bf_retry_buy:{co['ref_id']}"),
                            InlineKeyboardButton(f"💸 Refund {co['sale_price']:,} Ks to Wallet", callback_data=f"ma_bf_refund_wallet:{cid}"),
                        ]])
                        try:
                            await active_bot.send_message(
                                chat_id=ops_c,
                                text=(
                                    f"🚨 <b>Blox Fruits Purchase Failed</b>\n"
                                    f"• Checkout: <code>{html.escape(cid)}</code> | Order: <code>{html.escape(co['ref_id'])}</code>\n"
                                    f"• Account: <code>BF-{bf_aid}</code>\n"
                                    f"• Error: <code>{html.escape(err_txt[:220])}</code>\n"
                                    + ("✅ <i>100% Wallet payment was auto-refunded.</i>" if is_pure_wallet else "<i>Tap below to refund buyer to AShop Wallet.</i>")
                                ),
                                parse_mode="HTML",
                                reply_markup=kb_fail,
                            )
                        except Exception:
                            pass
                bshop_results.append((co["ref_id"], False, err_txt))
                await log_app_event(
                    "bf_buy_failed", level="error", tg_user_id=int(tg_uid), ref_id=co["ref_id"],
                    detail={"bf_account_id": bf_aid, "checkout_id": cid, "pure_wallet": is_pure_wallet, "error": err_txt[:220]},
                )
            continue

        debt_res_ord = None
        if not is_pure_wallet:
            debt_res_ord = await log_order_debt_add(
                co["ref_id"], co["sale_price"], co["cost_price"], order_paid_to,
                co["own_stock"], co["settled"], actor_id=actor_id,
                note=f"{order_source} {co['method']} {co['roblox_user']}",
            )
        if active_bot is not None:
            await dispatch_order_to_friend(
                active_bot, co["ref_id"], cust_label, co["roblox_user"], co["amount"],
                co["sale_price"], co["cost_price"], co["profit"], co["method"], order_paid_to,
                photo_ids=photo_list, kpay_txn_id=co["txn_id"], settled=co["settled"], source=order_source,
                qr_cache_key=ma_qr_key,
                qr_cache_keys=ma_qr_keys,
                prev_debt_override=debt_res_ord["balance_before"] if debt_res_ord else None,
            )
            bshop_auto_ok = False
            if auto_bshop and co["method"] == "PLUS":
                ok_bs, msg_bs = await submit_order_to_bshop(active_bot, co["ref_id"])
                bshop_results.append((co["ref_id"], ok_bs, msg_bs))
                bshop_auto_ok = bool(ok_bs)

            ops_c = (await get_app_order_chat_id()) if order_source == "MINIAPP" else (await get_order_chat_id())
            ops_c = ops_c or (await get_ops_chat_id()) or ADMIN_USER_ID
            if ops_c and not bshop_auto_ok:
                pay_lbl = "💰 AShop Wallet" if is_pure_wallet else ("💳 KBZPay + 💰 Wallet" if wallet_used > 0 else "💳 KBZPay")
                creator_line = f"\n• Creator: <code>{html.escape(checkout_creator_code)}</code>" if checkout_creator_code else ""
                m_up_co = co["method"]
                if m_up_co == "BF_GAMEPASS":
                    item_lbl_disp = co.get("item_label") or "Blox Fruits Gamepass / Perm"
                    card_kb = build_order_card_keyboard(co["ref_id"], "BF_GAMEPASS", co["roblox_user"], item_lbl_disp[:18])
                    card_text = (
                        f"<b>🎮 BF GAMEPASS / PERM</b> • <code>{html.escape(order_source)}</code>\n"
                        f"• Item: <b>{html.escape(item_lbl_disp)}</b> ({co['amount']:,} R$)\n"
                        f"• Roblox User: <code>{html.escape(co['roblox_user'])}</code>\n"
                        f"• Total: <code>{co['sale_price']:,} Ks</code> ({pay_lbl})\n"
                        f"• Buyer: @{html.escape(cust_label)}{creator_line}\n"
                        f"• Ref: <code>{html.escape(co['ref_id'])}</code>\n\n"
                        f"<i>Gift in-game, then tap Done or run <code>/done {html.escape(co['ref_id'])}</code></i>"
                    )
                elif m_up_co == "GIFTCARD":
                    gc_qty = normalize_stock_units("GIFTCARD", co["amount"])
                    gc_lbl = format_giftcard_item_label(co["amount"], short=True)
                    card_kb = build_order_card_keyboard(co["ref_id"], "GIFTCARD", "GIFT_CARD", f"{gc_qty}x $10")
                    card_text = (
                        f"<b>🎁 GIFT CARD ORDER</b> • <code>{html.escape(order_source)}</code>\n"
                        f"• Item: <b>{html.escape(gc_lbl)}</b>\n"
                        f"• Total: <code>{co['sale_price']:,} Ks</code> ({pay_lbl})\n"
                        f"• Buyer: @{html.escape(cust_label)}{creator_line}\n"
                        f"• Ref: <code>{html.escape(co['ref_id'])}</code>\n\n"
                        f"<i>Tap <b>🎁 Enter PIN(s)</b> or run <code>/giftdone {html.escape(co['ref_id'])} &lt;code&gt;</code></i>"
                    )
                else:
                    bonus_line = (
                        f" (incl. <b>+{int(co.get('bonus_robux') or 0):,} R$</b> first app bonus)"
                        if int(co.get("bonus_robux") or 0) > 0
                        else ""
                    )
                    card_kb = build_order_card_keyboard(co["ref_id"], m_up_co, co["roblox_user"], f"{co['amount']:,} R$")
                    card_text = (
                        f"<b>{format_method_badge(m_up_co)} ORDER READY</b> • <code>{html.escape(order_source)}</code>\n"
                        f"• Roblox User: <code>{html.escape(co['roblox_user'])}</code>\n"
                        f"• Amount: <b>{co['amount']:,} R$</b>{bonus_line}\n"
                        f"• Total: <code>{co['sale_price']:,} Ks</code> ({pay_lbl})\n"
                        f"• Buyer: @{html.escape(cust_label)}{creator_line}\n"
                        f"• Ref: <code>{html.escape(co['ref_id'])}</code>\n\n"
                        f"<i>Tap Done when delivered or run <code>/done {html.escape(co['ref_id'])}</code></i>"
                    )
                try:
                    await active_bot.send_message(
                        chat_id=ops_c,
                        text=card_text,
                        parse_mode="HTML",
                        reply_markup=card_kb,
                    )
                except Exception as exc_card:
                    print(f"[MA FULFILLMENT CARD ERR] {co['ref_id']}: {exc_card}")

    if depleted_methods and active_bot is not None:
        await _notify_stock_zero(active_bot, depleted_methods)

    # Buyer inbox notification for approved checkout
    if int(tg_uid or 0) > 0 and created_orders:
        first_ref = created_orders[0]["ref_id"]
        dl_type = "order" if len(created_orders) == 1 else "orders"
        dl_id = first_ref if len(created_orders) == 1 else ""
        try:
            await add_user_notification(
                int(tg_uid), "PAYMENT_APPROVED", cid,
                "Payment Approved — Order Processing!",
                "ငွေပေးချေမှု အတည်ပြုပြီး — ပို့ဆောင်နေပါသည်!",
                f"Checkout {cid} approved ({len(created_orders)} order(s): {', '.join(c['ref_id'] for c in created_orders)}).",
                f"{cid} အတည်ပြုပြီးပါပြီ ({len(created_orders)} ခု)။ မကြာမီ ပို့ဆောင်ပေးပါမည်။",
                deep_link_type=dl_type, deep_link_id=dl_id,
            )
        except Exception:
            pass

    # Reconcile hybrid wallet offset & overpayment change on partner debt ledger if FRIEND collected KPay cash
    if order_paid_to == "FRIEND" and await is_feature_enabled("toggle_partner_ledger", default="1"):
        if wallet_used > 0:
            await adjust_partner_debt(-wallet_used, "WALLET_HYBRID_USED", actor_id=actor_id, note=f"Wallet portion for {cid}")
        if actual_change > 0:
            await adjust_partner_debt(+actual_change, "WALLET_CHANGE", actor_id=actor_id, note=f"Overpayment change for {cid}")

    refs_str = ", ".join(f"<code>{html.escape(co['ref_id'])}</code>" for co in created_orders)
    if active_bot is not None:
        dm_app_uid = await resolve_telegram_dm_chat_id(int(tg_uid))
        if is_telegram_uid(dm_app_uid):
            try:
                received_note = await get_config("dm_order_received_text", DEFAULT_ORDER_RECEIVED_NOTE)
                if is_pure_wallet:
                    header_line = "✅ <b>Order Confirmed via AShop Wallet!</b>"
                    amt_line = f"• <b>Paid via Wallet:</b> <code>{wallet_used:,} MMK</code>"
                elif wallet_used > 0:
                    header_line = "✅ <b>Payment Approved (Wallet + KBZPay)!</b>"
                    amt_line = (
                        f"• <b>KBZPay Paid:</b> <code>{quoted_int:,} MMK</code>\n"
                        f"• <b>AShop Wallet Used:</b> <code>{wallet_used:,} MMK</code>"
                    )
                else:
                    header_line = "✅ <b>KBZPay Payment Approved!</b>"
                    amt_line = f"• <b>Total Paid:</b> <code>{quoted_int:,} MMK</code>"
                change_line = (
                    f"\n💰 <b>Change Added to Wallet:</b> <code>+{actual_change:,} MMK</code>"
                    if actual_change > 0
                    else ""
                )
                send_kw = {
                    "chat_id": dm_app_uid,
                    "text": (
                        f"{header_line}\n\n"
                        f"• <b>Checkout:</b> <code>{html.escape(cid)}</code>\n"
                        f"{amt_line}{change_line}\n"
                        f"• <b>Order Ref(s):</b> {refs_str}\n\n"
                        f"{render_custom_emojis(received_note)}"
                    ),
                    "parse_mode": "HTML",
                }
                if b_conn_id:
                    send_kw["business_connection_id"] = b_conn_id
                await active_bot.send_message(**send_kw)
            except Exception as exc:
                print(f"[MINIAPP CUST APPROVE DM ERR] {exc}")

    await log_app_event(
        "checkout_approved", tg_user_id=int(tg_uid), ref_id=cid,
        detail={"orders": [co["ref_id"] for co in created_orders], "quoted_total_mmk": quoted_int, "wallet_used_mmk": wallet_used, "paid_to": order_paid_to},
    )
    return {
        "ok": True,
        "status": "approved",
        "checkout_id": cid,
        "created_orders": created_orders,
        "bshop_results": bshop_results,
        "overpayment_credited_mmk": actual_change,
    }


async def request_miniapp_reupload(bot, checkout_id: str, actor_id: int) -> dict:
    cid = checkout_id.strip().upper()
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    staged_to_rm: list[str] = []
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT tg_user_id, status, COALESCE(business_connection_id, ''), COALESCE(source, 'MINIAPP') FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        row = await cur.fetchone()
        if not row:
            await db.rollback()
            return {"status": "not_found"}
        if row[1] != "PENDING_REVIEW":
            await db.rollback()
            return {"status": "already_handled", "current_status": row[1]}
        sp_rows = await (
            await db.execute(
                "SELECT COALESCE(local_staging_path, '') FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
                (cid,),
            )
        ).fetchall()
        staged_to_rm = [str(x[0]) for x in sp_rows if x[0]]
        await db.execute(
            "UPDATE miniapp_receipts SET is_active = 0, reupload_rejected = 1, local_staging_path = '' WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
            (cid,),
        )
        await db.execute(
            "UPDATE miniapp_checkouts SET status = 'REUPLOAD_REQUESTED', verification_summary_json = '{}', reviewed_by = ?, review_note = ?, updated_at = ? WHERE checkout_id = ?",
            (int(actor_id), "Previous slip could not be verified — please upload a new or clearer KBZPay receipt.", now_iso, cid),
        )
        await add_user_notification(
            int(row[0]), "REUPLOAD_REQUESTED", cid,
            f"Please Re-upload Slip ({cid})",
            f"ငွေလွှဲ Slip အသစ်ပြန်တင်ပေးပါ ({cid})",
            "Your previous receipt could not be verified. Open the order to upload a clearer or new KBZPay slip.",
            "ယခင်တင်ထားသော ငွေလွှဲပုံကို စစ်ဆေး၍မရပါ။ ကြည်လင်သော Slip အသစ်ကို ပြန်တင်ပေးပါ။",
            deep_link_type="checkout", deep_link_id=cid, db=db,
        )
        await db.commit()
    for sp in staged_to_rm:
        remove_staged_file(sp)
    tg_uid = int(row[0])
    b_conn_id = (row[2] or "").strip()
    order_source = (row[3] or "MINIAPP").strip().upper()

    if order_source == "DM":
        markup = None
        body_hint = "Admin needs a clearer screenshot or the remaining payment slip. Reply directly with your KPay photo here 👇"
    else:
        miniapp_url = (await get_config("miniapp_url", "")).strip()
        markup = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🧾 Upload Receipt in App", web_app=WebAppInfo(url=miniapp_url))]])
            if is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
            else None
        )
        body_hint = "Admin needs a clearer screenshot or the remaining payment slip. Open <b>Orders</b> in the store app to upload another receipt."

    dm_reup_uid = await resolve_telegram_dm_chat_id(tg_uid)
    if is_telegram_uid(dm_reup_uid):
        try:
            send_kw = {
                "chat_id": dm_reup_uid,
                "text": (
                    f"📝 <b>Additional / Clearer Receipt Requested</b>\n\n"
                    f"• <b>Checkout:</b> <code>{html.escape(cid)}</code>\n"
                    f"{body_hint}"
                ),
                "parse_mode": "HTML",
            }
            if markup is not None:
                send_kw["reply_markup"] = markup
            if b_conn_id:
                send_kw["business_connection_id"] = b_conn_id
            await bot.send_message(**send_kw)
        except Exception:
            pass
    return {"ok": True, "status": "reupload_requested", "checkout_id": cid}


async def reject_miniapp_checkout(bot, checkout_id: str, actor_id: int, reason: str, actor_name: str = "") -> dict:
    cid = checkout_id.strip().upper()
    now_iso = now_mmt_iso()
    keep_receipt_blocked = "duplicate" in reason.lower() or "fake" in reason.lower()
    hold_ids_to_release: list[int] = []
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT tg_user_id, status, COALESCE(business_connection_id, ''), COALESCE(bf_hold_account_ids_json, '[]') FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        row = await cur.fetchone()
        if not row:
            await db.rollback()
            return {"status": "not_found"}
        if row[1] not in ("PENDING_REVIEW", "AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            await db.rollback()
            return {"status": "already_handled", "current_status": row[1]}
        try:
            parsed_h = json.loads(row[3] or "[]")
            if isinstance(parsed_h, list):
                hold_ids_to_release = [int(x) for x in parsed_h if str(x).isdigit() and int(x) > 0]
        except Exception:
            hold_ids_to_release = []
        await refund_checkout_acoins_if_any(db, cid, "CHECKOUT_REJECT_REFUND")
        sp_rows = await (
            await db.execute("SELECT COALESCE(local_staging_path, '') FROM miniapp_receipts WHERE checkout_id = ?", (cid,))
        ).fetchall()
        staged_to_rm = [str(x[0]) for x in sp_rows if x[0]]
        await db.execute(
            "UPDATE miniapp_checkouts SET status = 'REJECTED', bf_hold_account_ids_json = '[]', reviewed_by = ?, review_note = ?, updated_at = ? WHERE checkout_id = ?",
            (int(actor_id), reason, now_iso, cid),
        )
        if not keep_receipt_blocked:
            await db.execute("UPDATE miniapp_receipts SET is_active = 0, local_staging_path = '' WHERE checkout_id = ?", (cid,))
        else:
            await db.execute("UPDATE miniapp_receipts SET local_staging_path = '' WHERE checkout_id = ?", (cid,))
        await add_user_notification(
            int(row[0]), "CHECKOUT_REJECTED", cid,
            f"Checkout Rejected ({cid})",
            f"အော်ဒါ ငြင်းပယ်ခံရသည် ({cid})",
            f"Reason: {reason}",
            f"အကြောင်းရင်း - {reason}",
            deep_link_type="checkout", deep_link_id=cid, db=db,
        )
        await db.commit()
    for sp in staged_to_rm:
        remove_staged_file(sp)
    if hold_ids_to_release and (is_bshop_configured(require_secret=True) or os.getenv("BSHOP_DRY_RUN_PURCHASES", "0").strip() == "1"):
        for aid in dict.fromkeys(hold_ids_to_release):
            try:
                await bshop_bf_release_hold(aid)
            except Exception as exc_rel:
                print(f"[REJECT BF HOLD RELEASE ERR] aid={aid}: {exc_rel}")
        try:
            from miniapp_api import invalidate_bf_catalog_cache
            invalidate_bf_catalog_cache()
        except Exception:
            pass
    b_conn_id = (row[2] or "").strip()
    support_handle = await get_admin_handle() or "@aceyredd"
    dm_rej_uid = await resolve_telegram_dm_chat_id(int(row[0]))
    if is_telegram_uid(dm_rej_uid):
        try:
            send_kw = {
                "chat_id": dm_rej_uid,
                "text": (
                    f"❌ <b>Checkout Rejected</b>\n\n"
                    f"• <b>Checkout:</b> <code>{html.escape(cid)}</code>\n"
                    f"• <b>Reason:</b> {html.escape(reason)}\n"
                    f"If this looks like a mistake, message {html.escape(support_handle)} directly."
                ),
                "parse_mode": "HTML",
            }
            if b_conn_id:
                send_kw["business_connection_id"] = b_conn_id
            await bot.send_message(**send_kw)
        except Exception:
            pass
    await log_app_event("checkout_rejected", level="warn", tg_user_id=int(row[0] or 0), ref_id=cid, detail={"reason": reason[:160]})
    return {"ok": True, "status": "rejected", "checkout_id": cid, "reason": reason}


async def cmd_checkouts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admin command (/checkouts, /approvals, /reviews) listing pending Mini App checkouts AND wallet top-ups."""
    if not update.effective_user or not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status,
                   quoted_total_mmk, paid_to, kpay_name_snapshot, items_json,
                   verification_summary_json, created_at
            FROM miniapp_checkouts
            WHERE status IN ('PENDING_REVIEW', 'REUPLOAD_REQUESTED')
            ORDER BY created_at DESC
            LIMIT 10
            """
        )
        rows = await cur.fetchall()
        top_rows = await (
            await db.execute(
                """
                SELECT wt.topup_id, wt.tg_user_id, COALESCE(wt.tg_username, ''), COALESCE(wt.tg_full_name, ''),
                       wt.amount_mmk, wt.paid_to, COALESCE(wt.kpay_name_snapshot, ''),
                       COALESCE(wt.receipt_file_id, ''), COALESCE(wt.verification_json, '{}'), wt.status
                FROM wallet_topups wt
                WHERE wt.status = 'PENDING_REVIEW'
                ORDER BY wt.created_at DESC
                LIMIT 10
                """
            )
        ).fetchall()
        if not rows and not top_rows:
            await update.message.reply_text("✅ No pending Mini App checkouts or wallet top-ups waiting for review.")
            return

        cids = [r[0] for r in rows]
        rec_rows = []
        if cids:
            placeholders = ",".join("?" for _ in cids)
            cur_rec = await db.execute(
                f"""
                SELECT checkout_id, tg_file_id, resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags
                FROM miniapp_receipts
                WHERE checkout_id IN ({placeholders}) AND COALESCE(is_active, 1) = 1
                ORDER BY id ASC
                """,
                cids,
            )
            rec_rows = await cur_rec.fetchall()

    rec_by_cid: dict[str, list[dict]] = {}
    for cid_r, fid, txn_r, amt_r, vst, wj in rec_rows:
        rec_by_cid.setdefault(cid_r, []).append({
            "tg_file_id": fid or "",
            "resolved_txn_id": txn_r,
            "resolved_amount_mmk": amt_r,
            "verify_status": vst or "UNREADABLE",
            "warnings": json.loads(wj or "[]"),
        })

    for cid, tg_uid, tg_uname, tg_fname, st, quoted_total, paid_to, kpay_snap, items_json, ver_json, created_at in rows:
        items = json.loads(items_json or "[]")
        summary = json.loads(ver_json or "{}")
        receipts = rec_by_cid.get(cid, [])
        detected = int(summary.get("detected_total_mmk") or 0)
        warnings = list(summary.get("warnings") or [])
        u_disp = f"@{html.escape(tg_uname.lstrip('@'))}" if tg_uname else html.escape(tg_fname or str(tg_uid))

        has_plus = any(str(it.get("method") or "PLUS").upper() == "PLUS" for it in items)
        item_lines = []
        for idx, it in enumerate(items, 1):
            m = str(it.get("method") or "PLUS").upper()
            if m == "GIFTCARD":
                item_lines.append(f"  {idx}. 🎁 <b>{int(it.get('amount') or 1)}x $10 Gift Card</b> — <code>{int(it.get('sale_price') or 0):,} Ks</code>")
            elif m == "BLOXFRUIT":
                bf_t = str(it.get("bf_title") or it.get("title_en") or f"BF-{it.get('bf_account_id') or '?'}")
                item_lines.append(f"  {idx}. 🍎 <b>{html.escape(bf_t)}</b> — <code>{int(it.get('sale_price') or 0):,} Ks</code>")
            elif m == "BF_GAMEPASS":
                gp_t = str(it.get("item_label") or it.get("title_en") or "BF Gamepass/Perm")
                item_lines.append(f"  {idx}. 🎮 <b>{html.escape(gp_t)}</b> · <code>{html.escape(str(it.get('roblox_username') or ''))}</code> — <code>{int(it.get('sale_price') or 0):,} Ks</code>")
            else:
                item_lines.append(
                    f"  {idx}. <b>{html.escape(m)}</b> · <code>{html.escape(str(it.get('roblox_username') or ''))}</code> "
                    f"({int(it.get('amount') or 0):,} R$) — <code>{int(it.get('sale_price') or 0):,} Ks</code>"
                )

        rec_lines = []
        for idx, rc in enumerate(receipts, 1):
            amt_s = f"{int(rc['resolved_amount_mmk']):,} Ks" if rc.get("resolved_amount_mmk") else "Amount ?"
            txn_s = rc.get("resolved_txn_id") or "Txn ?"
            rec_lines.append(f"  • Slip #{idx}: <b>{html.escape(rc['verify_status'])}</b> | <code>{amt_s}</code> | Txn <code>{html.escape(str(txn_s))}</code>")

        warn_line = f"\n🚨 <b>Flags:</b> <code>{html.escape(', '.join(warnings))}</code>" if warnings else ""
        card = (
            f"🛒 <b>MINI APP CHECKOUT ({html.escape(st)})</b>\n"
            f"• <b>Checkout:</b> <code>{html.escape(cid)}</code>\n"
            f"• <b>Buyer:</b> {u_disp} (<code>{tg_uid}</code>)\n"
            f"• <b>Collector:</b> <b>{html.escape(kpay_snap or paid_to)}</b> ({paid_to})\n\n"
            f"<b>Items:</b>\n" + "\n".join(item_lines) + "\n\n"
            f"• <b>Quoted vs Detected:</b> <code>{int(quoted_total):,}</code> vs <code>{detected:,} MMK</code>\n"
            + ("• <b>Slips:</b>\n" + "\n".join(rec_lines) if rec_lines else "• <b>Slips:</b> None")
            + warn_line
        )

        row1 = [InlineKeyboardButton("✅ Approve (Manual)", callback_data=f"ma_approve:{cid}")]
        if has_plus and is_bshop_configured(require_secret=True):
            row1.append(InlineKeyboardButton("🤖 Approve & BShop", callback_data=f"ma_approve_bshop:{cid}"))
        kb = InlineKeyboardMarkup([
            row1,
            [
                InlineKeyboardButton("📝 Request Re-upload", callback_data=f"ma_reupload:{cid}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"ma_reject:{cid}"),
            ],
        ])
        first_fid = next((r["tg_file_id"] for r in receipts if r.get("tg_file_id")), "")
        if first_fid:
            try:
                await update.message.reply_photo(
                    photo=first_fid,
                    caption=card[:1024],
                    parse_mode="HTML",
                    reply_markup=kb,
                )
                continue
            except Exception:
                pass
        await update.message.reply_text(card, parse_mode="HTML", reply_markup=kb)

    for tid, t_uid, t_uname, t_fname, t_amt, t_paid, t_kpay, t_fid, t_ver_j, t_st in top_rows:
        u_disp = f"@{html.escape(t_uname.lstrip('@'))}" if t_uname else html.escape(t_fname or str(t_uid))
        ver = json.loads(t_ver_j or "{}")
        det = int(ver.get("resolved_amount_mmk") or 0)
        txn = ver.get("resolved_txn_id") or "Txn ?"
        t_card = (
            f"💳 <b>WALLET TOP-UP ({html.escape(t_st)})</b>\n"
            f"• <b>Ref:</b> <code>{html.escape(tid)}</code>\n"
            f"• <b>Buyer:</b> {u_disp} (<code>{t_uid}</code>)\n"
            f"• <b>Amount:</b> <code>{int(t_amt or 0):,} MMK</code> (Detected: <code>{det:,} Ks</code>)\n"
            f"• <b>Collector:</b> {html.escape(t_kpay or t_paid)} ({t_paid}) | Txn <code>{html.escape(str(txn))}</code>"
        )
        t_kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Approve Top-Up", callback_data=f"wt_approve:{tid}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"wt_reject:{tid}"),
        ]])
        if t_fid and t_fid not in ("uploaded", "staged"):
            try:
                await update.message.reply_photo(photo=t_fid, caption=t_card[:1024], parse_mode="HTML", reply_markup=t_kb)
                continue
            except Exception:
                pass
        await update.message.reply_text(t_card, parse_mode="HTML", reply_markup=t_kb)


async def _notify_referral_awarded(bot, cust_profile: dict | None):
    if not cust_profile or not bot:
        return
    ref_info = cust_profile.get("referral_awarded")
    if not ref_info:
        return
    coins = int(ref_info.get("coins") or 0)
    referrer_id = int(ref_info.get("referrer_id") or 0)
    buyer_id = int(ref_info.get("buyer_id") or 0)
    if coins <= 0:
        return
    if referrer_id > 0:
        dm_ref_uid = await resolve_telegram_dm_chat_id(referrer_id)
        if is_telegram_uid(dm_ref_uid):
            try:
                await bot.send_message(
                    chat_id=dm_ref_uid,
                    text=(
                        f"💳 <b>+{coins:,} MMK Cashback Added!</b>\n"
                        f"Your invited friend just completed an eligible order! "
                        f"<b>{coins:,} MMK</b> was credited to your AShop Wallet."
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
    if buyer_id > 0:
        dm_buy_uid = await resolve_telegram_dm_chat_id(buyer_id)
        if is_telegram_uid(dm_buy_uid):
            try:
                await bot.send_message(
                    chat_id=dm_buy_uid,
                    text=(
                        f"💳 <b>Welcome Cashback: +{coins:,} MMK!</b>\n"
                        f"Unlocked on your completed order and added to your AShop Wallet!"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass


async def cmd_setsupportgp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Run inside the dedicated Support group to bind/toggle Mini App order support forwarding, or pass <id|off>."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    chat = update.effective_chat
    args = context.args or []
    curr_id = await get_support_group_id()

    if chat.type in ("group", "supergroup") and not args:
        await set_config("support_group_id", str(chat.id))
        await update.message.reply_text(
            f"🟢 <b>Support Chat Group bound!</b>\n"
            f"• Group ID: <code>{chat.id}</code>\n\n"
            "Buyer messages sent from Mini App Order Chat will appear here. Simply <b>Reply</b> to any message here to send your answer straight back to the buyer's Mini App.",
            parse_mode="HTML",
        )
        return

    if args:
        tok = args[0].strip().lower()
        if tok in ("off", "0", "disable"):
            await set_config("support_group_id", "0")
            await update.message.reply_text("🔴 Support group unbound (falls back to Ops Notification Group).", parse_mode="HTML")
            return
        norm_id = normalize_channel_id(args[0])
        await set_config("support_group_id", str(norm_id))
        await update.message.reply_text(f"🟢 <b>Support Group set:</b> <code>{norm_id}</code>", parse_mode="HTML")
        return

    await update.message.reply_text(
        f"💬 <b>Support Group Status</b>\n"
        f"• Group ID: <code>{curr_id or 'Not set (using Ops group fallback)'}</code>\n\n"
        f"<i>Add the bot to your Support group and run <code>/setsupportgp</code> inside it.</i>",
        parse_mode="HTML",
    )


async def cmd_setreviewchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Set optional dedicated public channel ID to mirror 4-5 star Mini App reviews alongside vouch thread."""
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    curr_id = await get_review_channel_id()
    if args:
        tok = args[0].strip().lower()
        if tok in ("off", "0", "disable"):
            await set_config("review_channel_id", "0")
            await update.message.reply_text("🔴 Review channel mirror disabled.", parse_mode="HTML")
            return
        norm_id = normalize_channel_id(args[0])
        await set_config("review_channel_id", str(norm_id))
        await update.message.reply_text(f"🟢 <b>Review Channel set:</b> <code>{norm_id}</code>", parse_mode="HTML")
        return
    await update.message.reply_text(
        f"🌟 <b>Review Channel Status</b>\n"
        f"• Channel ID: <code>{curr_id or 'Not set'}</code>\n\n"
        f"<i>Usage: <code>/setreviewchannel -100...</code> or <code>/setreviewchannel off</code></i>",
        parse_mode="HTML",
    )


async def handle_support_group_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Bridges admin replies in the Telegram Support group back into the Mini App order chat + buyer DM."""
    msg = update.message
    if not msg or not update.effective_chat or not msg.reply_to_message or not msg.from_user:
        return
    if msg.from_user.is_bot:
        return
    chat_id = update.effective_chat.id
    sup_gid = await get_support_group_id()
    ops_gid = await get_ops_chat_id()
    if chat_id not in {x for x in (sup_gid, ops_gid) if x}:
        return
    if not is_admin(msg.from_user.id, chat_id):
        return

    rep = msg.reply_to_message
    rep_txt = (rep.text or rep.caption or "").strip()
    reply_body = (msg.text or "").strip()
    if not reply_body:
        return

    ref_id = ""
    owner_uid = 0
    async with aiosqlite.connect(DB_PATH) as db:
        row_m = await (
            await db.execute(
                "SELECT ref_id, tg_user_id FROM support_messages WHERE tg_msg_id = ? ORDER BY id DESC LIMIT 1",
                (int(rep.message_id),),
            )
        ).fetchone()
        if row_m:
            ref_id = str(row_m[0] or "")
            owner_uid = int(row_m[1] or 0)
        else:
            m_ref = re.search(r"\[(#?ORD-\d{8}-\d+|CHK-\d{8}-\d+)\]", rep_txt, re.IGNORECASE)
            if m_ref:
                cand = m_ref.group(1).upper()
                if cand.startswith("ORD-"):
                    cand = f"#{cand}"
                ref_id = cand
                if ref_id.startswith("CHK-"):
                    r_o = await (await db.execute("SELECT tg_user_id FROM miniapp_checkouts WHERE UPPER(checkout_id) = ?", (ref_id,))).fetchone()
                else:
                    r_o = await (await db.execute("SELECT COALESCE(customer_chat_id, 0) FROM orders WHERE UPPER(ref_id) = ?", (ref_id,))).fetchone()
                if r_o:
                    owner_uid = int(r_o[0] or 0)

        if not ref_id:
            return

        now_iso = datetime.datetime.now(MMT_TZ).isoformat()
        admin_label = ADMIN_CHAT_DISPLAY_NAME
        await db.execute(
            """
            INSERT INTO support_messages (
                ref_id, tg_user_id, sender_role, sender_name, text,
                tg_msg_id, read_by_admin, read_by_buyer, created_at
            ) VALUES (?, ?, 'admin', ?, ?, ?, 1, 0, ?)
            """,
            (ref_id, owner_uid, admin_label, reply_body, int(msg.message_id), now_iso),
        )
        if owner_uid > 0:
            await add_user_notification(
                owner_uid, "ADMIN_REPLY", ref_id,
                f"New Reply on {ref_id}",
                f"{ref_id} အတွက် Admin မှ ပြန်ကြားပါသည်",
                reply_body[:160],
                reply_body[:160],
                deep_link_type="chat", deep_link_id=ref_id, db=db,
            )
        await db.commit()

    if owner_uid > 0:
        dm_sup_uid = await resolve_telegram_dm_chat_id(owner_uid)
        if is_telegram_uid(dm_sup_uid):
            try:
                miniapp_url = (await get_config("miniapp_url", "")).strip()
                dm_text, dm_markup = build_support_reply_dm_payload(ref_id, miniapp_url)
                await context.bot.send_message(
                    chat_id=dm_sup_uid,
                    text=dm_text,
                    parse_mode="HTML",
                    reply_markup=dm_markup,
                )
            except Exception:
                pass
    try:
        await msg.reply_text(f"✅ Sent to <code>{html.escape(ref_id)}</code> Mini App chat.", parse_mode="HTML")
    except Exception:
        pass


async def handle_owner_remote_dm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Logs private DMs (and photos) sent by the shop owner to this bot when ENABLE_OWNER_REMOTE_DM=1."""
    if os.getenv("ENABLE_OWNER_REMOTE_DM", "0").strip() != "1":
        return
    msg = update.message
    if not msg or not update.effective_chat or update.effective_chat.type != "private":
        return
    if not msg.from_user or msg.from_user.is_bot or msg.from_user.id != ADMIN_USER_ID:
        return

    caption_or_text = (msg.text or msg.caption or "").strip()
    media_prefix = ""
    if msg.photo:
        try:
            media_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "owner_dm_media")
            os.makedirs(media_dir, exist_ok=True)
            saved_path = os.path.join(media_dir, f"msg_{int(msg.message_id or 0)}.jpg")
            tg_file = await msg.photo[-1].get_file()
            await tg_file.download_to_drive(custom_path=saved_path)
            media_prefix = f"[Photo: {saved_path}]"
        except Exception as exc:
            media_prefix = f"[Photo download failed: {exc}]"
    elif msg.document:
        fname = msg.document.file_name or "file"
        media_prefix = f"[Document: {fname}]"
    elif msg.voice:
        media_prefix = "[Voice]"

    if media_prefix and caption_or_text:
        body_text = f"{media_prefix}\n{caption_or_text}"
    else:
        body_text = media_prefix or caption_or_text or "[Message]"

    s_name = (
        f"@{msg.from_user.username}"
        if msg.from_user.username
        else f"{msg.from_user.first_name or ''} {msg.from_user.last_name or ''}".strip() or str(ADMIN_USER_ID)
    )
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO collab_dm_messages (
                chat_id, sender_id, sender_name, direction, text, message_id, business_connection_id, created_at
            ) VALUES (?, ?, ?, 'IN', ?, ?, '', ?)
            """,
            (ADMIN_USER_ID, ADMIN_USER_ID, s_name, body_text, int(msg.message_id or 0), now_iso),
        )
        await db.commit()


# ==========================================
# NEW OPS COMMANDS & HELPERS (Pause/Resume, 2nd KPay, Search, Auto-Backup, BF Markup/Refund)
# ==========================================
request_checkout_reupload = request_miniapp_reupload


async def attach_second_kpay_receipt(
    bot,
    photo_file_id: str,
    ref_id: str | None = None,
    customer_chat_id: int | None = None,
    actor_id: int = 0,
) -> tuple[bool, str]:
    """Attaches a 2nd (or additional) KPay receipt to an existing order in DMs or bot chat."""
    target = (ref_id or "").strip()
    if target and not target.startswith("#"):
        target = f"#{target}"
    ocr_res, dup_err = await _download_and_scan_kpay_photo(bot, photo_file_id, err_label="2nd KPay Slip")
    if dup_err:
        return False, dup_err
    new_txn = (ocr_res.get("txn_id") or "").strip() if ocr_res else ""
    new_mmk = int(ocr_res.get("amount_mmk") or 0) if ocr_res and ocr_res.get("amount_mmk") else 0

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        if target:
            row = await (await db.execute(
                "SELECT ref_id, sale_price, kpay_txn_id, COALESCE(kpay_txn_ids_json, '[]'), receipt_file_id, COALESCE(receipt_file_ids_json, '[]'), paid_to, method, roblox_user, robux_amount FROM orders WHERE UPPER(ref_id) = UPPER(?) OR UPPER(ref_id) = UPPER(?) LIMIT 1",
                (target, target.lstrip("#")),
            )).fetchone()
        elif customer_chat_id:
            row = await (await db.execute(
                "SELECT ref_id, sale_price, kpay_txn_id, COALESCE(kpay_txn_ids_json, '[]'), receipt_file_id, COALESCE(receipt_file_ids_json, '[]'), paid_to, method, roblox_user, robux_amount FROM orders WHERE customer_chat_id = ? AND status IN ('PENDING', 'PARTIAL', 'ON_HOLD') ORDER BY start_time DESC LIMIT 1",
                (customer_chat_id,),
            )).fetchone()
        else:
            await db.rollback()
            return False, "⚠️ Specify an order ID: <code>/addkpay #ORD-ID</code>"

        if not row:
            await db.rollback()
            return False, "❌ No matching order found to attach this receipt."
        o_ref, sale_p, first_txn, txns_json, first_pid, pids_json, paid_to, method, rblx_u, rbx_amt = row
        try:
            txns = json.loads(txns_json or "[]")
            if not isinstance(txns, list):
                txns = []
        except Exception:
            txns = []
        if first_txn and first_txn not in txns:
            txns.insert(0, first_txn)
        if new_txn and new_txn not in txns:
            txns.append(new_txn)

        try:
            pids = json.loads(pids_json or "[]")
            if not isinstance(pids, list):
                pids = []
        except Exception:
            pids = []
        if first_pid:
            for p in str(first_pid).split(","):
                if p.strip() and p.strip() not in pids:
                    pids.append(p.strip())
        if photo_file_id not in pids:
            pids.append(photo_file_id)

        await db.execute(
            "UPDATE orders SET kpay_txn_ids_json = ?, receipt_file_ids_json = ?, kpay_txn_id = COALESCE(NULLIF(kpay_txn_id, ''), ?) WHERE ref_id = ?",
            (json.dumps(txns), json.dumps(pids), new_txn or None, o_ref),
        )
        await db.commit()

    kpay_gid = await get_kpay_group_id()
    if kpay_gid:
        try:
            slip_no = len(pids)
            amt_txt = f"{new_mmk:,} Ks" if new_mmk else "Amount ?"
            txn_txt = new_txn or "Txn ?"
            await bot.send_photo(
                chat_id=kpay_gid,
                photo=photo_file_id,
                caption=(
                    f"🧾 <b>Slip #{slip_no} Attached · <code>{html.escape(o_ref)}</code></b>\n"
                    f"• This Slip: <code>{amt_txt}</code> | Txn: <code>{html.escape(txn_txt)}</code>\n"
                    f"• Order Total: <code>{int(sale_p or 0):,} Ks</code> | Total Slips: <b>{slip_no}</b>"
                ),
                parse_mode="HTML",
            )
        except Exception as exc_kp:
            print(f"[ADDKPAY FWD ERR] {exc_kp}")
    return True, (
        f"✅ <b>Slip #{len(pids)} Attached to <code>{html.escape(o_ref)}</code></b>\n"
        f"• Amount: <code>{f'{new_mmk:,} Ks' if new_mmk else 'Manual check'}</code> | Txn: <code>{html.escape(new_txn or '?')}</code>"
    )


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    ref_arg = context.args[0] if context.args else None
    _, out_msg = await pause_order_timer_by_ref(ref_arg, actor_id=update.effective_user.id)
    await update.message.reply_text(out_msg, parse_mode="HTML")


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    ref_arg = context.args[0] if context.args else None
    _, out_msg = await resume_order_timer_by_ref(ref_arg, actor_id=update.effective_user.id)
    await update.message.reply_text(out_msg, parse_mode="HTML")


async def cmd_addkpay(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    replied_pid = _get_replied_photo_id(update.message)
    if not replied_pid:
        await update.message.reply_text("⚠️ Reply to the 2nd KPay screenshot with <code>/addkpay #ORD-ID</code>.", parse_mode="HTML")
        return
    ref_arg = context.args[0] if context.args else None
    _, out_msg = await attach_second_kpay_receipt(context.bot, replied_pid, ref_id=ref_arg, actor_id=update.effective_user.id)
    await update.message.reply_text(out_msg, parse_mode="HTML")


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    q = " ".join(context.args or []).strip().lstrip("@")
    if len(q) < 2:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/search &lt;ref|roblox|customer&gt;</code>", parse_mode="HTML")
        return
    like = f"%{q}%"
    async with open_db() as db:
        rows = await (await db.execute(
            """
            SELECT ref_id, COALESCE(method, 'PLUS'), status, customer, roblox_user, robux_amount, sale_price, start_time, COALESCE(item_label, '')
            FROM orders
            WHERE ref_id LIKE ? OR roblox_user LIKE ? OR customer LIKE ? OR COALESCE(bf_title, '') LIKE ? OR COALESCE(item_label, '') LIKE ?
            ORDER BY start_time DESC LIMIT 12
            """,
            (like, like, like, like, like),
        )).fetchall()
    if not rows:
        await update.message.reply_text(f"🔍 No orders matching <code>{html.escape(q)}</code>.", parse_mode="HTML")
        return
    lines = [f"🔍 <b>Search:</b> <code>{html.escape(q)}</code> ({len(rows)} shown)"]
    for ref_id, mth, st, cust, rblx, rbx, sale, st_time, it_lbl in rows:
        dt_s = str(st_time or "")[:10]
        target_disp = f"{html.escape(it_lbl)} → <code>{html.escape(rblx)}</code>" if str(mth or "").upper() == "BF_GAMEPASS" and it_lbl else f"<code>{html.escape(rblx)}</code>"
        lines.append(f"• {format_method_dot(mth)} <code>{html.escape(ref_id)}</code> [{html.escape(st)}] — {target_disp} | {int(sale or 0):,} Ks | @{html.escape(cust or '')} ({dt_s})")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_autobackup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        en = await get_config("auto_backup_enabled", "1") == "1"
        hrs = await get_config("auto_backup_interval_hours", "6")
        keep = await get_config("auto_backup_keep_count", "14")
        await update.message.reply_text(
            f"🗄️ <b>Auto DB Backup Settings</b>\n"
            f"• Status: <b>{'ON 🟢' if en else 'OFF 🔴'}</b>\n"
            f"• Interval: every <code>{html.escape(hrs)}h</code>\n"
            f"• Retention: keep last <code>{html.escape(keep)}</code> backups\n\n"
            f"Usage: <code>/autobackup on|off|hours &lt;1-72&gt;|keep &lt;3-60&gt;|now</code>",
            parse_mode="HTML",
        )
        return
    sub = args[0].lower()
    if sub in ("on", "off"):
        await set_config("auto_backup_enabled", "1" if sub == "on" else "0")
        await update.message.reply_text(f"✅ Auto backup turned <b>{sub.upper()}</b>.", parse_mode="HTML")
    elif sub == "hours" and len(args) >= 2 and args[1].isdigit() and 1 <= int(args[1]) <= 72:
        await set_config("auto_backup_interval_hours", str(int(args[1])))
        await update.message.reply_text(f"✅ Auto backup interval set to every <b>{int(args[1])} hours</b>.", parse_mode="HTML")
    elif sub == "keep" and len(args) >= 2 and args[1].isdigit() and 3 <= int(args[1]) <= 60:
        await set_config("auto_backup_keep_count", str(int(args[1])))
        await update.message.reply_text(f"✅ Auto backup retention set to last <b>{int(args[1])} backups</b>.", parse_mode="HTML")
    elif sub == "now":
        await cmd_backup(update, context)
    else:
        await update.message.reply_text("⚠️ Usage: <code>/autobackup on|off|hours &lt;1-72&gt;|keep &lt;3-60&gt;|now</code>", parse_mode="HTML")


async def cmd_setbfmarkup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        cur = await get_config("bf_markup_mmk", "0")
        await update.message.reply_text(
            f"🍎 <b>Blox Fruits Markup:</b> <code>{cur} MMK</code>\n"
            f"Usage: <code>/setbfmarkup &lt;mmk&gt;</code> (added on top of BShop retail price)",
            parse_mode="HTML",
        )
        return
    val_raw = args[0].replace(",", "").strip()
    if not val_raw.isdigit() or int(val_raw) > 500000:
        await update.message.reply_text("❌ Enter a valid non-negative MMK markup (0–500,000).", parse_mode="HTML")
        return
    await set_config("bf_markup_mmk", str(int(val_raw)))
    try:
        from miniapp_api import invalidate_bf_catalog_cache
        invalidate_bf_catalog_cache()
    except Exception:
        pass
    await update.message.reply_text(f"✅ Blox Fruits markup set to <b>+{int(val_raw):,} MMK</b>.", parse_mode="HTML")


async def cmd_setbfgprate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        cur = await get_bf_gp_rate_mmk()
        await update.message.reply_text(
            f"🎮 <b>Blox Fruits Gamepass Rate:</b> <code>{cur} Ks / R$</code>\n"
            f"• Fast Boats (350 R$): <code>{calc_bf_gp_mmk(350, cur):,} Ks</code>\n"
            f"• Perm Kitsune (4,000 R$): <code>{calc_bf_gp_mmk(4000, cur):,} Ks</code>\n\n"
            f"Usage: <code>/setbfgprate &lt;mmk&gt;</code> (1–500)",
            parse_mode="HTML",
        )
        return
    val_raw = args[0].replace(",", "").strip()
    if not val_raw.isdigit() or not (1 <= int(val_raw) <= 500):
        await update.message.reply_text("❌ Enter a valid MMK per Robux rate (1–500).", parse_mode="HTML")
        return
    rate = int(val_raw)
    await set_config("bf_gp_rate_mmk", str(rate))
    await update.message.reply_text(
        f"✅ <b>BF Gamepass Rate updated:</b> <code>{rate} Ks / R$</code>\n"
        f"• Refund Stats (75 R$): <code>{calc_bf_gp_mmk(75, rate):,} Ks</code>\n"
        f"• Fast Boats (350 R$): <code>{calc_bf_gp_mmk(350, rate):,} Ks</code>\n"
        f"• Perm Kitsune (4,000 R$): <code>{calc_bf_gp_mmk(4000, rate):,} Ks</code>\n"
        f"• Perm Dragon (5,000 R$): <code>{calc_bf_gp_mmk(5000, rate):,} Ks</code>",
        parse_mode="HTML",
    )


async def refund_failed_bf_checkout_to_wallet(bot, checkout_id: str, actor_id: int) -> dict:
    """Refunds a failed KPay Blox Fruits checkout to buyer's AShop Wallet idempotently."""
    cid = checkout_id.strip().upper()
    paid_to = "FRIEND"
    quoted_total_mmk = 0
    tg_uname = ""
    tg_fname = ""
    rec_fid = ""
    rec_txn = ""
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        chk = await (await db.execute(
            "SELECT tg_user_id, quoted_total_mmk, COALESCE(wallet_used_mmk, 0), COALESCE(paid_to, 'FRIEND'), COALESCE(tg_username, ''), COALESCE(tg_full_name, '') FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )).fetchone()
        if not chk:
            await db.rollback()
            return {"ok": False, "error": "Checkout not found"}
        uid = int(chk[0] or 0)
        quoted_total_mmk = int(chk[1] or 0)
        paid_to = str(chk[3] or "FRIEND").strip().upper()
        tg_uname = str(chk[4] or "")
        tg_fname = str(chk[5] or "")
        failed_rows = await (await db.execute(
            "SELECT ref_id, sale_price, COALESCE(bf_account_id, 0) FROM orders WHERE checkout_id = ? AND method = 'BLOXFRUIT' AND supplier_status = 'bf_failed'",
            (cid,),
        )).fetchall()
        if not failed_rows:
            await db.rollback()
            return {"ok": False, "error": "No failed Blox Fruits orders to refund for this checkout"}
        rec_row = await (await db.execute(
            "SELECT COALESCE(tg_file_id, ''), COALESCE(resolved_txn_id, '') FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1 ORDER BY id ASC LIMIT 1",
            (cid,),
        )).fetchone()
        if rec_row:
            rec_fid = str(rec_row[0] or "").strip()
            rec_txn = str(rec_row[1] or "").strip()
        total_refunded = 0
        for ref_id, sale_p, bf_aid in failed_rows:
            await credit_wallet_mmk(
                db, uid, int(sale_p or 0), "CHECKOUT_BF_SOLD_REFUND",
                ref_id=f"{cid}:BF:{bf_aid}", note=f"Refund for unavailable BF-{bf_aid} ({ref_id})",
            )
            await db.execute(
                "UPDATE orders SET status = 'CANCELLED', supplier_status = 'bf_refunded' WHERE ref_id = ?",
                (ref_id,),
            )
            total_refunded += int(sale_p or 0)
        if uid > 0 and total_refunded > 0:
            await add_user_notification(
                uid, "ORDER_REFUNDED", cid,
                f"Refunded +{total_refunded:,} Ks to Wallet ({cid})",
                f"Wallet သို့ +{total_refunded:,} Ks ပြန်အမ်းပြီး ({cid})",
                f"That Blox Fruits account was unavailable. +{total_refunded:,} MMK has been added to your AShop Wallet.",
                f"Blox Fruits အကောင့် မရနိုင်တော့ပါ။ +{total_refunded:,} MMK ကို သင့် AShop Wallet ထဲသို့ ပြန်အမ်းပေးပြီးပါပြီ။",
                deep_link_type="wallet", deep_link_id=cid, db=db,
            )
        await db.commit()
    active_bot = bot or (_HttpBotFallback(BOT_TOKEN) if BOT_TOKEN else None)
    if paid_to == "FRIEND" and quoted_total_mmk > 0 and total_refunded > 0 and await is_feature_enabled("toggle_partner_ledger", default="1"):
        kpay_portion = min(total_refunded, quoted_total_mmk)
        if kpay_portion > 0:
            try:
                debt_res = await adjust_partner_debt(+kpay_portion, "WALLET_TOPUP", actor_id=actor_id, note=f"BF refund to Wallet {cid}")
                kpay_gid = await get_kpay_group_id()
                if active_bot is not None and kpay_gid and await is_feature_enabled("toggle_kpay_group", default="0"):
                    k_name = await get_kpay_label("FRIEND")
                    u_lbl = f"@{html.escape(tg_uname.lstrip('@'))}" if tg_uname else html.escape(tg_fname or str(uid))
                    txn_s = f" | Txn: <code>{html.escape(rec_txn)}</code>" if rec_txn else ""
                    cap = (
                        f"💳 <b>KPay Verify [BF Refund → AShop Wallet]</b>\n"
                        f"KPay: <b>{html.escape(k_name)}</b> | Paid: <b>{kpay_portion:,} Ks</b>\n"
                        f"Buyer: {u_lbl} (<code>{uid}</code>)\n"
                        f"Debt: {debt_res['balance_before']:,} + {kpay_portion:,} = <b>{debt_res['balance_after']:,} Ks</b>\n"
                        f"Ref: <code>{html.escape(cid)}</code>{txn_s}"
                    )
                    try:
                        if rec_fid and rec_fid not in ("uploaded", "staged"):
                            await active_bot.send_photo(chat_id=kpay_gid, photo=rec_fid, caption=cap, parse_mode="HTML")
                        else:
                            await active_bot.send_message(chat_id=kpay_gid, text=cap, parse_mode="HTML")
                    except Exception as exc_kpg:
                        print(f"[BF REFUND KPAY GP ERR] {cid}: {exc_kpg}")
            except Exception as exc_d:
                print(f"[BF REFUND DEBT ERR] {cid}: {exc_d}")
    await log_app_event(
        "bf_refunded_to_wallet", level="warn", tg_user_id=uid, ref_id=cid,
        detail={"refunded_mmk": total_refunded, "paid_to": paid_to},
    )
    if active_bot is not None and uid > 0:
        dm_bf_ref = await resolve_telegram_dm_chat_id(uid)
        if is_telegram_uid(dm_bf_ref):
            try:
                await active_bot.send_message(
                    chat_id=dm_bf_ref,
                    text=(
                        f"💸 <b>AShop Wallet Refund Processed</b>\n\n"
                        f"• Checkout: <code>{html.escape(cid)}</code>\n"
                        f"• Refunded: <b>+{total_refunded:,} MMK</b>\n\n"
                        f"<i>That Blox Fruits account was unavailable before approval. Your money is safely in your AShop Wallet.</i>"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
    return {"ok": True, "refunded_mmk": total_refunded}


async def retry_failed_bf_order(bot, ref_id: str, actor_id: int) -> tuple[bool, str]:
    """Retries purchasing an ON_HOLD/bf_failed Blox Fruits account from BShop."""
    clean_ref = (ref_id or "").strip().upper()
    if not clean_ref:
        return False, "Missing order reference"
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    async with open_db() as db:
        row = await (
            await db.execute(
                """
                SELECT ref_id, status, COALESCE(method, 'PLUS'), COALESCE(supplier_status, ''),
                       COALESCE(bf_account_id, 0), sale_price, cost_price, COALESCE(paid_to, 'FRIEND'),
                       COALESCE(own_stock, 0), COALESCE(settled, 1), COALESCE(customer, ''),
                       COALESCE(customer_chat_id, 0), COALESCE(checkout_id, ''),
                       COALESCE(warranty_tier, 'none'), COALESCE(item_label, ''),
                       COALESCE(bf_title, ''), COALESCE(bf_account_code, ''),
                       COALESCE(roblox_user, ''), COALESCE(source, 'MINIAPP')
                FROM orders
                WHERE UPPER(ref_id) = UPPER(?)
                LIMIT 1
                """,
                (clean_ref,),
            )
        ).fetchone()
    if not row:
        return False, f"Order {clean_ref} not found"

    (
        o_ref, o_stat, o_meth, o_sup_stat, bf_aid, sale_p, cost_p, o_paid_to,
        o_own, o_settled, o_cust, tg_uid, o_cid, w_tier, o_item_lbl,
        o_bf_title, o_bf_code, o_rblx, o_source,
    ) = row
    if str(o_meth).upper() != "BLOXFRUIT" or str(o_stat).upper() != "ON_HOLD" or str(o_sup_stat).lower() != "bf_failed" or int(bf_aid or 0) <= 0:
        return False, f"Order {o_ref} is not a retryable failed Blox Fruits order"

    bf_aid = int(bf_aid)
    sale_p = int(sale_p or 0)
    cost_p = int(cost_p or 0)
    bf_code = o_bf_code or o_rblx or f"BF-{bf_aid}"
    bf_title = o_bf_title or o_item_lbl or bf_code
    w_tier = str(w_tier or "none").strip().lower()
    active_bot = bot or (_HttpBotFallback(BOT_TOKEN) if BOT_TOKEN else None)

    try:
        bf_res = await bshop_bf_create_order(
            bf_aid,
            idempotency_key=str(uuid.uuid4()),
            notes=f"AShop {o_ref} retry",
        )
        creds_obj = bf_res.get("credentials") or (bf_res.get("account") or {}).get("credentials") or {}
        sup_no = str(bf_res.get("order_number") or "")
        w_hours = 168 if w_tier == "full_7d" else (24 if w_tier == "basic_24h" else 0)
        now_dt = now_mmt()
        end_iso = now_dt.isoformat()
        w_exp_iso = (now_dt + datetime.timedelta(hours=w_hours)).isoformat() if w_hours > 0 else ""
        w_label = "7-Day Full Warranty (+30%)" if w_tier == "full_7d" else ("24h Basic Warranty (+10%)" if w_tier == "basic_24h" else "No Warranty")
        async with open_db() as db_bf:
            await db_bf.execute(
                """
                UPDATE orders
                SET status = 'COMPLETED', end_time = ?, duration_seconds = 1,
                    supplier = 'BSHOP', supplier_order_number = ?, supplier_status = 'completed',
                    supplier_error = '', profit = ?, bf_credentials_json = ?, warranty_expires_at = ?
                WHERE ref_id = ?
                """,
                (end_iso, sup_no, sale_p - cost_p, json.dumps(creds_obj), w_exp_iso, o_ref),
            )
            await db_bf.commit()

        await log_order_debt_add(
            o_ref, sale_p, cost_p, o_paid_to, bool(o_own), int(o_settled or 0),
            actor_id=actor_id, note=f"BLOXFRUIT {bf_code} retry",
        )
        if int(tg_uid or 0) > 0:
            await add_user_notification(
                int(tg_uid), "ORDER_COMPLETED", o_ref,
                f"Blox Fruits Account Delivered ({o_ref})",
                f"Blox Fruits အကောင့် ပို့ဆောင်ပြီး ({o_ref})",
                f"{bf_title} credentials are ready in your order detail.",
                f"{bf_title} အကောင့်အချက်အလက်များ အော်ဒါထဲတွင် ကြည့်နိုင်ပါပြီ။",
                deep_link_type="order", deep_link_id=o_ref,
            )
            await record_customer_completed_order(
                tg_user_id=int(tg_uid), username=(o_cust or str(tg_uid)).lstrip("@"), roblox_user=bf_code,
                robux_amount=0, sale_price=sale_p, order_time=end_iso, order_ref_id=o_ref,
            )

        if active_bot is not None:
            v_buf = await generate_bf_voucher_image(
                ref_id=o_ref,
                account_title=bf_title,
                sale_price=sale_p,
                warranty_label=w_label,
                status="DELIVERED",
                shop_name=await get_shop_name(),
            )
            v_bytes = v_buf.getvalue()
            if int(tg_uid or 0) > 0:
                dm_bf_uid = await resolve_telegram_dm_chat_id(int(tg_uid))
                if is_telegram_uid(dm_bf_uid):
                    try:
                        await active_bot.send_photo(
                            chat_id=dm_bf_uid,
                            photo=io.BytesIO(v_bytes),
                            caption=f"🍎 <b>Blox Fruits Account Delivered · <code>{html.escape(o_ref)}</code></b>\n🛡️ {html.escape(w_label)}",
                            parse_mode="HTML",
                        )
                        from bf_delivery import send_bf_credentials_dm
                        ma_url_cfg = (await get_config("miniapp_url", "")).strip()
                        await send_bf_credentials_dm(
                            active_bot,
                            dm_bf_uid,
                            {
                                "ref_id": o_ref,
                                "bf_title": bf_title,
                                "bf_account_code": bf_code,
                                "warranty_tier": w_tier,
                                "warranty_label": w_label,
                                "warranty_expires_at": w_exp_iso,
                            },
                            creds_obj,
                            miniapp_url=ma_url_cfg,
                        )
                    except Exception as exc_dm_bf:
                        print(f"[BF RETRY DM ERR] {o_ref}: {type(exc_dm_bf).__name__}")
            ops_c = (await get_app_order_chat_id()) if str(o_source).upper() == "MINIAPP" else (await get_order_chat_id())
            ops_c = ops_c or (await get_ops_chat_id())
            if ops_c:
                try:
                    await active_bot.send_photo(
                        chat_id=ops_c,
                        photo=io.BytesIO(v_bytes),
                        caption=(
                            f"🍎 <b>Blox Fruits Sold (Retry):</b> <code>{html.escape(o_ref)}</code>\n"
                            f"• {html.escape(bf_title)}\n"
                            f"• Sale: <code>{sale_p:,} Ks</code> | Profit: <b>{sale_p - cost_p:,} Ks</b>\n"
                            f"• Warranty: {html.escape(w_label)}"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        try:
            from miniapp_api import invalidate_bf_catalog_cache
            invalidate_bf_catalog_cache(bf_aid)
        except Exception:
            pass
        await log_app_event(
            "bf_retry_ok", tg_user_id=int(tg_uid or 0), ref_id=o_ref,
            detail={"bf_account_id": bf_aid, "sale_price": sale_p},
        )
        return True, f"Purchased BF-{bf_aid} ({o_ref})"
    except Exception as exc_bf:
        err_txt = exc_bf.friendly_message() if isinstance(exc_bf, BShopAPIError) else str(exc_bf)
        async with open_db() as db_bf:
            await db_bf.execute(
                "UPDATE orders SET supplier_error = ? WHERE ref_id = ?",
                (err_txt[:300], o_ref),
            )
            await db_bf.commit()
        await log_app_event(
            "bf_retry_failed", level="warn", tg_user_id=int(tg_uid or 0), ref_id=o_ref,
            detail={"bf_account_id": bf_aid, "error": err_txt[:220]},
        )
        return False, err_txt


async def render_stock_summary() -> str:
    """Computes live Base / Reserved / Available inventory summary for PLUS, GROUP, 500 R$ GC, and 1,000 R$ GC."""
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    reupload_cutoff_iso = (now_dt - datetime.timedelta(hours=24)).isoformat()
    async with open_db() as db:
        cfg = dict(await (await db.execute(
            """
            SELECT key, value FROM bot_config
            WHERE key IN (
                'stock_qty_plus', 'stock_qty_gp', 'stock_qty_gc', 'stock_qty_gc_500',
                'toggle_plus_in_stock', 'toggle_gp_in_stock', 'toggle_gc_available', 'toggle_gc_500_available',
                'stock_mode_plus', 'stock_mode_gp', 'stock_mode_gc', 'stock_mode_gc_500'
            )
            """
        )).fetchall())
        reserved = {"PLUS": 0, "GROUP": 0, "GIFTCARD_500": 0, "GIFTCARD": 0}
        rows = await (await db.execute(
            """
            SELECT items_json FROM miniapp_checkouts
            WHERE status = 'PENDING_REVIEW'
               OR (status = 'AWAITING_PAYMENT' AND expires_at > ?)
               OR (status = 'REUPLOAD_REQUESTED' AND updated_at > ?)
            """,
            (now_iso, reupload_cutoff_iso),
        )).fetchall()
        for (items_raw,) in rows:
            try:
                for it in json.loads(items_raw or "[]"):
                    bucket = resolve_stock_bucket(
                        str(it.get("method") or ""),
                        product_id=str(it.get("product_id") or ""),
                        gc_robux_per_card=int(it.get("gc_robux_per_card") or 0),
                        item_label=str(it.get("item_label") or it.get("title_en") or ""),
                    )
                    if bucket in reserved:
                        reserved[bucket] += normalize_stock_units(bucket, int(it.get("amount") or 0))
            except Exception:
                pass

    lines = ["📦 <b>Live Inventory Stock</b>\n"]
    specs = [
        ("PLUS", "Plus Transfer", "stock_qty_plus", "toggle_plus_in_stock", "stock_mode_plus", "R$"),
        ("GROUP", "Group Payout", "stock_qty_gp", "toggle_gp_in_stock", "stock_mode_gp", "R$"),
        ("GIFTCARD_500", "500 R$ Gift Card", "stock_qty_gc_500", "toggle_gc_500_available", "stock_mode_gc_500", "cards"),
        ("GIFTCARD", "1,000 R$ Gift Card", "stock_qty_gc", "toggle_gc_available", "stock_mode_gc", "cards"),
    ]
    for m_key, label, qk, tk, mk, unit in specs:
        try:
            base_q = int(str(cfg.get(qk, "-1") or "-1").strip())
        except ValueError:
            base_q = -1
        on_flag = cfg.get(tk, "1") == "1"
        mode_val = str(cfg.get(mk, "") or "").strip().lower()
        res_q = reserved[m_key]
        if mode_val == "preorder":
            base_lbl = "Unlimited" if base_q < 0 else f"Base <code>{base_q:,}</code>"
            lines.append(f"• 🟡 <b>{label}:</b> PRE-ORDER ({base_lbl} | Reserved: {res_q:,} {unit})")
        elif base_q < 0:
            st_lbl = "🟢 Unlimited" if on_flag and mode_val != "out_of_stock" else "🔴 OFF"
            lines.append(f"• <b>{label}:</b> {st_lbl} (Reserved: {res_q:,} {unit})")
        else:
            avail_q = max(0, base_q - res_q)
            st_lbl = "🟢" if (on_flag and mode_val != "out_of_stock" and avail_q > 0) else "🔴"
            lines.append(
                f"• {st_lbl} <b>{label}:</b> Base <code>{base_q:,}</code> | Reserved <code>{res_q:,}</code> | Avail <b>{avail_q:,}</b> {unit}"
            )
    lines.append("\n<i>Update: <code>/setstock &lt;plus|gp|gc500|gc1000&gt; &lt;qty|on|off|preorder|unlimited&gt;</code></i>")
    return "\n".join(lines)


async def cmd_stock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await update.message.reply_text(await render_stock_summary(), parse_mode="HTML")


async def render_creators_summary() -> str:
    async with open_db() as db:
        rows = await (await db.execute(
            """
            SELECT cc.code, cc.creator_name, cc.tg_handle, cc.is_active,
                   COUNT(o.ref_id), COALESCE(SUM(o.sale_price), 0)
            FROM creator_codes cc
            LEFT JOIN orders o
              ON UPPER(COALESCE(o.creator_code, '')) = UPPER(cc.code)
             AND o.status = 'COMPLETED'
            GROUP BY cc.code
            ORDER BY COALESCE(SUM(o.sale_price), 0) DESC, cc.code ASC
            """
        )).fetchall()
    if not rows:
        return (
            "🎬 <b>Creator Codes (0)</b>\n\n"
            "<i>No creator codes yet.</i>\n"
            "Add one: <code>/addcreator &lt;CODE&gt; &lt;Name&gt; [@handle]</code>"
        )
    lines = [f"🎬 <b>Creator Codes ({len(rows)})</b>\n"]
    for code, cname, handle, active, o_cnt, sales_mmk in rows:
        dot = "🟢" if active else "🔴"
        h_str = f" ({html.escape(handle)})" if handle else ""
        lines.append(
            f"• {dot} <code>{html.escape(code)}</code> — <b>{html.escape(cname)}</b>{h_str}\n"
            f"  Completed: <b>{int(o_cnt or 0):,}</b> orders | Sales: <code>{int(sales_mmk or 0):,} Ks</code>"
        )
    lines.append("\n<i>Commands: <code>/addcreator</code> | <code>/delcreator</code> | <code>/creatorstats [CODE]</code></i>")
    return "\n".join(lines)


async def cmd_creators(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    await update.message.reply_text(await render_creators_summary(), parse_mode="HTML")


async def cmd_addcreator(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "⚠️ <b>Usage:</b> <code>/addcreator &lt;CODE&gt; &lt;Creator Name&gt; [@handle]</code>\n"
            "<i>Example:</i> <code>/addcreator ACEY AceyGaming @aceyredd</code>",
            parse_mode="HTML",
        )
        return
    code = re.sub(r"[^A-Za-z0-9_-]", "", args[0].strip()).upper()
    if len(code) < 2 or len(code) > 24:
        await update.message.reply_text("❌ Code must be 2–24 letters, numbers, `_` or `-`.", parse_mode="HTML")
        return
    rest = list(args[1:])
    tg_handle = ""
    if rest and rest[-1].startswith("@"):
        tg_handle = rest.pop().strip()
    creator_name = " ".join(rest).strip() or code
    now_iso = now_mmt_iso()
    async with open_db() as db:
        await db.execute(
            """
            INSERT INTO creator_codes (code, creator_name, tg_handle, is_active, created_at)
            VALUES (?, ?, ?, 1, ?)
            ON CONFLICT(code) DO UPDATE SET
                creator_name = excluded.creator_name,
                tg_handle = CASE WHEN excluded.tg_handle != '' THEN excluded.tg_handle ELSE creator_codes.tg_handle END,
                is_active = 1
            """,
            (code, creator_name[:60], tg_handle[:40], now_iso),
        )
        await db.commit()
    h_str = f" ({html.escape(tg_handle)})" if tg_handle else ""
    await update.message.reply_text(
        f"✅ Creator code <code>{html.escape(code)}</code> active for <b>{html.escape(creator_name)}</b>{h_str}.",
        parse_mode="HTML",
    )


async def cmd_delcreator(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/delcreator &lt;CODE&gt;</code>", parse_mode="HTML")
        return
    code = context.args[0].strip().upper()
    async with open_db() as db:
        cur = await db.execute("UPDATE creator_codes SET is_active = 0 WHERE UPPER(code) = ?", (code,))
        await db.commit()
    if cur.rowcount == 0:
        await update.message.reply_text(f"❌ Creator code <code>{html.escape(code)}</code> not found.", parse_mode="HTML")
        return
    await update.message.reply_text(f"🔴 Deactivated creator code <code>{html.escape(code)}</code>.", parse_mode="HTML")


async def cmd_creatorstats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text(await render_creators_summary(), parse_mode="HTML")
        return
    code = context.args[0].strip().upper()
    async with open_db() as db:
        c_row = await (await db.execute(
            "SELECT code, creator_name, tg_handle, is_active FROM creator_codes WHERE UPPER(code) = ?",
            (code,),
        )).fetchone()
        if not c_row:
            await update.message.reply_text(f"❌ Creator code <code>{html.escape(code)}</code> not found.", parse_mode="HTML")
            return
        agg = await (await db.execute(
            """
            SELECT COUNT(*), COALESCE(SUM(sale_price), 0), COALESCE(SUM(profit), 0),
                   COUNT(DISTINCT customer_chat_id)
            FROM orders
            WHERE UPPER(COALESCE(creator_code, '')) = ? AND status = 'COMPLETED'
            """,
            (code,),
        )).fetchone()
        recent = await (await db.execute(
            """
            SELECT ref_id, method, sale_price, start_time
            FROM orders
            WHERE UPPER(COALESCE(creator_code, '')) = ? AND status = 'COMPLETED'
            ORDER BY start_time DESC LIMIT 8
            """,
            (code,),
        )).fetchall()
    lines = [
        f"📊 <b>Creator Stats · <code>{html.escape(c_row[0])}</code></b>",
        f"• Name: <b>{html.escape(c_row[1])}</b> ({'Active 🟢' if c_row[3] else 'Inactive 🔴'})",
        f"• Completed Orders: <b>{int(agg[0] or 0):,}</b> | Unique Buyers: <b>{int(agg[3] or 0):,}</b>",
        f"• Total Sales: <code>{int(agg[1] or 0):,} Ks</code> | Profit: <code>{int(agg[2] or 0):,} Ks</code>",
    ]
    if recent:
        lines.append("\n<b>Recent Completed:</b>")
        for r_ref, r_m, r_s, r_ts in recent:
            lines.append(f"  • <code>{html.escape(r_ref)}</code> [{html.escape(r_m)}] — {int(r_s or 0):,} Ks ({str(r_ts)[:10]})")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_setreviewcashback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        en = await get_config("toggle_review_cashback", "0") == "1"
        amt = await get_config("review_reward_coins", "300")
        await update.message.reply_text(
            f"⭐ <b>Review Cashback (1× per user)</b>\n"
            f"• Status: <b>{'ON 🟢' if en else 'OFF 🔴'}</b>\n"
            f"• Amount: <code>{int(amt or 0):,} Ks</code>\n\n"
            f"<i>Usage: <code>/setreviewcashback &lt;on|off|amount&gt;</code></i>",
            parse_mode="HTML",
        )
        return
    tok = args[0].strip().lower().replace(",", "")
    if tok in ("on", "1", "enable"):
        await set_config("toggle_review_cashback", "1")
        await update.message.reply_text("🟢 Review cashback enabled (one-time per user).", parse_mode="HTML")
    elif tok in ("off", "0", "disable"):
        await set_config("toggle_review_cashback", "0")
        await update.message.reply_text("🔴 Review cashback disabled.", parse_mode="HTML")
    elif tok.isdigit() and int(tok) <= 50000:
        await set_config("review_reward_coins", str(int(tok)))
        await update.message.reply_text(f"✅ Review cashback amount set to <code>{int(tok):,} Ks</code> (1× per user).", parse_mode="HTML")
    else:
        await update.message.reply_text("⚠️ Use <code>on</code>, <code>off</code>, or a Ks amount (0–50,000).", parse_mode="HTML")


async def cmd_setreferralreward(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    args = context.args or []
    if not args:
        en = await get_config("toggle_referral_reward", "0") == "1"
        mode = (await get_config("referral_reward_mode", "percent")).strip().lower()
        pct = await get_config("referral_reward_pct", "2")
        amt = await get_config("referral_reward_coins", "500")
        min_mmk = await get_config("referral_min_order_mmk", "5000")
        cap_mmk = await get_config("referral_reward_cap_mmk", "5000")
        scope = await get_config("referral_scope", "first_order")
        target = await get_config("referral_payout_target", "referrer_only")
        rate_str = f"{pct}% (cap {int(float(cap_mmk or 0)):,} Ks)" if mode == "percent" else f"{int(float(amt or 0)):,} Ks fixed"
        await update.message.reply_text(
            f"🔗 <b>Referral Reward</b>\n"
            f"• Status: <b>{'ON 🟢' if en else 'OFF 🔴'}</b>\n"
            f"• Mode/Rate: <code>{html.escape(rate_str)}</code>\n"
            f"• Min Order: <code>{int(float(min_mmk or 0)):,} Ks</code>\n"
            f"• Scope: <code>{html.escape(scope)}</code> | Target: <code>{html.escape(target)}</code>\n\n"
            f"<i>Usage:</i>\n"
            f"• <code>/setreferralreward on|off</code>\n"
            f"• <code>/setreferralreward 2%</code> (percent mode)\n"
            f"• <code>/setreferralreward fixed 500</code>\n"
            f"• <code>/setreferralreward min 5000</code>\n"
            f"• <code>/setreferralreward cap 5000</code>\n"
            f"• <code>/setreferralreward scope first_order|first_3|all_orders</code>\n"
            f"• <code>/setreferralreward target referrer_only|both</code>",
            parse_mode="HTML",
        )
        return
    tok = args[0].strip().lower().replace(",", "")
    if tok in ("on", "1", "enable"):
        await set_config("toggle_referral_reward", "1")
        await update.message.reply_text("🟢 Referral reward enabled.", parse_mode="HTML")
    elif tok in ("off", "0", "disable"):
        await set_config("toggle_referral_reward", "0")
        await update.message.reply_text("🔴 Referral reward disabled.", parse_mode="HTML")
    elif tok.endswith("%"):
        try:
            pct_val = float(tok[:-1])
        except ValueError:
            pct_val = -1.0
        if 0 < pct_val <= 25:
            await set_config("referral_reward_mode", "percent")
            await set_config("referral_reward_pct", f"{pct_val:g}")
            await update.message.reply_text(f"✅ Referral reward set to <b>{pct_val:g}%</b> of completed order cash paid.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Percentage must be between 0.1% and 25%.", parse_mode="HTML")
    elif tok == "fixed" and len(args) >= 2:
        val_s = args[1].strip().replace(",", "")
        if val_s.isdigit() and 0 <= int(val_s) <= 50000:
            await set_config("referral_reward_mode", "fixed")
            await set_config("referral_reward_coins", str(int(val_s)))
            await update.message.reply_text(f"✅ Referral reward set to <b>{int(val_s):,} Ks</b> fixed.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Fixed amount must be 0–50,000 Ks.", parse_mode="HTML")
    elif tok == "min" and len(args) >= 2:
        val_s = args[1].strip().replace(",", "")
        if val_s.isdigit() and 0 <= int(val_s) <= 1000000:
            await set_config("referral_min_order_mmk", str(int(val_s)))
            await update.message.reply_text(f"✅ Referral minimum order set to <code>{int(val_s):,} Ks</code>.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Minimum order must be 0–1,000,000 Ks.", parse_mode="HTML")
    elif tok == "cap" and len(args) >= 2:
        val_s = args[1].strip().replace(",", "")
        if val_s.isdigit() and 0 <= int(val_s) <= 100000:
            await set_config("referral_reward_cap_mmk", str(int(val_s)))
            await update.message.reply_text(f"✅ Referral per-order reward cap set to <code>{int(val_s):,} Ks</code>.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Cap must be 0–100,000 Ks.", parse_mode="HTML")
    elif tok == "scope" and len(args) >= 2:
        sc = args[1].strip().lower()
        if sc in ("first_order", "first_3", "all_orders"):
            await set_config("referral_scope", sc)
            await update.message.reply_text(f"✅ Referral scope set to <code>{html.escape(sc)}</code>.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Scope must be <code>first_order</code>, <code>first_3</code>, or <code>all_orders</code>.", parse_mode="HTML")
    elif tok == "target" and len(args) >= 2:
        tg = args[1].strip().lower()
        if tg in ("referrer_only", "both"):
            await set_config("referral_payout_target", tg)
            await update.message.reply_text(f"✅ Referral payout target set to <code>{html.escape(tg)}</code>.", parse_mode="HTML")
        else:
            await update.message.reply_text("⚠️ Target must be <code>referrer_only</code> or <code>both</code>.", parse_mode="HTML")
    elif tok.isdigit() and int(tok) <= 50000:
        await set_config("referral_reward_mode", "fixed")
        await set_config("referral_reward_coins", str(int(tok)))
        await update.message.reply_text(f"✅ Referral reward amount set to <code>{int(tok):,} Ks</code> (fixed).", parse_mode="HTML")
    else:
        await update.message.reply_text(
            "⚠️ Use <code>on|off|2%|fixed &lt;amt&gt;|min &lt;mmk&gt;|cap &lt;mmk&gt;|scope ...|target ...</code>.",
            parse_mode="HTML",
        )


def _parse_bf_item_tokens(tokens: list[str]) -> list[tuple[dict[str, Any], int]]:
    resolved: list[tuple[dict[str, Any], int]] = []
    for tok in tokens:
        hit = resolve_bf_gp_token(tok)
        if hit:
            resolved.append(hit)
    return resolved


def _parse_bf_order_args(
    args: list[str],
    default_collector: str,
) -> dict[str, Any]:
    """Parses `[user] <item(s)...> [paid_mmk] [cost_mmk] [me|fr] [nt]`."""
    clean_args, exclude_timer = _pop_notime_flag(list(args or []))
    paid_to = default_collector
    explicit_paid_to = False
    if clean_args and clean_args[-1].lower() in ("me", "my", "admin", "fr", "friend", "partner"):
        tok = clean_args.pop(-1).lower()
        paid_to = "ME" if tok in ("me", "my", "admin") else "FRIEND"
        explicit_paid_to = True

    # Pull optional trailing numeric overrides [paid_mmk] [cost_mmk]
    nums: list[int] = []
    while clean_args and len(nums) < 2:
        cand = clean_args[-1].replace(",", "").strip()
        if cand.lower().endswith("k"):
            parsed_n = _parse_mmk_token(cand)
            if parsed_n is not None and parsed_n >= 1000:
                nums.append(parsed_n)
                clean_args.pop(-1)
                continue
        if cand.isdigit() and int(cand) >= 1000:
            nums.append(int(cand))
            clean_args.pop(-1)
            continue
        break
    nums.reverse()
    custom_sale = nums[0] if len(nums) >= 1 else None
    custom_cost = nums[1] if len(nums) >= 2 else None

    roblox_user = ""
    items: list[tuple[dict[str, Any], int]] = []
    for tok in clean_args:
        hit = resolve_bf_gp_token(tok)
        if hit:
            items.append(hit)
        elif not roblox_user:
            roblox_user = tok.strip().lstrip("@")

    return {
        "roblox_user": roblox_user,
        "items": items,
        "custom_sale": custom_sale,
        "custom_cost": custom_cost,
        "paid_to": paid_to,
        "explicit_paid_to": explicit_paid_to,
        "exclude_timer": exclude_timer,
    }


async def _get_bf_sell_buy_rates() -> tuple[int, int]:
    sell_r = await get_bf_gp_rate_mmk()
    raw_buy = await get_config("bf_gp_buy_rate", str(DEFAULT_BF_GP_BUY_RATE_MMK))
    try:
        buy_val = int(round(float(raw_buy or 0)))
        buy_r = buy_val if 1 <= buy_val <= 500 else DEFAULT_BF_GP_BUY_RATE_MMK
    except (TypeError, ValueError):
        buy_r = DEFAULT_BF_GP_BUY_RATE_MMK
    return sell_r, buy_r


async def _format_bf_quote_html(items: list[tuple[dict[str, Any], int]]) -> str:
    sell_r, buy_r = await _get_bf_sell_buy_rates()
    item_lbl, total_rbx, _ = format_bf_multi_items(items)
    total_sell = sum(calc_bf_item_prices(it, q, sell_r, buy_r)[0] for it, q in items)
    total_buy = sum(calc_bf_item_prices(it, q, sell_r, buy_r)[1] for it, q in items)
    profit = total_sell - total_buy
    return (
        f"🎮 <b>BF Price Quote</b>\n"
        f"• Item: <b>{html.escape(item_lbl)}</b>\n"
        f"• Robux: <code>{total_rbx:,} R$</code>\n"
        f"• Sell: <b>{total_sell:,} Ks</b>\n"
        f"• Buy (Cost): <code>{total_buy:,} Ks</code>\n"
        f"• Profit: <b>{profit:,} Ks</b>"
    )


async def _save_and_notify_bf_order(
    bot,
    *,
    customer_handle: str,
    customer_chat_id: int | None,
    customer_bconn_id: str | None,
    roblox_user: str,
    items: list[tuple[dict[str, Any], int]],
    custom_sale: int | None,
    custom_cost: int | None,
    paid_to: str,
    exclude_timer: bool,
    is_silent: bool,
    source: str,
    order_chat_id: int,
    ops_chat_id: int,
    replied_pid: str | None = None,
    kpay_txn_id: str | None = None,
    kpay_meta_html: str = "",
    kpay_warn_html: str = "",
    qr_cache_key: str = "",
    triggered_by: str = "Admin",
) -> str:
    sell_r, buy_r = await _get_bf_sell_buy_rates()
    item_lbl, total_rbx, icon_csv = format_bf_multi_items(items)
    def_sell = sum(calc_bf_item_prices(it, q, sell_r, buy_r)[0] for it, q in items)
    def_buy = sum(calc_bf_item_prices(it, q, sell_r, buy_r)[1] for it, q in items)
    sale_price = int(custom_sale) if custom_sale is not None else def_sell
    cost_price = int(custom_cost) if custom_cost is not None else def_buy
    profit = sale_price - cost_price

    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    today_str = now_dt.strftime("%Y%m%d")
    own_stock_on = await is_feature_enabled("toggle_own_stock")
    own_stock_val = 1 if own_stock_on else 0
    settled_val = 1 if paid_to == "ME" else 0
    prefix = "SAL" if is_silent else "ORD"
    ref_id = await _generate_unique_ref_id(prefix, today_str)
    status_val = "COMPLETED" if is_silent else "PENDING"

    async with open_db() as db:
        await db.execute(
            """
            INSERT INTO orders (
                ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
                start_time, end_time, duration_seconds, status, method, paid_to, settled,
                receipt_file_id, customer_chat_id, customer_bconn_id, kpay_txn_id, own_stock,
                source, exclude_timer, supplier, item_label, bf_title
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'BF_GAMEPASS', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'LOCAL', ?, ?)
            """,
            (
                ref_id, customer_handle, roblox_user or "N/A", total_rbx, sale_price, cost_price, profit,
                now_iso, now_iso if is_silent else None, 1 if is_silent else None, status_val,
                paid_to, settled_val, replied_pid, customer_chat_id, customer_bconn_id, kpay_txn_id,
                own_stock_val, source, 1 if exclude_timer else 0, item_lbl, icon_csv,
            ),
        )
        await db.commit()

    await log_order_debt_add(
        ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
        note=f"BF_GAMEPASS {item_lbl}",
    )

    if paid_to == "FRIEND" and settled_val == 0 and replied_pid:
        await forward_kpay_receipt_to_friend(
            bot, ref_id, sale_price, paid_to, [replied_pid], kpay_txn_id,
            cost_price=cost_price, profit=profit, own_stock=own_stock_on,
            method="BF_GAMEPASS", roblox_user=roblox_user or "N/A", robux_amount=total_rbx,
            settled=settled_val, kpay_meta_html=kpay_meta_html, qr_cache_key=qr_cache_key,
        )

    shop_name = await get_shop_name()
    img_buf = await generate_order_receipt_image(
        ref_id=ref_id,
        roblox_user=roblox_user or "N/A",
        robux_amount=total_rbx,
        sale_price=sale_price,
        status=status_val,
        method="BF_GAMEPASS",
        shop_name=shop_name,
        bot=bot,
        item_label=item_lbl,
        item_icons=icon_csv,
    )
    img_buf.seek(0)
    k_blk = f"\n{kpay_meta_html}" if kpay_meta_html else ""
    w_blk = f"\n{kpay_warn_html}" if kpay_warn_html else ""
    hdr = "✅ <b>BF Silent Sale</b>" if is_silent else "🎮 <b>BF ORDER LOGGED</b>"
    cap = (
        f"{hdr}\n"
        f"• Item: <b>{html.escape(item_lbl)}</b> ({total_rbx:,} R$)\n"
        f"• Roblox: <code>{html.escape(roblox_user or 'N/A')}</code>\n"
        f"• Total: <code>{sale_price:,} Ks</code> | Cost: <code>{cost_price:,}</code> | Profit: <b>{profit:,} Ks</b>\n"
        f"• Collector: <b>{html.escape(paid_to)}</b> | Buyer: @{html.escape(customer_handle)}\n"
        f"• Ref: <code>{html.escape(ref_id)}</code>{k_blk}{w_blk}"
    )
    kb = None if is_silent else build_order_card_keyboard(ref_id, "BF_GAMEPASS", roblox_user or "N/A", item_lbl[:18])
    try:
        await bot.send_photo(
            chat_id=order_chat_id,
            photo=io.BytesIO(img_buf.getvalue()),
            caption=cap,
            parse_mode="HTML",
            reply_markup=kb,
        )
    except Exception:
        await bot.send_message(chat_id=order_chat_id, text=cap, parse_mode="HTML", reply_markup=kb)

    if not is_silent and customer_chat_id:
        dm_dest = await resolve_telegram_dm_chat_id(int(customer_chat_id))
        if is_telegram_uid(dm_dest):
            try:
                kw = {"chat_id": dm_dest, "photo": io.BytesIO(img_buf.getvalue()), "caption": f"🎮 <b>Order Confirmed · <code>{html.escape(ref_id)}</code></b>\n• {html.escape(item_lbl)}\n• Roblox: <code>{html.escape(roblox_user or 'N/A')}</code>\n• Total: <b>{sale_price:,} MMK</b>", "parse_mode": "HTML"}
                if customer_bconn_id:
                    kw["business_connection_id"] = customer_bconn_id
                await bot.send_photo(**kw)
            except Exception:
                pass
    return ref_id


async def _handle_bf_dm_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    customer_chat,
    b_conn_id: str | None,
    ops_chat_id: int,
    order_chat_id: int,
    args: list[str],
    is_silent: bool,
    replied_pid: str | None,
):
    if not args:
        sell_r, buy_r = await _get_bf_sell_buy_rates()
        await context.bot.send_message(
            chat_id=ops_chat_id,
            text=build_bf_catalog_help_html(sell_r, buy_r),
            parse_mode="HTML",
        )
        return

    default_col = await get_config("default_payment_collector", "FRIEND")
    parsed = _parse_bf_order_args(args, default_col)
    if not parsed["items"]:
        await context.bot.send_message(
            chat_id=ops_chat_id,
            text="⚠️ No valid BF item found. Run <code>.bf</code> to see codes (e.g. <code>chroma10</code>, <code>elemental</code>, <code>toxic</code>, <code>ultimate</code>).",
            parse_mode="HTML",
        )
        return

    # Quote-only mode when no Roblox username given and not replying to a receipt
    if not parsed["roblox_user"] and not replied_pid:
        await context.bot.send_message(
            chat_id=ops_chat_id,
            text=await _format_bf_quote_html(parsed["items"]),
            parse_mode="HTML",
        )
        return

    ocr_res = None
    dup_err = None
    if replied_pid:
        ocr_res, dup_err = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label="DM .bf")
        if dup_err:
            await context.bot.send_message(chat_id=ops_chat_id, text=dup_err, parse_mode="HTML")
            return
    paid_to = parsed["paid_to"]
    if ocr_res and not parsed["explicit_paid_to"] and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
        paid_to = ocr_res["detected_collector"]

    cust_handle = (customer_chat.username or customer_chat.first_name or str(customer_chat.id)).lstrip("@")
    await _save_and_notify_bf_order(
        context.bot,
        customer_handle=cust_handle,
        customer_chat_id=customer_chat.id,
        customer_bconn_id=b_conn_id,
        roblox_user=parsed["roblox_user"] or "N/A",
        items=parsed["items"],
        custom_sale=parsed["custom_sale"],
        custom_cost=parsed["custom_cost"],
        paid_to=paid_to,
        exclude_timer=parsed["exclude_timer"],
        is_silent=is_silent,
        source="TELEGRAM",
        order_chat_id=order_chat_id,
        ops_chat_id=ops_chat_id,
        replied_pid=replied_pid,
        kpay_txn_id=ocr_res.get("txn_id") if ocr_res else None,
        kpay_meta_html=format_kpay_scan_summary_html(ocr_res, compact=True, include_warnings=False) if ocr_res else "",
        kpay_warn_html=format_kpay_warnings_html(ocr_res) if ocr_res else "",
        qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
    )


async def _handle_bf_group_command(update: Update, context: ContextTypes.DEFAULT_TYPE, is_silent: bool):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not await ensure_order_group_allowed(update):
        return
    args = list(context.args or [])
    if not args:
        sell_r, buy_r = await _get_bf_sell_buy_rates()
        await update.message.reply_text(build_bf_catalog_help_html(sell_r, buy_r), parse_mode="HTML")
        return

    cust_handle = "Buyer"
    rem = list(args)
    if rem and rem[0].startswith("@"):
        cust_handle = rem.pop(0).lstrip("@") or "Buyer"

    default_col = await get_config("default_payment_collector", "FRIEND")
    parsed = _parse_bf_order_args(rem, default_col)
    if not parsed["items"]:
        await update.message.reply_text(
            "⚠️ No valid BF item found. Run <code>/bf</code> to see all item codes.",
            parse_mode="HTML",
        )
        return

    if not parsed["roblox_user"]:
        await update.message.reply_text(await _format_bf_quote_html(parsed["items"]), parse_mode="HTML")
        return

    replied_pid = _get_replied_photo_id(update.message)
    ocr_res = None
    if replied_pid:
        ocr_res, dup_err = await _download_and_scan_kpay_photo(context.bot, replied_pid, err_label="/bf")
        if dup_err:
            await update.message.reply_text(dup_err, parse_mode="HTML")
            return
    paid_to = parsed["paid_to"]
    if ocr_res and not parsed["explicit_paid_to"] and ocr_res.get("detected_collector") in ("ME", "FRIEND"):
        paid_to = ocr_res["detected_collector"]

    order_chat_id = (await get_order_chat_id()) or update.effective_chat.id
    ops_chat_id = (await get_ops_chat_id()) or update.effective_chat.id
    await _save_and_notify_bf_order(
        context.bot,
        customer_handle=cust_handle,
        customer_chat_id=None,
        customer_bconn_id=None,
        roblox_user=parsed["roblox_user"],
        items=parsed["items"],
        custom_sale=parsed["custom_sale"],
        custom_cost=parsed["custom_cost"],
        paid_to=paid_to,
        exclude_timer=parsed["exclude_timer"],
        is_silent=is_silent,
        source="TELEGRAM",
        order_chat_id=order_chat_id,
        ops_chat_id=ops_chat_id,
        replied_pid=replied_pid,
        kpay_txn_id=ocr_res.get("txn_id") if ocr_res else None,
        kpay_meta_html=format_kpay_scan_summary_html(ocr_res, compact=True, include_warnings=False) if ocr_res else "",
        kpay_warn_html=format_kpay_warnings_html(ocr_res) if ocr_res else "",
        qr_cache_key=(ocr_res.get("qr_cache_key") or "") if ocr_res else "",
    )


async def cmd_bf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _handle_bf_group_command(update, context, is_silent=False)


async def cmd_bfs(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _handle_bf_group_command(update, context, is_silent=True)



