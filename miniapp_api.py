"""
Authenticated FastAPI router for the AShop Myanmar Telegram Mini App (/api/miniapp/*).
All customer endpoints require valid Telegram WebApp initData (HMAC-SHA256).
"""

from __future__ import annotations

from collections import OrderedDict
import asyncio
import base64
import datetime
import difflib
import hashlib
import hmac
import html
import io
import json
import math
import os
import random
import re
import sqlite3
import threading
import time
from typing import Any

import aiosqlite
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
import httpx
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

from bf_gamepasses import (
    BF_GP_TOTAL_COUNT,
    build_bf_gp_catalog,
    calc_bf_gp_mmk,
    calc_bf_item_prices,
    format_bf_gp_order_label,
    get_bf_gp_item,
)
from bshop_client import (
    BShopAPIError,
    bshop_bf_create_hold,
    bshop_bf_get_account,
    bshop_bf_get_facets,
    bshop_bf_get_values,
    bshop_bf_list_accounts,
    bshop_bf_release_hold,
    check_eligibility_batch as bshop_check_eligibility_batch,
    get_balance as get_bshop_balance,
    get_status as get_bshop_status,
    is_bshop_configured,
)
from config_db import (
    ADMIN_CHAT_DISPLAY_NAME,
    ADMIN_USER_ID,
    BOT_TOKEN,
    DB_PATH,
    GOOGLE_CLIENT_ID,
    MMT_TZ,
    WEB_UID_BASE,
    add_user_notification,
    calculate_robux_price,
    create_online_db_backup,
    credit_wallet_mmk,
    debit_wallet_mmk,
    ensure_customer_referral_code,
    ensure_customer_row,
    get_action_chat_id,
    get_app_order_chat_id,
    get_ashop_own_group_ids,
    get_ashop_roblox_cookie,
    get_backup_chat_id,
    get_bf_gp_rate_mmk,
    get_config,
    get_customer_completed_order_count,
    get_kpay_group_id,
    get_method_rates,
    get_ops_chat_id,
    get_order_chat_id,
    get_partner_name,
    get_review_channel_id,
    get_roblox_group_ids,
    get_support_group_id,
    parse_roblox_group_ids,
    get_telegram_bot,
    get_user_lang,
    is_admin,
    is_feature_enabled,
    is_roblox_eligible_for_app_first_bonus,
    is_telegram_uid,
    is_user_eligible_for_app_first_bonus,
    log_app_event,
    mask_giftcard_code,
    mask_giftcard_codes_list,
    normalize_stock_units,
    resolve_stock_bucket,
    notify_heard_about,
    notify_new_user_signup,
    notify_ops_error,
    now_mmt,
    now_mmt_iso,
    open_db,
    parse_giftcard_codes,
    parse_mmt,
    prune_old_backups,
    refund_checkout_wallet_if_any,
    register_store_meta_invalidator,
    remove_staged_file,
    resolve_telegram_dm_chat_id,
    save_staged_receipt_jpeg,
    set_ashop_roblox_cookie,
    set_user_lang,
)
from kpay_ocr import (
    OCR_SEMAPHORE as _OCR_SEMAPHORE,
    check_duplicate_receipt_hash,
    check_duplicate_txn_id,
    extract_kpay_sender_key,
    verify_kpay_receipt_cross_check_async,
)
from miniapp_auth import (
    get_current_tg_user,
    get_optional_tg_user,
    rate_limiter,
    require_verified_user,
    verify_csrf_origin,
)
from bot_copy import (
    get_customer_lang,
    kb_view_order,
    msg_order_received,
    msg_topup_received,
)
from orders_crm import (
    approve_miniapp_checkout,
    approve_wallet_topup,
    build_support_reply_dm_payload,
    close_partial_order_with_refund,
    complete_giftcard_order_by_ref,
    complete_order_by_ref,
    enable_buyer_partial_refund_by_ref,
    pause_order_timer_by_ref,
    refund_failed_bf_checkout_to_wallet,
    retry_failed_bf_order,
    reject_miniapp_checkout,
    reject_wallet_topup,
    request_checkout_reupload,
    resume_held_order_by_ref,
    submit_order_to_bshop,
)
from receipt_gen import generate_order_receipt_image, roblox_http_request

Image.MAX_IMAGE_PIXELS = 25_000_000
_MAX_UPLOAD_PIXELS = 20_000_000
_BF_MAX_ACCOUNTS_PER_CHECKOUT = 2
_BF_HOLD_TTL_MINUTES = 15
_WARRANTY_RATES = {
    "none": 0.0,
    "basic_24h": 0.10,
    "full_7d": 0.30,
}
_WARRANTY_LABELS = {
    "none": "No Warranty",
    "basic_24h": "24h Basic Warranty (+10%)",
    "full_7d": "7-Day Full Warranty (+30%)",
}

router = APIRouter(prefix="/api/miniapp", tags=["miniapp"])

_RBLX_NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
_CHECKOUT_ID_RE = re.compile(r"^CHK-\d{8}-\d{4,6}$", re.IGNORECASE)
_TOPUP_ID_RE = re.compile(r"^TOP-\d{8}-\d{4,6}$", re.IGNORECASE)
_MAX_RECEIPT_BYTES = 5 * 1024 * 1024
_MAX_RECEIPTS_PER_CHECKOUT = 4
_MAX_ACTIVE_UNPAID_PER_USER = 1
_CHECKOUT_TTL_MINUTES = 30
_MIN_TOPUP_MMK = 5000
_MAX_TOPUP_MMK = 500000

# Bounded RAM caches (safe for 1 GB VPS)
_rblx_profile_lock = threading.Lock()
_rblx_profile_cache: OrderedDict[str, tuple[dict[str, Any] | None, float]] = OrderedDict()
_RBLX_CACHE_MAX = 128

_rblx_group_lock = threading.Lock()
_rblx_group_cache: dict[int, tuple[dict[str, Any], float]] = {}

_group_elig_lock = threading.Lock()
_group_elig_cache: OrderedDict[str, tuple[dict[str, Any], float]] = OrderedDict()
_GROUP_ELIG_TTL_SEC = 180.0
_GROUP_ELIG_MAX_CACHE = 400
_roblox_cookie_alert_ts: float = 0.0

_qr_bytes_lock = threading.Lock()
_qr_bytes_cache: OrderedDict[str, tuple[bytes, float]] = OrderedDict()
_QR_CACHE_MAX = 8

from bf_vault_filters import extract_bf_feature_tags, filter_and_sort_bf_accounts

# Bounded Blox Fruits Vault TTL caches (low RAM on 1 GB VPS)
_bf_cache_lock = threading.Lock()
_bf_facets_cache: tuple[dict[str, Any], float] | None = None
_bf_values_cache: tuple[dict[str, Any], float] | None = None
_bf_catalog_cache: OrderedDict[int, tuple[list[dict[str, Any]], float]] = OrderedDict()
_bf_list_cache: OrderedDict[str, tuple[dict[str, Any], float]] = OrderedDict()
_bf_detail_cache: OrderedDict[int, tuple[dict[str, Any], float]] = OrderedDict()
_BF_CATALOG_CACHE_MAX = 8
_BF_CATALOG_TTL_SEC = 30.0
_BF_CATALOG_STALE_MAX_SEC = 300.0
_bf_catalog_refreshing: set[int] = set()
_BF_LIST_CACHE_MAX = 32
_BF_DETAIL_CACHE_MAX = 64

_leaderboard_cache: dict[str, tuple[dict[str, Any], float]] = {}

_http_async_client: httpx.AsyncClient | None = None
_bshop_live_cache: tuple[bool, float] | None = None
_store_meta_cache: tuple[dict[str, Any], float] | None = None
_bot_username_cache: str = ""


def clear_store_meta_cache() -> None:
    global _store_meta_cache
    _store_meta_cache = None


register_store_meta_invalidator(clear_store_meta_cache)


async def _get_bot_username() -> str:
    global _bot_username_cache
    if _bot_username_cache:
        return _bot_username_cache
    if not BOT_TOKEN:
        return ""
    try:
        resp = await _get_http_client().get(f"https://api.telegram.org/bot{BOT_TOKEN}/getMe", timeout=4.0)
        if resp.status_code == 200:
            data = resp.json() or {}
            if data.get("ok"):
                uname = str((data.get("result") or {}).get("username") or "").strip().lstrip("@")
                if uname:
                    _bot_username_cache = uname
    except Exception:
        pass
    return _bot_username_cache


def _normalize_ref_id(raw_id: str) -> str:
    s = (raw_id or "").strip().upper()
    if s.startswith("ORD-"):
        return f"#{s}"
    return s


async def _compute_avg_delivery_minutes(db: aiosqlite.Connection) -> int | None:
    try:
        cur = await db.execute(
            """
            SELECT start_time, end_time FROM orders
            WHERE status = 'COMPLETED'
              AND COALESCE(exclude_timer, 0) = 0
              AND start_time IS NOT NULL AND start_time != ''
              AND end_time IS NOT NULL AND end_time != ''
            ORDER BY end_time DESC LIMIT 40
            """
        )
        rows = await cur.fetchall()
        mins: list[float] = []
        for st_s, en_s in rows:
            try:
                t0 = datetime.datetime.fromisoformat(str(st_s).replace("Z", "+00:00"))
                t1 = datetime.datetime.fromisoformat(str(en_s).replace("Z", "+00:00"))
                if t0.tzinfo is None:
                    t0 = t0.replace(tzinfo=MMT_TZ)
                if t1.tzinfo is None:
                    t1 = t1.replace(tzinfo=MMT_TZ)
                sec = (t1 - t0).total_seconds()
                if 5 <= sec <= 7200:
                    mins.append(sec / 60.0)
            except Exception:
                continue
        if len(mins) < 3:
            return None
        mins.sort()
        median_m = mins[len(mins) // 2]
        return max(1, int(round(median_m)))
    except Exception:
        return None


def _get_http_client() -> httpx.AsyncClient:
    """Returns a pooled keep-alive async HTTP client for Roblox & Telegram API calls."""
    global _http_async_client
    if _http_async_client is None or _http_async_client.is_closed:
        _http_async_client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=4.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            follow_redirects=True,
        )
    return _http_async_client


_pending_ocr_tasks: dict[str, asyncio.Task] = {}
_bshop_stock_cache: tuple[dict[str, Any], float] | None = None
_ashop_gp_stock_cache: tuple[dict[str, Any], float] | None = None


async def _get_live_ashop_gp_stock(force: bool = False) -> dict[str, Any]:
    """Reads live AShop Group Robux balance via dedicated alt cookie (60s TTL cache)."""
    global _ashop_gp_stock_cache
    own_gids = get_ashop_own_group_ids()
    gid = int(own_gids[0]) if own_gids else 574707928
    ck = get_ashop_roblox_cookie()
    if not ck:
        return {"configured": False, "available_robux": None, "group_id": gid, "status": "no_cookie"}
    now = time.monotonic()
    if not force and _ashop_gp_stock_cache is not None and (now - _ashop_gp_stock_cache[1]) < 60.0:
        return _ashop_gp_stock_cache[0]
    snap: dict[str, Any] = {"configured": True, "available_robux": None, "group_id": gid, "status": "error"}
    try:
        st, body = await roblox_http_request(
            "GET",
            f"https://economy.roblox.com/v1/groups/{gid}/currency",
            timeout=8,
            extra_headers={"Cookie": f".ROBLOSECURITY={ck}"},
        )
        if st == 200 and body:
            data = json.loads(body) or {}
            if "robux" in data:
                snap["available_robux"] = max(0, int(data["robux"]))
                snap["status"] = "ok"
        else:
            snap["status"] = f"http_{st}"
    except Exception as exc:
        snap["status"] = f"error:{type(exc).__name__}"
        if _ashop_gp_stock_cache is not None:
            return _ashop_gp_stock_cache[0]
    _ashop_gp_stock_cache = (snap, time.monotonic())
    return snap


async def _get_live_bshop_plus_stock(force: bool = False) -> dict[str, Any]:
    """60s TTL cached read-only BShop balance + live Plus stock snapshot."""
    global _bshop_stock_cache
    if not is_bshop_configured(require_secret=False):
        return {"configured": False, "available_robux": None, "balance_mmk": None, "online": None, "status": "unconfigured"}
    now = time.monotonic()
    if not force and _bshop_stock_cache is not None and (now - _bshop_stock_cache[1]) < 60.0:
        return _bshop_stock_cache[0]
    snap: dict[str, Any] = {
        "configured": True,
        "available_robux": None,
        "balance_mmk": None,
        "online": None,
        "status": "unknown",
    }
    try:
        bal_res = await asyncio.wait_for(get_bshop_balance(client=_get_http_client()), timeout=3.5)
        if isinstance(bal_res, dict):
            dealer = bal_res.get("dealer") or {}
            stock_plus = (bal_res.get("stock") or {}).get("plus") or {}
            raw_avail = stock_plus.get("available_robux")
            if raw_avail is not None:
                snap["available_robux"] = max(0, int(raw_avail))
            if dealer.get("balance_mmk") is not None:
                snap["balance_mmk"] = float(dealer.get("balance_mmk") or 0)
            st_str = str(stock_plus.get("status") or "")
            if not st_str and snap["available_robux"] is not None:
                st_str = "available" if snap["available_robux"] > 0 else "refilling"
            snap["status"] = st_str or "unknown"
            snap["online"] = bool(stock_plus.get("online", (snap["available_robux"] or 0) > 0))
    except Exception:
        if _bshop_stock_cache is not None:
            return _bshop_stock_cache[0]
    _bshop_stock_cache = (snap, time.monotonic())
    return snap


async def await_pending_receipt_scans(scope_id: str) -> None:
    """Awaits any in-flight background OCR/submission tasks for checkout_id or topup_id."""
    sid = str(scope_id or "").strip().upper()
    if not sid:
        return
    matching = [
        task for key, task in list(_pending_ocr_tasks.items())
        if (key.startswith(f"chk:{sid}:") or key == f"sub:{sid}" or key == f"top:{sid}" or key == f"tsub:{sid}")
        and not task.done()
    ]
    if matching:
        try:
            await asyncio.wait_for(asyncio.gather(*matching, return_exceptions=True), timeout=25.0)
        except Exception:
            pass


def _track_bg_task(key: str, coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _pending_ocr_tasks[key] = task

    def _cleanup(_t: asyncio.Task) -> None:
        if _pending_ocr_tasks.get(key) is _t:
            _pending_ocr_tasks.pop(key, None)

    task.add_done_callback(_cleanup)
    return task


async def _get_live_auto_delivery_online() -> bool:
    """Checks live BShop laptop agent status with a 45s TTL cache and fast 2s timeout."""
    global _bshop_live_cache
    if not is_bshop_configured(require_secret=False):
        return False
    now = time.monotonic()
    if _bshop_live_cache is not None and (now - _bshop_live_cache[1]) < 45.0:
        return _bshop_live_cache[0]

    is_online = False
    try:
        res = await asyncio.wait_for(
            get_bshop_status(client=_get_http_client()),
            timeout=2.2,
        )
        if res.ok and isinstance(res.data, dict):
            auto = res.data.get("auto_delivery") or {}
            is_online = bool(auto.get("agent_online"))
    except Exception:
        is_online = _bshop_live_cache[0] if _bshop_live_cache is not None else False

    _bshop_live_cache = (is_online, time.monotonic())
    return is_online


def _format_item_label(method: str, raw_amount: int, bf_title: str = "", item_label: str = "") -> str:
    m_up = (method or "PLUS").strip().upper()
    amt = int(raw_amount or 0)
    if m_up == "GIFTCARD":
        qty = amt if 1 <= amt <= 20 else max(1, int(round((amt or 1000) / 1000)))
        return "$10 Roblox Gift Card" if qty == 1 else f"{qty}x $10 Roblox Gift Card"
    if m_up == "BLOXFRUIT":
        return (bf_title or "").strip() or "Blox Fruits Account"
    if m_up == "BF_GAMEPASS":
        return (item_label or bf_title or "").strip() or f"Blox Fruits Pass/Perm ({amt:,} R$)"
    return f"{amt:,} R$"


def _compute_warranty_options(base_price_mmk: int) -> dict[str, dict[str, Any]]:
    base = max(0, int(base_price_mmk or 0))
    return {
        "none": {
            "tier": "none",
            "label": _WARRANTY_LABELS["none"],
            "rate": 0.0,
            "fee_mmk": 0,
            "total_mmk": base,
            "duration_hours": 0,
        },
        "basic_24h": {
            "tier": "basic_24h",
            "label": _WARRANTY_LABELS["basic_24h"],
            "rate": 0.10,
            "fee_mmk": int(math.ceil(base * 0.10)),
            "total_mmk": base + int(math.ceil(base * 0.10)),
            "duration_hours": 24,
        },
        "full_7d": {
            "tier": "full_7d",
            "label": _WARRANTY_LABELS["full_7d"],
            "rate": 0.30,
            "fee_mmk": int(math.ceil(base * 0.30)),
            "total_mmk": base + int(math.ceil(base * 0.30)),
            "duration_hours": 168,
        },
    }


def normalize_bf_account(raw: dict[str, Any], bf_markup_mmk: int = 0) -> dict[str, Any]:
    """Strips wholesale fields (price_mmk, discount_percent) and computes buyer pricing + warranties."""
    src = raw
    if isinstance(src, dict) and isinstance(src.get("account"), dict) and "account_id" not in src:
        src = src["account"]
    item = dict(src or {})
    item.pop("price_mmk", None)
    item.pop("discount_percent", None)
    item.pop("cost_price", None)
    item.pop("wholesale_price_mmk", None)
    item.pop("credentials", None)

    inv = item.get("inventory") if isinstance(item.get("inventory"), dict) else {}
    resv = item.get("reservation") if isinstance(item.get("reservation"), dict) else {}
    val = item.get("valuation") if isinstance(item.get("valuation"), dict) else {}

    aid = int(item.get("account_id") or 0)
    retail_mmk = max(0, int(item.get("retail_price_mmk") or 0))
    base_price_mmk = retail_mmk + max(0, int(bf_markup_mmk or 0))
    title = str(item.get("display_title") or item.get("title") or f"Blox Fruits Account #{aid}")
    available = bool(resv.get("purchasable", True)) and str(resv.get("status") or "available").lower() != "sold"

    item["account_id"] = aid
    raw_code = (
        item.get("account_code")
        or item.get("batch_code")
        or item.get("public_code")
        or item.get("sku")
        or item.get("code")
        or ""
    )
    item["account_code"] = str(raw_code).strip() or f"BF-{aid}"
    item["display_title"] = title
    item["title"] = title
    item["subtitle"] = str(item.get("subtitle") or "")
    item["available"] = available
    item["level"] = int(inv.get("level") or item.get("level") or 0)
    item["sea"] = int(inv.get("sea") or 0)
    item["race"] = str(inv.get("race") or item.get("race") or "")
    item["race_stage"] = str(inv.get("race_stage") or "")
    item["v4_ready"] = bool(inv.get("v4_ready") or False)
    item["v4_full_gear"] = bool(inv.get("v4_full_gear") or False)
    item["fragments"] = int(inv.get("fragments") or 0)
    item["beli"] = int(inv.get("beli") or 0)
    item["bounty_honor"] = int(inv.get("bounty_honor") or 0)
    item["equipped_fruit"] = str(inv.get("equipped_fruit") or "")
    item["stored_fruits"] = list(inv.get("stored_fruits") or [])
    item["perm_fruits"] = list(inv.get("perm_fruits") or [])
    item["fighting_styles"] = list(inv.get("fighting_styles") or [])
    item["swords"] = list(inv.get("swords") or [])
    item["guns"] = list(inv.get("guns") or [])
    item["accessories"] = list(inv.get("accessories") or [])
    item["materials"] = list(inv.get("materials") or [])
    item["gamepasses"] = list(inv.get("gamepasses") or [])
    item["total_value_m"] = float(val.get("total_value_m") or 0)
    item["highlights"] = list(item.get("highlights") or inv.get("highlights") or [])
    item["base_price_mmk"] = base_price_mmk
    item["display_price_mmk"] = base_price_mmk
    item["retail_price_mmk"] = base_price_mmk
    item["warranty_options"] = _compute_warranty_options(base_price_mmk)
    item.update(extract_bf_feature_tags(item))
    return item


class CheckoutItemIn(BaseModel):
    product_id: str = Field(default="", max_length=64)
    method: str = Field(default="", max_length=24)
    gp_item_id: str = Field(default="", max_length=64)
    amount: int = Field(default=1, ge=1, le=50000)
    quantity: int | None = Field(default=None, ge=1, le=5)
    roblox_username: str = Field(default="", max_length=32)
    bf_account_id: int | None = Field(default=None, ge=1)
    warranty_tier: str = Field(default="basic_24h", max_length=20)


def _is_bf_gp_item(it: CheckoutItemIn) -> bool:
    return (
        it.method.strip().upper() == "BF_GAMEPASS"
        or bool(it.gp_item_id.strip())
        or it.product_id.strip().lower().startswith("bfgp-")
        or it.product_id.strip().upper() == "BF_GAMEPASS"
    )


def _is_bf_account_item(it: CheckoutItemIn) -> bool:
    return (
        it.bf_account_id is not None
        or it.product_id.strip().lower().startswith("bf-")
        or it.product_id.strip().upper() == "BLOXFRUIT"
    )


class AdminCheckoutActionRequest(BaseModel):
    action: str = Field(..., min_length=3, max_length=32)
    reason: str = Field(default="", max_length=300)
    overpayment_change_mmk: int = Field(default=0, ge=0, le=500_000)


class AdminTopupActionRequest(BaseModel):
    action: str = Field(..., min_length=3, max_length=32)
    reason: str = Field(default="", max_length=300)
    amount_mmk: int | None = Field(default=None, ge=100, le=5_000_000)


class CreateCheckoutRequest(BaseModel):
    items: list[CheckoutItemIn] = Field(..., min_length=1, max_length=10)
    use_wallet: bool = False
    use_a_coins: bool = False
    creator_code: str = Field(default="", max_length=32)
    client_request_id: str = Field(default="", max_length=64)


class RedeemReferralRequest(BaseModel):
    code: str = Field(..., min_length=3, max_length=24)


class CreateWalletTopupRequest(BaseModel):
    amount_mmk: int = Field(..., ge=_MIN_TOPUP_MMK, le=_MAX_TOPUP_MMK)
    client_request_id: str = Field(default="", max_length=64)


class ProfileUpdateRequest(BaseModel):
    custom_display_name: str | None = Field(default=None, max_length=40)
    hide_from_leaderboard: bool | None = None
    lang: str | None = Field(default=None, max_length=8)
    heard_about: str | None = Field(default=None, max_length=80)


_AVATAR_FILE_RE = re.compile(r"^av_[0-9]+_[0-9]+\.webp$")
_MAX_AVATAR_BYTES = int(2.5 * 1024 * 1024)


def _get_avatar_dir() -> str:
    d = os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "data", "avatars")
    os.makedirs(d, exist_ok=True)
    return d


def _avatar_public_url(fname: str | None) -> str:
    clean = str(fname or "").strip()
    if clean and _AVATAR_FILE_RE.match(clean):
        return f"/api/miniapp/avatars/{clean}"
    return ""


def _process_avatar_bytes_sync(raw_bytes: bytes) -> bytes:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 25_000_000
    with Image.open(io.BytesIO(raw_bytes)) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("RGB")
        w, h = im.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        im = im.crop((left, top, left + side, top + side))
        im = im.resize((256, 256), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="WEBP", quality=82, method=4)
        return buf.getvalue()


class ReviewSubmitRequest(BaseModel):
    stars: int = Field(..., ge=1, le=5)
    review_text: str = Field(default="", max_length=400)


class SupportMessageRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)
    as_admin: bool = False


class SaveRobloxRequest(BaseModel):
    roblox_username: str = Field(..., min_length=3, max_length=20)


def _format_date_short(iso_str: str | None) -> str:
    if not iso_str:
        return datetime.datetime.now(MMT_TZ).strftime("%b %Y")
    try:
        dt = datetime.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.strftime("%b %Y")
    except ValueError:
        return iso_str[:7]


def _get_download_signing_key() -> bytes:
    seed = (os.getenv("DOWNLOAD_TOKEN_SECRET", "").strip() or (BOT_TOKEN or "").strip())
    if not seed:
        raise RuntimeError("Neither DOWNLOAD_TOKEN_SECRET nor BOT_TOKEN is configured for signed downloads")
    return hashlib.sha256(f"ashop_dl::{seed}".encode("utf-8")).digest()


def _make_download_token(kind: str, resource_id: str, uid: int, ttl_sec: int = 300) -> str:
    exp = int(time.time()) + max(60, int(ttl_sec))
    payload = json.dumps({"k": kind, "r": resource_id, "u": int(uid), "e": exp}, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(_get_download_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"{b64}.{sig}"


def _verify_download_token(token: str) -> dict[str, Any]:
    parts = (token or "").strip().split(".")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(status_code=403, detail="Invalid download link")
    b64, sig = parts
    expected = hmac.new(_get_download_signing_key(), b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(expected, sig):
        raise HTTPException(status_code=403, detail="Invalid or tampered download link")
    try:
        pad = "=" * ((4 - len(b64) % 4) % 4)
        obj = json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=403, detail="Invalid download token payload")
    if int(obj.get("e") or 0) < int(time.time()):
        raise HTTPException(status_code=410, detail="Download link expired — tap Save again")
    return obj


def _is_confident_kpay_receipt(scan_res: dict[str, Any]) -> bool:
    """
    Returns True when KBZPay OCR/QR sees confident receipt signals.
    Rejects blank, selfie, or random non-receipt uploads cleanly while allowing blurry phone photos
    that still contain KBZPay structure, 0100 Txn ID, or QR token.
    """
    if bool(scan_res.get("is_valid_receipt")):
        return True
    score = int(scan_res.get("receipt_score") or 0)
    if score >= 3 and (scan_res.get("resolved_txn_id") or scan_res.get("qr_is_kpay_token")):
        return True
    return False


async def _lookup_roblox_user_live(raw_username: str) -> dict[str, Any] | None:
    """
    Resolves a public Roblox user (id, name, displayName, avatarUrl).
    Returns dict if found, {"not_found": True} if Roblox confirms non-existent, or None on network error.
    """
    clean = (raw_username or "").strip().lstrip("@")
    if not _RBLX_NAME_RE.match(clean):
        return {"not_found": True}

    key = clean.lower()
    now = time.monotonic()
    with _rblx_profile_lock:
        cached = _rblx_profile_cache.get(key)
        if cached is not None:
            val, ts = cached
            ttl = 1800.0 if val and not val.get("not_found") else 120.0
            if (now - ts) < ttl:
                _rblx_profile_cache.move_to_end(key)
                return val
            _rblx_profile_cache.pop(key, None)

    result_obj: dict[str, Any] | None = None
    try:
        # Use curl -4 via roblox_http_request (avoids httpx TLS tarpit on the VPS)
        st_u, body_u = await roblox_http_request(
            "POST",
            "https://users.roblox.com/v1/usernames/users",
            json_body={"usernames": [clean], "excludeBannedUsers": False},
            timeout=6,
        )
        if st_u == 200:
            users = (json.loads(body_u.decode("utf-8", errors="replace") or "{}") or {}).get("data") or []
            if not users or not users[0].get("id"):
                result_obj = {"not_found": True}
            else:
                u0 = users[0]
                uid = int(u0["id"])
                avatar_url = ""
                try:
                    st_t, body_t = await roblox_http_request(
                        "GET",
                        f"https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds={uid}&size=150x150&format=Png&isCircular=false",
                        timeout=6,
                    )
                    if st_t == 200:
                        thumbs = (json.loads(body_t.decode("utf-8", errors="replace") or "{}") or {}).get("data") or []
                        if thumbs and thumbs[0].get("imageUrl"):
                            avatar_url = str(thumbs[0]["imageUrl"])
                except Exception:
                    avatar_url = ""
                result_obj = {
                    "not_found": False,
                    "id": uid,
                    "username": str(u0.get("name") or clean),
                    "display_name": str(u0.get("displayName") or u0.get("name") or clean),
                    "avatar_url": avatar_url,
                }
    except Exception:
        result_obj = None

    if result_obj is not None:
        with _rblx_profile_lock:
            _rblx_profile_cache[key] = (result_obj, time.monotonic())
            _rblx_profile_cache.move_to_end(key)
            while len(_rblx_profile_cache) > _RBLX_CACHE_MAX:
                _rblx_profile_cache.popitem(last=False)

    return result_obj


async def _fetch_tg_file_bytes(file_id: str) -> bytes | None:
    fid = (file_id or "").strip()
    if not fid or not BOT_TOKEN:
        return None
    now = time.monotonic()
    with _qr_bytes_lock:
        cached = _qr_bytes_cache.get(fid)
        if cached and (now - cached[1]) < 300.0:
            _qr_bytes_cache.move_to_end(fid)
            return cached[0]

    try:
        client = _get_http_client()
        r_meta = await client.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getFile",
            params={"file_id": fid},
            timeout=8.0,
        )
        if r_meta.status_code != 200:
            return None
        meta = r_meta.json()
        if not meta.get("ok"):
            return None
        file_path = meta["result"]["file_path"]
        r_dl = await client.get(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}", timeout=10.0)
        if r_dl.status_code != 200:
            return None
        data = r_dl.content
        with _qr_bytes_lock:
            _qr_bytes_cache[fid] = (data, time.monotonic())
            _qr_bytes_cache.move_to_end(fid)
            while len(_qr_bytes_cache) > _QR_CACHE_MAX:
                _qr_bytes_cache.popitem(last=False)
        return data
    except Exception:
        return None


async def _upload_receipt_to_telegram_storage(image_bytes: bytes, caption: str) -> str:
    """Forwards a sanitized receipt JPEG silently to Telegram storage/Ops group and returns tg_file_id."""
    if not BOT_TOKEN:
        return ""
    storage_chat = await get_kpay_group_id() or await get_ops_chat_id() or await get_order_chat_id() or ADMIN_USER_ID
    if not storage_chat:
        return ""
    try:
        client = _get_http_client()
        resp = await client.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            data={
                "chat_id": str(storage_chat),
                "caption": caption[:900],
                "parse_mode": "HTML",
                "disable_notification": "true",
            },
            files={"photo": ("receipt.jpg", image_bytes, "image/jpeg")},
            timeout=15.0,
        )
        if resp.status_code == 200:
            body = resp.json()
            photos = (body.get("result") or {}).get("photo") or []
            if photos:
                return str(photos[-1].get("file_id") or "")
    except Exception as exc:
        print(f"[MINIAPP TG UPLOAD WARN] {exc}")
    return ""


async def _send_ops_approval_card(
    checkout_row: dict[str, Any],
    receipts: list[dict[str, Any]],
) -> tuple[int | None, int | None, dict[int, str]]:
    """
    Posts receipt photo(s) + interactive Admin Approval card to Telegram Orders group.
    Uploads local staged JPEGs directly (avoiding KPay group posts before approval) and returns
    (message_id, chat_id, {receipt_row_id: tg_file_id}).
    """
    if not BOT_TOKEN:
        return None, None, {}
    target_chat = await get_app_order_chat_id() or await get_ops_chat_id() or ADMIN_USER_ID
    if not target_chat:
        return None, None, {}

    try:
        checkout_id = str(checkout_row.get("checkout_id") or "")
        items = list(checkout_row.get("items") or [])
        summary = dict(checkout_row.get("verification_summary") or {})
        quoted = int(checkout_row.get("quoted_total_mmk") or 0)
        detected_sum = int(summary.get("detected_total_mmk") or 0)
        warnings = list(summary.get("warnings") or [])

        if detected_sum > 0 and detected_sum == quoted and not warnings:
            verdict_line = f"✅ <b>Amount &amp; QR/OCR Match:</b> <code>{detected_sum:,} / {quoted:,} MMK</code>"
        elif detected_sum > 0 and detected_sum != quoted:
            diff = detected_sum - quoted
            diff_lbl = f"+{diff:,}" if diff > 0 else f"{diff:,}"
            verdict_line = f"⚠️ <b>Amount Mismatch:</b> Detected <code>{detected_sum:,} MMK</code> vs Quoted <code>{quoted:,} MMK</code> (<code>{diff_lbl} Ks</code>)"
        elif detected_sum > 0:
            verdict_line = f"⚠️ <b>Detected Total:</b> <code>{detected_sum:,} / {quoted:,} MMK</code> (Warnings present)"
        else:
            verdict_line = f"⚠️ <b>Manual Verification Needed:</b> Could not confirm amount automatically (Quoted <code>{quoted:,} MMK</code>)"

        tg_username = str(checkout_row.get("tg_username") or "").strip().lstrip("@")
        tg_full_name = str(checkout_row.get("tg_full_name") or "").strip()
        tg_user_id = checkout_row.get("tg_user_id") or ""
        u_handle = f"@{html.escape(tg_username)}" if tg_username else html.escape(tg_full_name or str(tg_user_id) or "Customer")

        item_lines = []
        has_plus = False
        has_preorder = False
        for idx, it in enumerate(items, 1):
            m = str(it.get("method") or "PLUS").upper()
            pre_badge = "<b>[PRE-ORDER]</b> " if it.get("is_preorder") else ""
            if it.get("is_preorder"):
                has_preorder = True
            if m == "PLUS":
                has_plus = True
            if m == "GIFTCARD":
                qty = int(it.get("amount") or 1)
                item_lines.append(f"  {idx}. {pre_badge}🎁 <b>{qty}x $10 Gift Card</b> — <code>{int(it['sale_price']):,} Ks</code>")
            elif m == "BLOXFRUIT":
                wt = str(it.get("warranty_tier") or "none")
                wt_lbl = _WARRANTY_LABELS.get(wt, wt)
                bf_t = str(it.get("bf_title") or it.get("title_en") or f"BF-{it.get('bf_account_id') or '?'}")
                item_lines.append(
                    f"  {idx}. {pre_badge}🍎 <b>{html.escape(bf_t)}</b> ({html.escape(wt_lbl)}) — <code>{int(it['sale_price']):,} Ks</code>"
                )
            elif m == "BF_GAMEPASS":
                gp_t = str(it.get("item_label") or it.get("title_en") or "BF Gamepass/Perm")
                item_lines.append(
                    f"  {idx}. {pre_badge}🎮 <b>{html.escape(gp_t)}</b> · <code>{html.escape(str(it.get('roblox_username') or ''))}</code> — <code>{int(it['sale_price']):,} Ks</code>"
                )
            else:
                item_lines.append(
                    f"  {idx}. {pre_badge}<b>{html.escape(m)}</b> · <code>{html.escape(it.get('roblox_username') or '')}</code> "
                    f"({int(it['amount']):,} R$) — <code>{int(it['sale_price']):,} Ks</code>"
                )

        rec_lines = []
        for idx, rc in enumerate(receipts, 1):
            st = rc.get("verify_status") or "UNREADABLE"
            icon = "✅" if st == "VERIFIED_BOTH" else ("🚨" if st == "CONFLICT" else "⚠️")
            amt_s = f"{int(rc['resolved_amount_mmk']):,} Ks" if rc.get("resolved_amount_mmk") else "Amount ?"
            txn_s = rc.get("resolved_txn_id") or "Txn ?"
            rec_lines.append(f"  • Slip #{idx}: {icon} <b>{html.escape(st)}</b> | <code>{amt_s}</code> | Txn <code>{html.escape(str(txn_s))}</code>")

        p_name = await get_partner_name()
        paid_to = str(checkout_row.get("paid_to") or "FRIEND").upper()
        kpay_lbl = str(
            checkout_row.get("kpay_name_snapshot")
            or checkout_row.get("kpay_name")
            or (p_name if paid_to == "FRIEND" else "Admin")
        )
        warn_line = f"\n🚨 <b>Flags:</b> <code>{html.escape(', '.join(warnings))}</code>" if warnings else ""
        creator_c = str(checkout_row.get("creator_code") or "").strip().upper()
        creator_line = f"\n• <b>Creator Code:</b> <code>{html.escape(creator_c)}</code>" if creator_c else ""

        wallet_used = int(checkout_row.get("wallet_used_mmk") or 0)
        wallet_line = f"\n• <b>AShop Wallet Used:</b> <code>{wallet_used:,} MMK</code>" if wallet_used > 0 else ""
        bf_hold_exp = str(checkout_row.get("bf_hold_expires_at") or "").strip()
        hold_line = f"\n• <b>BF Hold Expires:</b> <code>{html.escape(bf_hold_exp[:19].replace('T', ' '))}</code>" if bf_hold_exp else ""

        header_title = "⏳ <b>NEW MINI APP PRE-ORDER REVIEW</b>" if has_preorder else "🛒 <b>NEW MINI APP ORDER REVIEW</b>"
        card_text = (
            f"{header_title}\n"
            f"• <b>Checkout:</b> <code>{html.escape(checkout_id)}</code>\n"
            f"• <b>Buyer:</b> {u_handle} (<code>{tg_user_id}</code>)\n"
            f"• <b>Collector:</b> KPay — <b>{html.escape(kpay_lbl)}</b> ({paid_to}){creator_line}\n\n"
            f"<b>Items ({len(items)}):</b>\n" + "\n".join(item_lines) + "\n\n"
            f"• <b>Quoted KPay Due:</b> <code>{quoted:,} MMK</code>{wallet_line}{hold_line}\n"
            f"• <b>Slips ({len(receipts)}):</b>\n" + "\n".join(rec_lines) + "\n"
            f"{verdict_line}{warn_line}"
        )

        row1 = [{"text": "✅ Approve (Manual)", "callback_data": f"ma_approve:{checkout_id}"}]
        if has_plus and is_bshop_configured(require_secret=True):
            row1.append({"text": "🤖 Approve & BShop", "callback_data": f"ma_approve_bshop:{checkout_id}"})
        kb_rows: list[list[dict[str, str]]] = [row1]
        if detected_sum > quoted and (detected_sum - quoted) <= 500000:
            excess = detected_sum - quoted
            kb_rows.append([{
                "text": f"✅ Approve + Credit +{excess:,} Ks Change",
                "callback_data": f"ma_approve_change:{checkout_id}:{excess}",
            }])
        kb_rows.append([
            {"text": "📝 Request Re-upload", "callback_data": f"ma_reupload:{checkout_id}"},
            {"text": "❌ Reject", "callback_data": f"ma_reject:{checkout_id}"},
        ])
        if any(str(r.get("qr_raw") or "").strip() for r in receipts):
            kb_rows.append([{"text": "🔍 Clean QR", "callback_data": f"ma_clean_qr:{checkout_id}"}])
        reply_markup = {"inline_keyboard": kb_rows}

        client = _get_http_client()
        uploaded_fids: dict[int, str] = {}

        # Load local staged bytes (or reuse existing tg_file_id)
        slip_sources: list[dict[str, Any]] = []
        for r in receipts:
            rid = int(r.get("id") or 0)
            fid = str(r.get("tg_file_id") or "").strip()
            spath = str(r.get("local_staging_path") or "").strip()
            raw_b = b""
            if not fid and spath and os.path.isfile(spath):
                try:
                    with open(spath, "rb") as f:
                        raw_b = f.read()
                except OSError:
                    raw_b = b""
            if fid or raw_b:
                slip_sources.append({"id": rid, "fid": fid, "bytes": raw_b})

        async def _post_to_chat(chat_target: int | str) -> int | None:
            if len(slip_sources) == 1:
                src = slip_sources[0]
                if src["bytes"]:
                    rp = await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                        data={
                            "chat_id": str(chat_target),
                            "caption": f"🧾 Payment Slip for <code>{html.escape(checkout_id)}</code>",
                            "parse_mode": "HTML",
                        },
                        files={"photo": ("receipt.jpg", src["bytes"], "image/jpeg")},
                        timeout=20.0,
                    )
                    if rp.status_code == 200:
                        photos_out = ((rp.json() or {}).get("result") or {}).get("photo") or []
                        if photos_out and src["id"]:
                            uploaded_fids[src["id"]] = str(photos_out[-1].get("file_id") or "")
                else:
                    await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                        json={
                            "chat_id": chat_target,
                            "photo": src["fid"],
                            "caption": f"🧾 Payment Slip for <code>{html.escape(checkout_id)}</code>",
                            "parse_mode": "HTML",
                        },
                        timeout=15.0,
                    )
            elif len(slip_sources) > 1:
                media = []
                files_map: dict[str, tuple[str, bytes, str]] = {}
                for i, src in enumerate(slip_sources):
                    item_m: dict[str, Any] = {"type": "photo"}
                    if src["bytes"]:
                        attach_key = f"photo{i}"
                        item_m["media"] = f"attach://{attach_key}"
                        files_map[attach_key] = (f"receipt_{i}.jpg", src["bytes"], "image/jpeg")
                    else:
                        item_m["media"] = src["fid"]
                    if i == 0:
                        item_m["caption"] = f"🧾 {len(slip_sources)} Payment Slips for <code>{html.escape(checkout_id)}</code>"
                        item_m["parse_mode"] = "HTML"
                    media.append(item_m)
                if files_map:
                    rmg = await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMediaGroup",
                        data={"chat_id": str(chat_target), "media": json.dumps(media)},
                        files=files_map,
                        timeout=25.0,
                    )
                else:
                    rmg = await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMediaGroup",
                        json={"chat_id": chat_target, "media": media},
                        timeout=20.0,
                    )
                if rmg.status_code == 200:
                    res_list = (rmg.json() or {}).get("result") or []
                    for i, msg_obj in enumerate(res_list):
                        if i < len(slip_sources) and slip_sources[i]["id"]:
                            p_arr = (msg_obj or {}).get("photo") or []
                            if p_arr and not slip_sources[i]["fid"]:
                                uploaded_fids[slip_sources[i]["id"]] = str(p_arr[-1].get("file_id") or "")

            r_msg = await client.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={
                    "chat_id": chat_target,
                    "text": card_text,
                    "parse_mode": "HTML",
                    "reply_markup": reply_markup,
                },
                timeout=15.0,
            )
            if r_msg.status_code == 200:
                res_j = r_msg.json()
                mid = (res_j.get("result") or {}).get("message_id")
                return int(mid) if mid else None
            print(f"[MINIAPP OPS CARD ERR] chat={chat_target} status={r_msg.status_code} body={r_msg.text[:250]}")
            return None

        sent_msg_id = await _post_to_chat(target_chat)
        used_chat = target_chat
        if sent_msg_id is None and ADMIN_USER_ID and str(target_chat) != str(ADMIN_USER_ID):
            sent_msg_id = await _post_to_chat(ADMIN_USER_ID)
            if sent_msg_id is not None:
                used_chat = ADMIN_USER_ID
        if sent_msg_id is None:
            return None, None, uploaded_fids
        return sent_msg_id, int(used_chat), uploaded_fids
    except Exception as exc:
        print(f"[MINIAPP OPS CARD ERR] {exc}")
        return None, None, {}


def _validate_and_clean_receipt_image(raw_bytes: bytes) -> bytes:
    """Validates image magic bytes and re-encodes via Pillow to strip EXIF and block polyglot payloads."""
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Empty file uploaded")
    if len(raw_bytes) > _MAX_RECEIPT_BYTES:
        raise HTTPException(status_code=413, detail="Receipt image must be 5 MB or smaller")

    is_jpeg = raw_bytes[:3] == b"\xff\xd8\xff"
    is_png = raw_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    is_webp = raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    if not (is_jpeg or is_png or is_webp):
        raise HTTPException(status_code=400, detail="Only JPEG, PNG, or WEBP receipt images are allowed")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or (w * h) > _MAX_UPLOAD_PIXELS:
                raise HTTPException(status_code=400, detail="Image resolution is too large")
            img = ImageOps.exif_transpose(img).convert("RGB")
            max_dim = 1600
            if max(img.size) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=92, optimize=True)
            return out.getvalue()
    except Image.DecompressionBombError:
        raise HTTPException(status_code=400, detail="Image resolution is too large")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Corrupted or unreadable image file")


async def _get_available_stock_map(db: aiosqlite.Connection, cfg: dict[str, str], exclude_checkout_id: str = "") -> dict[str, int | None]:
    """
    Computes remaining soft-reserved stock per method.
    Returns None for unlimited (-1), or int >= 0 for finite configured stock.
    """
    def _cfg_qty(key: str) -> int:
        raw = str(cfg.get(key, "-1") or "-1").strip()
        try:
            return int(raw)
        except ValueError:
            return -1

    base_map = {
        "PLUS": _cfg_qty("stock_qty_plus"),
        "GROUP": _cfg_qty("stock_qty_gp"),
        "GIFTCARD": _cfg_qty("stock_qty_gc"),
        "GIFTCARD_500": _cfg_qty("stock_qty_gc_500"),
    }
    if all(v < 0 for v in base_map.values()):
        return {"PLUS": None, "GROUP": None, "GIFTCARD": None, "GIFTCARD_500": None}

    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    reupload_cutoff_iso = (now_dt - datetime.timedelta(hours=24)).isoformat()
    reserved = {"PLUS": 0, "GROUP": 0, "GIFTCARD": 0, "GIFTCARD_500": 0}
    cur = await db.execute(
        """
        SELECT checkout_id, items_json FROM miniapp_checkouts
        WHERE status = 'PENDING_REVIEW'
           OR (status = 'AWAITING_PAYMENT' AND expires_at > ?)
           OR (status = 'REUPLOAD_REQUESTED' AND updated_at > ?)
        """,
        (now_iso, reupload_cutoff_iso),
    )
    for cid, items_raw in await cur.fetchall():
        if exclude_checkout_id and str(cid).upper() == exclude_checkout_id.upper():
            continue
        try:
            items = json.loads(items_raw or "[]")
            if isinstance(items, list):
                for it in items:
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

    out: dict[str, int | None] = {}
    for m, base_q in base_map.items():
        if base_q < 0:
            out[m] = None
        else:
            out[m] = max(0, base_q - reserved[m])
    return out


_VALID_STOCK_MODES = ("in_stock", "preorder", "out_of_stock")
_STOCK_MODE_KEYS = {
    "PLUS": ("stock_mode_plus", "toggle_plus_in_stock"),
    "GROUP": ("stock_mode_gp", "toggle_gp_in_stock"),
    "GIFTCARD": ("stock_mode_gc", "toggle_gc_available"),
    "GIFTCARD_500": ("stock_mode_gc_500", "toggle_gc_500_available"),
    "BF_GAMEPASS": ("stock_mode_bf_gp", ""),
}


def _get_configured_stock_mode(cfg: dict[str, str], method: str) -> str:
    m_up = str(method or "PLUS").upper()
    mode_key, legacy_key = _STOCK_MODE_KEYS.get(m_up, ("", ""))
    raw_mode = str(cfg.get(mode_key) or "").strip().lower() if mode_key else ""
    if raw_mode in _VALID_STOCK_MODES:
        return raw_mode
    if legacy_key and cfg.get(legacy_key, "1") != "1":
        return "out_of_stock"
    return "in_stock"


def _resolve_stock_state(cfg: dict[str, str], method: str, avail_stock: int | None = None) -> str:
    """Returns effective stock state: 'in_stock' | 'preorder' | 'out_of_stock'."""
    mode = _get_configured_stock_mode(cfg, method)
    if mode == "preorder":
        return "preorder"
    if mode == "out_of_stock":
        return "out_of_stock"
    if avail_stock is not None and avail_stock <= 0:
        return "out_of_stock"
    return "in_stock"


def _resolve_eta_text(cfg: dict[str, str], method: str, stock_state: str) -> str:
    if cfg.get("show_delivery_etas", "1") != "1":
        return ""
    if stock_state == "out_of_stock":
        return ""
    if stock_state == "preorder":
        return str(cfg.get("eta_preorder", "1–6 h") or "").strip()
    m_up = str(method or "PLUS").upper()
    if m_up == "PLUS":
        return str(cfg.get("eta_plus", "5–15 min") or "").strip()
    if m_up == "GROUP":
        return str(cfg.get("eta_group", "5–15 min") or "").strip()
    if m_up in ("GIFTCARD", "GIFTCARD_500"):
        return str(cfg.get("eta_giftcard", "5–15 min") or "").strip()
    if m_up == "BF_GAMEPASS":
        return str(cfg.get("eta_bf_gp", "15 min–2 h") or "").strip()
    return ""


async def _load_active_catalog(db: aiosqlite.Connection, cfg: dict[str, str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    plus_tiered = cfg.get("toggle_plus_tiered", "1") == "1"
    t1 = float(cfg.get("tier1_rate", "59") or "59")
    t2 = float(cfg.get("tier2_rate", "58") or "58")
    t3 = float(cfg.get("tier3_rate", "57") or "57")
    gp_sell = float(cfg.get("gp_sell_rate", "46") or "46")
    gc_sell = int(round(float(cfg.get("gc_10_sell", "66000") or "66000")))
    gc_500_sell = int(round(float(cfg.get("gc_500_sell", "35000") or "35000")))

    plus_in_stock = cfg.get("toggle_plus_in_stock", "1") == "1"
    gp_in_stock = cfg.get("toggle_gp_in_stock", "1") == "1"
    gc_in_stock = cfg.get("toggle_gc_available", "1") == "1"
    gc_500_in_stock = cfg.get("toggle_gc_500_available", "1") == "1"

    cur = await db.execute(
        """
        SELECT product_id, category_id, category_name_en, category_name_my,
               title_en, title_my, method, badge_en, badge_my, in_stock, icon_key
        FROM miniapp_catalog
        ORDER BY sort_order ASC
        """
    )
    rows = await cur.fetchall()
    products: list[dict[str, Any]] = []
    cat_map: dict[str, dict[str, Any]] = {}

    for pid, cid, cname_en, cname_my, title_en, title_my, method, badge_en, badge_my, db_stock, icon_key in rows:
        m_up = str(method or "PLUS").upper()
        stock_flag = bool(db_stock)
        if m_up == "PLUS":
            stock_flag = stock_flag and plus_in_stock
            display_rate = t3
            unit_label = "Ks/R$"
            min_amt, max_amt = 50, 20000
        elif m_up == "GROUP":
            stock_flag = stock_flag and gp_in_stock
            display_rate = gp_sell
            unit_label = "Ks/R$"
            min_amt, max_amt = 50, 20000
        else:
            is_gc_500 = (pid == "robux-giftcard-500")
            stock_flag = stock_flag and (gc_500_in_stock if is_gc_500 else gc_in_stock)
            card_price = gc_500_sell if is_gc_500 else gc_sell
            card_rbx = 500 if is_gc_500 else 1000
            display_rate = float(card_price)
            unit_label = "Ks / 500 R$ Card" if is_gc_500 else "Ks / 1,000 R$ Card"
            min_amt, max_amt = 1, 10

        prod = {
            "product_id": pid,
            "category_id": cid,
            "title_en": title_en,
            "title_my": title_my,
            "method": m_up,
            "badge_en": badge_en,
            "badge_my": badge_my,
            "in_stock": stock_flag,
            "stock_count": None,
            "icon_key": icon_key,
            "display_rate": display_rate,
            "unit_label": unit_label,
            "min_amount": min_amt,
            "max_amount": max_amt,
            "pricing": {
                "plus_tiered": plus_tiered,
                "tier1": t1,
                "tier2": t2,
                "tier3": t3,
                "group": gp_sell,
                "giftcard_10_mmk": (gc_500_sell if pid == "robux-giftcard-500" else gc_sell),
                **({"giftcard_robux": 500 if pid == "robux-giftcard-500" else 1000} if m_up == "GIFTCARD" else {}),
            },
        }
        products.append(prod)
        if cid not in cat_map:
            cat_map[cid] = {
                "category_id": cid,
                "name_en": cname_en,
                "name_my": cname_my,
                "icon_key": "roblox-mark",
                "product_count": 0,
            }
        cat_map[cid]["product_count"] += 1

    return list(cat_map.values()), products


def _build_verification_summary(receipts: list[dict[str, Any]], quoted_total_mmk: int) -> dict[str, Any]:
    detected_total = sum(int(r["resolved_amount_mmk"]) for r in receipts if r.get("resolved_amount_mmk"))
    warnings: list[str] = []
    for r in receipts:
        for w in (r.get("warnings") or []):
            if w not in warnings:
                warnings.append(w)
    if receipts and detected_total == 0 and "AMOUNT_NOT_DETECTED" not in warnings:
        warnings.append("AMOUNT_NOT_DETECTED")
    elif detected_total > 0 and detected_total != int(quoted_total_mmk):
        warnings.append("AMOUNT_MISMATCH")

    return {
        "receipt_count": len(receipts),
        "detected_total_mmk": detected_total,
        "quoted_total_mmk": int(quoted_total_mmk),
        "amount_matches": detected_total > 0 and detected_total == int(quoted_total_mmk),
        "warnings": warnings,
    }


async def _expire_user_checkouts(db: aiosqlite.Connection, uid: int | None = None, cid: str | None = None) -> list[int]:
    """Atomically expires overdue AWAITING_PAYMENT checkouts & top-ups, refunds held wallet MMK, and returns BF hold IDs to release."""
    now_iso = now_mmt_iso()
    where_extra = ""
    params: list[Any] = [now_iso]
    if cid:
        where_extra = " AND checkout_id = ?"
        params.append(cid)
    elif uid:
        where_extra = " AND tg_user_id = ?"
        params.append(int(uid))

    cur_exp = await db.execute(
        f"SELECT checkout_id, COALESCE(bf_hold_account_ids_json, '[]') FROM miniapp_checkouts WHERE status = 'AWAITING_PAYMENT' AND expires_at < ?{where_extra}",
        tuple(params),
    )
    exp_rows = await cur_exp.fetchall()
    hold_ids: list[int] = []
    for exp_cid, holds_raw in exp_rows:
        await refund_checkout_wallet_if_any(db, exp_cid, "CHECKOUT_EXPIRED_REFUND")
        try:
            parsed = json.loads(holds_raw or "[]")
            if isinstance(parsed, list):
                for aid in parsed:
                    if str(aid).isdigit() and int(aid) > 0:
                        hold_ids.append(int(aid))
        except Exception:
            pass
    if exp_rows:
        await db.execute(
            f"UPDATE miniapp_checkouts SET status = 'EXPIRED', bf_hold_account_ids_json = '[]', updated_at = ? WHERE status = 'AWAITING_PAYMENT' AND expires_at < ?{where_extra}",
            tuple([now_iso] + params),
        )
    if uid and not cid:
        await db.execute(
            "UPDATE wallet_topups SET status = 'EXPIRED', updated_at = ? WHERE tg_user_id = ? AND status = 'AWAITING_PAYMENT' AND expires_at < ?",
            (now_iso, int(uid), now_iso),
        )
    return list(dict.fromkeys(hold_ids))


async def _release_bf_holds_best_effort(account_ids: list[int]) -> None:
    if not account_ids:
        return
    dry_run = os.getenv("BSHOP_DRY_RUN_PURCHASES", "0").strip() == "1"
    if not (is_bshop_configured(require_secret=True) or dry_run):
        return
    for aid in dict.fromkeys(account_ids):
        try:
            await bshop_bf_release_hold(int(aid))
        except Exception as exc:
            print(f"[MINIAPP BF HOLD RELEASE ERR] account_id={aid}: {exc}")
    invalidate_bf_catalog_cache()


def _sanitize_public_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strips internal wholesale cost fields from checkout line items before returning to buyers."""
    out: list[dict[str, Any]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        clean = {k: v for k, v in it.items() if k not in ("cost_price", "price_mmk", "discount_percent", "wholesale_price_mmk", "credentials")}
        out.append(clean)
    return out


async def _serialize_checkout(
    db: aiosqlite.Connection,
    row: tuple,
    include_receipts: bool = True,
    receipts_by_cid: dict[str, list[dict[str, Any]]] | None = None,
    qr_cfg: dict[str, str] | None = None,
    include_internal_telemetry: bool = False,
) -> dict[str, Any]:
    # Support optional trailing columns (wallet_used_mmk, a_coins_used, bf_hold_expires_at, bf_hold_account_ids_json) to eliminate N+1 queries
    if len(row) >= 19:
        (
            checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
            paid_to, kpay_name_snap, kpay_phone_snap, items_json, ver_json,
            created_at, expires_at, updated_at, review_note,
            row_wallet_used, row_acoins_used, row_bf_hold_exp, row_bf_hold_ids,
        ) = row[:19]
        wallet_used_mmk = max(int(row_wallet_used or 0), int(row_acoins_used or 0))
        bf_hold_expires_at = str(row_bf_hold_exp or "")
        has_bf_hold = bool(row_bf_hold_ids and str(row_bf_hold_ids).strip() not in ("", "[]"))
    else:
        (
            checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
            paid_to, kpay_name_snap, kpay_phone_snap, items_json, ver_json,
            created_at, expires_at, updated_at, review_note,
        ) = row[:15]
        w_row = await (
            await db.execute(
                "SELECT COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0), COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]') FROM miniapp_checkouts WHERE checkout_id = ?",
                (checkout_id,),
            )
        ).fetchone()
        wallet_used_mmk = max(int(w_row[0] or 0), int(w_row[1] or 0)) if w_row else 0
        bf_hold_expires_at = str(w_row[2] or "") if w_row else ""
        has_bf_hold = bool(w_row and w_row[3] and str(w_row[3]).strip() not in ("", "[]"))

    items = json.loads(items_json or "[]")
    items_out = items if include_internal_telemetry else _sanitize_public_items(items)
    ver_summary_raw = json.loads(ver_json or "{}")

    receipts_raw: list[dict[str, Any]] = []
    if include_receipts:
        if receipts_by_cid is not None:
            receipts_raw = receipts_by_cid.get(checkout_id, [])
        else:
            cur_r = await db.execute(
                """
                SELECT id, image_sha256, qr_txn_id, qr_amount_mmk, ocr_txn_id, ocr_amount_mmk,
                       resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags, created_at
                FROM miniapp_receipts
                WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1
                ORDER BY id ASC
                """,
                (checkout_id,),
            )
            for rr in await cur_r.fetchall():
                receipts_raw.append({
                    "id": rr[0],
                    "sha256_short": (rr[1] or "")[:12],
                    "qr_txn_id": rr[2],
                    "qr_amount_mmk": rr[3],
                    "ocr_txn_id": rr[4],
                    "ocr_amount_mmk": rr[5],
                    "resolved_txn_id": rr[6],
                    "resolved_amount_mmk": rr[7],
                    "verify_status": rr[8],
                    "warnings": json.loads(rr[9] or "[]"),
                    "created_at": rr[10],
                })

    if qr_cfg is None:
        cur_cfg = await db.execute("SELECT key, value FROM bot_config WHERE key IN ('friend_kpay_qr_file_id', 'my_kpay_qr_file_id')")
        qr_cfg = dict(await cur_cfg.fetchall())
    qr_key = "friend_kpay_qr_file_id" if paid_to == "FRIEND" else "my_kpay_qr_file_id"
    has_qr = bool((qr_cfg.get(qr_key) or "").strip())

    if include_internal_telemetry:
        ver_summary_out = ver_summary_raw
        receipts_out = receipts_raw
    else:
        ver_summary_out = {
            "receipt_count": int(ver_summary_raw.get("receipt_count") or len(receipts_raw)),
        }
        receipts_out = [
            {"id": int(r["id"]), "created_at": r.get("created_at") or ""}
            for r in receipts_raw
        ]

    return {
        "checkout_id": checkout_id,
        "status": status,
        "quoted_total_mmk": int(quoted_total_mmk),
        "wallet_used_mmk": wallet_used_mmk,
        "a_coins_used": wallet_used_mmk,
        "paid_to": paid_to,
        "kpay_name": kpay_name_snap,
        "kpay_phone": kpay_phone_snap,
        "has_kpay_qr": has_qr,
        "has_bf_hold": has_bf_hold,
        "bf_hold_expires_at": bf_hold_expires_at,
        "items": items_out,
        "verification_summary": ver_summary_out,
        "receipts": receipts_out,
        "review_note": review_note or "",
        "created_at": created_at,
        "expires_at": expires_at,
        "updated_at": updated_at,
    }


def _serialize_topup_public(row: tuple, qr_cfg: dict[str, str] | None = None) -> dict[str, Any]:
    (
        topup_id, amount_mmk, paid_to, kpay_name_snap, kpay_phone_snap,
        status, receipt_file_id, review_note, created_at, expires_at, updated_at,
    ) = row
    has_qr = False
    if qr_cfg is not None:
        qr_key = "friend_kpay_qr_file_id" if str(paid_to or "FRIEND").upper() == "FRIEND" else "my_kpay_qr_file_id"
        has_qr = bool((qr_cfg.get(qr_key) or "").strip())
    return {
        "topup_id": topup_id,
        "amount_mmk": int(amount_mmk or 0),
        "paid_to": str(paid_to or "FRIEND").upper(),
        "kpay_name": kpay_name_snap or "",
        "kpay_phone": kpay_phone_snap or "",
        "has_kpay_qr": has_qr,
        "has_receipt": bool((receipt_file_id or "").strip()),
        "status": status,
        "review_note": review_note or "",
        "created_at": created_at,
        "expires_at": expires_at,
        "updated_at": updated_at,
    }


def _rl_subject_key(user: dict[str, Any] | None, request: Request | None = None) -> int:
    """Returns positive customer UID when signed in, or negative hashed IP int for guest browsing."""
    if user and user.get("id"):
        return int(user["id"])
    raw_ip = ""
    if request is not None:
        xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        raw_ip = xff or (request.headers.get("x-real-ip") or "").strip() or (request.client.host if request.client else "")
    digest = hashlib.sha256((raw_ip or "anon").encode("utf-8")).digest()
    val = int.from_bytes(digest[:4], "big") or 1
    return -val


def _build_store_referral_meta(cfg: dict[str, str]) -> dict[str, Any]:
    ref_rw_enabled = cfg.get("toggle_referral_reward", "0") == "1"
    ref_mode = str(cfg.get("referral_reward_mode", "percent") or "percent").strip().lower()
    if ref_mode not in ("percent", "fixed"):
        ref_mode = "percent"
    try:
        ref_pct = float(cfg.get("referral_reward_pct", "3") or 3)
    except ValueError:
        ref_pct = 3.0
    try:
        ref_min_mmk = int(float(cfg.get("referral_min_order_mmk", "5000") or 5000))
    except ValueError:
        ref_min_mmk = 5000
    try:
        ref_cap_mmk = int(float(cfg.get("referral_reward_cap_mmk", "3000") or 3000))
    except ValueError:
        ref_cap_mmk = 3000
    try:
        ref_fixed_mmk = int(cfg.get("referral_reward_coins", "500") or 500)
    except ValueError:
        ref_fixed_mmk = 500
    ref_scope = str(cfg.get("referral_scope", "first_order") or "first_order").strip().lower()
    if ref_scope not in ("first_order", "first_3", "all_orders"):
        ref_scope = "first_order"
    ref_target = str(cfg.get("referral_payout_target", "referrer_only") or "referrer_only").strip().lower()
    if ref_target not in ("referrer_only", "both"):
        ref_target = "referrer_only"
    try:
        afb_pct = max(0, min(50, int(float(cfg.get("app_first_bonus_pct", "5") or 5))))
    except ValueError:
        afb_pct = 5
    return {
        "referral_reward_enabled": ref_rw_enabled,
        "referral_reward_mmk": ref_fixed_mmk if ref_rw_enabled else 0,
        "referral_reward_coins": ref_fixed_mmk if ref_rw_enabled else 0,
        "referral_reward_mode": ref_mode,
        "referral_reward_pct": ref_pct,
        "referral_min_order_mmk": ref_min_mmk,
        "referral_reward_cap_mmk": ref_cap_mmk,
        "referral_scope": ref_scope,
        "referral_payout_target": ref_target,
        "first_app_bonus_enabled": cfg.get("toggle_app_first_bonus", "1") == "1",
        "first_app_bonus_pct": afb_pct,
    }


@router.get("/bootstrap")
async def miniapp_bootstrap(user: dict[str, Any] | None = Depends(get_optional_tg_user)) -> dict[str, Any]:
    global _store_meta_cache
    uid = int(user["id"]) if user is not None else 0
    uname = user["username"] if user is not None else ""

    async with open_db() as db:
        now_m = time.monotonic()
        if _store_meta_cache is not None and (now_m - _store_meta_cache[1]) < 15.0:
            meta = _store_meta_cache[0]
            cfg = meta["cfg"]
            if cfg.get("toggle_miniapp_enabled", "1") != "1":
                raise HTTPException(status_code=503, detail="Store Mini App is currently paused for maintenance")
            categories = meta["categories"]
            products = meta["products"]
            store_completed = meta["store_completed"]
            avg_delivery_minutes = meta.get("avg_delivery_minutes")
        else:
            cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
            if cfg.get("toggle_miniapp_enabled", "1") != "1":
                raise HTTPException(status_code=503, detail="Store Mini App is currently paused for maintenance")
            categories, products = await _load_active_catalog(db, cfg)
            cur_store = await db.execute("SELECT COUNT(*) FROM orders WHERE status = 'COMPLETED'")
            store_completed = int((await cur_store.fetchone())[0] or 0)
            avg_delivery_minutes = await _compute_avg_delivery_minutes(db)
            _store_meta_cache = (
                {
                    "cfg": cfg,
                    "categories": categories,
                    "products": products,
                    "store_completed": store_completed,
                    "avg_delivery_minutes": avg_delivery_minutes,
                },
                now_m,
            )

        is_new_tg_cust = False
        if user is not None:
            # Ensure customer row + expire overdue checkouts inside BEGIN IMMEDIATE (prevents SQLITE_BUSY lock upgrade)
            await db.execute("BEGIN IMMEDIATE")
            try:
                ex_cust = await (await db.execute("SELECT 1 FROM customers WHERE tg_user_id = ? LIMIT 1", (uid,))).fetchone()
                is_new_tg_cust = ex_cust is None
                await ensure_customer_row(db, uid, uname, user["full_name"])
                await db.execute(
                    "UPDATE customers SET app_first_seen_at = ? WHERE tg_user_id = ? AND COALESCE(app_first_seen_at, '') = ''",
                    (now_mmt_iso(), uid),
                )
                expired_bf_holds = await _expire_user_checkouts(db, uid=uid)
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        else:
            expired_bf_holds = []

        if is_new_tg_cust and user is not None:
            ident_tg = f"@{uname}" if uname else str(uid)
            prov_tg = "Telegram Mini App" if user.get("auth_type") == "telegram_miniapp" else str(user.get("auth_provider") or "App")
            asyncio.create_task(notify_new_user_signup(uid, user["full_name"], prov_tg, ident_tg))

        # Inject live soft-reserved available_stock per method (+ optional BShop Plus / AShop Group sync concurrently)
        stock_map = await _get_available_stock_map(db, cfg)
        sync_bshop = cfg.get("bshop_sync_plus_stock", "1") == "1"
        sync_ashop_gp = cfg.get("ashop_sync_gp_stock", "1") == "1"

        async def _bshop_stock_task() -> dict[str, Any]:
            if sync_bshop:
                return await _get_live_bshop_plus_stock()
            return {"configured": is_bshop_configured(require_secret=False), "available_robux": None, "status": "disabled"}

        async def _ashop_gp_stock_task() -> dict[str, Any]:
            if sync_ashop_gp:
                return await _get_live_ashop_gp_stock()
            return {"configured": bool(get_ashop_roblox_cookie()), "available_robux": None, "status": "disabled"}

        bshop_stock_snap, ashop_gp_snap = await asyncio.gather(
            _bshop_stock_task(),
            _ashop_gp_stock_task(),
        )
        bshop_plus_avail = bshop_stock_snap.get("available_robux")
        if sync_bshop and bshop_plus_avail is not None:
            local_plus = stock_map.get("PLUS")
            stock_map["PLUS"] = int(bshop_plus_avail) if local_plus is None else min(int(local_plus), int(bshop_plus_avail))
        ashop_gp_avail = ashop_gp_snap.get("available_robux")
        if sync_ashop_gp and ashop_gp_avail is not None:
            local_gp = stock_map.get("GROUP")
            stock_map["GROUP"] = int(ashop_gp_avail) if local_gp is None else min(int(local_gp), int(ashop_gp_avail))
        products_out = []
        for p in products:
            pc = dict(p)
            stock_bucket = resolve_stock_bucket(pc["method"], product_id=pc["product_id"])
            avail = stock_map.get(stock_bucket)
            pc["available_stock"] = avail
            pc["stock_count"] = avail
            st_state = _resolve_stock_state(cfg, stock_bucket, avail)
            pc["stock_state"] = st_state
            pc["in_stock"] = st_state == "in_stock"
            pc["is_preorder"] = st_state == "preorder"
            pc["can_purchase"] = st_state in ("in_stock", "preorder")
            pc["eta_text"] = _resolve_eta_text(cfg, stock_bucket, st_state)
            products_out.append(pc)
        products = products_out

        if user is None:
            saved_roblox = []
            active_checkout = None
            active_topup = None
        else:
            # User lifetime stats + AShop Wallet + referral metrics
            cur_cust = await db.execute(
                """
                SELECT total_orders, total_robux, total_spent_mmk, first_order_at,
                       COALESCE(wallet_balance_mmk, 0), COALESCE(wallet_lifetime_topup_mmk, 0),
                       COALESCE(wallet_lifetime_spent_mmk, 0), COALESCE(custom_display_name, ''),
                       COALESCE(hide_from_leaderboard, 0), COALESCE(created_at, ''),
                       COALESCE(referral_code, ''), COALESCE(referred_by, 0),
                       COALESCE(review_cashback_claimed, 0), COALESCE(custom_avatar_path, ''),
                       COALESCE(heard_about, ''), COALESCE(linked_tg_id, 0)
                FROM customers WHERE tg_user_id = ?
                """,
                (uid,),
            )
            cust_row = await cur_cust.fetchone()
            custom_av_file = str(cust_row[13] or "").strip() if cust_row else ""
            custom_av_url = _avatar_public_url(custom_av_file)
            user_heard_about = str(cust_row[14] or "").strip() if cust_row else ""
            linked_tg_val = int(cust_row[15] or 0) if cust_row else 0
            if not user_heard_about and is_telegram_uid(linked_tg_val):
                lh_row = await (await db.execute("SELECT COALESCE(heard_about, '') FROM customers WHERE tg_user_id = ?", (linked_tg_val,))).fetchone()
                if lh_row:
                    user_heard_about = str(lh_row[0] or "").strip()
            saved_lang_row = await (await db.execute("SELECT lang FROM user_settings WHERE user_id = ?", (uid,))).fetchone()
            raw_saved_lang = str(saved_lang_row[0] or "").strip().lower() if saved_lang_row else ""
            saved_lang = "mm" if raw_saved_lang in ("mm", "my") else ("en" if raw_saved_lang == "en" else "")
            cur_ref = await db.execute("SELECT COUNT(*) FROM customers WHERE referred_by = ?", (uid,))
            ref_count = int((await cur_ref.fetchone())[0] or 0)

            cur_ord_stats = await db.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(CASE WHEN COALESCE(method, 'PLUS') NOT IN ('GIFTCARD', 'BLOXFRUIT', 'BF_GAMEPASS') THEN robux_amount ELSE 0 END), 0),
                       COALESCE(SUM(sale_price), 0),
                       MIN(start_time)
                FROM orders
                WHERE status = 'COMPLETED'
                  AND (customer_chat_id = ? OR (COALESCE(customer_chat_id, 0) = 0 AND ? != '' AND LOWER(REPLACE(customer, '@', '')) = LOWER(?)))
                """,
                (uid, uname, uname),
            )
            o_cnt, o_rbx, o_mmk, o_first = await cur_ord_stats.fetchone()

            total_orders = int(o_cnt or 0)
            total_robux = int(o_rbx or 0)
            total_spent_mmk = int(o_mmk or 0)
            referral_unlocked = total_orders >= 1
            joined_raw = (cust_row[3] if cust_row else None) or o_first or (cust_row[9] if cust_row else None)
            member_since = _format_date_short(joined_raw)
            wallet_balance_mmk = int(cust_row[4] or 0) if cust_row else 0
            wallet_topup_total = int(cust_row[5] or 0) if cust_row else 0
            wallet_spent_total = int(cust_row[6] or 0) if cust_row else 0
            custom_display_name = str(cust_row[7] or "").strip() if cust_row else ""
            hide_from_leaderboard = bool(int(cust_row[8] or 0)) if cust_row else False
            short_ref_code = str(cust_row[10] or "").strip().upper() if (cust_row and referral_unlocked) else ""
            if referral_unlocked and not short_ref_code:
                short_ref_code = await ensure_customer_referral_code(db, uid)
                await db.commit()
            has_redeemed_ref = bool(int(cust_row[11] or 0) > 0) if cust_row else False
            rev_cashback_claimed = bool(int(cust_row[12] or 0) > 0) if cust_row else False
            ref_earn_row = await (
                await db.execute(
                    "SELECT COALESCE(SUM(delta_mmk), 0) FROM wallet_ledger WHERE tg_user_id = ? AND tx_type = 'REFERRAL_CASHBACK'",
                    (uid,),
                )
            ).fetchone()
            referral_earnings_mmk = int((ref_earn_row[0] if ref_earn_row else 0) or 0)
            ref_hist_rows = await (
                await db.execute(
                    """
                    SELECT delta_mmk, ref_id, note, created_at
                    FROM wallet_ledger
                    WHERE tg_user_id = ? AND tx_type = 'REFERRAL_CASHBACK'
                    ORDER BY id DESC LIMIT 15
                    """,
                    (uid,),
                )
            ).fetchall()
            referral_history = [
                {
                    "amount_mmk": int(r[0] or 0),
                    "ref_id": str(r[1] or ""),
                    "note": str(r[2] or ""),
                    "created_at": str(r[3] or ""),
                }
                for r in ref_hist_rows
            ]
            first_app_bonus_eligible = await is_user_eligible_for_app_first_bonus(db, uid)

            cur_unr_msg = await db.execute(
                "SELECT COUNT(*) FROM support_messages WHERE tg_user_id = ? AND sender_role = 'admin' AND COALESCE(read_by_buyer, 0) = 0",
                (uid,),
            )
            unread_msg_count = int((await cur_unr_msg.fetchone())[0] or 0)
            cur_unr_notif = await db.execute(
                "SELECT COUNT(*) FROM user_notifications WHERE tg_user_id = ? AND COALESCE(is_read, 0) = 0 AND kind != 'ADMIN_REPLY'",
                (uid,),
            )
            unread_notif_count = int((await cur_unr_notif.fetchone())[0] or 0)
            unread_inbox_count = unread_msg_count + unread_notif_count

            # Saved Roblox usernames (exclude legacy unverified blank rows)
            cur_saved = await db.execute(
                "SELECT roblox_username, roblox_user_id, avatar_url, last_used_at FROM miniapp_saved_roblox WHERE tg_user_id = ? AND roblox_user_id IS NOT NULL ORDER BY last_used_at DESC LIMIT 8",
                (uid,),
            )
            saved_roblox = [
                {"username": r[0], "user_id": r[1], "avatar_url": r[2] or "", "last_used_at": r[3]}
                for r in await cur_saved.fetchall()
            ]

            # Latest active checkout needing user action
            cur_act = await db.execute(
                """
                SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                       paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                       created_at, expires_at, updated_at, review_note,
                       COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                       COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]')
                FROM miniapp_checkouts
                WHERE tg_user_id = ? AND status IN ('AWAITING_PAYMENT', 'REUPLOAD_REQUESTED', 'PENDING_REVIEW')
                ORDER BY created_at DESC LIMIT 1
                """,
                (uid,),
            )
            act_row = await cur_act.fetchone()
            qr_cfg_snap = {
                "friend_kpay_qr_file_id": cfg.get("friend_kpay_qr_file_id", ""),
                "my_kpay_qr_file_id": cfg.get("my_kpay_qr_file_id", ""),
            }
            active_checkout = await _serialize_checkout(db, act_row, include_receipts=True, qr_cfg=qr_cfg_snap) if act_row else None

            cur_top = await db.execute(
                """
                SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                       status, receipt_file_id, review_note, created_at, expires_at, updated_at
                FROM wallet_topups
                WHERE tg_user_id = ? AND status IN ('AWAITING_PAYMENT', 'PENDING_REVIEW')
                ORDER BY created_at DESC LIMIT 1
                """,
                (uid,),
            )
            t_row = await cur_top.fetchone()
            active_topup = _serialize_topup_public(t_row, qr_cfg_snap) if t_row else None

    if expired_bf_holds:
        asyncio.create_task(_release_bf_holds_best_effort(expired_bf_holds))

    auto_online = await _get_live_auto_delivery_online()
    bot_uname = await _get_bot_username()
    bf_enabled = bool(is_bshop_configured(require_secret=False) and cfg.get("toggle_bf_enabled", "1") == "1")
    bf_available_count: int | None = None
    if bf_enabled:
        now_bf = time.monotonic()
        with _bf_cache_lock:
            if _bf_catalog_cache:
                latest_items, latest_ts = next(reversed(_bf_catalog_cache.values()))
                if (now_bf - latest_ts) < 300.0:
                    bf_available_count = len(latest_items)
            if bf_available_count is None and _bf_facets_cache is not None and (now_bf - _bf_facets_cache[1]) < 300.0:
                val_cnt = _bf_facets_cache[0].get("total_available")
                if val_cnt is None:
                    val_cnt = _bf_facets_cache[0].get("total_active")
                if val_cnt is not None:
                    bf_available_count = int(val_cnt)
        if bf_available_count is None:
            try:
                bf_items = await asyncio.wait_for(_get_cached_bf_available_catalog(), timeout=4.0)
                bf_available_count = len(bf_items)
            except Exception:
                bf_available_count = None
    support_handle = (cfg.get("admin_handle") or "").strip() or "@aceyredd"
    if not support_handle.startswith("@"):
        support_handle = f"@{support_handle}"
    support_url = (cfg.get("admin_dm_url") or "").strip() or f"https://t.me/{support_handle.lstrip('@')}"
    rev_cb_enabled = cfg.get("toggle_review_cashback", "0") == "1"
    try:
        review_reward_mmk = int(cfg.get("review_reward_coins", "300") or 300) if rev_cb_enabled else 0
    except ValueError:
        review_reward_mmk = 300 if rev_cb_enabled else 0

    bf_gp_state = _resolve_stock_state(cfg, "BF_GAMEPASS", None)
    bf_lim_enabled = cfg.get("bf_limited_enabled", "1") == "1"
    show_etas = cfg.get("show_delivery_etas", "1") == "1"
    store_payload = {
        "shop_name": cfg.get("shop_name", "AShop"),
        "support_handle": support_handle,
        "support_url": support_url,
        "bot_username": bot_uname or "ashopautobot",
        "miniapp_web_url": (os.getenv("WEB_APP_URL", "") or "https://app.ashopmyanmar.com").rstrip("/"),
        "app_version": (cfg.get("app_version") or "v1.0").strip() or "v1.0",
        "orders_delivered": store_completed,
        "avg_delivery_minutes": avg_delivery_minutes,
        "review_cashback_enabled": rev_cb_enabled,
        "review_reward_mmk": review_reward_mmk,
        "review_reward_coins": review_reward_mmk,
        **_build_store_referral_meta(cfg),
        "auto_delivery_online": auto_online,
        "maintenance": cfg.get("toggle_maintenance", "0") == "1",
        "kpay_enabled": cfg.get("toggle_kpay_enabled", "1") == "1",
        "bshop_sync_plus_stock": cfg.get("bshop_sync_plus_stock", "1") == "1",
        "bshop_plus_available_robux": bshop_plus_avail,
        "bshop_plus_status": str(bshop_stock_snap.get("status") or ""),
        "show_delivery_etas": show_etas,
        "eta_plus": str(cfg.get("eta_plus", "5–15 min") or "5–15 min"),
        "eta_group": str(cfg.get("eta_group", "5–15 min") or "5–15 min"),
        "eta_giftcard": str(cfg.get("eta_giftcard", "5–15 min") or "5–15 min"),
        "eta_bf_gp": str(cfg.get("eta_bf_gp", "15 min–2 h") or "15 min–2 h"),
        "eta_preorder": str(cfg.get("eta_preorder", "1–6 h") or "1–6 h"),
        "bf_enabled": bf_enabled,
        "bf_available_count": bf_available_count,
        "bf_gp_rate_mmk": await get_bf_gp_rate_mmk(),
        "bf_gp_count": BF_GP_TOTAL_COUNT if bf_lim_enabled else (BF_GP_TOTAL_COUNT - 6),
        "bf_gp_stock_state": bf_gp_state,
        "bf_gp_eta_text": _resolve_eta_text(cfg, "BF_GAMEPASS", bf_gp_state),
        "bf_limited_enabled": bf_lim_enabled,
        "bf_limited_ends_at": str(cfg.get("bf_limited_ends_at", "") or "").strip(),
        "roblox_group_ids": str(cfg.get("roblox_group_ids", "") or "").strip(),
        "group_wait_note": str(cfg.get("group_wait_note", "Stay in our Roblox group for 15 days before payout.") or "").strip(),
        "ashop_cookie_configured": bool(get_ashop_roblox_cookie()),
        "google_client_id": os.getenv("GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID),
        "web_auth_enabled": True,
    }

    if user is None:
        return {
            "authenticated": False,
            "user": None,
            "store": store_payload,
            "categories": categories,
            "products": products,
            "saved_roblox": [],
            "active_checkout": None,
            "active_topup": None,
        }

    return {
        "authenticated": True,
        "user": {
            **user,
            "full_name": custom_display_name or user["full_name"],
            "custom_display_name": custom_display_name,
            "photo_url": custom_av_url or user.get("photo_url") or "",
            "has_custom_avatar": bool(custom_av_url),
            "saved_lang": saved_lang,
            "heard_about": user_heard_about,
            "total_orders": total_orders,
            "total_robux": total_robux,
            "total_spent_mmk": total_spent_mmk,
            "member_since": member_since,
            "wallet_balance_mmk": wallet_balance_mmk,
            "wallet_lifetime_topup_mmk": wallet_topup_total,
            "wallet_lifetime_spent_mmk": wallet_spent_total,
            "a_coins": wallet_balance_mmk,
            "hide_from_leaderboard": hide_from_leaderboard,
            "unread_inbox_count": unread_inbox_count,
            "referral_unlocked": referral_unlocked,
            "referral_code": short_ref_code if referral_unlocked else "",
            "referral_earnings_mmk": referral_earnings_mmk,
            "referral_history": referral_history,
            "has_redeemed_referral": has_redeemed_ref,
            "review_cashback_claimed": rev_cashback_claimed,
            "referral_count": ref_count,
            "first_app_bonus_eligible": first_app_bonus_eligible,
            "is_admin": bool(is_admin(uid, uid)),
        },
        "store": store_payload,
        "categories": categories,
        "products": products,
        "saved_roblox": saved_roblox,
        "active_checkout": active_checkout,
        "active_topup": active_topup,
    }


@router.get("/roblox/lookup")
async def miniapp_roblox_lookup(
    request: Request,
    username: str = Query(..., min_length=3, max_length=24),
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    rl_key = _rl_subject_key(user, request)
    if not rate_limiter.check(rl_key, "roblox_lookup", limit=30, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many username lookups — please wait a few seconds")

    clean = username.strip().lstrip("@")
    if not _RBLX_NAME_RE.match(clean):
        raise HTTPException(status_code=400, detail="Enter a valid Roblox username (3-20 letters, numbers, or _)")

    res = await _lookup_roblox_user_live(clean)
    if res and res.get("not_found"):
        raise HTTPException(status_code=404, detail=f"Roblox account '{clean}' was not found")
    if not res or not res.get("id"):
        raise HTTPException(status_code=503, detail="Roblox account lookup is temporarily unavailable — try again")
    bonus_avail = True
    try:
        async with open_db() as db_bfchk:
            bonus_avail = await is_roblox_eligible_for_app_first_bonus(db_bfchk, res["id"], res["username"])
    except Exception:
        bonus_avail = True
    return {
        "username": res["username"],
        "display_name": res["display_name"],
        "user_id": res["id"],
        "avatar_url": res["avatar_url"],
        "verified": True,
        "first_app_bonus_available": bool(bonus_avail),
    }


@router.post("/saved-roblox")
async def miniapp_save_roblox(
    body: SaveRobloxRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not rate_limiter.check(uid, "saved_roblox", limit=20, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests — please wait a moment")
    clean = body.roblox_username.strip().lstrip("@")
    if not _RBLX_NAME_RE.match(clean):
        raise HTTPException(status_code=400, detail="Invalid Roblox username")
    res = await _lookup_roblox_user_live(clean)
    if res and res.get("not_found"):
        raise HTTPException(status_code=404, detail=f"Roblox account '{clean}' not found")
    r_uname = res["username"] if res else clean
    r_uid = res["id"] if res else None
    r_avatar = res["avatar_url"] if res else ""
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO miniapp_saved_roblox (tg_user_id, roblox_username, roblox_user_id, avatar_url, last_used_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(tg_user_id, roblox_username) DO UPDATE SET
                roblox_user_id = COALESCE(excluded.roblox_user_id, miniapp_saved_roblox.roblox_user_id),
                avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE miniapp_saved_roblox.avatar_url END,
                last_used_at = excluded.last_used_at
            """,
            (uid, r_uname, r_uid, r_avatar, now_iso),
        )
        await db.commit()
    return {"username": r_uname, "user_id": r_uid, "avatar_url": r_avatar}


@router.post("/checkouts")
async def create_miniapp_checkout(
    payload: CreateCheckoutRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    require_verified_user(user)
    uid = int(user["id"])
    if not rate_limiter.check(uid, "create_checkout", limit=10, window_sec=300):
        raise HTTPException(status_code=429, detail="Too many checkout requests — please wait a moment")

    # Validate optional creator code (0% buyer discount — attribution only)
    validated_creator_code = ""
    raw_cc = (payload.creator_code or "").strip().upper()
    if raw_cc:
        async with open_db() as db_cc:
            cc_row = await (
                await db_cc.execute(
                    "SELECT code FROM creator_codes WHERE UPPER(code) = ? AND is_active = 1 LIMIT 1",
                    (raw_cc,),
                )
            ).fetchone()
        if not cc_row:
            raise HTTPException(
                status_code=400,
                detail="Creator code not found or inactive. Please check the spelling or clear it.",
            )
        validated_creator_code = str(cc_row[0]).strip().upper()

    async with open_db() as db:
        cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
        if cfg.get("toggle_miniapp_enabled", "1") != "1" or cfg.get("toggle_maintenance", "0") == "1":
            raise HTTPException(status_code=503, detail="Store is temporarily paused for maintenance")

        _, products = await _load_active_catalog(db, cfg)
        prod_map = {p["product_id"]: p for p in products}

    bf_items_raw = [it for it in payload.items if _is_bf_account_item(it)]
    seen_bf_ids: set[int] = set()
    if len(bf_items_raw) > _BF_MAX_ACCOUNTS_PER_CHECKOUT:
        raise HTTPException(status_code=400, detail=f"Maximum {_BF_MAX_ACCOUNTS_PER_CHECKOUT} Blox Fruits accounts per checkout.")

    bshop_plus_avail_chk: int | None = None
    if cfg.get("bshop_sync_plus_stock", "1") == "1" and any(
        not _is_bf_account_item(it) and not _is_bf_gp_item(it) and prod_map[it.product_id]["method"] == "PLUS"
        for it in payload.items
    ):
        try:
            b_snap = await _get_live_bshop_plus_stock()
            if b_snap.get("available_robux") is not None:
                bshop_plus_avail_chk = int(b_snap["available_robux"])
        except Exception:
            bshop_plus_avail_chk = None

    ashop_gp_avail_chk: int | None = None
    if cfg.get("ashop_sync_gp_stock", "1") == "1" and any(
        not _is_bf_account_item(it) and not _is_bf_gp_item(it) and prod_map[it.product_id]["method"] == "GROUP"
        for it in payload.items
    ):
        try:
            g_snap = await _get_live_ashop_gp_stock()
            if g_snap.get("available_robux") is not None:
                ashop_gp_avail_chk = int(g_snap["available_robux"])
        except Exception:
            ashop_gp_avail_chk = None

    bf_gp_stock_state = _resolve_stock_state(cfg, "BF_GAMEPASS", None)
    bf_lim_enabled_chk = cfg.get("bf_limited_enabled", "1") == "1"

    for raw_item in payload.items:
        if _is_bf_account_item(raw_item):
            if not is_bshop_configured(require_secret=False):
                raise HTTPException(status_code=503, detail="Blox Fruits Vault is temporarily unavailable")
            if not raw_item.bf_account_id or raw_item.bf_account_id <= 0:
                raise HTTPException(status_code=400, detail="Missing Blox Fruits account ID")
            if raw_item.bf_account_id in seen_bf_ids:
                raise HTTPException(status_code=400, detail="Duplicate Blox Fruits account in checkout")
            seen_bf_ids.add(int(raw_item.bf_account_id))
            continue
        if _is_bf_gp_item(raw_item):
            gp_id = (raw_item.gp_item_id or "").strip()
            if not gp_id and raw_item.product_id.strip().lower().startswith("bfgp-"):
                gp_id = raw_item.product_id.strip()[5:]
            gp_item = get_bf_gp_item(gp_id)
            if not gp_item:
                raise HTTPException(status_code=400, detail=f"Unknown Blox Fruits gamepass or perm fruit: {gp_id or raw_item.product_id}")
            if gp_item.get("category") == "limited" and not bf_lim_enabled_chk:
                raise HTTPException(status_code=409, detail="Limited items are currently closed")
            if bf_gp_stock_state == "out_of_stock":
                raise HTTPException(status_code=409, detail="Blox Fruits Gifting is currently out of stock")
            continue
        prod = prod_map.get(raw_item.product_id)
        if not prod:
            raise HTTPException(status_code=400, detail=f"Unknown product: {raw_item.product_id}")
        p_bucket = resolve_stock_bucket(prod["method"], product_id=prod["product_id"])
        p_state = _resolve_stock_state(cfg, p_bucket, None)
        if p_state == "out_of_stock":
            raise HTTPException(status_code=409, detail=f"{prod['title_en']} is currently out of stock")

    robux_item_count = sum(
        1 for it in payload.items
        if not _is_bf_account_item(it) and not _is_bf_gp_item(it)
        and prod_map[it.product_id]["method"] in ("PLUS", "GROUP")
    )
    use_wallet_flag = bool(payload.use_wallet or payload.use_a_coins)
    req_id = re.sub(r"[^A-Za-z0-9_-]", "", (payload.client_request_id or "").strip())[:64]

    try:
        bf_markup_mmk = max(0, int(round(float(cfg.get("bf_markup_mmk", "0") or 0))))
    except ValueError:
        bf_markup_mmk = 0
    bf_gp_rate_mmk = await get_bf_gp_rate_mmk()
    try:
        bf_gp_buy_rate = max(0, int(round(float(cfg.get("bf_gp_buy_rate", "0") or 0))))
    except ValueError:
        bf_gp_buy_rate = 0

    validated_items: list[dict[str, Any]] = []
    bf_account_ids: list[int] = []
    requested_qty_by_method: dict[str, int] = {"PLUS": 0, "GROUP": 0, "GIFTCARD": 0, "GIFTCARD_500": 0}
    total_mmk = 0
    saved_to_record: list[tuple[str, int | None, str]] = []
    try:
        afb_pct = max(0, min(50, int(float(cfg.get("app_first_bonus_pct", "5") or 5))))
    except ValueError:
        afb_pct = 5
    afb_enabled = cfg.get("toggle_app_first_bonus", "1") == "1" and afb_pct > 0
    user_afb_eligible = False
    if afb_enabled:
        async with open_db() as db_afb:
            user_afb_eligible = await is_user_eligible_for_app_first_bonus(db_afb, uid)
    bonus_seen_roblox_keys: set[str] = set()

    for raw_item in payload.items:
        if _is_bf_account_item(raw_item):
            aid = int(raw_item.bf_account_id)
            wt = (raw_item.warranty_tier or "basic_24h").strip().lower()
            if wt not in _WARRANTY_RATES:
                raise HTTPException(status_code=400, detail="Invalid warranty tier")
            try:
                bf_raw = await bshop_bf_get_account(aid)
            except BShopAPIError as exc_bf:
                raise HTTPException(status_code=409 if exc_bf.status_code in (404, 409) else 503, detail=exc_bf.friendly_message())
            if not isinstance(bf_raw, dict) or not bf_raw.get("account_id"):
                raise HTTPException(status_code=404, detail=f"Blox Fruits account #{aid} not found")
            resv = bf_raw.get("reservation") or {}
            if resv.get("purchasable") is False and not resv.get("held_by_me"):
                raise HTTPException(status_code=409, detail=f"Account BF-{aid} is currently reserved or sold")
            norm_bf = normalize_bf_account(bf_raw, bf_markup_mmk)
            w_opt = norm_bf["warranty_options"][wt]
            base_mmk = int(norm_bf["base_price_mmk"])
            w_fee = int(w_opt["fee_mmk"])
            sale_price = base_mmk + w_fee
            cost_price = int(bf_raw.get("price_mmk") or base_mmk)
            bf_title = str(norm_bf.get("display_title") or f"Blox Fruits Account #{aid}")
            total_mmk += sale_price
            bf_account_ids.append(aid)
            validated_items.append({
                "product_id": f"bf-{aid}",
                "title_en": bf_title,
                "bf_title": bf_title,
                "method": "BLOXFRUIT",
                "bf_account_id": aid,
                "bf_account_code": norm_bf["account_code"],
                "warranty_tier": wt,
                "warranty_fee_mmk": w_fee,
                "base_price_mmk": base_mmk,
                "roblox_username": norm_bf["account_code"],
                "roblox_user_id": None,
                "avatar_url": "",
                "amount": 1,
                "sale_price": sale_price,
                "cost_price": cost_price,
            })
            continue

        if _is_bf_gp_item(raw_item):
            gp_id = (raw_item.gp_item_id or "").strip()
            if not gp_id and raw_item.product_id.strip().lower().startswith("bfgp-"):
                gp_id = raw_item.product_id.strip()[5:]
            gp_item = get_bf_gp_item(gp_id)
            if not gp_item:
                raise HTTPException(status_code=400, detail="Unknown Blox Fruits gamepass or perm fruit")
            qty = int(raw_item.quantity if raw_item.quantity is not None else raw_item.amount)
            if qty < 1 or qty > 5:
                raise HTTPException(status_code=400, detail="Quantity must be between 1 and 5")
            clean_u = raw_item.roblox_username.strip().lstrip("@")
            if not _RBLX_NAME_RE.match(clean_u):
                raise HTTPException(status_code=400, detail="Valid Roblox username (3-20 chars) is required")
            rblx = await _lookup_roblox_user_live(clean_u)
            if rblx and rblx.get("not_found"):
                raise HTTPException(status_code=404, detail=f"Roblox account '{clean_u}' does not exist")
            if not rblx or not rblx.get("id"):
                raise HTTPException(status_code=503, detail=f"Unable to verify Roblox account '{clean_u}' right now — please try again")
            roblox_user = rblx["username"]
            roblox_uid = rblx["id"]
            avatar_url = rblx["avatar_url"] or ""
            saved_to_record.append((roblox_user, roblox_uid, avatar_url))

            sale_price, cost_price = calc_bf_item_prices(gp_item, qty, bf_gp_rate_mmk, bf_gp_buy_rate)
            gp_robux_total = int(gp_item["robux"]) * qty
            label = format_bf_gp_order_label(gp_item, qty)
            total_mmk += sale_price
            validated_items.append({
                "product_id": f"bfgp-{gp_item['id']}",
                "title_en": label,
                "item_label": label,
                "method": "BF_GAMEPASS",
                "is_preorder": bf_gp_stock_state == "preorder",
                "gp_item_id": gp_item["id"],
                "gp_category": gp_item["category"],
                "gp_icon": gp_item["icon"],
                "gp_robux": gp_robux_total,
                "roblox_username": roblox_user,
                "roblox_user_id": roblox_uid,
                "avatar_url": avatar_url,
                "amount": qty,
                "quantity": qty,
                "sale_price": sale_price,
                "cost_price": cost_price,
            })
            continue

        prod = prod_map[raw_item.product_id]
        method = prod["method"]
        amt = int(raw_item.amount)
        if method in ("PLUS", "GROUP") and robux_item_count > 1 and amt < 100:
            raise HTTPException(
                status_code=400,
                detail="Minimum 100 Robux per account is required for multi-account orders.",
            )
        if amt < prod["min_amount"] or amt > prod["max_amount"]:
            raise HTTPException(status_code=400, detail=f"Amount for {prod['title_en']} must be {prod['min_amount']}–{prod['max_amount']}")

        gc_robux_per_card = 0
        gc_item_label = ""
        if method == "GIFTCARD":
            is_gc_500 = (prod["product_id"] == "robux-giftcard-500")
            if is_gc_500:
                sell_r = float(cfg.get("gc_500_sell", "35000") or "35000")
                buy_r = float(cfg.get("gc_500_buy", "29500") or "29500")
                gc_robux_per_card = 500
                gc_item_label = "500 Robux Gift Card [Global]" if amt == 1 else f"{amt}x 500 Robux Gift Card [Global]"
            else:
                sell_r, buy_r = await get_method_rates("GIFTCARD", amt)
                gc_robux_per_card = 1000
                gc_item_label = "1,000 Robux Gift Card [Global]" if amt == 1 else f"{amt}x 1,000 Robux Gift Card [Global]"
            sale_price = int(round(amt * sell_r))
            cost_price = int(round(amt * buy_r))
            roblox_user = gc_item_label
            roblox_uid = None
            avatar_url = ""
        else:
            clean_u = raw_item.roblox_username.strip().lstrip("@")
            if not _RBLX_NAME_RE.match(clean_u):
                raise HTTPException(status_code=400, detail="Valid Roblox username (3-20 chars) is required")
            rblx = await _lookup_roblox_user_live(clean_u)
            if rblx and rblx.get("not_found"):
                raise HTTPException(status_code=404, detail=f"Roblox account '{clean_u}' does not exist")
            if not rblx or not rblx.get("id"):
                raise HTTPException(status_code=503, detail=f"Unable to verify Roblox account '{clean_u}' right now — please try again")
            roblox_user = rblx["username"]
            roblox_uid = rblx["id"]
            avatar_url = rblx["avatar_url"] or ""
            saved_to_record.append((roblox_user, roblox_uid, avatar_url))

            sale_price, _ = await calculate_robux_price(amt, method)
            _, buy_r = await get_method_rates(method, amt)
            cost_price = int(round(amt * buy_r))

        item_stock_bucket = resolve_stock_bucket(method, product_id=prod["product_id"])
        if item_stock_bucket in requested_qty_by_method:
            requested_qty_by_method[item_stock_bucket] += amt
        total_mmk += sale_price
        bonus_r = 0
        promo_tag_it = ""
        if method == "PLUS" and user_afb_eligible and afb_pct > 0 and roblox_user:
            r_key_u = f"u:{roblox_user.strip().lstrip('@').lower()}"
            r_key_id = f"id:{roblox_uid}" if roblox_uid else ""
            if r_key_u not in bonus_seen_roblox_keys and (not r_key_id or r_key_id not in bonus_seen_roblox_keys):
                async with open_db() as db_rchk:
                    rblx_ok = await is_roblox_eligible_for_app_first_bonus(db_rchk, roblox_uid, roblox_user)
                if rblx_ok:
                    bonus_r = int(amt * afb_pct // 100)
                    if bonus_r > 0:
                        promo_tag_it = "APP_FIRST_5PCT"
                        bonus_seen_roblox_keys.add(r_key_u)
                        if r_key_id:
                            bonus_seen_roblox_keys.add(r_key_id)
                        _, buy_r_b = await get_method_rates("PLUS", amt)
                        cost_price = int(round((amt + bonus_r) * buy_r_b))
        item_stock_mode = _get_configured_stock_mode(cfg, item_stock_bucket)
        item_dict: dict[str, Any] = {
            "product_id": prod["product_id"],
            "title_en": prod["title_en"],
            "method": method,
            "is_preorder": item_stock_mode == "preorder",
            "roblox_username": roblox_user,
            "roblox_user_id": roblox_uid,
            "avatar_url": avatar_url,
            "amount": amt,
            "base_amount": amt,
            "bonus_robux": bonus_r,
            "promo_tag": promo_tag_it,
            "sale_price": sale_price,
            "cost_price": cost_price,
        }
        if method == "GIFTCARD":
            item_dict["gc_robux_per_card"] = gc_robux_per_card
            item_dict["item_label"] = gc_item_label
        validated_items.append(item_dict)

    paid_to = (cfg.get("default_payment_collector") or "FRIEND").strip().upper()
    if paid_to not in ("FRIEND", "ME"):
        paid_to = "FRIEND"
    kpay_name = cfg.get("friend_kpay_name" if paid_to == "FRIEND" else "my_kpay_name", "")
    kpay_phone = cfg.get("friend_kpay_phone" if paid_to == "FRIEND" else "my_kpay_phone", "")

    now_dt = now_mmt()
    exp_dt = now_dt + datetime.timedelta(minutes=_BF_HOLD_TTL_MINUTES if bf_account_ids else _CHECKOUT_TTL_MINUTES)
    checkout_id = f"CHK-{now_dt.strftime('%Y%m%d')}-{random.randint(1000, 9999)}"
    now_iso = now_dt.isoformat()
    exp_iso = exp_dt.isoformat()
    instant_approval_needed = False
    created_hold_ids: list[int] = []
    bf_hold_expires_at = ""

    # Pre-check if KPay/Hybrid needs BF holds (100% wallet buys directly without holding!)
    est_wallet_cover = False
    if bf_account_ids and use_wallet_flag and total_mmk > 0:
        async with open_db() as db_bal:
            w_bal_row = await (await db_bal.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
            est_wallet_cover = int((w_bal_row[0] if w_bal_row else 0) or 0) >= total_mmk

    # Reserve BF accounts on BShop ONLY for KPay / Hybrid checkouts (never hold on browse/cart/100%-wallet)
    if bf_account_ids and not est_wallet_cover:
        earliest_hold_exp: datetime.datetime | None = None
        for aid in bf_account_ids:
            try:
                h_res = await bshop_bf_create_hold(aid)
                created_hold_ids.append(aid)
                raw_ru = h_res.get("reserved_until") or h_res.get("expires_at") or ""
                h_dt = parse_mmt(str(raw_ru)) if raw_ru else (now_dt + datetime.timedelta(minutes=_BF_HOLD_TTL_MINUTES))
                if h_dt and (earliest_hold_exp is None or h_dt < earliest_hold_exp):
                    earliest_hold_exp = h_dt
            except Exception as exc_hold:
                await _release_bf_holds_best_effort(created_hold_ids)
                msg = exc_hold.friendly_message() if isinstance(exc_hold, BShopAPIError) else "Unable to reserve this Blox Fruits account right now."
                await log_app_event(
                    "checkout_bf_hold_failed",
                    level="warn",
                    tg_user_id=uid,
                    detail={"bf_account_id": aid, "error": msg[:200]},
                )
                raise HTTPException(status_code=409, detail=msg)
        if earliest_hold_exp is not None:
            bf_hold_expires_at = earliest_hold_exp.isoformat()
            if earliest_hold_exp < exp_dt:
                exp_dt = earliest_hold_exp
                exp_iso = exp_dt.isoformat()
        if created_hold_ids:
            invalidate_bf_catalog_cache()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            await ensure_customer_row(db, uid, user["username"], user["full_name"])

            if req_id:
                existing_req = await (
                    await db.execute(
                        """
                        SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                               paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                               created_at, expires_at, updated_at, review_note,
                               COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                               COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]')
                        FROM miniapp_checkouts WHERE tg_user_id = ? AND client_request_id = ? LIMIT 1
                        """,
                        (uid, req_id),
                    )
                ).fetchone()
                if existing_req:
                    await db.rollback()
                    if created_hold_ids:
                        asyncio.create_task(_release_bf_holds_best_effort(created_hold_ids))
                    ser_ex = await _serialize_checkout(db, existing_req, include_receipts=True)
                    return {**ser_ex, "instant_approved": existing_req[4] == "APPROVED"}

            exp_bf_holds = await _expire_user_checkouts(db, uid=uid)

            # Enforce soft stock reservation inside BEGIN IMMEDIATE so concurrent buyers cannot oversell last stock
            # Methods explicitly set to 'preorder' bypass stock exhaustion checks.
            avail_map = await _get_available_stock_map(db, cfg)
            if bshop_plus_avail_chk is not None:
                local_plus_av = avail_map.get("PLUS")
                avail_map["PLUS"] = int(bshop_plus_avail_chk) if local_plus_av is None else min(int(local_plus_av), int(bshop_plus_avail_chk))
            if ashop_gp_avail_chk is not None:
                local_gp_av = avail_map.get("GROUP")
                avail_map["GROUP"] = int(ashop_gp_avail_chk) if local_gp_av is None else min(int(local_gp_av), int(ashop_gp_avail_chk))
            for m_key, req_q in requested_qty_by_method.items():
                if req_q <= 0:
                    continue
                if _get_configured_stock_mode(cfg, m_key) == "preorder":
                    continue
                avail_q = avail_map.get(m_key)
                if avail_q is not None and req_q > avail_q:
                    await db.rollback()
                    if created_hold_ids:
                        asyncio.create_task(_release_bf_holds_best_effort(created_hold_ids))
                    label = (
                        "500 R$ Gift Card"
                        if m_key == "GIFTCARD_500"
                        else "1,000 R$ Gift Card"
                        if m_key == "GIFTCARD"
                        else m_key.title()
                    )
                    raise HTTPException(
                        status_code=409,
                        detail=f"Insufficient {label} stock available right now ({avail_q:,} left). Please adjust quantity or try again shortly.",
                    )

            cur_active = await db.execute(
                """
                SELECT checkout_id FROM miniapp_checkouts
                WHERE tg_user_id = ? AND status = 'AWAITING_PAYMENT'
                ORDER BY created_at DESC LIMIT 1
                """,
                (uid,),
            )
            active_row = await cur_active.fetchone()
            if active_row:
                existing_cid = str(active_row[0])
                await db.rollback()
                if created_hold_ids:
                    asyncio.create_task(_release_bf_holds_best_effort(created_hold_ids))
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "You already have an unpaid checkout. Open or cancel it before creating another.",
                        "active_checkout_id": existing_cid,
                    },
                )

            try:
                max_pending_rev = max(1, int(str(cfg.get("max_pending_review_checkouts", "2") or "2").strip()))
            except ValueError:
                max_pending_rev = 2
            cur_pr = await db.execute(
                "SELECT COUNT(*) FROM miniapp_checkouts WHERE tg_user_id = ? AND status = 'PENDING_REVIEW'",
                (uid,),
            )
            pr_cnt = int((await cur_pr.fetchone())[0] or 0)
            if pr_cnt >= max_pending_rev:
                await db.rollback()
                if created_hold_ids:
                    asyncio.create_task(_release_bf_holds_best_effort(created_hold_ids))
                raise HTTPException(
                    status_code=409,
                    detail=f"You already have {pr_cnt} order(s) waiting for payment review (max {max_pending_rev}). Please wait for an admin to review them first.",
                )

            wallet_used = 0
            final_total_mmk = total_mmk
            if use_wallet_flag and total_mmk > 0:
                w_row_bal = await (
                    await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))
                ).fetchone()
                avail_wallet = max(0, int(w_row_bal[0] or 0) if w_row_bal else 0)
                wallet_used = min(avail_wallet, total_mmk)
                final_total_mmk = total_mmk - wallet_used

            if final_total_mmk > 0 and cfg.get("toggle_kpay_enabled", "1") != "1":
                await db.rollback()
                if created_hold_ids:
                    asyncio.create_task(_release_bf_holds_best_effort(created_hold_ids))
                raise HTTPException(
                    status_code=400,
                    detail="KBZPay checkout is temporarily paused. Please message us on Telegram or pay with AShop Wallet.",
                )

            initial_status = "PENDING_REVIEW" if (final_total_mmk == 0 and wallet_used > 0) else "AWAITING_PAYMENT"
            instant_approval_needed = initial_status == "PENDING_REVIEW"
            ver_summary = json.dumps(_build_verification_summary([], final_total_mmk))

            for attempt in range(5):
                try:
                    await db.execute(
                        """
                        INSERT INTO miniapp_checkouts (
                            checkout_id, tg_user_id, tg_username, tg_full_name, status,
                            quoted_total_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                            items_json, verification_summary_json, wallet_used_mmk, a_coins_used,
                            bf_hold_account_ids_json, bf_hold_expires_at, creator_code,
                            client_request_id, created_at, expires_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            checkout_id, uid, user["username"], user["full_name"], initial_status,
                            final_total_mmk, paid_to, kpay_name, kpay_phone,
                            json.dumps(validated_items), ver_summary, wallet_used, wallet_used,
                            json.dumps(created_hold_ids), bf_hold_expires_at, validated_creator_code,
                            req_id, now_iso, exp_iso, now_iso,
                        ),
                    )
                    break
                except sqlite3.IntegrityError as ie:
                    # Could be client_request_id race OR rare random checkout_id collision
                    if "client_request_id" in str(ie).lower() and req_id:
                        await db.rollback()
                        raise HTTPException(status_code=409, detail="Duplicate checkout request ignored")
                    if attempt == 4:
                        raise HTTPException(status_code=500, detail="Could not allocate unique checkout ID")
                    checkout_id = f"CHK-{now_dt.strftime('%Y%m%d')}-{random.randint(10000, 99999)}"

            if wallet_used > 0:
                try:
                    await debit_wallet_mmk(
                        db, uid, wallet_used, "ORDER_PAY",
                        ref_id=checkout_id, note=f"Checkout {checkout_id}",
                    )
                except ValueError:
                    await db.rollback()
                    raise HTTPException(status_code=409, detail="Insufficient AShop Wallet balance")

            for r_u, r_id, r_av in saved_to_record:
                await db.execute(
                    """
                    INSERT INTO miniapp_saved_roblox (tg_user_id, roblox_username, roblox_user_id, avatar_url, last_used_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(tg_user_id, roblox_username) DO UPDATE SET
                        roblox_user_id = COALESCE(excluded.roblox_user_id, miniapp_saved_roblox.roblox_user_id),
                        avatar_url = CASE WHEN excluded.avatar_url != '' THEN excluded.avatar_url ELSE miniapp_saved_roblox.avatar_url END,
                        last_used_at = excluded.last_used_at
                    """,
                    (uid, r_u, r_id, r_av, now_iso),
                )
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            if created_hold_ids:
                asyncio.create_task(_release_bf_holds_best_effort(created_hold_ids))
            raise

    if exp_bf_holds:
        asyncio.create_task(_release_bf_holds_best_effort(exp_bf_holds))

    await log_app_event(
        "checkout_created",
        tg_user_id=uid,
        ref_id=checkout_id,
        detail={
            "total_mmk": final_total_mmk,
            "wallet_used_mmk": wallet_used,
            "methods": [it.get("method") for it in validated_items],
            "bf_holds": created_hold_ids,
        },
    )

    created_refs: list[str] = []
    if instant_approval_needed:
        instant_ok = False
        instant_err = ""
        try:
            app_res = await approve_miniapp_checkout(
                get_telegram_bot(),
                checkout_id,
                actor_id=0,
                actor_name="AShop Wallet",
                auto_bshop=False,
                force_confirm=True,
            )
            created_refs = [co["ref_id"] for co in (app_res.get("created_orders") or [])]
            instant_ok = bool(app_res.get("ok") or app_res.get("status") == "approved")
            instant_err = str(app_res.get("error") or "")
        except Exception as exc_inst:
            instant_err = str(exc_inst)
            print(f"[INSTANT WALLET APPROVE ERR] {checkout_id}: {exc_inst}")

        if not instant_ok and not created_refs:
            # Never strand debited wallet funds in PENDING_REVIEW forever — auto-refund cleanly!
            async with open_db() as db_ref:
                await db_ref.execute("BEGIN IMMEDIATE")
                try:
                    await refund_checkout_wallet_if_any(db_ref, checkout_id, "CHECKOUT_INSTANT_FAILED_REFUND")
                    await db_ref.execute(
                        "UPDATE miniapp_checkouts SET status = 'CANCELLED', review_note = ?, updated_at = ? WHERE checkout_id = ? AND status = 'PENDING_REVIEW'",
                        (f"Auto-refunded: {instant_err[:120] or 'Order creation failed'}", now_mmt_iso(), checkout_id),
                    )
                    await db_ref.commit()
                except Exception:
                    await db_ref.rollback()
            raise HTTPException(status_code=503, detail="Could not complete instant wallet checkout. Your wallet balance has been refunded.")

    async with aiosqlite.connect(DB_PATH) as db:
        cur_row = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note
            FROM miniapp_checkouts WHERE checkout_id = ?
            """,
            (checkout_id,),
        )
        c_row = await cur_row.fetchone()
        ser = await _serialize_checkout(db, c_row, include_receipts=True)
        return {**ser, "instant_approved": instant_approval_needed, "created_order_refs": created_refs}


@router.get("/checkouts/{checkout_id}")
async def get_miniapp_checkout(
    checkout_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await _expire_user_checkouts(db, cid=cid)
        await db.commit()
        cur = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note
            FROM miniapp_checkouts WHERE checkout_id = ?
            """,
            (cid,),
        )
        row = await cur.fetchone()
        if not row or int(row[1]) != uid:
            raise HTTPException(status_code=404, detail="Checkout not found")
        return await _serialize_checkout(db, row, include_receipts=True)


@router.get("/checkouts/{checkout_id}/kpay-qr")
async def get_checkout_kpay_qr(
    checkout_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> Response:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT tg_user_id, paid_to, status FROM miniapp_checkouts WHERE checkout_id = ?",
            (checkout_id.upper(),),
        )
        row = await cur.fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Checkout not found")
        if row[2] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            raise HTTPException(status_code=410, detail="QR code is only shown while checkout is awaiting payment")
        qr_key = "friend_kpay_qr_file_id" if row[1] == "FRIEND" else "my_kpay_qr_file_id"
        qr_fid = (await (await db.execute("SELECT value FROM bot_config WHERE key = ?", (qr_key,))).fetchone() or ("",))[0]

    if not qr_fid:
        raise HTTPException(status_code=404, detail="KPay QR not configured")
    img_bytes = await _fetch_tg_file_bytes(qr_fid)
    if not img_bytes:
        raise HTTPException(status_code=502, detail="Unable to load KPay QR right now")
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=120"},
    )


@router.post("/checkouts/{checkout_id}/send-qr-dm")
async def send_checkout_qr_to_dm(
    checkout_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()
    if not rate_limiter.check(uid, "send_qr_dm", limit=3, window_sec=60):
        raise HTTPException(status_code=429, detail="QR already sent — check your bot DM chat")

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT tg_user_id, paid_to, status, quoted_total_mmk, kpay_name_snapshot, kpay_phone_snapshot FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        row = await cur.fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Checkout not found")
        if row[2] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            raise HTTPException(status_code=410, detail="Checkout is no longer awaiting payment")
        qr_key = "friend_kpay_qr_file_id" if row[1] == "FRIEND" else "my_kpay_qr_file_id"
        qr_fid = (await (await db.execute("SELECT value FROM bot_config WHERE key = ?", (qr_key,))).fetchone() or ("",))[0]

    if not qr_fid or not BOT_TOKEN:
        raise HTTPException(status_code=404, detail="KPay QR not configured")
    dm_uid = await resolve_telegram_dm_chat_id(uid)
    if not is_telegram_uid(dm_uid):
        raise HTTPException(status_code=400, detail="Link Telegram in Settings to receive images in DM.")

    k_name = (row[4] or "").strip() or "AShop"
    k_phone = (row[5] or "").strip()
    phone_line = f"\n• <b>Phone:</b> <code>{html.escape(k_phone)}</code>" if k_phone else ""
    caption = (
        f"💳 <b>KBZPay QR · {html.escape(cid)}</b>\n"
        f"• <b>Amount:</b> <code>{int(row[3]):,} MMK</code>\n"
        f"• <b>Name:</b> <b>{html.escape(k_name)}</b>{phone_line}\n\n"
        f"Save this QR image, scan inside KBZPay, then upload your slip back in the store."
    )
    try:
        client = _get_http_client()
        resp = await client.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            json={"chat_id": dm_uid, "photo": qr_fid, "caption": caption, "parse_mode": "HTML"},
            timeout=10.0,
        )
        if resp.status_code != 200 or not (resp.json() or {}).get("ok"):
            raise HTTPException(status_code=502, detail="Could not deliver QR to your Telegram chat")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=502, detail="Could not deliver QR to your Telegram chat")
    return {"ok": True}


# Bounded in-memory chunked upload sessions (bypasses nginx 9KB body buffer bug without disk writes)
_upload_chunk_sessions: OrderedDict[str, dict[str, Any]] = OrderedDict()
_upload_chunk_lock = threading.Lock()
_MAX_CHUNK_SESSIONS = 12
_CHUNK_TTL_SEC = 120.0
_MAX_CHUNK_TOTAL_BYTES = 1_800_000


class ChunkUploadPartRequest(BaseModel):
    upload_id: str = Field(..., min_length=6, max_length=64)
    chunk_index: int = Field(..., ge=0, le=299)
    total_chunks: int = Field(..., ge=1, le=300)
    data_b64: str = Field(..., min_length=1, max_length=16384)


class ChunkUploadFinalizeRequest(BaseModel):
    upload_id: str = Field(..., min_length=6, max_length=64)


def _prune_chunk_sessions_locked(now_m: float) -> None:
    stale = [k for k, v in _upload_chunk_sessions.items() if (now_m - float(v.get("ts") or 0)) > _CHUNK_TTL_SEC]
    for k in stale:
        _upload_chunk_sessions.pop(k, None)
    while len(_upload_chunk_sessions) > _MAX_CHUNK_SESSIONS:
        _upload_chunk_sessions.popitem(last=False)


def _consume_chunked_upload(uid: int, upload_id: str) -> bytes:
    clean_id = re.sub(r"[^A-Za-z0-9_-]", "", (upload_id or "").strip())
    if not clean_id:
        raise HTTPException(status_code=400, detail="Invalid upload ID")
    key = f"{int(uid)}:{clean_id}"
    with _upload_chunk_lock:
        _prune_chunk_sessions_locked(time.monotonic())
        sess = _upload_chunk_sessions.pop(key, None)
    if not sess:
        raise HTTPException(status_code=410, detail="Upload session expired — please select your slip again.")
    total = int(sess["total_chunks"])
    chunks: dict[int, bytes] = sess["chunks"]
    if len(chunks) != total:
        raise HTTPException(status_code=400, detail="Incomplete image upload — please try again.")
    raw = b"".join(chunks[i] for i in range(total))
    if len(raw) > _MAX_CHUNK_TOTAL_BYTES:
        raise HTTPException(status_code=413, detail="Image is too large — please send a smaller screenshot.")
    return raw


@router.post("/uploads/chunk")
async def upload_image_chunk(
    body: ChunkUploadPartRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    clean_id = re.sub(r"[^A-Za-z0-9_-]", "", body.upload_id.strip())
    if not clean_id or body.chunk_index >= body.total_chunks:
        raise HTTPException(status_code=400, detail="Invalid upload chunk")
    try:
        chunk_bytes = base64.b64decode(body.data_b64, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid chunk encoding")
    if len(chunk_bytes) > 12288:
        raise HTTPException(status_code=413, detail="Chunk too large")

    key = f"{uid}:{clean_id}"
    now_m = time.monotonic()
    with _upload_chunk_lock:
        _prune_chunk_sessions_locked(now_m)
        sess = _upload_chunk_sessions.get(key)
        if sess is None:
            sess = {"total_chunks": body.total_chunks, "chunks": {}, "bytes": 0, "ts": now_m}
            _upload_chunk_sessions[key] = sess
        elif sess["total_chunks"] != body.total_chunks:
            raise HTTPException(status_code=400, detail="Mismatched chunk count")
        prev = sess["chunks"].get(body.chunk_index)
        new_total = sess["bytes"] - (len(prev) if prev else 0) + len(chunk_bytes)
        if new_total > _MAX_CHUNK_TOTAL_BYTES:
            _upload_chunk_sessions.pop(key, None)
            raise HTTPException(status_code=413, detail="Image is too large")
        sess["chunks"][body.chunk_index] = chunk_bytes
        sess["bytes"] = new_total
        sess["ts"] = now_m
        _upload_chunk_sessions.move_to_end(key)
        received = len(sess["chunks"])
    return {"ok": True, "received": received, "total_chunks": body.total_chunks}


@router.post("/checkouts/{checkout_id}/apply-wallet")
async def apply_wallet_to_checkout(
    checkout_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()
    now_iso = now_mmt_iso()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            row = await (
                await db.execute(
                    """
                    SELECT tg_user_id, status, quoted_total_mmk, COALESCE(wallet_used_mmk, 0), expires_at
                    FROM miniapp_checkouts WHERE checkout_id = ?
                    """,
                    (cid,),
                )
            ).fetchone()
            if not row or int(row[0] or 0) != uid:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Checkout not found")
            if row[1] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                await db.rollback()
                raise HTTPException(status_code=409, detail=f"Cannot apply wallet while checkout is {row[1]}")
            quoted = int(row[2] or 0)
            prev_w = int(row[3] or 0)
            if quoted <= 0:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This checkout is already fully covered.")

            w_row = await (
                await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))
            ).fetchone()
            avail = max(0, int(w_row[0] or 0) if w_row else 0)
            if avail <= 0:
                await db.rollback()
                raise HTTPException(status_code=409, detail="Your AShop Wallet balance is 0 Ks.")

            apply_amt = min(avail, quoted)
            new_quoted = quoted - apply_amt
            new_wallet_used = prev_w + apply_amt
            new_status = "PENDING_REVIEW" if new_quoted == 0 else str(row[1])
            tx_ref = f"{cid}:W{new_wallet_used}"
            new_bal = await debit_wallet_mmk(
                db, uid, apply_amt, "ORDER_PAY", ref_id=tx_ref, note=f"Wallet applied to {cid}",
            )
            upd = await db.execute(
                """
                UPDATE miniapp_checkouts
                SET quoted_total_mmk = ?, wallet_used_mmk = ?, a_coins_used = ?,
                    status = ?, updated_at = ?
                WHERE checkout_id = ? AND tg_user_id = ? AND quoted_total_mmk = ?
                """,
                (new_quoted, new_wallet_used, new_wallet_used, new_status, now_iso, cid, uid, quoted),
            )
            if upd.rowcount != 1:
                await db.rollback()
                raise HTTPException(status_code=409, detail="Checkout changed — please refresh and try again.")
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

    instant_ok = False
    created_refs: list[str] = []
    if new_quoted == 0:
        try:
            app_res = await approve_miniapp_checkout(
                get_telegram_bot(), cid, actor_id=0, actor_name="AShop Wallet",
                auto_bshop=False, force_confirm=True,
            )
            created_refs = [co["ref_id"] for co in (app_res.get("created_orders") or [])]
            instant_ok = bool(app_res.get("ok") or app_res.get("status") == "approved")
        except Exception as exc_inst:
            print(f"[APPLY WALLET INSTANT APPROVE ERR] {cid}: {exc_inst}")
        if not instant_ok and not created_refs:
            # Roll back only the newly applied wallet amount and reopen checkout cleanly
            async with open_db() as db_ref:
                await db_ref.execute("BEGIN IMMEDIATE")
                try:
                    new_bal = await credit_wallet_mmk(
                        db_ref, uid, apply_amt, "CHECKOUT_INSTANT_FAILED_REFUND",
                        ref_id=f"{cid}:WREV{new_wallet_used}",
                        note=f"Auto-refund: instant approval failed for {cid}",
                        reverse_spent=True,
                    )
                    await db_ref.execute(
                        "UPDATE miniapp_checkouts SET quoted_total_mmk = ?, wallet_used_mmk = ?, a_coins_used = ?, status = 'AWAITING_PAYMENT', updated_at = ? WHERE checkout_id = ?",
                        (quoted, prev_w, prev_w, now_mmt_iso(), cid),
                    )
                    await db_ref.commit()
                except Exception:
                    await db_ref.rollback()
            raise HTTPException(status_code=503, detail="Could not complete wallet payment. Your balance was refunded.")

    async with aiosqlite.connect(DB_PATH) as db:
        cur_row = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note,
                   COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                   COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]')
            FROM miniapp_checkouts WHERE checkout_id = ?
            """,
            (cid,),
        )
        ser = await _serialize_checkout(db, await cur_row.fetchone(), include_receipts=True)
    return {
        **ser,
        "instant_approved": instant_ok,
        "created_order_refs": created_refs,
        "wallet_applied_mmk": apply_amt,
        "new_wallet_balance_mmk": new_bal,
    }


@router.post("/checkouts/{checkout_id}/receipts")
async def upload_checkout_receipt(
    checkout_id: str,
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    raw_bytes = await file.read(_MAX_RECEIPT_BYTES + 1)
    return await _process_checkout_receipt_bytes(checkout_id, raw_bytes, user)


@router.post("/checkouts/{checkout_id}/receipts-chunked")
async def upload_checkout_receipt_chunked(
    checkout_id: str,
    body: ChunkUploadFinalizeRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    raw_bytes = _consume_chunked_upload(int(user["id"]), body.upload_id)
    return await _process_checkout_receipt_bytes(checkout_id, raw_bytes, user)


async def _scan_checkout_receipt_bg(
    cid: str,
    receipt_id: int,
    clean_jpeg: bytes,
    raw_bytes: bytes,
    paid_to_expected: str,
    quoted_expected: int | None,
    now_dt: datetime.datetime,
) -> None:
    """Runs OCR + QR + duplicate-txn check asynchronously after fast upload response."""
    try:
        scan_res = await verify_kpay_receipt_cross_check_async(
            clean_jpeg,
            reference_dt=now_dt,
            raw_metadata_bytes=raw_bytes,
            expected_amount_mmk=quoted_expected,
        )
        warnings = list(scan_res.get("warnings") or [])
        if not _is_confident_kpay_receipt(scan_res) and "NOT_A_KPAY_RECEIPT" not in warnings:
            warnings.append("NOT_A_KPAY_RECEIPT")
        resolved_txn = scan_res.get("resolved_txn_id")
        if resolved_txn:
            is_dup_txn, dup_ref, _ = await check_duplicate_txn_id(resolved_txn)
            if is_dup_txn and str(dup_ref or "").upper() != cid and "DUPLICATE_TXN_ID" not in warnings:
                warnings.append("DUPLICATE_TXN_ID")
        det_collector = (scan_res.get("detected_collector") or "").upper()
        if det_collector in ("ME", "FRIEND") and det_collector != paid_to_expected:
            if "WRONG_KPAY_ACCOUNT" not in warnings:
                warnings.append("WRONG_KPAY_ACCOUNT")
        sender_key_val = extract_kpay_sender_key(scan_res.get("raw_text") or "", scan_res.get("qr_raw") or "")
        async with open_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute(
                    """
                    UPDATE miniapp_receipts
                    SET qr_raw = ?, qr_txn_id = ?, qr_amount_mmk = ?,
                        ocr_txn_id = ?, ocr_amount_mmk = ?, ocr_raw = ?,
                        resolved_txn_id = ?, resolved_amount_mmk = ?,
                        verify_status = ?, warning_flags = ?, sender_key = ?
                    WHERE id = ? AND checkout_id = ?
                    """,
                    (
                        scan_res["qr_raw"], scan_res["qr_txn_id"], scan_res["qr_amount_mmk"],
                        scan_res["ocr_txn_id"], scan_res["ocr_amount_mmk"], (scan_res["raw_text"] or "")[:2000],
                        resolved_txn, scan_res["resolved_amount_mmk"],
                        scan_res["verify_status"], json.dumps(warnings), sender_key_val,
                        int(receipt_id), cid,
                    ),
                )
                c_q_row = await (await db.execute("SELECT quoted_total_mmk FROM miniapp_checkouts WHERE checkout_id = ?", (cid,))).fetchone()
                quoted_mmk = int((c_q_row[0] if c_q_row else 0) or 0)
                cur_all = await db.execute(
                    "SELECT resolved_amount_mmk, warning_flags FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
                    (cid,),
                )
                agg_rows = [{"resolved_amount_mmk": r[0], "warnings": json.loads(r[1] or "[]")} for r in await cur_all.fetchall()]
                summary = _build_verification_summary(agg_rows, quoted_mmk)
                await db.execute(
                    "UPDATE miniapp_checkouts SET verification_summary_json = ?, updated_at = ? WHERE checkout_id = ?",
                    (json.dumps(summary), now_mmt_iso(), cid),
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise
    except Exception as exc_bg:
        print(f"[BG RECEIPT SCAN ERR] {cid}#{receipt_id}: {exc_bg}")


async def _finalize_and_dispatch_checkout_review(cid: str, stock_warnings: list[str]) -> None:
    """Awaits any pending OCR scan tasks for cid, rebuilds summary, and sends the admin review card."""
    try:
        # Wait for in-flight receipt OCR scans belonging to this checkout
        pending = [
            t for k, t in list(_pending_ocr_tasks.items())
            if k.startswith(f"chk:{cid}:") and not t.done()
        ]
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=25.0)

        async with open_db() as db:
            fresh_row = await (
                await db.execute(
                    """
                    SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                           paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                           created_at, expires_at, updated_at, review_note,
                           COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                           COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]'),
                           COALESCE(creator_code, '')
                    FROM miniapp_checkouts WHERE checkout_id = ?
                    """,
                    (cid,),
                )
            ).fetchone()
            if not fresh_row:
                return
            rec_rows = await (
                await db.execute(
                    """
                    SELECT id, tg_file_id, resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags,
                           COALESCE(local_staging_path, ''), COALESCE(qr_raw, '')
                    FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1
                    ORDER BY id ASC
                    """,
                    (cid,),
                )
            ).fetchall()
            rec_dicts = [
                {
                    "id": r[0],
                    "tg_file_id": r[1],
                    "resolved_txn_id": r[2],
                    "resolved_amount_mmk": r[3],
                    "verify_status": r[4],
                    "warnings": json.loads(r[5] or "[]"),
                    "local_staging_path": r[6] or "",
                    "qr_raw": r[7] or "",
                }
                for r in rec_rows
            ]
            summary = _build_verification_summary(rec_dicts, int(fresh_row[5] or 0))
            for sw in stock_warnings:
                if sw not in summary["warnings"]:
                    summary["warnings"].append(sw)
            await db.execute(
                "UPDATE miniapp_checkouts SET verification_summary_json = ?, updated_at = ? WHERE checkout_id = ?",
                (json.dumps(summary), now_mmt_iso(), cid),
            )
            await db.commit()

            ops_serialized = await _serialize_checkout(db, fresh_row[:19], include_receipts=True, include_internal_telemetry=True)
            ops_serialized["verification_summary"] = summary
            ops_ctx = {
                **ops_serialized,
                "tg_user_id": int(fresh_row[1]),
                "tg_username": fresh_row[2] or "",
                "tg_full_name": fresh_row[3] or "",
                "kpay_name_snapshot": fresh_row[7] or "",
                "creator_code": str(fresh_row[19] or "").strip().upper(),
            }
            ops_msg_id, ops_chat_id, uploaded_fids = await _send_ops_approval_card(ops_ctx, rec_dicts)
            if uploaded_fids:
                for rid_u, fid_u in uploaded_fids.items():
                    if fid_u:
                        await db.execute(
                            "UPDATE miniapp_receipts SET tg_file_id = ?, local_staging_path = '' WHERE id = ?",
                            (fid_u, int(rid_u)),
                        )
                for rd in rec_dicts:
                    if rd.get("id") in uploaded_fids and rd.get("local_staging_path"):
                        remove_staged_file(str(rd["local_staging_path"]))
            if ops_msg_id and ops_chat_id:
                await db.execute(
                    "UPDATE miniapp_checkouts SET ops_message_id = ?, ops_chat_id = ? WHERE checkout_id = ?",
                    (ops_msg_id, ops_chat_id, cid),
                )
            if uploaded_fids or (ops_msg_id and ops_chat_id):
                await db.commit()
    except Exception as exc_disp:
        print(f"[BG CHECKOUT SUBMIT DISPATCH ERR] {cid}: {exc_disp}")


async def _process_checkout_receipt_bytes(
    checkout_id: str,
    raw_bytes: bytes,
    user: dict[str, Any],
) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()

    if not rate_limiter.check(uid, "upload_receipt", limit=8, window_sec=600):
        raise HTTPException(status_code=429, detail="Upload limit reached — please wait a few minutes")

    now_dt = datetime.datetime.now(MMT_TZ)
    now_iso = now_dt.isoformat()

    # Validate checkout ownership, status, expiry & slip limit BEFORE image processing
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await _expire_user_checkouts(db, cid=cid)
        await db.commit()
        cur = await db.execute(
            "SELECT tg_user_id, status, quoted_total_mmk, expires_at, paid_to FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        c_row = await cur.fetchone()
        if not c_row or int(c_row[0]) != uid:
            raise HTTPException(status_code=404, detail="Checkout not found")
        if c_row[1] == "EXPIRED":
            raise HTTPException(status_code=410, detail="Checkout expired — please start a new checkout")
        if c_row[1] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            raise HTTPException(status_code=409, detail=f"Cannot upload receipts while checkout is {c_row[1]}")

        cur_cnt = await db.execute(
            "SELECT COUNT(*) FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
            (cid,),
        )
        cnt = int((await cur_cnt.fetchone())[0] or 0)
        if cnt >= _MAX_RECEIPTS_PER_CHECKOUT:
            raise HTTPException(status_code=400, detail=f"Maximum {_MAX_RECEIPTS_PER_CHECKOUT} receipts per checkout")

    paid_to_expected = str(c_row[4] or "FRIEND").upper()
    quoted_expected = int(c_row[2] or 0) or None
    # Fast synchronous path: validate JPEG + compute SHA-256 + block exact duplicate screenshots
    clean_jpeg = await asyncio.to_thread(_validate_and_clean_receipt_image, raw_bytes)
    sha_hex = hashlib.sha256(clean_jpeg).hexdigest()

    async with open_db() as db_rej:
        rej_same = await (
            await db_rej.execute(
                """
                SELECT 1 FROM miniapp_receipts
                WHERE checkout_id = ? AND image_sha256 = ? AND COALESCE(reupload_rejected, 0) = 1
                LIMIT 1
                """,
                (cid, sha_hex),
            )
        ).fetchone()
    if rej_same:
        raise HTTPException(
            status_code=409,
            detail="This exact receipt screenshot was already rejected — please upload a new or clearer screenshot.",
        )

    is_dup_hash, _ = await check_duplicate_receipt_hash(sha_hex)
    if is_dup_hash:
        raise HTTPException(status_code=409, detail="This payment receipt screenshot has already been used.")

    staged_path = await asyncio.to_thread(save_staged_receipt_jpeg, cid, sha_hex, clean_jpeg)
    new_receipt_id = 0

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            chk_tx2 = await (
                await db.execute(
                    "SELECT status, expires_at FROM miniapp_checkouts WHERE checkout_id = ? AND tg_user_id = ?",
                    (cid, uid),
                )
            ).fetchone()
            if not chk_tx2:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Checkout not found")
            if chk_tx2[0] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                await db.rollback()
                raise HTTPException(status_code=409, detail=f"Cannot upload receipts while checkout is {chk_tx2[0]}")
            if chk_tx2[0] == "AWAITING_PAYMENT" and str(chk_tx2[1] or "") < now_mmt_iso():
                await db.rollback()
                raise HTTPException(status_code=410, detail="Checkout expired — please start a new checkout")

            dup_in_ma = await (
                await db.execute(
                    """
                    SELECT 1 FROM miniapp_receipts r
                    LEFT JOIN miniapp_checkouts c ON c.checkout_id = r.checkout_id
                    WHERE r.image_sha256 = ? AND COALESCE(r.is_active, 1) = 1
                      AND COALESCE(c.status, '') NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED')
                    LIMIT 1
                    """,
                    (sha_hex,),
                )
            ).fetchone()
            if dup_in_ma:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This payment receipt screenshot has already been used.")

            dup_in_wt = await (
                await db.execute(
                    "SELECT 1 FROM wallet_topups WHERE receipt_sha256 = ? AND COALESCE(is_receipt_active, 1) = 1 AND status NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED') LIMIT 1",
                    (sha_hex,),
                )
            ).fetchone()
            if dup_in_wt:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This payment receipt screenshot has already been used.")

            cur_cnt2 = await db.execute(
                "SELECT COUNT(*) FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1",
                (cid,),
            )
            if int((await cur_cnt2.fetchone())[0] or 0) >= _MAX_RECEIPTS_PER_CHECKOUT:
                await db.rollback()
                raise HTTPException(status_code=400, detail=f"Maximum {_MAX_RECEIPTS_PER_CHECKOUT} receipts per checkout")

            cur_ins = await db.execute(
                """
                INSERT INTO miniapp_receipts (
                    checkout_id, tg_user_id, image_sha256, tg_file_id, local_staging_path,
                    verify_status, warning_flags, is_active, sender_key, created_at
                ) VALUES (?, ?, ?, '', ?, 'PENDING_SCAN', '[]', 1, '', ?)
                """,
                (cid, uid, sha_hex, staged_path, now_iso),
            )
            new_receipt_id = int(cur_ins.lastrowid or 0)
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
        except HTTPException:
            remove_staged_file(staged_path)
            raise
        except Exception:
            await db.rollback()
            remove_staged_file(staged_path)
            raise

        cur_updated = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note
            FROM miniapp_checkouts WHERE checkout_id = ?
            """,
            (cid,),
        )
        resp_payload = await _serialize_checkout(db, await cur_updated.fetchone(), include_receipts=True)

    # Kick off heavy OCR/QR/sender/txn scan in background so buyer gets instant upload response
    _track_bg_task(
        f"chk:{cid}:{new_receipt_id}",
        _scan_checkout_receipt_bg(
            cid, new_receipt_id, clean_jpeg, raw_bytes,
            paid_to_expected, quoted_expected if cnt == 0 else None, now_dt,
        ),
    )
    return resp_payload


async def _deactivate_checkout_receipt(checkout_id: str, receipt_id: int, uid: int) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    cid = checkout_id.strip().upper()
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute(
                "SELECT tg_user_id, status, quoted_total_mmk FROM miniapp_checkouts WHERE checkout_id = ?",
                (cid,),
            )
            c_row = await cur.fetchone()
            if not c_row or int(c_row[0]) != uid:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Checkout not found")
            if c_row[1] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                await db.rollback()
                raise HTTPException(status_code=409, detail="Receipts can only be removed before final submission")

            sp_row = await (
                await db.execute(
                    "SELECT COALESCE(local_staging_path, '') FROM miniapp_receipts WHERE id = ? AND checkout_id = ? AND tg_user_id = ? AND COALESCE(is_active, 1) = 1",
                    (int(receipt_id), cid, uid),
                )
            ).fetchone()
            upd = await db.execute(
                """
                UPDATE miniapp_receipts
                SET is_active = 0, local_staging_path = ''
                WHERE id = ? AND checkout_id = ? AND tg_user_id = ? AND COALESCE(is_active, 1) = 1
                """,
                (int(receipt_id), cid, uid),
            )
            if upd.rowcount == 0:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Receipt not found")
            if sp_row and sp_row[0]:
                staged_to_rm = str(sp_row[0])
            else:
                staged_to_rm = ""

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
            if staged_to_rm:
                remove_staged_file(staged_to_rm)
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

        cur_updated = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note
            FROM miniapp_checkouts WHERE checkout_id = ?
            """,
            (cid,),
        )
        return await _serialize_checkout(db, await cur_updated.fetchone(), include_receipts=True)


@router.delete("/checkouts/{checkout_id}/receipts/{receipt_id}")
async def delete_checkout_receipt(
    checkout_id: str,
    receipt_id: int,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    return await _deactivate_checkout_receipt(checkout_id, receipt_id, int(user["id"]))


@router.post("/checkouts/{checkout_id}/receipts/{receipt_id}/remove")
async def remove_checkout_receipt_post(
    checkout_id: str,
    receipt_id: int,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    return await _deactivate_checkout_receipt(checkout_id, receipt_id, int(user["id"]))


@router.post("/checkouts/{checkout_id}/submit")
async def submit_checkout_for_review(
    checkout_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()
    now_iso = now_mmt_iso()
    exp_bf_holds: list[int] = []

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur = await db.execute(
                """
                SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                       paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                       created_at, expires_at, updated_at, review_note,
                       COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                       COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]')
                FROM miniapp_checkouts WHERE checkout_id = ?
                """,
                (cid,),
            )
            c_row = await cur.fetchone()
            if not c_row or int(c_row[1]) != uid:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Checkout not found")
            if c_row[4] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                await db.rollback()
                raise HTTPException(status_code=409, detail=f"Checkout is already {c_row[4]}")
            if c_row[4] == "AWAITING_PAYMENT" and str(c_row[12] or "") < now_iso:
                exp_bf_holds = await _expire_user_checkouts(db, cid=cid)
                await db.commit()
                if exp_bf_holds:
                    asyncio.create_task(_release_bf_holds_best_effort(exp_bf_holds))
                raise HTTPException(status_code=410, detail="Checkout expired. Any reserved wallet balance has been refunded.")

            # Re-verify method stock toggles before final submission (flag cleanly if stock ran out during payment)
            cfg_now = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
            stock_warnings: list[str] = []
            try:
                chk_items = json.loads(c_row[9] or "[]")
            except Exception:
                chk_items = []
            for it in chk_items:
                m = str(it.get("method") or "").upper()
                bucket = resolve_stock_bucket(
                    m,
                    product_id=str(it.get("product_id") or ""),
                    gc_robux_per_card=int(it.get("gc_robux_per_card") or 0),
                    item_label=str(it.get("item_label") or it.get("title_en") or ""),
                )
                if m == "PLUS" and not it.get("is_preorder") and _get_configured_stock_mode(cfg_now, "PLUS") == "out_of_stock":
                    stock_warnings.append("STOCK_OUT_PLUS")
                elif m == "GROUP" and not it.get("is_preorder") and _get_configured_stock_mode(cfg_now, "GROUP") == "out_of_stock":
                    stock_warnings.append("STOCK_OUT_GROUP")
                elif bucket == "GIFTCARD_500" and not it.get("is_preorder") and _get_configured_stock_mode(cfg_now, "GIFTCARD_500") == "out_of_stock":
                    stock_warnings.append("STOCK_OUT_GIFTCARD_500")
                elif bucket == "GIFTCARD" and not it.get("is_preorder") and _get_configured_stock_mode(cfg_now, "GIFTCARD") == "out_of_stock":
                    stock_warnings.append("STOCK_OUT_GIFTCARD")

            cur_rec = await db.execute(
                """
                SELECT id, tg_file_id, resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags,
                       COALESCE(local_staging_path, ''), COALESCE(qr_raw, '')
                FROM miniapp_receipts WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1
                ORDER BY id ASC
                """,
                (cid,),
            )
            rec_rows = await cur_rec.fetchall()
            if not rec_rows:
                await db.rollback()
                raise HTTPException(status_code=400, detail="Upload at least 1 payment receipt before submitting")

            rec_dicts = [
                {
                    "id": r[0],
                    "tg_file_id": r[1],
                    "resolved_txn_id": r[2],
                    "resolved_amount_mmk": r[3],
                    "verify_status": r[4],
                    "warnings": json.loads(r[5] or "[]"),
                    "local_staging_path": r[6] or "",
                    "qr_raw": r[7] or "",
                }
                for r in rec_rows
            ]
            summary = _build_verification_summary(rec_dicts, int(c_row[5]))
            for sw in stock_warnings:
                if sw not in summary["warnings"]:
                    summary["warnings"].append(sw)
            upd_sub = await db.execute(
                """
                UPDATE miniapp_checkouts
                SET status = 'PENDING_REVIEW', verification_summary_json = ?, updated_at = ?
                WHERE checkout_id = ? AND status IN ('AWAITING_PAYMENT', 'REUPLOAD_REQUESTED')
                """,
                (json.dumps(summary), now_iso, cid),
            )
            if upd_sub.rowcount != 1:
                await db.rollback()
                raise HTTPException(status_code=409, detail="Checkout was already submitted")
            quoted_sub = int(c_row[5] or 0)
            wallet_sub = int(c_row[15] or 0) if len(c_row) > 15 else 0
            await add_user_notification(
                uid, "ORDER_RECEIVED", cid,
                f"Order Received ({cid})",
                f"အော်ဒါ လက်ခံရရှိပါသည် ({cid})",
                f"Payment receipt received for {quoted_sub:,} MMK. We are verifying it now.",
                f"{quoted_sub:,} MMK အတွက် ငွေလွှဲပြေစာ လက်ခံရရှိပြီး စစ်ဆေးနေပါသည်။",
                deep_link_type="checkout", deep_link_id=cid, db=db,
            )
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

        fresh_row = await (
            await db.execute(
                """
                SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                       paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                       created_at, expires_at, updated_at, review_note,
                       COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                       COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]')
                FROM miniapp_checkouts WHERE checkout_id = ?
                """,
                (cid,),
            )
        ).fetchone()
        resp_ser = await _serialize_checkout(db, fresh_row, include_receipts=True, include_internal_telemetry=False)

    # Dispatch OCR finalization & Telegram approval card in background so submit feels instant
    _track_bg_task(f"sub:{cid}", _finalize_and_dispatch_checkout_review(cid, stock_warnings))
    # Send clean Apple-minimalist "Order received." Telegram DM
    async def _send_order_received_dm() -> None:
        try:
            bot_obj = get_telegram_bot()
            if bot_obj is None or not BOT_TOKEN:
                return
            dm_uid = await resolve_telegram_dm_chat_id(uid)
            if not is_telegram_uid(dm_uid):
                return
            c_lang = await get_customer_lang(uid)
            async with open_db() as db_m:
                ma_row = await (await db_m.execute("SELECT value FROM bot_config WHERE key = 'miniapp_url' LIMIT 1")).fetchone()
            ma_url = str(ma_row[0] or "").strip() if ma_row else ""
            await bot_obj.send_message(
                chat_id=dm_uid,
                text=msg_order_received(c_lang, cid, int(resp_ser.get("quoted_total_mmk") or 0), int(resp_ser.get("wallet_used_mmk") or 0)),
                parse_mode="HTML",
                reply_markup=kb_view_order(ma_url, c_lang),
            )
        except Exception as exc_dm_r:
            print(f"[ORDER RECEIVED DM ERR] {cid}: {exc_dm_r}")
    _track_bg_task(f"ordrcv:{cid}", _send_order_received_dm())
    await log_app_event(
        "checkout_submitted",
        tg_user_id=uid,
        ref_id=cid,
        detail={"receipt_count": len(rec_dicts), "warnings": summary.get("warnings", [])},
    )
    return resp_ser


@router.post("/checkouts/{checkout_id}/cancel")
async def cancel_miniapp_checkout(
    checkout_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    hold_ids_to_release: list[int] = []
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur_chk = await db.execute(
            "SELECT tg_user_id, status, COALESCE(bf_hold_account_ids_json, '[]') FROM miniapp_checkouts WHERE checkout_id = ?",
            (cid,),
        )
        c_row = await cur_chk.fetchone()
        if not c_row or int(c_row[0]) != uid:
            await db.rollback()
            raise HTTPException(status_code=404, detail="Checkout not found")
        if c_row[1] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            await db.rollback()
            raise HTTPException(status_code=409, detail="Only active unpaid checkouts can be cancelled")
        try:
            parsed_h = json.loads(c_row[2] or "[]")
            if isinstance(parsed_h, list):
                hold_ids_to_release = [int(x) for x in parsed_h if str(x).isdigit() and int(x) > 0]
        except Exception:
            hold_ids_to_release = []
        upd = await db.execute(
            "UPDATE miniapp_checkouts SET status = 'CANCELLED', bf_hold_account_ids_json = '[]', updated_at = ? WHERE checkout_id = ? AND status IN ('AWAITING_PAYMENT', 'REUPLOAD_REQUESTED')",
            (now_iso, cid),
        )
        if upd.rowcount != 1:
            await db.rollback()
            raise HTTPException(status_code=409, detail="Checkout status already changed")
        sp_rows = await (
            await db.execute("SELECT COALESCE(local_staging_path, '') FROM miniapp_receipts WHERE checkout_id = ?", (cid,))
        ).fetchall()
        staged_rm = [str(x[0]) for x in sp_rows if x[0]]
        await db.execute("UPDATE miniapp_receipts SET local_staging_path = '' WHERE checkout_id = ?", (cid,))
        await refund_checkout_wallet_if_any(db, cid, "CHECKOUT_CANCEL_REFUND")
        await db.commit()
    for sp in staged_rm:
        remove_staged_file(sp)
    if hold_ids_to_release:
        asyncio.create_task(_release_bf_holds_best_effort(hold_ids_to_release))
    await log_app_event("checkout_cancelled", tg_user_id=uid, ref_id=cid)
    return {"ok": True, "checkout_id": cid, "status": "CANCELLED"}


def _extract_primary_roblox_name(raw_user: str) -> str:
    s = (raw_user or "").strip()
    if not s or s.upper() in ("N/A", "GIFT_CARD") or s.startswith("$"):
        return ""
    if "," in s:
        s = s.split(",", 1)[0].strip()
    if ":" in s:
        s = s.split(":", 1)[0].strip()
    clean = s.lstrip("@").strip()
    return clean if _RBLX_NAME_RE.match(clean) else ""


def _build_public_origin(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


@router.get("/orders")
async def list_miniapp_orders(
    status_filter: str = Query("all", alias="status"),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    uname = user["username"]
    flt = status_filter.strip().lower()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await _expire_user_checkouts(db, uid=uid)
        await db.commit()

        cur_c = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note,
                   COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0),
                   COALESCE(bf_hold_expires_at, ''), COALESCE(bf_hold_account_ids_json, '[]')
            FROM miniapp_checkouts
            WHERE tg_user_id = ? AND status != 'APPROVED'
            ORDER BY created_at DESC LIMIT 40
            """,
            (uid,),
        )
        chk_rows = await cur_c.fetchall()

        receipts_by_cid: dict[str, list[dict[str, Any]]] = {}
        if chk_rows:
            cids = [r[0] for r in chk_rows]
            placeholders = ",".join("?" for _ in cids)
            cur_recs = await db.execute(
                f"""
                SELECT checkout_id, id, image_sha256, qr_txn_id, qr_amount_mmk, ocr_txn_id, ocr_amount_mmk,
                       resolved_txn_id, resolved_amount_mmk, verify_status, warning_flags, created_at
                FROM miniapp_receipts
                WHERE checkout_id IN ({placeholders}) AND COALESCE(is_active, 1) = 1
                ORDER BY id ASC
                """,
                tuple(cids),
            )
            for rr in await cur_recs.fetchall():
                receipts_by_cid.setdefault(rr[0], []).append({
                    "id": rr[1],
                    "sha256_short": (rr[2] or "")[:12],
                    "qr_txn_id": rr[3],
                    "qr_amount_mmk": rr[4],
                    "ocr_txn_id": rr[5],
                    "ocr_amount_mmk": rr[6],
                    "resolved_txn_id": rr[7],
                    "resolved_amount_mmk": rr[8],
                    "verify_status": rr[9],
                    "warnings": json.loads(rr[10] or "[]"),
                    "created_at": rr[11],
                })

        cur_qr_cfg = await db.execute(
            "SELECT key, value FROM bot_config WHERE key IN ('friend_kpay_qr_file_id', 'my_kpay_qr_file_id')"
        )
        qr_cfg = dict(await cur_qr_cfg.fetchall())
        checkouts = [
            await _serialize_checkout(db, r, include_receipts=True, receipts_by_cid=receipts_by_cid, qr_cfg=qr_cfg)
            for r in chk_rows
        ]

        cur_o = await db.execute(
            """
            SELECT ref_id, roblox_user, robux_amount, sale_price, status, method,
                   start_time, end_time, COALESCE(delivered_robux, 0), checkout_id, COALESCE(giftcard_code, ''),
                   COALESCE(bf_title, ''), COALESCE(bf_account_code, ''), COALESCE(warranty_tier, 'none'),
                   COALESCE(item_label, '')
            FROM orders
            WHERE customer_chat_id = ?
               OR (COALESCE(customer_chat_id, 0) = 0 AND ? != '' AND LOWER(REPLACE(customer, '@', '')) = LOWER(?))
            ORDER BY start_time DESC LIMIT 60
            """,
            (uid, uname, uname),
        )
        o_rows = await cur_o.fetchall()

        rev_map: dict[str, tuple[int, str]] = {}
        cur_rev = await db.execute("SELECT ref_id, stars, COALESCE(review_text, '') FROM reviews WHERE tg_user_id = ?", (uid,))
        for r_ref, r_stars, r_txt in await cur_rev.fetchall():
            if r_ref:
                rev_map[str(r_ref).upper()] = (int(r_stars or 5), str(r_txt or ""))

        avatar_map: dict[str, str] = {}
        display_map: dict[str, str] = {}
        cur_av = await db.execute("SELECT LOWER(roblox_username), COALESCE(avatar_url, '') FROM miniapp_saved_roblox WHERE tg_user_id = ?", (uid,))
        for a_u, a_url in await cur_av.fetchall():
            if a_u and a_url:
                avatar_map[a_u] = a_url

        unread_map: dict[str, int] = {}
        cur_unr = await db.execute(
            "SELECT ref_id, COUNT(*) FROM support_messages WHERE tg_user_id = ? AND sender_role = 'admin' AND COALESCE(read_by_buyer, 0) = 0 GROUP BY ref_id",
            (uid,),
        )
        for u_ref, u_cnt in await cur_unr.fetchall():
            if u_ref:
                unread_map[str(u_ref).upper()] = int(u_cnt or 0)

        cur_cut = await db.execute(
            "SELECT value FROM bot_config WHERE key = 'miniapp_legacy_cutoff_iso' LIMIT 1"
        )
        cut_row = await cur_cut.fetchone()
        legacy_cutoff_iso = str(cut_row[0] or "").strip() if cut_row else ""

    # Refresh ALL unique Roblox avatars concurrently (30-min cached) & write fresh URLs back to miniapp_saved_roblox
    all_names: set[str] = set()
    for r in o_rows:
        if str(r[5] or "PLUS").upper() not in ("GIFTCARD", "BLOXFRUIT"):
            prim = _extract_primary_roblox_name(r[1] or "")
            if prim:
                all_names.add(prim)
    for c in checkouts:
        for it in (c.get("items") or []):
            if str(it.get("method") or "PLUS").upper() not in ("GIFTCARD", "BLOXFRUIT"):
                prim = _extract_primary_roblox_name(str(it.get("roblox_username") or ""))
                if prim:
                    if it.get("avatar_url"):
                        avatar_map.setdefault(prim.lower(), str(it["avatar_url"]))
                    all_names.add(prim)

    if all_names:
        sem = asyncio.Semaphore(4)
        fresh_saved_updates: list[tuple[str, int | None, str]] = []

        async def _enrich_one(name: str):
            async with sem:
                info = await _lookup_roblox_user_live(name)
                if info and not info.get("not_found"):
                    av = str(info.get("avatar_url") or "")
                    if av:
                        avatar_map[name.lower()] = av
                        fresh_saved_updates.append((str(info.get("username") or name), info.get("id"), av))
                    if info.get("display_name"):
                        display_map[name.lower()] = str(info["display_name"])

        try:
            await asyncio.wait_for(
                asyncio.gather(*(_enrich_one(n) for n in list(all_names)[:15]), return_exceptions=True),
                timeout=4.5,
            )
        except Exception:
            pass

        if fresh_saved_updates:
            try:
                now_av_iso = now_mmt_iso()
                async with open_db() as db_av:
                    for u_nm, u_id, av_url in fresh_saved_updates:
                        await db_av.execute(
                            """
                            UPDATE miniapp_saved_roblox
                            SET avatar_url = ?, roblox_user_id = COALESCE(?, roblox_user_id)
                            WHERE tg_user_id = ? AND LOWER(roblox_username) = LOWER(?)
                            """,
                            (av_url, u_id, uid, u_nm),
                        )
                    await db_av.commit()
            except Exception:
                pass

    now_perm_dt = now_mmt()
    orders_list = []
    for r in o_rows:
        ref_s = str(r[0] or "")
        m_up = str(r[5] or "PLUS").upper()
        st_up = str(r[4] or "PENDING").upper()
        raw_amt = int(r[2] or 0)
        rblx_u = r[1] or ""
        prim = _extract_primary_roblox_name(rblx_u)
        prim_low = prim.lower()
        bf_title_v = str(r[11] or "") if len(r) > 11 else ""
        bf_code_v = str(r[12] or "") if len(r) > 12 else ""
        wt_tier_v = str(r[13] or "none") if len(r) > 13 else "none"
        item_label_v = str(r[14] or "") if len(r) > 14 else ""
        gc_raw = str(r[10] or "").strip() if (m_up == "GIFTCARD" and st_up == "COMPLETED") else ""
        gc_codes_l = parse_giftcard_codes(gc_raw) if gc_raw else []
        masked_gc_v = "\n".join(mask_giftcard_codes_list(gc_codes_l)) if gc_codes_l else (mask_giftcard_code(gc_raw) if gc_raw else "")
        rev_hit = rev_map.get(ref_s.upper())
        perms = _evaluate_order_permissions(
            kind="ORDER",
            ref_id=ref_s,
            status=st_up,
            created_at=r[6],
            completed_at=r[7],
            checkout_id=r[9] or "",
            has_review=rev_hit is not None,
            legacy_cutoff_iso=legacy_cutoff_iso,
            now_dt=now_perm_dt,
        )
        orders_list.append({
            "kind": "ORDER",
            "id": ref_s,
            "ref_id": ref_s,
            "roblox_username": rblx_u,
            "roblox_display_name": display_map.get(prim_low, prim or rblx_u),
            "roblox_avatar_url": avatar_map.get(prim_low, "") if m_up not in ("GIFTCARD", "BLOXFRUIT") else "",
            "robux_amount": raw_amt,
            "item_label": _format_item_label(m_up, raw_amt, bf_title=bf_title_v, item_label=item_label_v),
            "bf_title": bf_title_v,
            "bf_account_code": bf_code_v,
            "warranty_tier": wt_tier_v,
            "total_mmk": int(r[3] or 0),
            "status": st_up,
            "method": m_up,
            "created_at": r[6],
            "completed_at": r[7],
            "delivered_robux": int(r[8] or 0),
            "checkout_id": r[9] or "",
            "has_review": rev_hit is not None,
            "review_stars": rev_hit[0] if rev_hit else None,
            "review_text": rev_hit[1] if rev_hit else "",
            "masked_giftcard_code": masked_gc_v,
            "unread_support_count": unread_map.get(ref_s.upper(), 0),
            **perms,
        })

    combined: list[dict[str, Any]] = []
    for c in checkouts:
        c_id = c["checkout_id"]
        c_items = c.get("items") or []
        first_rb = next((it for it in c_items if str(it.get("method") or "PLUS").upper() != "GIFTCARD"), None)
        first_prim = _extract_primary_roblox_name(str((first_rb or {}).get("roblox_username") or ""))
        c_avatar = (first_rb or {}).get("avatar_url") or avatar_map.get(first_prim.lower(), "")
        c_perms = _evaluate_order_permissions(
            kind="CHECKOUT",
            ref_id=c_id,
            status=c["status"],
            created_at=c.get("created_at"),
            completed_at=None,
            checkout_id=c_id,
            has_review=False,
            legacy_cutoff_iso=legacy_cutoff_iso,
            now_dt=now_perm_dt,
        )
        combined.append({
            "kind": "CHECKOUT",
            "id": c_id,
            "checkout_id": c_id,
            "status": c["status"],
            "total_mmk": c["quoted_total_mmk"],
            "wallet_used_mmk": c.get("wallet_used_mmk", 0),
            "a_coins_used": c.get("wallet_used_mmk", 0),
            "roblox_username": first_prim or ((c_items[0].get("roblox_username") if c_items else "") or ""),
            "roblox_avatar_url": c_avatar,
            "items": c_items,
            "verification_summary": c["verification_summary"],
            "receipts": c["receipts"],
            "review_note": c["review_note"],
            "kpay_name": c["kpay_name"],
            "kpay_phone": c["kpay_phone"],
            "has_kpay_qr": c["has_kpay_qr"],
            "expires_at": c["expires_at"],
            "created_at": c["created_at"],
            "unread_support_count": unread_map.get(c_id.upper(), 0),
            **c_perms,
        })
    combined.extend(orders_list)
    combined.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)

    if flt == "active":
        combined = [x for x in combined if x["status"] in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED", "PENDING_REVIEW", "PENDING", "PARTIAL", "ON_HOLD")]
    elif flt == "completed":
        combined = [x for x in combined if x["status"] == "COMPLETED"]
    elif flt == "cancelled":
        combined = [x for x in combined if x["status"] in ("REJECTED", "EXPIRED", "CANCELLED")]

    return {"items": combined[:50]}



ORDER_REVIEW_WINDOW_DAYS = 7
ORDER_CHAT_WINDOW_DAYS = 14
ACTIVE_ORDER_STATUSES = {
    "AWAITING_PAYMENT",
    "REUPLOAD_REQUESTED",
    "PENDING_REVIEW",
    "PENDING",
    "PARTIAL",
    "ON_HOLD",
}
LEGACY_READONLY_PREFIXES = ("#SAL-", "#PRE-")


def _parse_order_dt(raw: str | None) -> datetime.datetime | None:
    s = str(raw or "").strip()
    if not s:
        return None
    dt = parse_mmt(s)
    if dt is None:
        try:
            dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MMT_TZ)
    return dt


def _evaluate_order_permissions(
    kind: str,
    ref_id: str,
    status: str,
    created_at: str | None,
    completed_at: str | None,
    checkout_id: str | None,
    has_review: bool,
    legacy_cutoff_iso: str = "",
    now_dt: datetime.datetime | None = None,
) -> dict[str, bool]:
    st = str(status or "").upper()
    ref_up = str(ref_id or "").upper()
    has_chk = bool(str(checkout_id or "").strip())
    now = now_dt or now_mmt()
    if now.tzinfo is None:
        now = now.replace(tzinfo=MMT_TZ)

    if kind in ("CHECKOUT", "TOPUP", "SUPPORT"):
        if kind in ("TOPUP", "SUPPORT"):
            return {
                "is_archived": False,
                "can_review": False,
                "can_chat": True,
                "can_send_dm_receipt": False,
            }
        is_active = st in ACTIVE_ORDER_STATUSES
        ts = _parse_order_dt(created_at)
        age_days = (now - ts).total_seconds() / 86400.0 if ts else 9999.0
        can_chat = is_active or (age_days <= ORDER_CHAT_WINDOW_DAYS)
        return {
            "is_archived": not can_chat,
            "can_review": False,
            "can_chat": can_chat,
            "can_send_dm_receipt": False,
        }

    # Rule A: Manual log / pre-order prefixes are always read-only archived
    if ref_up.startswith(LEGACY_READONLY_PREFIXES):
        return {
            "is_archived": True,
            "can_review": False,
            "can_chat": False,
            "can_send_dm_receipt": False,
        }

    ref_ts = _parse_order_dt(completed_at) or _parse_order_dt(created_at)
    age_days = (now - ref_ts).total_seconds() / 86400.0 if ref_ts else 9999.0
    is_active = st in ACTIVE_ORDER_STATUSES

    is_pre_cutoff = False
    cut_raw = str(legacy_cutoff_iso or "").strip()
    if not has_chk and cut_raw:
        cutoff_dt = _parse_order_dt(cut_raw)
        if cutoff_dt and (ref_ts is None or ref_ts < cutoff_dt):
            is_pre_cutoff = True

    # Rule B: Pre-launch legacy non-Mini-App orders
    if is_pre_cutoff:
        if is_active and age_days <= ORDER_CHAT_WINDOW_DAYS:
            return {
                "is_archived": False,
                "can_review": False,
                "can_chat": True,
                "can_send_dm_receipt": False,
            }
        return {
            "is_archived": True,
            "can_review": False,
            "can_chat": False,
            "can_send_dm_receipt": False,
        }

    # Rule C: Standard / post-launch & Mini App orders — rolling time windows
    can_review = (st == "COMPLETED") and (not has_review) and (age_days <= ORDER_REVIEW_WINDOW_DAYS)
    can_chat = (has_chk and is_active) or (age_days <= ORDER_CHAT_WINDOW_DAYS)
    is_archived = not can_chat
    can_send_dm_receipt = not is_archived
    return {
        "is_archived": is_archived,
        "can_review": can_review,
        "can_chat": can_chat,
        "can_send_dm_receipt": can_send_dm_receipt,
    }


async def _load_order_access(
    db: aiosqlite.Connection,
    raw_id: str,
    uid: int,
    uname: str,
) -> tuple[str, dict[str, Any], bool]:
    """
    Resolves either an ORDER (#ORD-...) or CHECKOUT (CHK-...) and checks whether
    uid owns it or is a verified store admin. Returns (kind, row_dict, is_owner).
    """
    norm = _normalize_ref_id(raw_id)
    admin_ok = bool(is_admin(uid, uid))

    if norm.startswith("TOP-"):
        t_row = await (
            await db.execute(
                """
                SELECT topup_id, tg_user_id, tg_username, tg_full_name, status, amount_mmk, created_at
                FROM wallet_topups WHERE UPPER(topup_id) = ? LIMIT 1
                """,
                (norm,),
            )
        ).fetchone()
        if not t_row:
            raise HTTPException(status_code=404, detail="Top-up not found")
        owner_uid = int(t_row[1] or 0)
        is_owner = owner_uid == uid
        if not is_owner and not admin_ok:
            raise HTTPException(status_code=404, detail="Top-up not found")
        return "TOPUP", {
            "ref_id": t_row[0],
            "checkout_id": t_row[0],
            "owner_uid": owner_uid,
            "owner_username": t_row[2] or "",
            "owner_full_name": t_row[3] or "",
            "status": t_row[4] or "PENDING_REVIEW",
            "total_mmk": int(t_row[5] or 0),
            "created_at": t_row[6] or "",
        }, is_owner

    if norm == "SUPPORT" or norm.startswith("SUPPORT-"):
        if norm == "SUPPORT":
            owner_uid = uid
            canon = f"SUPPORT-{uid}"
        else:
            try:
                owner_uid = int(norm.split("-", 1)[1])
            except ValueError:
                raise HTTPException(status_code=404, detail="Support thread not found")
            canon = f"SUPPORT-{owner_uid}"
        is_owner = owner_uid == uid
        if not is_owner and not admin_ok:
            raise HTTPException(status_code=404, detail="Support thread not found")
        return "SUPPORT", {
            "ref_id": canon,
            "checkout_id": canon,
            "owner_uid": owner_uid,
            "owner_username": uname if is_owner else "",
            "owner_full_name": "" if not is_owner else uname,
            "status": "OPEN",
            "total_mmk": 0,
            "created_at": now_mmt_iso(),
        }, is_owner

    if norm.startswith("CHK-"):
        cur = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status, quoted_total_mmk,
                   paid_to, kpay_name_snapshot, kpay_phone_snapshot, items_json, verification_summary_json,
                   created_at, expires_at, updated_at, review_note
            FROM miniapp_checkouts WHERE UPPER(checkout_id) = ?
            """,
            (norm,),
        )
        c_row = await cur.fetchone()
        if not c_row:
            raise HTTPException(status_code=404, detail="Checkout not found")
        owner_uid = int(c_row[1] or 0)
        is_owner = owner_uid == uid
        if not is_owner and not admin_ok:
            raise HTTPException(status_code=404, detail="Checkout not found")
        ser = await _serialize_checkout(db, c_row, include_receipts=True)
        ser["owner_uid"] = owner_uid
        ser["owner_username"] = c_row[2] or ""
        ser["owner_full_name"] = c_row[3] or ""
        ser["b_conn_id"] = ""
        try:
            bc_row = await (await db.execute("SELECT COALESCE(business_connection_id, '') FROM miniapp_checkouts WHERE checkout_id = ?", (c_row[0],))).fetchone()
            if bc_row:
                ser["b_conn_id"] = bc_row[0] or ""
        except Exception:
            pass
        return "CHECKOUT", ser, is_owner

    candidates = [norm]
    if norm.startswith("#"):
        candidates.append(norm[1:])
    else:
        candidates.append(f"#{norm}")
    cur_o = await db.execute(
        """
        SELECT ref_id, customer, roblox_user, robux_amount, sale_price, status, method,
               start_time, end_time, COALESCE(delivered_robux, 0), checkout_id,
               COALESCE(customer_chat_id, 0), COALESCE(giftcard_code, ''),
               COALESCE(bf_account_id, 0), COALESCE(bf_account_code, ''),
               COALESCE(bf_title, ''), COALESCE(bf_credentials_json, ''),
               COALESCE(warranty_tier, 'none'), COALESCE(warranty_fee_mmk, 0),
               COALESCE(warranty_expires_at, ''), COALESCE(item_label, ''),
               COALESCE(bonus_robux, 0), COALESCE(promo_tag, ''),
               COALESCE(supplier_status, ''), COALESCE(supplier_error, ''),
               COALESCE(first_done_time, ''), COALESCE(supplier, ''),
               COALESCE(allow_buyer_partial_refund, 0)
        FROM orders WHERE UPPER(ref_id) IN (?, ?) LIMIT 1
        """,
        (candidates[0], candidates[1]),
    )
    o_row = await cur_o.fetchone()
    if not o_row:
        raise HTTPException(status_code=404, detail="Order not found")

    owner_uid = int(o_row[11] or 0)
    cust_handle = str(o_row[1] or "").strip().lstrip("@").lower()
    # Prevent username-reuse IDOR: only fall back to username when owner_uid == 0 (legacy manual orders)
    is_owner = (owner_uid > 0 and owner_uid == uid) or (
        owner_uid == 0 and bool(uname) and cust_handle == uname.strip().lstrip("@").lower()
    )
    if not is_owner and not admin_ok:
        raise HTTPException(status_code=404, detail="Order not found")

    m_up = str(o_row[6] or "PLUS").upper()
    raw_amt = int(o_row[3] or 0)
    st_up = str(o_row[5] or "PENDING").upper()
    bf_title_v = str(o_row[15] or "")
    item_label_v = str(o_row[20] or "") if len(o_row) > 20 else ""
    return "ORDER", {
        "ref_id": o_row[0],
        "id": o_row[0],
        "customer": o_row[1] or "",
        "roblox_username": o_row[2] or "",
        "robux_amount": raw_amt,
        "item_label": _format_item_label(m_up, raw_amt, bf_title=bf_title_v, item_label=item_label_v),
        "total_mmk": int(o_row[4] or 0),
        "status": st_up,
        "method": m_up,
        "created_at": o_row[7],
        "completed_at": o_row[8],
        "delivered_robux": int(o_row[9] or 0),
        "checkout_id": o_row[10] or "",
        "owner_uid": owner_uid,
        "giftcard_code_raw": str(o_row[12] or "").strip(),
        "bf_account_id": int(o_row[13] or 0) or None,
        "bf_account_code": str(o_row[14] or ""),
        "bf_title": bf_title_v,
        "bf_credentials_raw": str(o_row[16] or ""),
        "warranty_tier": str(o_row[17] or "none"),
        "warranty_fee_mmk": int(o_row[18] or 0),
        "warranty_expires_at": str(o_row[19] or ""),
        "bonus_robux": int(o_row[21] or 0) if len(o_row) > 21 else 0,
        "promo_tag": str(o_row[22] or "") if len(o_row) > 22 else "",
        "supplier_status": str(o_row[23] or "") if len(o_row) > 23 else "",
        "supplier_error": str(o_row[24] or "") if len(o_row) > 24 else "",
        "first_done_time": str(o_row[25] or "") if len(o_row) > 25 else "",
        "supplier": str(o_row[26] or "") if len(o_row) > 26 else "",
        "allow_buyer_partial_refund": bool(o_row[27]) if len(o_row) > 27 else False,
    }, is_owner


def _evaluate_partial_self_refund(rec: dict[str, Any], is_owner: bool) -> dict[str, Any]:
    """
    Single source of truth for buyer self-refund eligibility on PARTIAL Plus orders.
    Allowed when:
    - Admin explicitly unlocked it (`allow_buyer_partial_refund = 1`), OR
    - Supplier is BShop and the order hit monthly limit / was cancelled by BShop.
    Refund amount uses the order's effective sell rate (MMK per paid R$) for remaining Robux.
    """
    delivered = int(rec.get("delivered_robux") or 0)
    total_rbx = int(rec.get("robux_amount") or 0)
    bonus_rbx = int(rec.get("bonus_robux") or 0)
    sale_mmk = int(rec.get("total_mmk") or 0)
    rem_rbx = max(0, total_rbx - delivered)
    is_partial_plus = (
        str(rec.get("status") or "").upper() == "PARTIAL"
        and str(rec.get("method") or "").upper() == "PLUS"
        and delivered > 0
        and rem_rbx > 0
    )
    sup_up = str(rec.get("supplier") or "").upper().strip()
    sup_st = str(rec.get("supplier_status") or "").lower().strip()
    sup_err = str(rec.get("supplier_error") or "").lower().strip()
    bshop_monthly_hit = (
        sup_up == "BSHOP"
        and (
            "month" in f"{sup_st} {sup_err}"
            or sup_st in ("cancelled", "canceled", "refunded", "monthly_limit")
        )
    )
    admin_unlocked = bool(rec.get("allow_buyer_partial_refund"))
    paid_base = max(1, total_rbx - bonus_rbx)
    unfulfilled_paid = max(0, max(0, total_rbx - bonus_rbx) - delivered)
    refund_mmk = (
        min(sale_mmk, max(0, int(round(rem_rbx * (sale_mmk / float(paid_base))))))
        if (is_partial_plus and sale_mmk > 0 and rem_rbx > 0)
        else 0
    )
    eligible = bool(is_owner and is_partial_plus and (admin_unlocked or bshop_monthly_hit) and refund_mmk > 0)
    return {
        "can_cancel_partial_refund": eligible,
        "partial_refund_mmk": refund_mmk if eligible else 0,
        "partial_remaining_robux": rem_rbx if is_partial_plus else 0,
        "partial_bonus_only": bool(is_partial_plus and unfulfilled_paid == 0 and rem_rbx > 0),
        "partial_monthly_limit_hit": bool(is_partial_plus and (bshop_monthly_hit or admin_unlocked)),
    }


@router.get("/orders/{order_id}")
async def get_miniapp_order_detail(
    order_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    uname = user["username"]

    async with aiosqlite.connect(DB_PATH) as db:
        kind, rec, is_owner = await _load_order_access(db, order_id, uid, uname)
        ref_key = str(rec.get("ref_id") or rec.get("checkout_id") or "").upper()
        cur_unr = await db.execute(
            "SELECT COUNT(*) FROM support_messages WHERE UPPER(ref_id) = ? AND sender_role = 'admin' AND COALESCE(read_by_buyer, 0) = 0",
            (ref_key,),
        )
        unread_cnt = int((await cur_unr.fetchone())[0] or 0)

        cur_cut = await db.execute(
            "SELECT value FROM bot_config WHERE key = 'miniapp_legacy_cutoff_iso' LIMIT 1"
        )
        cut_row = await cur_cut.fetchone()
        legacy_cutoff_iso = str(cut_row[0] or "").strip() if cut_row else ""

        if kind == "CHECKOUT":
            c_perms = _evaluate_order_permissions(
                kind="CHECKOUT",
                ref_id=rec["checkout_id"],
                status=rec["status"],
                created_at=rec.get("created_at"),
                completed_at=None,
                checkout_id=rec["checkout_id"],
                has_review=False,
                legacy_cutoff_iso=legacy_cutoff_iso,
            )
            safe_chk = {k: v for k, v in rec.items() if k not in ("b_conn_id", "owner_uid", "owner_username", "owner_full_name")}
            return {
                "kind": "CHECKOUT",
                **safe_chk,
                "id": rec["checkout_id"],
                "total_mmk": rec["quoted_total_mmk"],
                "unread_support_count": unread_cnt,
                **c_perms,
            }

        cur_rev = await db.execute(
            "SELECT stars, COALESCE(review_text, ''), created_at FROM reviews WHERE UPPER(ref_id) = ? LIMIT 1",
            (rec["ref_id"].upper(),),
        )
        rev_row = await cur_rev.fetchone()

    rblx_display = ""
    rblx_avatar = ""
    prim_u = _extract_primary_roblox_name(rec["roblox_username"])
    if rec["method"] not in ("GIFTCARD", "BLOXFRUIT") and prim_u:
        # Seed avatar from DB cache first so detail view never drops the list preview
        try:
            async with aiosqlite.connect(DB_PATH) as db_av:
                av_row = await (
                    await db_av.execute(
                        "SELECT COALESCE(avatar_url, '') FROM miniapp_saved_roblox "
                        "WHERE LOWER(roblox_username) = LOWER(?) AND avatar_url != '' "
                        "ORDER BY (tg_user_id = ?) DESC, last_used_at DESC LIMIT 1",
                        (prim_u, uid),
                    )
                ).fetchone()
                if av_row and av_row[0]:
                    rblx_avatar = str(av_row[0])
        except Exception:
            pass
        rblx_info = await _lookup_roblox_user_live(prim_u)
        if rblx_info and not rblx_info.get("not_found"):
            rblx_display = rblx_info.get("display_name") or rblx_info.get("username") or ""
            if rblx_info.get("avatar_url"):
                rblx_avatar = str(rblx_info["avatar_url"])

    raw_gc = rec.pop("giftcard_code_raw", "")
    raw_bf_creds = rec.pop("bf_credentials_raw", "")
    rec.pop("owner_uid", None)
    show_gc = bool(raw_gc and rec["method"] == "GIFTCARD" and rec["status"] == "COMPLETED" and is_owner)
    gc_codes_list = parse_giftcard_codes(raw_gc) if raw_gc else []
    masked_gc = "\n".join(mask_giftcard_codes_list(gc_codes_list)) if gc_codes_list else (mask_giftcard_code(raw_gc) if raw_gc else "")

    bf_creds_out = None
    if is_owner and rec["method"] == "BLOXFRUIT" and rec["status"] == "COMPLETED" and raw_bf_creds:
        try:
            parsed_creds = json.loads(raw_bf_creds)
            if isinstance(parsed_creds, dict):
                bf_creds_out = parsed_creds
        except Exception:
            bf_creds_out = None

    o_perms = _evaluate_order_permissions(
        kind="ORDER",
        ref_id=rec["ref_id"],
        status=rec["status"],
        created_at=rec.get("created_at"),
        completed_at=rec.get("completed_at"),
        checkout_id=rec.get("checkout_id"),
        has_review=rev_row is not None,
        legacy_cutoff_iso=legacy_cutoff_iso,
    )

    part_info = _evaluate_partial_self_refund(rec, is_owner)

    return {
        "kind": "ORDER",
        **rec,
        "roblox_display_name": rblx_display or rec["roblox_username"],
        "roblox_avatar_url": rblx_avatar,
        "has_review": rev_row is not None,
        "review_stars": int(rev_row[0]) if rev_row else None,
        "review_text": str(rev_row[1] or "") if rev_row else "",
        "review_created_at": str(rev_row[2] or "") if rev_row else "",
        "giftcard_code": raw_gc if show_gc else "",
        "masked_giftcard_code": masked_gc,
        "bf_credentials": bf_creds_out,
        "warranty_label": _WARRANTY_LABELS.get(rec.get("warranty_tier") or "none", "No Warranty"),
        "unread_support_count": unread_cnt,
        **part_info,
        **o_perms,
    }


@router.post("/orders/{order_id}/cancel-partial-refund")
async def buyer_cancel_partial_order_refund(
    order_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    """
    Lets a buyer who hit Roblox Plus monthly limit (verified via BShop) or whose order was
    explicitly unlocked by admin cancel the remaining Robux of a PARTIAL Plus order and
    receive an instant AShop Wallet refund at the order's effective sell rate.
    """
    verify_csrf_origin(request, allow_missing=True)
    uid = int(user["id"])
    uname = user.get("username") or ""
    if not rate_limiter.check(uid, "cancel_partial", limit=5, window_sec=120):
        raise HTTPException(status_code=429, detail="Too many requests — please wait a moment")

    async with aiosqlite.connect(DB_PATH) as db:
        kind, rec, is_owner = await _load_order_access(db, order_id, uid, uname)
    if kind != "ORDER" or not is_owner:
        raise HTTPException(status_code=403, detail="Only the order owner can request a partial refund")
    if rec["status"] != "PARTIAL" or rec["method"] != "PLUS":
        raise HTTPException(status_code=409, detail="Only partially delivered Plus orders can be cancelled for a remainder refund")

    part_info = _evaluate_partial_self_refund(rec, is_owner)
    if not part_info["can_cancel_partial_refund"]:
        raise HTTPException(
            status_code=409,
            detail="Self-refund is only available after monthly limit is hit or unlocked by Support. Please message us if you need help.",
        )

    delivered = int(rec.get("delivered_robux") or 0)
    total_rbx = int(rec.get("robux_amount") or 0)
    rem_rbx = int(part_info["partial_remaining_robux"])
    refund_mmk = int(part_info["partial_refund_mmk"])

    bot = get_telegram_bot()
    ok, msg = await close_partial_order_with_refund(
        bot,
        ref_id=rec["ref_id"],
        refund_mmk_override=refund_mmk,
        credit_to_wallet=True,
        cancel_bshop_first=True,
        actor_id=uid,
        reason="Buyer cancelled remaining Robux after Roblox limit",
    )
    if not ok:
        plain = re.sub(r"<[^>]+>", "", str(msg or "Unable to cancel remainder")).strip()
        raise HTTPException(status_code=409, detail=plain or "Unable to cancel remainder")

    if bot is not None:
        try:
            ops_id = await get_ops_chat_id() or ADMIN_USER_ID
            if ops_id:
                await bot.send_message(
                    chat_id=ops_id,
                    text=(
                        f"↩️ <b>Buyer Self-Cancelled Partial Remainder → Wallet</b>\n\n"
                        f"• Ref: <code>{html.escape(rec['ref_id'])}</code>\n"
                        f"• Buyer: @{html.escape(uname or str(uid))}\n"
                        f"• Delivered: <b>{delivered:,} / {total_rbx:,} R$</b> (cancelled {rem_rbx:,} R$)\n"
                        f"• Refunded to AShop Wallet: <b>+{refund_mmk:,} Ks</b>"
                    ),
                    parse_mode="HTML",
                )
        except Exception:
            pass

    return {
        "ok": True,
        "ref_id": rec["ref_id"],
        "refunded_mmk": refund_mmk,
        "delivered_robux": delivered,
        "remaining_robux": rem_rbx,
    }


@router.get("/orders/{order_id}/receipt-image")
async def download_order_receipt_image(
    order_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> Response:
    uid = int(user["id"])
    uname = user["username"]
    if not rate_limiter.check(uid, "receipt_img", limit=15, window_sec=120):
        raise HTTPException(status_code=429, detail="Too many receipt requests — wait a moment")

    async with aiosqlite.connect(DB_PATH) as db:
        kind, rec, _ = await _load_order_access(db, order_id, uid, uname)
        if kind != "ORDER":
            raise HTTPException(status_code=400, detail="PNG vouchers are available after checkout approval")
        shop_name = (await (await db.execute("SELECT value FROM bot_config WHERE key = 'shop_name'")).fetchone() or ("AShop",))[0]

    ts_label = ""
    raw_ts = rec.get("completed_at") or rec.get("created_at") or ""
    if raw_ts:
        try:
            dt = datetime.datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
            ts_label = dt.strftime("%d %b %Y • %H:%M")
        except Exception:
            ts_label = ""

    img_buf = await generate_order_receipt_image(
        ref_id=rec["ref_id"],
        roblox_user=rec["roblox_username"] or "N/A",
        robux_amount=int(rec["robux_amount"] or 0),
        sale_price=int(rec["total_mmk"] or 0),
        status=rec["status"],
        method=rec["method"],
        censor=False,
        shop_name=shop_name or "AShop",
        giftcard_code=rec.get("giftcard_code_raw") or "",
        timestamp_str=ts_label,
        bf_title=rec.get("bf_title") or "",
        warranty_label=_WARRANTY_LABELS.get(rec.get("warranty_tier") or "none", "No Warranty"),
        item_label=rec.get("item_label") or "",
        promo_tag=rec.get("promo_tag") or "",
        bonus_robux=int(rec.get("bonus_robux") or 0),
    )
    img_buf.seek(0)
    safe_fn = rec["ref_id"].lstrip("#")
    return Response(
        content=img_buf.getvalue(),
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="ashop-{safe_fn}.png"',
            "Cache-Control": "private, max-age=120",
        },
    )


@router.post("/orders/{order_id}/review")
async def submit_order_review(
    order_id: str,
    body: ReviewSubmitRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    uname = (user["username"] or "").strip().lstrip("@")
    fname = (user["full_name"] or "").strip()
    clean_quote = (body.review_text or "").strip()
    stars = int(body.stars)
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        kind, rec, is_owner = await _load_order_access(db, order_id, uid, uname)
        if kind != "ORDER" or not is_owner:
            raise HTTPException(status_code=403, detail="Only the buyer can rate a completed order")
        if rec["status"] != "COMPLETED":
            raise HTTPException(status_code=409, detail="You can leave a rating after your order is delivered")

        ref_id = rec["ref_id"]
        cfg_rows = await db.execute(
            "SELECT key, value FROM bot_config WHERE key IN ('vouch_group_id', 'vouch_post_msg_id', 'vouch_comment_count', 'review_channel_id', 'noti_group_id', 'toggle_noti_alerts', 'review_reward_coins', 'toggle_review_cashback', 'miniapp_legacy_cutoff_iso')"
        )
        cfg = dict(await cfg_rows.fetchall())
        rev_perms = _evaluate_order_permissions(
            kind="ORDER",
            ref_id=ref_id,
            status=rec["status"],
            created_at=rec.get("created_at"),
            completed_at=rec.get("completed_at"),
            checkout_id=rec.get("checkout_id"),
            has_review=False,
            legacy_cutoff_iso=str(cfg.get("miniapp_legacy_cutoff_iso", "") or ""),
        )
        if not rev_perms["can_review"]:
            raise HTTPException(status_code=403, detail="This order is archived and no longer accepts reviews.")
        rev_cb_enabled = str(cfg.get("toggle_review_cashback", "0") or "0").strip() == "1"
        try:
            reward_coins = max(0, int(cfg.get("review_reward_coins", "300") or 300)) if rev_cb_enabled else 0
        except ValueError:
            reward_coins = 300 if rev_cb_enabled else 0

        await db.execute("BEGIN IMMEDIATE")
        try:
            exists_row = await (await db.execute("SELECT 1 FROM reviews WHERE UPPER(ref_id) = ? LIMIT 1", (ref_id.upper(),))).fetchone()
            if exists_row:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This order has already been reviewed")

            await ensure_customer_row(db, uid, uname, fname)
            try:
                await db.execute(
                    """
                    INSERT INTO reviews (ref_id, tg_user_id, username, full_name, stars, review_text, is_public, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ref_id, uid, uname, fname, stars, clean_quote, 1 if stars >= 4 else 0, now_iso),
                )
            except sqlite3.IntegrityError:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This order has already been reviewed")

            cust_cur = await db.execute(
                "SELECT COALESCE(vouch_count, 0), COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?",
                (uid,),
            )
            cust_r = await cust_cur.fetchone()
            new_vc = (int(cust_r[0] or 0) if cust_r else 0) + 1
            new_coins = int(cust_r[1] or 0) if cust_r else 0
            awarded_coins = 0
            await db.execute(
                """
                UPDATE customers
                SET has_vouched = 1, vouch_count = ?, vouch_stars = ?, vouch_text = ?, last_vouched_at = ?
                WHERE tg_user_id = ?
                """,
                (new_vc, stars, clean_quote, now_iso, uid),
            )
            if rev_cb_enabled and reward_coins > 0:
                claim_cur = await db.execute(
                    "UPDATE customers SET review_cashback_claimed = 1 WHERE tg_user_id = ? AND COALESCE(review_cashback_claimed, 0) = 0",
                    (uid,),
                )
                if claim_cur.rowcount == 1:
                    new_coins = await credit_wallet_mmk(
                        db, uid, reward_coins, "REVIEW_CASHBACK",
                        ref_id=ref_id, note=f"One-time review cashback for {ref_id}",
                    )
                    awarded_coins = reward_coins
                    await add_user_notification(
                        uid, "WALLET_CREDIT", ref_id,
                        f"Review Bonus +{awarded_coins:,} Ks!",
                        f"Review ဆုကြေး +{awarded_coins:,} Ks ရရှိပါပြီ!",
                        f"Thanks for reviewing {ref_id}! One-time cashback credited to your AShop Wallet.",
                        f"{ref_id} အတွက် Review ပေး၍ ကျေးဇူးတင်ပါသည်။ Wallet ထဲသို့ +{awarded_coins:,} Ks ထည့်ပေးလိုက်ပါပြီ။",
                        deep_link_type="wallet", deep_link_id="", db=db,
                    )
            if stars >= 4:
                try:
                    nxt_cnt = int(cfg.get("vouch_comment_count", "400") or 400) + 1
                except ValueError:
                    nxt_cnt = 401
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('vouch_comment_count', ?)", (str(nxt_cnt),))
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

    # Mirror review to Telegram (exact same public vouch thread format + optional review channel + ops noti)
    if BOT_TOKEN:
        client = _get_http_client()
        star_icons = "⭐" * max(1, min(5, stars))
        buyer_disp = f"@{html.escape(uname)}" if uname else f'<a href="tg://user?id={uid}">{html.escape(fname or "Customer")}</a>'
        m_up = rec["method"]
        if m_up == "GIFTCARD":
            item_disp = rec["item_label"]
        elif m_up == "BLOXFRUIT":
            item_disp = rec.get("bf_title") or rec["item_label"] or "Blox Fruits Account"
        elif m_up == "BF_GAMEPASS":
            item_disp = rec.get("item_label") or "Blox Fruits Gamepass / Perm"
        elif m_up == "GROUP":
            item_disp = f"{int(rec['robux_amount']):,} Robux (Group Payout)"
        else:
            item_disp = f"{int(rec['robux_amount']):,} Robux (Plus Transfer)"

        quote_block = f"\n\n<blockquote>{html.escape(clean_quote)}</blockquote>" if clean_quote else ""
        public_html = (
            f"{star_icons} ({stars}/5){quote_block}\n\n"
            f"💵 Item: {html.escape(item_disp)}\n"
            f"👤 Buyer: {buyer_disp}"
        )

        if stars >= 4:
            posted_thread = False
            posted_chan = False
            try:
                v_gid = int(str(cfg.get("vouch_group_id", "0")).strip() or 0)
                v_mid = int(str(cfg.get("vouch_post_msg_id", "0")).strip() or 0)
            except ValueError:
                v_gid, v_mid = 0, 0
            if v_gid != 0 and v_mid > 0:
                try:
                    r1 = await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                        json={
                            "chat_id": v_gid,
                            "text": public_html,
                            "parse_mode": "HTML",
                            "reply_to_message_id": v_mid,
                            "disable_web_page_preview": True,
                        },
                        timeout=8.0,
                    )
                    posted_thread = r1.status_code == 200 and bool((r1.json() or {}).get("ok"))
                except Exception:
                    pass

            try:
                r_cid = int(str(cfg.get("review_channel_id", "0")).strip() or 0)
            except ValueError:
                r_cid = 0
            if r_cid != 0 and r_cid != v_gid:
                try:
                    r2 = await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                        json={
                            "chat_id": r_cid,
                            "text": f"🌟 <b>Verified Mini App Review · <code>{html.escape(ref_id)}</code></b>\n\n{public_html}",
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                        timeout=8.0,
                    )
                    posted_chan = r2.status_code == 200 and bool((r2.json() or {}).get("ok"))
                except Exception:
                    pass

            ops_id = await get_ops_chat_id()
            if ops_id:
                sync_notes = []
                if posted_thread:
                    sync_notes.append("Thread ✅")
                if posted_chan:
                    sync_notes.append("Channel ✅")
                sync_str = " · ".join(sync_notes) if sync_notes else "Saved in App DB"
                try:
                    await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                        json={
                            "chat_id": ops_id,
                            "text": f"🌟 <b>New Mini App Review ({sync_str})</b>\n• <b>Ref:</b> <code>{html.escape(ref_id)}</code>\n\n{public_html}",
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                        timeout=8.0,
                    )
                except Exception:
                    pass
        else:
            ops_id = await get_ops_chat_id() or ADMIN_USER_ID
            if ops_id:
                try:
                    await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                        json={
                            "chat_id": ops_id,
                            "text": (
                                f"🛟 <b>Private Mini App Feedback ({star_icons} {stars}/5)</b>\n\n"
                                f"• <b>Buyer:</b> {buyer_disp} (<code>{uid}</code>)\n"
                                f"• <b>Order Ref:</b> <code>{html.escape(ref_id)}</code>\n"
                                f"• <b>Item:</b> {html.escape(item_disp)}\n\n"
                                f"<b>Message:</b>\n<blockquote>{html.escape(clean_quote or '(No text)')}</blockquote>\n\n"
                                f"<i>Kept private (not posted publicly).</i>"
                            ),
                            "parse_mode": "HTML",
                        },
                        timeout=8.0,
                    )
                except Exception:
                    pass

    return {
        "ok": True,
        "ref_id": rec["ref_id"],
        "stars": stars,
        "review_text": clean_quote,
        "coins_awarded": awarded_coins,
        "new_a_coins": new_coins,
        "new_wallet_balance_mmk": new_coins,
    }


@router.get("/support/my-threads")
async def get_my_support_threads(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT sm.ref_id, sm.text, sm.sender_role, sm.created_at,
                   (
                       SELECT COUNT(*) FROM support_messages s2
                       WHERE UPPER(s2.ref_id) = UPPER(sm.ref_id)
                         AND s2.sender_role = 'admin'
                         AND COALESCE(s2.read_by_buyer, 0) = 0
                   ) AS unread_cnt
            FROM support_messages sm
            WHERE sm.tg_user_id = ?
              AND sm.id IN (
                  SELECT MAX(id) FROM support_messages WHERE tg_user_id = ? GROUP BY UPPER(ref_id)
              )
            ORDER BY sm.id DESC LIMIT 30
            """,
            (uid, uid),
        )
        rows = await cur.fetchall()
        threads = [
            {
                "ref_id": r[0],
                "last_text": r[1],
                "last_sender_role": r[2],
                "last_at": r[3],
                "unread_count": int(r[4] or 0),
            }
            for r in rows
        ]
    return {"threads": threads}


@router.get("/support/{ref_id}")
async def get_support_messages(
    ref_id: str,
    as_admin: bool = Query(False),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    uname = user["username"]
    viewer_is_admin = bool(is_admin(uid, uid))

    async with aiosqlite.connect(DB_PATH) as db:
        _, rec, is_owner = await _load_order_access(db, ref_id, uid, uname)
        canonical_ref = str(rec.get("ref_id") or rec.get("checkout_id"))
        acting_admin = viewer_is_admin and (as_admin or not is_owner)

        if acting_admin:
            await db.execute(
                "UPDATE support_messages SET read_by_admin = 1 WHERE UPPER(ref_id) = ? AND sender_role = 'buyer' AND COALESCE(read_by_admin, 0) = 0",
                (canonical_ref.upper(),),
            )
        else:
            await db.execute(
                "UPDATE support_messages SET read_by_buyer = 1 WHERE UPPER(ref_id) = ? AND sender_role = 'admin' AND COALESCE(read_by_buyer, 0) = 0",
                (canonical_ref.upper(),),
            )
            await db.execute(
                "UPDATE user_notifications SET is_read = 1 WHERE tg_user_id = ? AND kind = 'ADMIN_REPLY' AND UPPER(ref_id) = ?",
                (uid, canonical_ref.upper()),
            )
        await db.commit()

        cur = await db.execute(
            """
            SELECT id, sender_role, sender_name, text, created_at
            FROM support_messages
            WHERE UPPER(ref_id) = ?
            ORDER BY id ASC LIMIT 80
            """,
            (canonical_ref.upper(),),
        )
        msgs = [
            {
                "id": int(r[0]),
                "sender_role": r[1],
                "sender_name": (
                    ADMIN_CHAT_DISPLAY_NAME
                    if r[1] == "admin" and not acting_admin
                    else (r[2] or (ADMIN_CHAT_DISPLAY_NAME if r[1] == "admin" else "Customer"))
                ),
                "text": r[3],
                "created_at": r[4],
            }
            for r in await cur.fetchall()
        ]
    return {"ref_id": canonical_ref, "messages": msgs}


@router.post("/support/{ref_id}")
async def post_support_message(
    ref_id: str,
    body: SupportMessageRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    require_verified_user(user)
    uid = int(user["id"])
    uname = (user["username"] or "").strip().lstrip("@")
    fname = (user["full_name"] or "").strip() or (f"@{uname}" if uname else str(uid))
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Message cannot be empty")
    if len(text) > 500:
        raise HTTPException(status_code=400, detail="Message must be 500 characters or fewer")

    viewer_is_admin = bool(is_admin(uid, uid))
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()

    async with aiosqlite.connect(DB_PATH) as db:
        kind, rec, is_owner = await _load_order_access(db, ref_id, uid, uname)
        canonical_ref = str(rec.get("ref_id") or rec.get("checkout_id"))
        acting_admin = viewer_is_admin and (body.as_admin or not is_owner)
        sender_role = "admin" if acting_admin else "buyer"
        owner_uid = int(rec.get("owner_uid") or uid)
        sender_label = ADMIN_CHAT_DISPLAY_NAME if acting_admin else fname

        if sender_role == "buyer":
            cut_row = await (
                await db.execute(
                    "SELECT value FROM bot_config WHERE key = 'miniapp_legacy_cutoff_iso' LIMIT 1"
                )
            ).fetchone()
            chat_perms = _evaluate_order_permissions(
                kind=kind,
                ref_id=canonical_ref,
                status=str(rec.get("status") or ""),
                created_at=rec.get("created_at"),
                completed_at=rec.get("completed_at"),
                checkout_id=rec.get("checkout_id"),
                has_review=False,
                legacy_cutoff_iso=str(cut_row[0] or "").strip() if cut_row else "",
                now_dt=now_dt,
            )
            if not chat_perms["can_chat"]:
                raise HTTPException(status_code=403, detail="Support chat is closed for archived orders.")

            # Anti-spam: 3s cooldown, 6 msgs/60s, 25 msgs/10m, 15s duplicate-text block
            if not rate_limiter.check(uid, "support_cd", limit=1, window_sec=3):
                raise HTTPException(status_code=429, detail="Please wait 3 seconds before sending another message.")
            if not rate_limiter.check(uid, "support_burst", limit=6, window_sec=60):
                raise HTTPException(status_code=429, detail="Sending messages too fast — please wait a minute.")
            if not rate_limiter.check(uid, "support_10m", limit=25, window_sec=600):
                raise HTTPException(status_code=429, detail="Message limit reached — please wait a few minutes.")
            last_row = await (
                await db.execute(
                    """
                    SELECT text, created_at FROM support_messages
                    WHERE UPPER(ref_id) = ? AND sender_role = 'buyer' AND tg_user_id = ?
                    ORDER BY id DESC LIMIT 1
                    """,
                    (canonical_ref.upper(), uid),
                )
            ).fetchone()
            if last_row and str(last_row[0] or "").strip().lower() == text.lower():
                last_dt = parse_mmt(str(last_row[1] or ""))
                if last_dt and (now_dt - last_dt).total_seconds() < 15:
                    raise HTTPException(status_code=429, detail="Duplicate message — please wait a moment before resending.")

        cur = await db.execute(
            """
            INSERT INTO support_messages (
                ref_id, tg_user_id, sender_role, sender_name, text,
                tg_msg_id, read_by_admin, read_by_buyer, created_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                canonical_ref,
                owner_uid,
                sender_role,
                sender_label,
                text,
                1 if acting_admin else 0,
                1 if not acting_admin else 0,
                now_iso,
            ),
        )
        msg_row_id = int(cur.lastrowid or 0)
        if sender_role == "admin" and owner_uid > 0:
            await add_user_notification(
                owner_uid, "ADMIN_REPLY", canonical_ref,
                f"New Reply on {canonical_ref}",
                f"{canonical_ref} အတွက် Admin မှ ပြန်ကြားပါသည်",
                text[:160], text[:160],
                deep_link_type="chat", deep_link_id=canonical_ref, db=db,
            )
        await db.commit()

    # Telegram Two-Way Sync
    tg_msg_id = 0
    if BOT_TOKEN:
        client = _get_http_client()
        support_gid = await get_support_group_id()
        target_chat = support_gid or (await get_ops_chat_id()) or ADMIN_USER_ID
        if sender_role == "buyer" and target_chat:
            buyer_disp = f"@{html.escape(uname)}" if uname else html.escape(fname)
            summary_lbl = (
                f"{rec.get('item_label', '')} · {int(rec.get('total_mmk', 0)):,} MMK"
                if kind == "ORDER"
                else f"Checkout · {int(rec.get('quoted_total_mmk', 0)):,} MMK"
            )
            tg_text = (
                f"💬 <b>Order Support · [{html.escape(canonical_ref)}]</b>\n"
                f"• <b>Buyer:</b> {buyer_disp} (<code>{owner_uid}</code>)\n"
                f"• <b>Item:</b> {html.escape(summary_lbl)} ({html.escape(str(rec.get('status', '')))})\n\n"
                f"<blockquote>{html.escape(text)}</blockquote>\n\n"
                f"<i>↩️ Reply directly to this message to answer in the Mini App.</i>"
            )
            try:
                resp = await client.post(
                    f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                    json={"chat_id": target_chat, "text": tg_text, "parse_mode": "HTML"},
                    timeout=8.0,
                )
                if resp.status_code == 200 and (resp.json() or {}).get("ok"):
                    tg_msg_id = int(((resp.json() or {}).get("result") or {}).get("message_id") or 0)
                    if tg_msg_id and msg_row_id:
                        async with aiosqlite.connect(DB_PATH) as db:
                            await db.execute("UPDATE support_messages SET tg_msg_id = ? WHERE id = ?", (tg_msg_id, msg_row_id))
                            await db.commit()
            except Exception:
                pass
        elif sender_role == "admin":
            dm_uid = await resolve_telegram_dm_chat_id(owner_uid)
            if is_telegram_uid(dm_uid):
                try:
                    miniapp_url = (await get_config("miniapp_url", "")).strip()
                    dm_text, dm_markup = build_support_reply_dm_payload(canonical_ref, miniapp_url)
                    payload_dm: dict[str, Any] = {
                        "chat_id": dm_uid,
                        "text": dm_text,
                        "parse_mode": "HTML",
                    }
                    if dm_markup is not None:
                        payload_dm["reply_markup"] = dm_markup.to_dict()
                    await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                        json=payload_dm,
                        timeout=8.0,
                    )
                except Exception:
                    pass
            if target_chat:
                try:
                    await client.post(
                        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                        json={
                            "chat_id": target_chat,
                            "text": (
                                f"📤 <b>Admin Replied in Mini App · [{html.escape(canonical_ref)}]</b>\n"
                                f"<i>({html.escape(sender_label)}):</i> {html.escape(text)}"
                            ),
                            "parse_mode": "HTML",
                        },
                        timeout=6.0,
                    )
                except Exception:
                    pass

    return {
        "id": msg_row_id,
        "ref_id": canonical_ref,
        "sender_role": sender_role,
        "sender_name": sender_label,
        "text": text,
        "created_at": now_iso,
    }


@router.get("/admin/inbox")
async def get_admin_inbox(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not is_admin(uid, uid):
        raise HTTPException(status_code=403, detail="Admin access required")

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT sm.ref_id,
                   sm.tg_user_id,
                   sm.text,
                   sm.sender_role,
                   sm.created_at,
                   COALESCE(c.username, '') AS cust_username,
                   COALESCE(c.full_name, '') AS cust_full_name,
                   (
                       SELECT COUNT(*) FROM support_messages s2
                       WHERE UPPER(s2.ref_id) = UPPER(sm.ref_id)
                         AND s2.sender_role = 'buyer'
                         AND COALESCE(s2.read_by_admin, 0) = 0
                   ) AS unread_count
            FROM support_messages sm
            LEFT JOIN customers c ON c.tg_user_id = sm.tg_user_id
            WHERE sm.id IN (
                SELECT MAX(id) FROM support_messages GROUP BY UPPER(ref_id)
            )
            ORDER BY sm.id DESC
            LIMIT 30
            """
        )
        threads = [
            {
                "ref_id": r[0],
                "tg_user_id": int(r[1] or 0),
                "last_text": r[2],
                "last_sender_role": r[3],
                "last_at": r[4],
                "buyer_username": r[5] or "",
                "buyer_name": r[6] or (f"@{r[5]}" if r[5] else f"User {r[1]}"),
                "unread_count": int(r[7] or 0),
            }
            for r in await cur.fetchall()
        ]

        cur_pending = await db.execute(
            """
            SELECT checkout_id, tg_user_id, tg_username, tg_full_name, quoted_total_mmk,
                   COALESCE(wallet_used_mmk, 0), items_json, verification_summary_json,
                   status, created_at
            FROM miniapp_checkouts
            WHERE status IN ('PENDING_REVIEW', 'REUPLOAD_REQUESTED')
            ORDER BY created_at DESC LIMIT 20
            """
        )
        pending_checkouts = []
        for r in await cur_pending.fetchall():
            try:
                ver_s = json.loads(r[7] or "{}")
            except Exception:
                ver_s = {}
            try:
                items_s = _sanitize_public_items(json.loads(r[6] or "[]"))
            except Exception:
                items_s = []
            pending_checkouts.append({
                "checkout_id": r[0],
                "tg_user_id": int(r[1] or 0),
                "buyer_username": r[2] or "",
                "buyer_name": r[3] or (f"@{r[2]}" if r[2] else str(r[1])),
                "total_mmk": int(r[4] or 0),
                "kpay_due_mmk": int(r[4] or 0),
                "wallet_used_mmk": int(r[5] or 0),
                "items": items_s,
                "receipt_count": int(ver_s.get("receipt_count") or 0),
                "detected_total_mmk": int(ver_s.get("detected_total_mmk") or 0),
                "warnings": list(ver_s.get("warnings") or []),
                "status": r[8],
                "created_at": r[9],
            })

        cur_topups = await db.execute(
            """
            SELECT topup_id, tg_user_id, tg_username, tg_full_name, amount_mmk,
                   verification_json, status, created_at
            FROM wallet_topups
            WHERE status = 'PENDING_REVIEW'
            ORDER BY created_at DESC LIMIT 15
            """
        )
        pending_topups = []
        for r in await cur_topups.fetchall():
            try:
                vt = json.loads(r[5] or "{}")
            except Exception:
                vt = {}
            pending_topups.append({
                "topup_id": r[0],
                "tg_user_id": int(r[1] or 0),
                "buyer_username": r[2] or "",
                "buyer_name": r[3] or (f"@{r[2]}" if r[2] else str(r[1])),
                "amount_mmk": int(r[4] or 0),
                "verify_status": str(vt.get("verify_status") or ""),
                "warnings": list(vt.get("warnings") or []),
                "status": r[6],
                "created_at": r[7],
            })

    return {"threads": threads, "pending_checkouts": pending_checkouts, "pending_topups": pending_topups}


@router.post("/admin/checkouts/{checkout_id}/action")
async def admin_checkout_action(
    checkout_id: str,
    body: AdminCheckoutActionRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not is_admin(uid, uid):
        raise HTTPException(status_code=403, detail="Admin access required")
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    cid = checkout_id.strip().upper()
    action = body.action.strip().lower()
    actor_name = user.get("username") or user.get("full_name") or f"Admin {uid}"
    bot = get_telegram_bot()

    if action in ("approve", "approve_bshop", "approve_change"):
        res = await approve_miniapp_checkout(
            bot, cid, actor_id=uid, actor_name=actor_name,
            auto_bshop=(action == "approve_bshop"),
            force_confirm=True,
            overpayment_change_mmk=(int(body.overpayment_change_mmk or 0) if action == "approve_change" else 0),
        )
        if not (res.get("ok") or res.get("status") == "approved"):
            raise HTTPException(status_code=409, detail=res.get("error") or res.get("status") or "Could not approve checkout")
        credited_ch = int(res.get("overpayment_credited_mmk") or 0)
        return {
            "ok": True,
            "action": action,
            "checkout_id": cid,
            "overpayment_credited_mmk": credited_ch,
            "message": f"{cid} approved" + (f" (+{credited_ch:,} Ks change credited)" if credited_ch > 0 else ""),
            "created_orders": res.get("created_orders") or [],
        }
    if action == "reject":
        res = await reject_miniapp_checkout(bot, cid, actor_id=uid, reason=body.reason.strip() or "Payment could not be verified", actor_name=actor_name)
        if not (res.get("ok") or res.get("status") == "rejected"):
            raise HTTPException(status_code=409, detail=res.get("error") or res.get("status") or "Could not reject checkout")
        return {"ok": True, "action": action, "checkout_id": cid}
    if action == "reupload":
        res = await request_checkout_reupload(bot, cid, actor_id=uid)
        if not (res.get("ok") or res.get("status") == "reupload_requested"):
            raise HTTPException(status_code=409, detail=res.get("error") or res.get("status") or "Could not request re-upload")
        return {"ok": True, "action": action, "checkout_id": cid}
    raise HTTPException(status_code=400, detail="Unsupported action")


@router.post("/admin/topups/{topup_id}/action")
async def admin_topup_action(
    topup_id: str,
    body: AdminTopupActionRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not is_admin(uid, uid):
        raise HTTPException(status_code=403, detail="Admin access required")
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    tid = topup_id.strip().upper()
    action = body.action.strip().lower()
    actor_name = user.get("username") or user.get("full_name") or f"Admin {uid}"
    bot = get_telegram_bot()

    if action == "approve":
        res = await approve_wallet_topup(
            bot, tid, actor_id=uid, actor_name=actor_name, force_confirm=True,
            amount_override_mmk=body.amount_mmk,
        )
        if not (res.get("ok") or res.get("status") == "approved"):
            raise HTTPException(status_code=409, detail=res.get("error") or res.get("status") or "Could not approve top-up")
        credited = int(res.get("amount_mmk") or 0)
        return {
            "ok": True,
            "action": action,
            "topup_id": tid,
            "amount_mmk": credited,
            "message": f"Approved {tid} for +{credited:,} Ks",
        }
    if action == "reject":
        res = await reject_wallet_topup(bot, tid, actor_id=uid, reason=body.reason.strip() or "Payment could not be verified")
        if not (res.get("ok") or res.get("status") == "rejected"):
            raise HTTPException(status_code=409, detail=res.get("error") or res.get("status") or "Could not reject top-up")
        return {"ok": True, "action": action, "topup_id": tid}
    raise HTTPException(status_code=400, detail="Unsupported action")


# ==========================================
# SIGNED DOWNLOADS (SAVE QR & OFFICIAL RECEIPT PNG)
# ==========================================
@router.get("/download/{token}")
async def download_signed_asset(token: str, request: Request) -> Response:
    client_ip = (request.headers.get("X-Real-IP") or (request.client.host if request.client else "")).strip()
    if not rate_limiter.check(hash(client_ip) & 0x7FFFFFFF, "signed_dl", limit=25, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many downloads — please wait a moment")
    claims = _verify_download_token(token)
    kind = str(claims.get("k") or "")
    res_id = str(claims.get("r") or "")
    tok_uid = int(claims.get("u") or 0)

    if kind == "kpay_qr":
        qr_key = "friend_kpay_qr_file_id"
        safe_fn = "ashop-kpay-qr.jpg"
        async with open_db() as db:
            if res_id.upper().startswith("TOP-"):
                r = await (await db.execute("SELECT paid_to, tg_user_id, status FROM wallet_topups WHERE topup_id = ?", (res_id.upper(),))).fetchone()
            else:
                r = await (await db.execute("SELECT paid_to, tg_user_id, status FROM miniapp_checkouts WHERE checkout_id = ?", (res_id.upper(),))).fetchone()
            if not r or int(r[1] or 0) != tok_uid:
                raise HTTPException(status_code=404, detail="QR resource not found")
            if r[2] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
                raise HTTPException(status_code=410, detail="QR code is no longer active")
            qr_key = "friend_kpay_qr_file_id" if str(r[0] or "FRIEND").upper() == "FRIEND" else "my_kpay_qr_file_id"
            qr_fid = (await (await db.execute("SELECT value FROM bot_config WHERE key = ?", (qr_key,))).fetchone() or ("",))[0]
        if not qr_fid:
            raise HTTPException(status_code=404, detail="KPay QR not configured")
        img_bytes = await _fetch_tg_file_bytes(qr_fid)
        if not img_bytes:
            raise HTTPException(status_code=502, detail="Unable to load KPay QR")
        return Response(
            content=img_bytes,
            media_type="image/jpeg",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_fn}"',
                "Cache-Control": "private, no-store",
            },
        )

    if kind == "receipt_png":
        uid = int(claims.get("u") or 0)
        async with aiosqlite.connect(DB_PATH) as db:
            _, rec, _ = await _load_order_access(db, res_id, uid, "")
            shop_name = (await (await db.execute("SELECT value FROM bot_config WHERE key = 'shop_name'")).fetchone() or ("AShop",))[0]
        ts_label = ""
        raw_ts = rec.get("completed_at") or rec.get("created_at") or ""
        if raw_ts:
            try:
                dt = datetime.datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
                ts_label = dt.strftime("%d %b %Y • %H:%M")
            except Exception:
                ts_label = ""
        img_buf = await generate_order_receipt_image(
            ref_id=rec["ref_id"],
            roblox_user=rec["roblox_username"] or "N/A",
            robux_amount=int(rec["robux_amount"] or 0),
            sale_price=int(rec["total_mmk"] or 0),
            status=rec["status"],
            method=rec["method"],
            censor=False,
            shop_name=shop_name or "AShop",
            giftcard_code=rec.get("giftcard_code_raw") or "",
            timestamp_str=ts_label,
            bf_title=rec.get("bf_title") or "",
            warranty_label=_WARRANTY_LABELS.get(rec.get("warranty_tier") or "none", "No Warranty"),
            item_label=rec.get("item_label") or "",
            promo_tag=rec.get("promo_tag") or "",
            bonus_robux=int(rec.get("bonus_robux") or 0),
        )
        img_buf.seek(0)
        safe_fn = f"ashop-{rec['ref_id'].lstrip('#')}.png"
        return Response(
            content=img_buf.getvalue(),
            media_type="image/png",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_fn}"',
                "Cache-Control": "private, no-store",
            },
        )

    raise HTTPException(status_code=400, detail="Unsupported download type")


@router.post("/checkouts/{checkout_id}/qr-download-url")
async def get_checkout_qr_download_url(
    checkout_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, str]:
    if not _CHECKOUT_ID_RE.match(checkout_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid checkout ID")
    uid = int(user["id"])
    cid = checkout_id.strip().upper()
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT tg_user_id, status FROM miniapp_checkouts WHERE checkout_id = ?", (cid,))).fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Checkout not found")
        if row[1] not in ("AWAITING_PAYMENT", "REUPLOAD_REQUESTED"):
            raise HTTPException(status_code=410, detail="Checkout is no longer awaiting payment")
    tok = _make_download_token("kpay_qr", cid, uid, ttl_sec=300)
    return {
        "url": f"{_build_public_origin(request)}/api/miniapp/download/{tok}",
        "file_name": f"ashop-kpay-{cid.lower()}.jpg",
    }


@router.post("/orders/{order_id}/receipt-download-url")
async def get_order_receipt_download_url(
    order_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, str]:
    uid = int(user["id"])
    uname = user["username"]
    async with aiosqlite.connect(DB_PATH) as db:
        kind, rec, _ = await _load_order_access(db, order_id, uid, uname)
        if kind != "ORDER":
            raise HTTPException(status_code=400, detail="PNG vouchers are available after checkout approval")
    tok = _make_download_token("receipt_png", rec["ref_id"], uid, ttl_sec=300)
    safe_fn = rec["ref_id"].lstrip("#")
    return {
        "url": f"{_build_public_origin(request)}/api/miniapp/download/{tok}",
        "file_name": f"ashop-{safe_fn}.png",
    }


@router.post("/orders/{order_id}/send-receipt-dm")
async def send_order_receipt_to_dm(
    order_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, bool]:
    uid = int(user["id"])
    uname = user["username"]
    if not rate_limiter.check(uid, "send_receipt_dm", limit=5, window_sec=120):
        raise HTTPException(status_code=429, detail="Receipt already sent — check your Telegram chat")
    async with aiosqlite.connect(DB_PATH) as db:
        kind, rec, _ = await _load_order_access(db, order_id, uid, uname)
        if kind != "ORDER":
            raise HTTPException(status_code=400, detail="Receipts are available after checkout approval")
        cut_row = await (
            await db.execute(
                "SELECT value FROM bot_config WHERE key = 'miniapp_legacy_cutoff_iso' LIMIT 1"
            )
        ).fetchone()
        dm_perms = _evaluate_order_permissions(
            kind="ORDER",
            ref_id=rec["ref_id"],
            status=rec["status"],
            created_at=rec.get("created_at"),
            completed_at=rec.get("completed_at"),
            checkout_id=rec.get("checkout_id"),
            has_review=False,
            legacy_cutoff_iso=str(cut_row[0] or "").strip() if cut_row else "",
        )
        if not dm_perms["can_send_dm_receipt"]:
            raise HTTPException(status_code=403, detail="DM receipt sending is closed for archived orders. Use Download Receipt instead.")
        shop_name = (await (await db.execute("SELECT value FROM bot_config WHERE key = 'shop_name'")).fetchone() or ("AShop",))[0]

    if not BOT_TOKEN:
        raise HTTPException(status_code=503, detail="Bot messaging unavailable")
    dm_uid = await resolve_telegram_dm_chat_id(uid)
    if not is_telegram_uid(dm_uid):
        raise HTTPException(status_code=400, detail="Link Telegram in Settings to receive images in DM.")
    ts_label = ""
    raw_ts = rec.get("completed_at") or rec.get("created_at") or ""
    if raw_ts:
        try:
            dt = datetime.datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
            ts_label = dt.strftime("%d %b %Y • %H:%M")
        except Exception:
            ts_label = ""
    img_buf = await generate_order_receipt_image(
        ref_id=rec["ref_id"],
        roblox_user=rec["roblox_username"] or "N/A",
        robux_amount=int(rec["robux_amount"] or 0),
        sale_price=int(rec["total_mmk"] or 0),
        status=rec["status"],
        method=rec["method"],
        censor=False,
        shop_name=shop_name or "AShop",
        giftcard_code=rec.get("giftcard_code_raw") or "",
        timestamp_str=ts_label,
        bf_title=rec.get("bf_title") or "",
        warranty_label=_WARRANTY_LABELS.get(rec.get("warranty_tier") or "none", "No Warranty"),
        item_label=rec.get("item_label") or "",
        promo_tag=rec.get("promo_tag") or "",
        bonus_robux=int(rec.get("bonus_robux") or 0),
    )
    img_buf.seek(0)
    safe_fn = rec["ref_id"].lstrip("#")
    resp = await _get_http_client().post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
        data={
            "chat_id": str(dm_uid),
            "caption": f"🧾 <b>Official AShop Receipt · <code>{html.escape(rec['ref_id'])}</code></b>",
            "parse_mode": "HTML",
        },
        files={"photo": (f"ashop-{safe_fn}.png", img_buf.getvalue(), "image/png")},
        timeout=15.0,
    )
    if resp.status_code != 200 or not (resp.json() or {}).get("ok"):
        raise HTTPException(status_code=502, detail="Could not send receipt to your Telegram chat")
    return {"ok": True}


# ==========================================
# ASHOP WALLET & TOP-UP ENDPOINTS
# ==========================================
async def _send_topup_ops_card(
    topup_ctx: dict[str, Any],
    scan_res: dict[str, Any],
) -> tuple[int | None, int | None, str]:
    if not BOT_TOKEN:
        return None, None, ""
    target_chat = await get_app_order_chat_id() or await get_ops_chat_id() or ADMIN_USER_ID
    if not target_chat:
        return None, None, ""
    try:
        tid = str(topup_ctx["topup_id"])
        amt = int(topup_ctx["amount_mmk"])
        uid = int(topup_ctx["tg_user_id"])
        tg_u = str(topup_ctx.get("tg_username") or "").strip().lstrip("@")
        tg_fn = str(topup_ctx.get("tg_full_name") or "").strip()
        u_disp = f"@{html.escape(tg_u)}" if tg_u else html.escape(tg_fn or str(uid))
        paid_to = str(topup_ctx.get("paid_to") or "FRIEND").upper()
        kpay_snap = str(topup_ctx.get("kpay_name") or paid_to)

        vst = str(scan_res.get("verify_status") or "UNREADABLE")
        det_amt = int(scan_res.get("resolved_amount_mmk") or 0)
        det_txn = scan_res.get("resolved_txn_id") or "Txn ?"
        warnings = list(scan_res.get("warnings") or [])
        if det_amt == 0 and "AMOUNT_NOT_DETECTED" not in warnings:
            warnings.append("AMOUNT_NOT_DETECTED")
        elif det_amt > 0 and det_amt != amt and "AMOUNT_MISMATCH" not in warnings:
            warnings.append("AMOUNT_MISMATCH")

        if det_amt > 0 and det_amt == amt and not warnings:
            verdict = f"✅ <b>Amount &amp; QR/OCR Match:</b> <code>{det_amt:,} / {amt:,} MMK</code>"
        elif det_amt > 0 and det_amt != amt:
            verdict = f"⚠️ <b>Amount Mismatch:</b> Detected <code>{det_amt:,} MMK</code> vs Top-Up <code>{amt:,} MMK</code>"
        elif det_amt > 0:
            verdict = f"⚠️ <b>Detected:</b> <code>{det_amt:,} / {amt:,} MMK</code> (Warnings present)"
        else:
            verdict = f"⚠️ <b>Manual Verification Needed:</b> Could not read amount (Requested <code>{amt:,} MMK</code>)"

        warn_line = f"\n🚨 <b>Flags:</b> <code>{html.escape(', '.join(warnings))}</code>" if warnings else ""
        card_text = (
            f"💳 <b>NEW WALLET TOP-UP REVIEW</b>\n"
            f"• <b>Ref:</b> <code>{html.escape(tid)}</code>\n"
            f"• <b>Buyer:</b> {u_disp} (<code>{uid}</code>)\n"
            f"• <b>Collector:</b> KPay — <b>{html.escape(kpay_snap)}</b> ({paid_to})\n"
            f"• <b>Requested Top-Up:</b> <code>{amt:,} MMK</code>\n"
            f"• <b>Slip:</b> <b>{html.escape(vst)}</b> | <code>{det_amt:,} Ks</code> | Txn <code>{html.escape(str(det_txn))}</code>\n"
            f"{verdict}{warn_line}"
        )
        kb_rows: list[list[dict[str, str]]] = [[
            {"text": "✅ Approve Top-Up", "callback_data": f"wt_approve:{tid}"},
            {"text": "❌ Reject", "callback_data": f"wt_reject:{tid}"},
        ]]
        if det_amt >= 100 and det_amt != amt:
            kb_rows.insert(1, [{
                "text": f"✅ Approve Detected (+{det_amt:,} Ks)",
                "callback_data": f"wt_approve_amt:{tid}:{det_amt}",
            }])
        if str(topup_ctx.get("qr_raw") or "").strip():
            kb_rows.append([{"text": "🔍 Clean QR", "callback_data": f"wt_clean_qr:{tid}"}])

        client = _get_http_client()
        fid = str(topup_ctx.get("receipt_file_id") or "").strip()
        if fid in ("staged", "uploaded"):
            fid = ""
        staged_p = str(topup_ctx.get("local_staging_path") or "").strip()
        uploaded_fid = ""
        if not fid and staged_p and os.path.isfile(staged_p):
            try:
                with open(staged_p, "rb") as f:
                    raw_b = f.read()
                rp = await client.post(
                    f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                    data={
                        "chat_id": str(target_chat),
                        "caption": f"🧾 Top-Up Slip for <code>{html.escape(tid)}</code>",
                        "parse_mode": "HTML",
                    },
                    files={"photo": ("topup.jpg", raw_b, "image/jpeg")},
                    timeout=20.0,
                )
                if rp.status_code == 200:
                    p_arr = ((rp.json() or {}).get("result") or {}).get("photo") or []
                    if p_arr:
                        uploaded_fid = str(p_arr[-1].get("file_id") or "")
            except Exception as exc_up:
                print(f"[TOPUP STAGE UPLOAD ERR] {exc_up}")
        elif fid:
            await client.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                json={
                    "chat_id": target_chat,
                    "photo": fid,
                    "caption": f"🧾 Top-Up Slip for <code>{html.escape(tid)}</code>",
                    "parse_mode": "HTML",
                },
                timeout=15.0,
            )
        r_msg = await client.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
            json={
                "chat_id": target_chat,
                "text": card_text,
                "parse_mode": "HTML",
                "reply_markup": {"inline_keyboard": kb_rows},
            },
            timeout=15.0,
        )
        if r_msg.status_code == 200 and (r_msg.json() or {}).get("ok"):
            mid = (r_msg.json().get("result") or {}).get("message_id")
            return (int(mid) if mid else None), int(target_chat), uploaded_fid
        return None, None, uploaded_fid
    except Exception as exc:
        print(f"[TOPUP OPS CARD ERR] {exc}")
    return None, None, ""


@router.get("/wallet")
async def get_wallet_summary(user: dict[str, Any] = Depends(get_current_tg_user)) -> dict[str, Any]:
    uid = int(user["id"])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await ensure_customer_row(db, uid, user["username"], user["full_name"])
        await _expire_user_checkouts(db, uid=uid)
        await db.commit()

        row = await (
            await db.execute(
                """
                SELECT COALESCE(wallet_balance_mmk, 0), COALESCE(wallet_lifetime_topup_mmk, 0),
                       COALESCE(wallet_lifetime_spent_mmk, 0)
                FROM customers WHERE tg_user_id = ?
                """,
                (uid,),
            )
        ).fetchone()
        bal = int(row[0] or 0) if row else 0
        topup_tot = int(row[1] or 0) if row else 0
        spent_tot = int(row[2] or 0) if row else 0

        cur_tx = await db.execute(
            """
            SELECT id, delta_mmk, balance_after, tx_type, ref_id, note, created_at
            FROM wallet_ledger
            WHERE tg_user_id = ?
            ORDER BY id DESC LIMIT 40
            """,
            (uid,),
        )
        txs = [
            {
                "id": int(r[0]),
                "delta_mmk": int(r[1]),
                "balance_after": int(r[2]),
                "tx_type": r[3],
                "ref_id": r[4] or "",
                "note": r[5] or "",
                "created_at": r[6],
            }
            for r in await cur_tx.fetchall()
        ]

        qr_cfg = dict(
            await (
                await db.execute("SELECT key, value FROM bot_config WHERE key IN ('friend_kpay_qr_file_id', 'my_kpay_qr_file_id')")
            ).fetchall()
        )
        top_row = await (
            await db.execute(
                """
                SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                       status, receipt_file_id, review_note, created_at, expires_at, updated_at
                FROM wallet_topups
                WHERE tg_user_id = ? AND status IN ('AWAITING_PAYMENT', 'PENDING_REVIEW')
                ORDER BY created_at DESC LIMIT 1
                """,
                (uid,),
            )
        ).fetchone()
        active_topup = _serialize_topup_public(top_row, qr_cfg) if top_row else None

    return {
        "balance_mmk": bal,
        "lifetime_topup_mmk": topup_tot,
        "lifetime_spent_mmk": spent_tot,
        "min_topup_mmk": _MIN_TOPUP_MMK,
        "max_topup_mmk": _MAX_TOPUP_MMK,
        "active_topup": active_topup,
        "transactions": txs,
    }


@router.post("/wallet/topups")
async def create_wallet_topup(
    body: CreateWalletTopupRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    require_verified_user(user)
    uid = int(user["id"])
    if not rate_limiter.check(uid, "create_topup", limit=8, window_sec=300):
        raise HTTPException(status_code=429, detail="Too many top-up requests — please wait a moment")
    amt = int(body.amount_mmk)
    if amt < _MIN_TOPUP_MMK or amt > _MAX_TOPUP_MMK:
        raise HTTPException(status_code=400, detail=f"Top-up must be between {_MIN_TOPUP_MMK:,} and {_MAX_TOPUP_MMK:,} MMK")

    req_id = re.sub(r"[^A-Za-z0-9_-]", "", (body.client_request_id or "").strip())[:64]
    now_dt = datetime.datetime.now(MMT_TZ)
    exp_dt = now_dt + datetime.timedelta(minutes=_CHECKOUT_TTL_MINUTES)
    now_iso = now_dt.isoformat()
    exp_iso = exp_dt.isoformat()
    topup_id = f"TOP-{now_dt.strftime('%Y%m%d')}-{random.randint(1000, 9999)}"

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
        if cfg.get("toggle_miniapp_enabled", "1") != "1" or cfg.get("toggle_maintenance", "0") == "1":
            raise HTTPException(status_code=503, detail="Store is temporarily paused for maintenance")
        if cfg.get("toggle_kpay_enabled", "1") != "1":
            raise HTTPException(
                status_code=400,
                detail="KBZPay top-ups are temporarily paused. Please message us on Telegram.",
            )
        paid_to = (cfg.get("default_payment_collector") or "FRIEND").strip().upper()
        if paid_to not in ("FRIEND", "ME"):
            paid_to = "FRIEND"
        kpay_name = cfg.get("friend_kpay_name" if paid_to == "FRIEND" else "my_kpay_name", "")
        kpay_phone = cfg.get("friend_kpay_phone" if paid_to == "FRIEND" else "my_kpay_phone", "")
        qr_cfg = {
            "friend_kpay_qr_file_id": cfg.get("friend_kpay_qr_file_id", ""),
            "my_kpay_qr_file_id": cfg.get("my_kpay_qr_file_id", ""),
        }

        await db.execute("BEGIN IMMEDIATE")
        try:
            await ensure_customer_row(db, uid, user["username"], user["full_name"])
            if req_id:
                ex = await (
                    await db.execute(
                        """
                        SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                               status, receipt_file_id, review_note, created_at, expires_at, updated_at
                        FROM wallet_topups WHERE tg_user_id = ? AND client_request_id = ? LIMIT 1
                        """,
                        (uid, req_id),
                    )
                ).fetchone()
                if ex:
                    await db.rollback()
                    return _serialize_topup_public(ex, qr_cfg)

            await _expire_user_checkouts(db, uid=uid)
            act = await (
                await db.execute(
                    "SELECT topup_id FROM wallet_topups WHERE tg_user_id = ? AND status = 'AWAITING_PAYMENT' LIMIT 1",
                    (uid,),
                )
            ).fetchone()
            if act:
                await db.rollback()
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": "You already have an unpaid top-up session. Complete or cancel it first.",
                        "active_topup_id": str(act[0]),
                    },
                )

            for attempt in range(5):
                try:
                    await db.execute(
                        """
                        INSERT INTO wallet_topups (
                            topup_id, tg_user_id, tg_username, tg_full_name, amount_mmk, paid_to,
                            kpay_name_snapshot, kpay_phone_snapshot, status, client_request_id,
                            created_at, expires_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'AWAITING_PAYMENT', ?, ?, ?, ?)
                        """,
                        (
                            topup_id, uid, user["username"], user["full_name"], amt, paid_to,
                            kpay_name, kpay_phone, req_id, now_iso, exp_iso, now_iso,
                        ),
                    )
                    break
                except sqlite3.IntegrityError as ie:
                    if "client_request_id" in str(ie).lower() and req_id:
                        await db.rollback()
                        raise HTTPException(status_code=409, detail="Duplicate top-up request ignored")
                    if attempt == 4:
                        raise HTTPException(status_code=500, detail="Could not allocate top-up reference")
                    topup_id = f"TOP-{now_dt.strftime('%Y%m%d')}-{random.randint(10000, 99999)}"
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

        row = await (
            await db.execute(
                """
                SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                       status, receipt_file_id, review_note, created_at, expires_at, updated_at
                FROM wallet_topups WHERE topup_id = ?
                """,
                (topup_id,),
            )
        ).fetchone()
        await log_app_event("topup_created", tg_user_id=uid, ref_id=topup_id, detail={"amount_mmk": amt})
        return _serialize_topup_public(row, qr_cfg)


@router.get("/wallet/topups/{topup_id}")
async def get_wallet_topup(
    topup_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await _expire_user_checkouts(db, uid=uid)
        await db.commit()
        qr_cfg = dict(
            await (
                await db.execute("SELECT key, value FROM bot_config WHERE key IN ('friend_kpay_qr_file_id', 'my_kpay_qr_file_id')")
            ).fetchall()
        )
        row = await (
            await db.execute(
                """
                SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                       status, receipt_file_id, review_note, created_at, expires_at, updated_at, tg_user_id
                FROM wallet_topups WHERE topup_id = ?
                """,
                (tid,),
            )
        ).fetchone()
        if not row or int(row[11]) != uid:
            raise HTTPException(status_code=404, detail="Top-up not found")
        return _serialize_topup_public(row[:11], qr_cfg)


@router.get("/wallet/topups/{topup_id}/kpay-qr")
async def get_topup_kpay_qr(
    topup_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> Response:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT tg_user_id, paid_to, status FROM wallet_topups WHERE topup_id = ?", (tid,))).fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Top-up not found")
        if row[2] != "AWAITING_PAYMENT":
            raise HTTPException(status_code=410, detail="QR code is no longer active")
        qr_key = "friend_kpay_qr_file_id" if str(row[1] or "FRIEND").upper() == "FRIEND" else "my_kpay_qr_file_id"
        qr_fid = (await (await db.execute("SELECT value FROM bot_config WHERE key = ?", (qr_key,))).fetchone() or ("",))[0]
    if not qr_fid:
        raise HTTPException(status_code=404, detail="KPay QR not configured")
    img_bytes = await _fetch_tg_file_bytes(qr_fid)
    if not img_bytes:
        raise HTTPException(status_code=502, detail="Unable to load KPay QR")
    return Response(content=img_bytes, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=120"})


@router.post("/wallet/topups/{topup_id}/qr-download-url")
async def get_topup_qr_download_url(
    topup_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, str]:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (await db.execute("SELECT tg_user_id, status FROM wallet_topups WHERE topup_id = ?", (tid,))).fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Top-up not found")
        if row[1] != "AWAITING_PAYMENT":
            raise HTTPException(status_code=410, detail="Top-up is no longer awaiting payment")
    tok = _make_download_token("kpay_qr", tid, uid, ttl_sec=300)
    return {
        "url": f"{_build_public_origin(request)}/api/miniapp/download/{tok}",
        "file_name": f"ashop-kpay-{tid.lower()}.jpg",
    }


@router.post("/wallet/topups/{topup_id}/send-qr-dm")
async def send_topup_qr_to_dm(
    topup_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, bool]:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    if not rate_limiter.check(uid, "send_qr_dm", limit=3, window_sec=60):
        raise HTTPException(status_code=429, detail="QR already sent — check your bot DM chat")
    async with aiosqlite.connect(DB_PATH) as db:
        row = await (
            await db.execute(
                "SELECT tg_user_id, paid_to, status, amount_mmk, kpay_name_snapshot, kpay_phone_snapshot FROM wallet_topups WHERE topup_id = ?",
                (tid,),
            )
        ).fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Top-up not found")
        if row[2] != "AWAITING_PAYMENT":
            raise HTTPException(status_code=410, detail="Top-up is no longer awaiting payment")
        qr_key = "friend_kpay_qr_file_id" if str(row[1] or "FRIEND").upper() == "FRIEND" else "my_kpay_qr_file_id"
        qr_fid = (await (await db.execute("SELECT value FROM bot_config WHERE key = ?", (qr_key,))).fetchone() or ("",))[0]
    if not qr_fid or not BOT_TOKEN:
        raise HTTPException(status_code=404, detail="KPay QR not configured")
    dm_uid = await resolve_telegram_dm_chat_id(uid)
    if not is_telegram_uid(dm_uid):
        raise HTTPException(status_code=400, detail="Link Telegram in Settings to receive images in DM.")
    k_name = (row[4] or "").strip() or "AShop"
    k_phone = (row[5] or "").strip()
    phone_line = f"\n• <b>Phone:</b> <code>{html.escape(k_phone)}</code>" if k_phone else ""
    caption = (
        f"💳 <b>AShop Wallet Top-Up QR · {html.escape(tid)}</b>\n"
        f"• <b>Amount:</b> <code>{int(row[3]):,} MMK</code>\n"
        f"• <b>Name:</b> <b>{html.escape(k_name)}</b>{phone_line}\n\n"
        f"Save this QR, pay in KBZPay, then upload your slip back in the store."
    )
    resp = await _get_http_client().post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
        json={"chat_id": dm_uid, "photo": qr_fid, "caption": caption, "parse_mode": "HTML"},
        timeout=10.0,
    )
    if resp.status_code != 200 or not (resp.json() or {}).get("ok"):
        raise HTTPException(status_code=502, detail="Could not deliver QR to your Telegram chat")
    return {"ok": True}


@router.post("/wallet/topups/{topup_id}/receipt")
async def upload_wallet_topup_receipt(
    topup_id: str,
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    raw_bytes = await file.read(_MAX_RECEIPT_BYTES + 1)
    return await _process_topup_receipt_bytes(topup_id, raw_bytes, user)


@router.post("/wallet/topups/{topup_id}/receipt-chunked")
async def upload_wallet_topup_receipt_chunked(
    topup_id: str,
    body: ChunkUploadFinalizeRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    raw_bytes = _consume_chunked_upload(int(user["id"]), body.upload_id)
    return await _process_topup_receipt_bytes(topup_id, raw_bytes, user)


async def _scan_topup_receipt_bg(
    tid: str,
    clean_jpeg: bytes,
    raw_bytes: bytes,
    paid_to_expected: str,
    expected_amt: int,
    now_dt: datetime.datetime,
) -> None:
    """Runs OCR + QR + duplicate-txn check asynchronously for Wallet Top-Up slips."""
    try:
        scan_res = await verify_kpay_receipt_cross_check_async(
            clean_jpeg,
            reference_dt=now_dt,
            raw_metadata_bytes=raw_bytes,
            expected_amount_mmk=expected_amt,
        )
        warnings = list(scan_res.get("warnings") or [])
        if not _is_confident_kpay_receipt(scan_res) and "NOT_A_KPAY_RECEIPT" not in warnings:
            warnings.append("NOT_A_KPAY_RECEIPT")
        resolved_txn = scan_res.get("resolved_txn_id")
        if resolved_txn:
            is_dup_txn, txn_ref, _ = await check_duplicate_txn_id(resolved_txn)
            if is_dup_txn and str(txn_ref or "").upper() != tid and "DUPLICATE_TXN_ID" not in warnings:
                warnings.append("DUPLICATE_TXN_ID")
        det_collector = (scan_res.get("detected_collector") or "").upper()
        if det_collector in ("ME", "FRIEND") and det_collector != paid_to_expected:
            if "WRONG_KPAY_ACCOUNT" not in warnings:
                warnings.append("WRONG_KPAY_ACCOUNT")
        wt_sender_key = extract_kpay_sender_key(scan_res.get("raw_text") or "", scan_res.get("qr_raw") or "")
        ver_payload = {
            "verify_status": scan_res["verify_status"],
            "resolved_amount_mmk": scan_res["resolved_amount_mmk"],
            "resolved_txn_id": resolved_txn,
            "warnings": warnings,
        }
        async with open_db() as db:
            await db.execute("BEGIN IMMEDIATE")
            await db.execute(
                """
                UPDATE wallet_topups
                SET resolved_txn_id = ?, qr_raw = ?, verification_json = ?, sender_key = ?, updated_at = ?
                WHERE topup_id = ?
                """,
                (resolved_txn or "", scan_res["qr_raw"] or "", json.dumps(ver_payload), wt_sender_key, now_mmt_iso(), tid),
            )
            await db.commit()
    except Exception as exc_tbg:
        print(f"[BG TOPUP SCAN ERR] {tid}: {exc_tbg}")


async def _finalize_and_dispatch_topup_review(tid: str) -> None:
    try:
        t_task = _pending_ocr_tasks.get(f"top:{tid}")
        if t_task and not t_task.done():
            await asyncio.wait_for(asyncio.gather(t_task, return_exceptions=True), timeout=25.0)
        async with open_db() as db:
            row = await (
                await db.execute(
                    """
                    SELECT tg_user_id, tg_username, tg_full_name, amount_mmk, paid_to,
                           kpay_name_snapshot, status, receipt_file_id, receipt_sha256,
                           qr_raw, verification_json, expires_at, COALESCE(local_staging_path, '')
                    FROM wallet_topups WHERE topup_id = ?
                    """,
                    (tid,),
                )
            ).fetchone()
            if not row:
                return
            ops_ctx = {
                "topup_id": tid,
                "tg_user_id": int(row[0] or 0),
                "tg_username": row[1] or "",
                "tg_full_name": row[2] or "",
                "amount_mmk": int(row[3] or 0),
                "paid_to": row[4] or "FRIEND",
                "kpay_name": row[5] or "",
                "receipt_file_id": row[7] if row[7] and row[7] not in ("uploaded", "staged") else "",
                "local_staging_path": row[12] or "",
                "qr_raw": row[9] or "",
            }
            scan_res = json.loads(row[10] or "{}")
            mid, cid_ops, uploaded_fid = await _send_topup_ops_card(ops_ctx, scan_res)
            if uploaded_fid:
                await db.execute(
                    "UPDATE wallet_topups SET receipt_file_id = ?, local_staging_path = '' WHERE topup_id = ?",
                    (uploaded_fid, tid),
                )
                if row[12]:
                    remove_staged_file(str(row[12]))
            if mid and cid_ops:
                await db.execute(
                    "UPDATE wallet_topups SET ops_message_id = ?, ops_chat_id = ? WHERE topup_id = ?",
                    (mid, cid_ops, tid),
                )
            if uploaded_fid or (mid and cid_ops):
                await db.commit()
    except Exception as exc_td:
        print(f"[BG TOPUP SUBMIT DISPATCH ERR] {tid}: {exc_td}")


async def _process_topup_receipt_bytes(
    topup_id: str,
    raw_bytes: bytes,
    user: dict[str, Any],
) -> dict[str, Any]:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    if not rate_limiter.check(uid, "upload_receipt", limit=8, window_sec=600):
        raise HTTPException(status_code=429, detail="Upload limit reached — please wait a few minutes")

    now_dt = datetime.datetime.now(MMT_TZ)
    now_iso = now_dt.isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await _expire_user_checkouts(db, uid=uid)
        await db.commit()
        row = await (
            await db.execute("SELECT tg_user_id, status, amount_mmk, paid_to FROM wallet_topups WHERE topup_id = ?", (tid,))
        ).fetchone()
        if not row or int(row[0]) != uid:
            raise HTTPException(status_code=404, detail="Top-up not found")
        if row[1] == "EXPIRED":
            raise HTTPException(status_code=410, detail="Top-up expired — please start a new top-up")
        if row[1] != "AWAITING_PAYMENT":
            raise HTTPException(status_code=409, detail=f"Cannot upload slip while top-up is {row[1]}")

    expected_amt = int(row[2] or 0)
    paid_to_expected = str(row[3] or "FRIEND").upper()
    # Fast synchronous path: clean JPEG + SHA-256 exact duplicate check
    clean_jpeg = await asyncio.to_thread(_validate_and_clean_receipt_image, raw_bytes)
    sha_hex = hashlib.sha256(clean_jpeg).hexdigest()
    is_dup_hash, hash_ref = await check_duplicate_receipt_hash(sha_hex)
    if is_dup_hash and str(hash_ref or "").upper() != tid:
        raise HTTPException(status_code=409, detail="This payment receipt screenshot has already been used.")

    staged_topup_path = await asyncio.to_thread(save_staged_receipt_jpeg, tid, sha_hex, clean_jpeg)
    ver_payload = {"verify_status": "PENDING_SCAN", "resolved_amount_mmk": None, "resolved_txn_id": None, "warnings": []}

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            dup_ma = await (
                await db.execute(
                    """
                    SELECT 1 FROM miniapp_receipts r
                    LEFT JOIN miniapp_checkouts c ON c.checkout_id = r.checkout_id
                    WHERE r.image_sha256 = ? AND COALESCE(r.is_active, 1) = 1
                      AND COALESCE(c.status, '') NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED')
                    LIMIT 1
                    """,
                    (sha_hex,),
                )
            ).fetchone()
            if dup_ma:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This payment receipt screenshot has already been used.")

            dup_wt = await (
                await db.execute(
                    "SELECT 1 FROM wallet_topups WHERE receipt_sha256 = ? AND topup_id != ? AND COALESCE(is_receipt_active, 1) = 1 AND status NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED') LIMIT 1",
                    (sha_hex, tid),
                )
            ).fetchone()
            if dup_wt:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This payment receipt screenshot has already been used.")

            upd = await db.execute(
                """
                UPDATE wallet_topups
                SET receipt_file_id = 'staged', local_staging_path = ?, receipt_sha256 = ?, resolved_txn_id = '',
                    qr_raw = '', verification_json = ?, is_receipt_active = 1, sender_key = '', updated_at = ?
                WHERE topup_id = ? AND tg_user_id = ? AND status = 'AWAITING_PAYMENT'
                """,
                (staged_topup_path, sha_hex, json.dumps(ver_payload), now_iso, tid, uid),
            )
            if upd.rowcount != 1:
                await db.rollback()
                remove_staged_file(staged_topup_path)
                raise HTTPException(status_code=409, detail="Top-up is no longer accepting receipts")
            await db.commit()
        except HTTPException:
            remove_staged_file(staged_topup_path)
            raise
        except Exception:
            await db.rollback()
            remove_staged_file(staged_topup_path)
            raise

        qr_cfg = dict(
            await (
                await db.execute("SELECT key, value FROM bot_config WHERE key IN ('friend_kpay_qr_file_id', 'my_kpay_qr_file_id')")
            ).fetchall()
        )
        fresh = await (
            await db.execute(
                """
                SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                       status, receipt_file_id, review_note, created_at, expires_at, updated_at
                FROM wallet_topups WHERE topup_id = ?
                """,
                (tid,),
            )
        ).fetchone()
        resp_top = _serialize_topup_public(fresh, qr_cfg)

    _track_bg_task(
        f"top:{tid}",
        _scan_topup_receipt_bg(tid, clean_jpeg, raw_bytes, paid_to_expected, expected_amt, now_dt),
    )
    return resp_top


@router.post("/wallet/topups/{topup_id}/submit")
async def submit_wallet_topup(
    topup_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            row = await (
                await db.execute(
                    """
                    SELECT tg_user_id, tg_username, tg_full_name, amount_mmk, paid_to,
                           kpay_name_snapshot, status, receipt_file_id, receipt_sha256,
                           qr_raw, verification_json, expires_at, COALESCE(local_staging_path, '')
                    FROM wallet_topups WHERE topup_id = ?
                    """,
                    (tid,),
                )
            ).fetchone()
            if not row or int(row[0]) != uid:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Top-up not found")
            if row[6] != "AWAITING_PAYMENT":
                await db.rollback()
                raise HTTPException(status_code=409, detail=f"Top-up is already {row[6]}")
            if str(row[11] or "") and str(row[11]) < now_iso:
                await db.execute(
                    "UPDATE wallet_topups SET status = 'EXPIRED', updated_at = ? WHERE topup_id = ? AND status = 'AWAITING_PAYMENT'",
                    (now_iso, tid),
                )
                await db.commit()
                raise HTTPException(status_code=410, detail="Top-up expired — please start a new top-up")
            if not (row[8] or "").strip():
                await db.rollback()
                raise HTTPException(status_code=400, detail="Upload your KBZPay receipt before submitting")

            upd = await db.execute(
                "UPDATE wallet_topups SET status = 'PENDING_REVIEW', updated_at = ? WHERE topup_id = ? AND status = 'AWAITING_PAYMENT'",
                (now_iso, tid),
            )
            if upd.rowcount != 1:
                await db.rollback()
                raise HTTPException(status_code=409, detail="Top-up was already submitted")
            req_top_amt = int(row[3] or 0)
            await add_user_notification(
                uid, "TOPUP_RECEIVED", tid,
                f"Top-Up Received ({tid})",
                f"Wallet ငွေဖြည့်တောင်းဆိုမှု လက်ခံရရှိပါသည် ({tid})",
                f"Receipt received for {req_top_amt:,} MMK. We are verifying it now.",
                f"{req_top_amt:,} MMK အတွက် ပြေစာလက်ခံရရှိပြီး စစ်ဆေးနေပါသည်။",
                deep_link_type="wallet", deep_link_id=tid, db=db,
            )
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

        qr_cfg = dict(
            await (
                await db.execute("SELECT key, value FROM bot_config WHERE key IN ('friend_kpay_qr_file_id', 'my_kpay_qr_file_id')")
            ).fetchall()
        )
        fresh = await (
            await db.execute(
                """
                SELECT topup_id, amount_mmk, paid_to, kpay_name_snapshot, kpay_phone_snapshot,
                       status, receipt_file_id, review_note, created_at, expires_at, updated_at
                FROM wallet_topups WHERE topup_id = ?
                """,
                (tid,),
            )
        ).fetchone()
        resp_sub = _serialize_topup_public(fresh, qr_cfg)

    _track_bg_task(f"tsub:{tid}", _finalize_and_dispatch_topup_review(tid))
    async def _send_topup_received_dm() -> None:
        try:
            bot_obj = get_telegram_bot()
            if bot_obj is None or not BOT_TOKEN:
                return
            dm_uid = await resolve_telegram_dm_chat_id(uid)
            if not is_telegram_uid(dm_uid):
                return
            c_lang = await get_customer_lang(uid)
            async with open_db() as db_m:
                ma_row = await (await db_m.execute("SELECT value FROM bot_config WHERE key = 'miniapp_url' LIMIT 1")).fetchone()
            ma_url = str(ma_row[0] or "").strip() if ma_row else ""
            await bot_obj.send_message(
                chat_id=dm_uid,
                text=msg_topup_received(c_lang, tid, int(resp_sub.get("amount_mmk") or 0)),
                parse_mode="HTML",
                reply_markup=kb_view_order(ma_url, c_lang, path="/wallet", label_override=("📱 Wallet ကြည့်ရန်" if c_lang == "mm" else "📱 View Wallet")),
            )
        except Exception as exc_dm_t:
            print(f"[TOPUP RECEIVED DM ERR] {tid}: {exc_dm_t}")
    _track_bg_task(f"toprcv:{tid}", _send_topup_received_dm())
    return resp_sub


@router.post("/wallet/topups/{topup_id}/cancel")
async def cancel_wallet_topup(
    topup_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    if not _TOPUP_ID_RE.match(topup_id.strip()):
        raise HTTPException(status_code=400, detail="Invalid top-up ID")
    uid = int(user["id"])
    tid = topup_id.strip().upper()
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute("SELECT tg_user_id, status, COALESCE(local_staging_path, '') FROM wallet_topups WHERE topup_id = ?", (tid,))).fetchone()
        if not row or int(row[0]) != uid:
            await db.rollback()
            raise HTTPException(status_code=404, detail="Top-up not found")
        if row[1] != "AWAITING_PAYMENT":
            await db.rollback()
            raise HTTPException(status_code=409, detail="Only unpaid top-ups can be cancelled")
        await db.execute(
            "UPDATE wallet_topups SET status = 'CANCELLED', is_receipt_active = 0, local_staging_path = '', updated_at = ? WHERE topup_id = ? AND status = 'AWAITING_PAYMENT'",
            (now_iso, tid),
        )
        await db.commit()
    if row[2]:
        remove_staged_file(str(row[2]))
    return {"ok": True, "topup_id": tid, "status": "CANCELLED"}


# ==========================================
# PROFILE SETTINGS & SAVED ROBLOX ACCOUNTS
# ==========================================
@router.get("/profile/stats")
async def get_my_purchase_stats(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    uname = (user["username"] or "").strip().lstrip("@")
    async with aiosqlite.connect(DB_PATH) as db:
        cur_c = await db.execute(
            "SELECT COALESCE(wallet_balance_mmk, 0), COALESCE(first_order_at, '') FROM customers WHERE tg_user_id = ?",
            (uid,),
        )
        c_row = await cur_c.fetchone()
        wallet_bal = int(c_row[0] or 0) if c_row else 0

        avatar_map: dict[str, str] = {}
        cur_av = await db.execute(
            "SELECT LOWER(roblox_username), COALESCE(avatar_url, '') FROM miniapp_saved_roblox WHERE tg_user_id = ?",
            (uid,),
        )
        for au, aurl in await cur_av.fetchall():
            if au and aurl:
                avatar_map[au] = aurl

        cur_o = await db.execute(
            """
            SELECT UPPER(COALESCE(method, 'GROUP')), roblox_user, robux_amount, sale_price
            FROM orders
            WHERE status = 'COMPLETED'
              AND (customer_chat_id = ? OR (COALESCE(customer_chat_id, 0) = 0 AND ? != '' AND LOWER(REPLACE(customer, '@', '')) = LOWER(?)))
            ORDER BY start_time DESC
            """,
            (uid, uname, uname),
        )
        o_rows = await cur_o.fetchall()

    total_orders = 0
    total_robux = 0
    total_spent_mmk = 0
    by_method_map: dict[str, dict[str, Any]] = {}
    by_roblox_map: dict[str, dict[str, Any]] = {}

    for m_raw, r_user, rbx, sale in o_rows:
        m = str(m_raw or "GROUP").upper().strip()
        rbx_i = int(rbx or 0)
        sale_i = int(sale or 0)
        is_rbx_method = m not in ("GIFTCARD", "BLOXFRUIT", "BF_GAMEPASS")

        total_orders += 1
        total_spent_mmk += sale_i
        if is_rbx_method:
            total_robux += rbx_i

        mb = by_method_map.setdefault(m, {"method": m, "orders": 0, "robux": 0, "spent_mmk": 0})
        mb["orders"] += 1
        if is_rbx_method:
            mb["robux"] += rbx_i
        mb["spent_mmk"] += sale_i

        if m in ("GIFTCARD", "BLOXFRUIT"):
            continue
        raw_ru = str(r_user or "").strip()
        if not raw_ru or raw_ru.upper() in ("N/A", "GIFT_CARD"):
            continue

        parts: list[tuple[str, int]] = []
        if ":" in raw_ru and "," in raw_ru:
            for seg in raw_ru.split(","):
                seg = seg.strip()
                if ":" in seg:
                    u_s, a_s = seg.split(":", 1)
                    u_c = u_s.strip().lstrip("@")
                    try:
                        a_i = int(a_s.strip().replace(",", ""))
                    except ValueError:
                        a_i = 0
                    if u_c and u_c.upper() not in ("N/A", "GIFT_CARD"):
                        parts.append((u_c, a_i))
        elif ":" in raw_ru and re.match(r"^[A-Za-z0-9_@]{3,21}:\s*[\d,]+$", raw_ru):
            u_s, a_s = raw_ru.split(":", 1)
            u_c = u_s.strip().lstrip("@")
            try:
                a_i = int(a_s.strip().replace(",", ""))
            except ValueError:
                a_i = rbx_i
            parts.append((u_c, a_i))
        else:
            parts.append((raw_ru.lstrip("@"), rbx_i))

        tot_part_rbx = sum(max(0, a) for _, a in parts) or 1
        for u_c, a_i in parts:
            key = u_c.lower()
            entry = by_roblox_map.get(key)
            if entry is None:
                entry = {
                    "roblox_username": u_c,
                    "avatar_url": avatar_map.get(key, ""),
                    "orders": 0,
                    "robux": 0,
                    "spent_mmk": 0,
                    "methods": [],
                }
                by_roblox_map[key] = entry
            entry["orders"] += 1
            if is_rbx_method:
                entry["robux"] += max(0, a_i)
            entry["spent_mmk"] += sale_i if len(parts) == 1 else int(round(sale_i * (max(0, a_i) / tot_part_rbx)))
            if m not in entry["methods"]:
                entry["methods"].append(m)

    method_order = ["PLUS", "GROUP", "GIFTCARD", "BF_GAMEPASS", "BLOXFRUIT"]
    by_method = sorted(
        by_method_map.values(),
        key=lambda x: (method_order.index(x["method"]) if x["method"] in method_order else 99, -x["spent_mmk"]),
    )
    by_roblox_user = sorted(
        by_roblox_map.values(),
        key=lambda x: (x["spent_mmk"], x["robux"]),
        reverse=True,
    )

    return {
        "total_orders": total_orders,
        "total_robux": total_robux,
        "total_spent_mmk": total_spent_mmk,
        "wallet_balance_mmk": wallet_bal,
        "by_method": by_method,
        "by_roblox_user": by_roblox_user[:30],
    }


@router.patch("/profile")
@router.post("/profile")
async def update_miniapp_profile(
    body: ProfileUpdateRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute("BEGIN IMMEDIATE")
        await ensure_customer_row(db, uid, user["username"], user["full_name"])
        if body.custom_display_name is not None:
            clean_dn = re.sub(r"[\x00-\x1f<>]", "", body.custom_display_name).strip()[:40]
            await db.execute("UPDATE customers SET custom_display_name = ? WHERE tg_user_id = ?", (clean_dn, uid))
        if body.hide_from_leaderboard is not None:
            await db.execute(
                "UPDATE customers SET hide_from_leaderboard = ? WHERE tg_user_id = ?",
                (1 if body.hide_from_leaderboard else 0, uid),
            )
        if body.lang is not None:
            raw_l = body.lang.strip().lower()
            if raw_l in ("en", "mm", "my"):
                norm_l = "mm" if raw_l in ("mm", "my") else "en"
                await db.execute("INSERT OR REPLACE INTO user_settings (user_id, lang) VALUES (?, ?)", (uid, norm_l))
                linked_tg = int(user.get("linked_tg_id") or 0)
                if is_telegram_uid(linked_tg) and linked_tg != uid:
                    await db.execute("INSERT OR REPLACE INTO user_settings (user_id, lang) VALUES (?, ?)", (linked_tg, norm_l))
        new_heard_to_notify = ""
        if body.heard_about is not None:
            clean_h = re.sub(r"[\x00-\x1f<>]", "", body.heard_about).strip()[:80]
            if clean_h:
                ex_h = await (await db.execute("SELECT COALESCE(heard_about, '') FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
                if not ex_h or not str(ex_h[0] or "").strip():
                    await db.execute("UPDATE customers SET heard_about = ? WHERE tg_user_id = ?", (clean_h, uid))
                    linked_tg = int(user.get("linked_tg_id") or 0)
                    if is_telegram_uid(linked_tg) and linked_tg != uid:
                        await db.execute(
                            "UPDATE customers SET heard_about = ? WHERE tg_user_id = ? AND COALESCE(heard_about, '') = ''",
                            (clean_h, linked_tg),
                        )
                    new_heard_to_notify = clean_h
        await db.commit()
        if new_heard_to_notify:
            asyncio.create_task(notify_heard_about(uid, user["full_name"], user.get("username") or "", new_heard_to_notify))
        _leaderboard_cache.clear()
        r = await (
            await db.execute(
                "SELECT COALESCE(custom_display_name, ''), COALESCE(hide_from_leaderboard, 0), COALESCE(heard_about, '') FROM customers WHERE tg_user_id = ?",
                (uid,),
            )
        ).fetchone()
        l_r = await (await db.execute("SELECT lang FROM user_settings WHERE user_id = ?", (uid,))).fetchone()
    return {
        "ok": True,
        "custom_display_name": str(r[0] or "") if r else "",
        "hide_from_leaderboard": bool(int(r[1] or 0)) if r else False,
        "heard_about": str(r[2] or "") if r else "",
        "saved_lang": str(l_r[0] or "") if l_r else "",
    }


@router.post("/profile/avatar")
async def upload_profile_avatar(
    file: UploadFile = File(...),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not rate_limiter.check(uid, "avatar_upload", limit=6, window_sec=300):
        raise HTTPException(status_code=429, detail="Too many avatar updates — please wait a few minutes.")
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="Empty image file.")
    if len(raw) > _MAX_AVATAR_BYTES:
        raise HTTPException(status_code=413, detail="Image too large (max 2.5 MB).")
    try:
        webp_bytes = await asyncio.to_thread(_process_avatar_bytes_sync, raw)
    except Exception:
        raise HTTPException(status_code=400, detail="Please upload a valid PNG, JPG, or WebP image.")

    av_dir = _get_avatar_dir()
    new_fname = f"av_{uid}_{int(time.time())}.webp"
    new_path = os.path.join(av_dir, new_fname)
    with open(new_path, "wb") as fh:
        fh.write(webp_bytes)

    old_fname = ""
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_customer_row(db, uid, user["username"], user["full_name"])
        old_r = await (await db.execute("SELECT COALESCE(custom_avatar_path, '') FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
        old_fname = str(old_r[0] or "").strip() if old_r else ""
        await db.execute("UPDATE customers SET custom_avatar_path = ? WHERE tg_user_id = ?", (new_fname, uid))
        await db.commit()

    if old_fname and old_fname != new_fname and _AVATAR_FILE_RE.match(old_fname):
        try:
            old_p = os.path.join(av_dir, old_fname)
            if os.path.isfile(old_p):
                os.remove(old_p)
        except Exception:
            pass

    _leaderboard_cache.clear()
    return {"ok": True, "photo_url": _avatar_public_url(new_fname)}


@router.delete("/profile/avatar")
@router.post("/profile/avatar/remove")
async def remove_profile_avatar(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    old_fname = ""
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        old_r = await (await db.execute("SELECT COALESCE(custom_avatar_path, '') FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
        old_fname = str(old_r[0] or "").strip() if old_r else ""
        await db.execute("UPDATE customers SET custom_avatar_path = '' WHERE tg_user_id = ?", (uid,))
        await db.commit()
    if old_fname and _AVATAR_FILE_RE.match(old_fname):
        try:
            old_p = os.path.join(_get_avatar_dir(), old_fname)
            if os.path.isfile(old_p):
                os.remove(old_p)
        except Exception:
            pass
    _leaderboard_cache.clear()
    return {"ok": True}


@router.get("/avatars/{filename}")
async def serve_profile_avatar(filename: str) -> Response:
    if not _AVATAR_FILE_RE.match(filename):
        raise HTTPException(status_code=404, detail="Not found")
    p = os.path.join(_get_avatar_dir(), filename)
    if not os.path.isfile(p):
        raise HTTPException(status_code=404, detail="Not found")
    with open(p, "rb") as fh:
        data = fh.read()
    return Response(
        content=data,
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.delete("/profile/saved-roblox/{username}")
@router.post("/profile/saved-roblox/{username}/remove")
async def remove_saved_roblox_account(
    username: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, bool]:
    uid = int(user["id"])
    clean = username.strip().lstrip("@")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM miniapp_saved_roblox WHERE tg_user_id = ? AND LOWER(roblox_username) = LOWER(?)",
            (uid, clean),
        )
        await db.commit()
    return {"ok": True}


# ==========================================
# TOOLS (PLUS LIMIT & GROUP REQUIREMENTS) + LEADERBOARD
# ==========================================
def _parse_iso_mmt(raw: str | None) -> datetime.datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=MMT_TZ)
        return dt.astimezone(MMT_TZ)
    except Exception:
        return None


@router.get("/tools/plus-limit")
async def check_roblox_plus_limit(
    username: str = Query(..., min_length=3, max_length=24),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not rate_limiter.check(uid, "plus_limit", limit=25, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many checks — please wait a few seconds")

    clean = username.strip().lstrip("@")
    if not _RBLX_NAME_RE.match(clean):
        raise HTTPException(status_code=400, detail="Enter a valid Roblox username (3-20 chars)")

    rblx = await _lookup_roblox_user_live(clean)
    if rblx and rblx.get("not_found"):
        raise HTTPException(status_code=404, detail=f"Roblox account '{clean}' was not found")
    if not rblx or not rblx.get("id"):
        raise HTTPException(status_code=503, detail="Roblox lookup unavailable — try again shortly")

    target_lower = rblx["username"].lower()
    now_dt = datetime.datetime.now(MMT_TZ)
    cutoff_24h = now_dt - datetime.timedelta(hours=24)
    cutoff_30d = now_dt - datetime.timedelta(days=30)

    daily_used = 0
    monthly_used = 0
    daily_times: list[datetime.datetime] = []
    monthly_times: list[datetime.datetime] = []
    recent_orders: list[dict[str, Any]] = []

    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            """
            SELECT ref_id, roblox_user, robux_amount, COALESCE(delivered_robux, 0),
                   status, start_time, end_time, COALESCE(customer_chat_id, 0)
            FROM orders
            WHERE UPPER(COALESCE(method, 'PLUS')) = 'PLUS'
              AND UPPER(status) IN ('COMPLETED', 'PARTIAL')
              AND LOWER(roblox_user) LIKE ?
            ORDER BY start_time DESC LIMIT 200
            """,
            (f"%{target_lower}%",),
        )
        rows = await cur.fetchall()

    for ref_id, raw_rblx, raw_amt, deliv_amt, st, st_time, en_time, owner_chat_id in rows:
        amt_for_user = 0
        r_str = str(raw_rblx or "").strip()
        if ":" in r_str:
            parts = [p.strip() for p in r_str.split(",") if p.strip()]
            total_declared = 0
            matched_declared = 0
            for p in parts:
                if ":" in p:
                    u_p, a_p = p.split(":", 1)
                    u_clean = u_p.strip().lstrip("@").lower()
                    a_digits = re.sub(r"[^\d]", "", a_p)
                    a_val = int(a_digits) if a_digits else 0
                    total_declared += a_val
                    if u_clean == target_lower:
                        matched_declared += a_val
            if matched_declared <= 0:
                continue
            if str(st).upper() == "PARTIAL" and 0 < int(deliv_amt or 0) < (total_declared or int(raw_amt or 0)):
                denom = total_declared or int(raw_amt or 1)
                amt_for_user = int(round(int(deliv_amt) * (matched_declared / denom)))
            else:
                amt_for_user = matched_declared
        else:
            if r_str.lstrip("@").lower() != target_lower:
                continue
            if str(st).upper() == "PARTIAL" and int(deliv_amt or 0) > 0:
                amt_for_user = int(deliv_amt)
            else:
                amt_for_user = int(raw_amt or 0)

        if amt_for_user <= 0:
            continue
        ts = _parse_iso_mmt(st_time) or _parse_iso_mmt(en_time)
        if ts is None or ts < cutoff_30d:
            continue

        monthly_used += amt_for_user
        monthly_times.append(ts)
        if ts >= cutoff_24h:
            daily_used += amt_for_user
            daily_times.append(ts)
        if len(recent_orders) < 10 and int(owner_chat_id or 0) == uid:
            recent_orders.append({
                "ref_id": ref_id,
                "robux_amount": amt_for_user,
                "status": str(st).upper(),
                "at": ts.isoformat(),
            })

    daily_limit = 500
    monthly_limit = 1000
    next_daily_reset = (min(daily_times) + datetime.timedelta(hours=24)).isoformat() if daily_times else None
    next_monthly_reset = (min(monthly_times) + datetime.timedelta(days=30)).isoformat() if monthly_times else None

    return {
        "username": rblx["username"],
        "display_name": rblx["display_name"],
        "user_id": rblx["id"],
        "avatar_url": rblx["avatar_url"],
        "daily_used_robux": daily_used,
        "daily_limit_robux": daily_limit,
        "daily_remaining_robux": max(0, daily_limit - daily_used),
        "next_daily_reset_at": next_daily_reset,
        "monthly_used_robux": monthly_used,
        "monthly_limit_robux": monthly_limit,
        "monthly_remaining_robux": max(0, monthly_limit - monthly_used),
        "next_monthly_reset_at": next_monthly_reset,
        "recent_orders": recent_orders,
    }


@router.get("/tools/roblox-groups")
async def list_roblox_groups(
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    gids = await get_roblox_group_ids()
    if not gids:
        return {"groups": []}

    now_m = time.monotonic()
    missing_gids: list[int] = []
    cached_results: dict[int, dict[str, Any]] = {}
    with _rblx_group_lock:
        for gid in gids:
            hit = _rblx_group_cache.get(gid)
            if hit and (now_m - hit[1]) < 1800.0:
                cached_results[gid] = hit[0]
            else:
                missing_gids.append(gid)

    if missing_gids:
        ids_q = ",".join(str(x) for x in missing_gids)
        name_map: dict[int, str] = {}
        icon_map: dict[int, str] = {}

        async def _fetch_names_batch() -> None:
            try:
                st_v2, body_v2 = await roblox_http_request(
                    "GET",
                    f"https://groups.roblox.com/v2/groups?groupIds={ids_q}",
                    timeout=8.0,
                )
                if st_v2 == 200 and body_v2:
                    for it in ((json.loads(body_v2) or {}).get("data") or []):
                        gid_v = int(it.get("id") or 0)
                        if gid_v and it.get("name"):
                            name_map[gid_v] = str(it["name"])
            except Exception:
                pass

        async def _fetch_icons_batch() -> None:
            try:
                st_ic, body_ic = await roblox_http_request(
                    "GET",
                    f"https://thumbnails.roblox.com/v1/groups/icons?groupIds={ids_q}&size=150x150&format=Png&isCircular=false",
                    timeout=8.0,
                )
                if st_ic == 200 and body_ic:
                    for it in ((json.loads(body_ic) or {}).get("data") or []):
                        tid = int(it.get("targetId") or 0)
                        if tid and it.get("imageUrl"):
                            icon_map[tid] = str(it["imageUrl"])
            except Exception:
                pass

        await asyncio.gather(_fetch_names_batch(), _fetch_icons_batch(), return_exceptions=True)

        v1_sem = asyncio.Semaphore(2)

        async def _fetch_grp(gid: int):
            got_real_name = gid in name_map
            item = {
                "id": gid,
                "name": name_map.get(gid) or f"AShop Roblox Group #{gid}",
                "member_count": None,
                "icon_url": icon_map.get(gid, ""),
                "join_url": f"https://www.roblox.com/communities/{gid}",
            }
            async with v1_sem:
                try:
                    st_g, body_g = await roblox_http_request(
                        "GET",
                        f"https://groups.roblox.com/v1/groups/{gid}",
                        timeout=6.0,
                    )
                    if st_g == 200 and body_g:
                        d = json.loads(body_g) or {}
                        if d.get("name"):
                            item["name"] = str(d["name"])
                            got_real_name = True
                        if isinstance(d.get("memberCount"), int):
                            item["member_count"] = d["memberCount"]
                except Exception:
                    pass
                await asyncio.sleep(0.15)
            cached_results[gid] = item
            # Cache real names for 30 min; cache failures for only 60s so they self-heal quickly.
            cache_ts = time.monotonic() if got_real_name else (time.monotonic() - 1740.0)
            with _rblx_group_lock:
                _rblx_group_cache[gid] = (item, cache_ts)

        await asyncio.gather(*(_fetch_grp(g) for g in missing_gids), return_exceptions=True)

    return {
        "groups": [
            {**cached_results[g], "index": idx}
            for idx, g in enumerate([x for x in gids if x in cached_results], start=1)
        ]
    }


def _map_roblox_direct_eligibility(raw_val: Any) -> str | None:
    """Maps Roblox economy usersGroupPayoutEligibility string to normalized status."""
    s = str(raw_val or "").strip().lower()
    if s == "eligible":
        return "eligible"
    if s in ("insufficienttenure", "pending"):
        return "waiting_cooldown"
    if s == "notingroup":
        return "not_joined"
    if s in ("devicerestricted", "payoutrestricted", "restricted", "noteligible"):
        return "restricted"
    return None


async def evaluate_group_payout_eligibility(
    username: str,
    *,
    bypass_cache: bool = False,
    include_admin_meta: bool = False,
) -> dict[str, Any]:
    """
    Unified per-group Group Payout eligibility check across ALL configured Roblox groups:
    1) Public membership across all configured groups (groups.roblox.com/v2/users/{uid}/groups/roles)
    2) Partner groups (GP 2-9) via BShop check_eligibility_batch() — zero Roblox cookies needed
    3) AShop-owned group(s) (e.g. 574707928) via economy.roblox.com/v1/groups/{gid}/users-payout-eligibility
       when optional ASHOP_ROBLOX_COOKIE is configured in env.
    Never exposes 'bshop', 'cookie', or internal errors unless include_admin_meta=True (admin bot command only).
    """
    global _roblox_cookie_alert_ts, _ashop_gp_stock_cache
    clean = (username or "").strip().lstrip("@")
    if not _RBLX_NAME_RE.match(clean):
        raise HTTPException(status_code=400, detail="Enter a valid Roblox username (3-20 chars)")

    cache_key = clean.lower()
    now_m = time.monotonic()
    if not bypass_cache and not include_admin_meta:
        with _group_elig_lock:
            hit = _group_elig_cache.get(cache_key)
            if hit and (now_m - hit[1]) < _GROUP_ELIG_TTL_SEC:
                _group_elig_cache.move_to_end(cache_key)
                return dict(hit[0])

    rblx = await _lookup_roblox_user_live(clean)
    if rblx and rblx.get("not_found"):
        raise HTTPException(status_code=404, detail=f"Roblox account '{clean}' was not found")
    if not rblx or not rblx.get("id"):
        raise HTTPException(status_code=503, detail="Roblox lookup unavailable — try again shortly")

    user_id = int(rblx["id"])
    resolved_username = str(rblx["username"])
    groups_resp = await list_roblox_groups(user=None)
    configured_groups: list[dict[str, Any]] = list(groups_resp.get("groups") or [])
    gids = [int(g["id"]) for g in configured_groups]
    own_gids = set(get_ashop_own_group_ids())
    cookie = get_ashop_roblox_cookie()

    async def _fetch_public_memberships() -> tuple[bool, set[int]]:
        try:
            st, body = await roblox_http_request(
                "GET",
                f"https://groups.roblox.com/v2/users/{user_id}/groups/roles",
                timeout=8,
            )
            if st == 200 and body:
                data = (json.loads(body) or {}).get("data") or []
                found: set[int] = set()
                for row in data:
                    grp = row.get("group") or {}
                    gid_v = int(grp.get("id") or 0)
                    if gid_v > 0:
                        found.add(gid_v)
                return True, found
        except Exception:
            pass
        return False, set()

    async def _fetch_bshop_elig() -> tuple[bool, str, str]:
        if not is_bshop_configured(require_secret=False):
            return False, "", ""
        try:
            res = await bshop_check_eligibility_batch([resolved_username])
            items = list(res.get("results") or [])
            target_low = resolved_username.lower()
            matched = next(
                (it for it in items if str(it.get("username") or "").strip().lstrip("@").lower() == target_low),
                items[0] if items else None,
            )
            if matched:
                st_str = str(matched.get("status") or "").strip().lower()
                rsn_str = str(matched.get("reason") or "").strip()
                return True, st_str, rsn_str
        except Exception:
            pass
        return False, "", ""

    async def _fetch_own_group_direct(gid: int) -> tuple[int, str | None, bool]:
        """Returns (gid, mapped_status_or_none, cookie_invalid)."""
        if not cookie:
            return gid, None, False
        try:
            st, body = await roblox_http_request(
                "GET",
                f"https://economy.roblox.com/v1/groups/{gid}/users-payout-eligibility?userIds={user_id}",
                timeout=8,
                extra_headers={"Cookie": f".ROBLOSECURITY={cookie}"},
            )
            if st in (401, 403):
                return gid, None, True
            if st == 200 and body:
                payload = json.loads(body) or {}
                elig_map = payload.get("usersGroupPayoutEligibility") or {}
                raw_state = elig_map.get(str(user_id))
                return gid, _map_roblox_direct_eligibility(raw_state), False
        except Exception:
            pass
        return gid, None, False

    own_targets = [g for g in gids if g in own_gids]
    tasks: list[Any] = [_fetch_public_memberships(), _fetch_bshop_elig()]
    for og in own_targets:
        tasks.append(_fetch_own_group_direct(og))

    results = await asyncio.gather(*tasks, return_exceptions=True)
    membership_ok, member_gids = results[0] if not isinstance(results[0], Exception) else (False, set())
    bshop_ok, bshop_status, bshop_reason = results[1] if not isinstance(results[1], Exception) else (False, "", "")
    direct_states: dict[int, str | None] = {}
    cookie_invalid = False
    for r_dir in results[2:]:
        if isinstance(r_dir, Exception):
            continue
        d_gid, d_state, d_invalid = r_dir
        direct_states[int(d_gid)] = d_state
        if d_invalid:
            cookie_invalid = True

    if cookie_invalid and (time.monotonic() - _roblox_cookie_alert_ts) > 21600.0:
        _roblox_cookie_alert_ts = time.monotonic()
        try:
            bot = get_telegram_bot()
            if bot is not None:
                asyncio.create_task(
                    notify_ops_error(
                        bot,
                        "ROBLOX_COOKIE",
                        "AShop own-group eligibility cookie returned 401/403",
                        "Check/refresh ASHOP_ROBLOX_COOKIE in VPS .env (dedicated payout-role alt). Falling back to membership-only for AShop Group.",
                        throttle_sec=21600.0,
                    )
                )
        except Exception:
            pass

    bshop_eligible = bshop_ok and bshop_status == "eligible"
    bshop_restricted = bshop_ok and (
        bshop_status in ("restricted", "device_restricted", "payout_restricted")
        or "restrict" in bshop_reason.lower()
    )

    out_groups: list[dict[str, Any]] = []
    for g in configured_groups:
        gid = int(g["id"])
        is_member = gid in member_gids
        status: str
        if gid in own_gids:
            d_state = direct_states.get(gid)
            if d_state is not None:
                status = d_state
                is_member = d_state != "not_joined"
            else:
                status = "joined_unverified" if is_member else "not_joined"
        else:
            if membership_ok and not is_member:
                status = "not_joined"
            elif bshop_eligible:
                status = "eligible"
            elif bshop_ok and is_member:
                status = "restricted" if bshop_restricted else "waiting_cooldown"
            elif is_member:
                status = "joined_unverified"
            else:
                status = "not_joined"

        out_groups.append({
            "id": gid,
            "index": int(g.get("index") or (len(out_groups) + 1)),
            "name": str(g.get("name") or f"AShop Roblox Group #{gid}"),
            "icon_url": str(g.get("icon_url") or ""),
            "join_url": str(g.get("join_url") or f"https://www.roblox.com/communities/{gid}"),
            "is_member": bool(is_member),
            "is_primary": bool(gid in own_gids),
            "status": status,
        })

    eligible_count = sum(1 for x in out_groups if x["status"] == "eligible")
    waiting_count = sum(1 for x in out_groups if x["status"] == "waiting_cooldown")
    joined_count = sum(1 for x in out_groups if x["is_member"])
    total_groups = len(out_groups)

    # Hard requirement to buy Group Payout is eligibility in AShop's primary group (e.g. 574707928).
    # Backup partner groups (GP 2-9) are still checked and displayed with Join buttons.
    eval_pool = [x for x in out_groups if x["is_primary"]] or out_groups
    pool_statuses = {x["status"] for x in eval_pool}
    if "eligible" in pool_statuses:
        primary_status = "eligible"
    elif "joined_unverified" in pool_statuses:
        primary_status = "joined_unverified"
    elif "waiting_cooldown" in pool_statuses:
        primary_status = "waiting_cooldown"
    elif "restricted" in pool_statuses:
        primary_status = "restricted"
    else:
        primary_status = "not_joined"

    public_payload: dict[str, Any] = {
        "username": resolved_username,
        "display_name": str(rblx.get("display_name") or resolved_username),
        "user_id": user_id,
        "avatar_url": str(rblx.get("avatar_url") or ""),
        "primary_group_status": primary_status,
        "overall_status": primary_status,
        "can_buy_now": primary_status in ("eligible", "joined_unverified"),
        "eligible_count": eligible_count,
        "joined_count": joined_count,
        "waiting_count": waiting_count,
        "total_groups": total_groups,
        "all_joined": (total_groups > 0 and joined_count == total_groups),
        "groups": out_groups,
    }

    with _group_elig_lock:
        _group_elig_cache[resolved_username.lower()] = (public_payload, time.monotonic())
        _group_elig_cache[cache_key] = (public_payload, time.monotonic())
        while len(_group_elig_cache) > _GROUP_ELIG_MAX_CACHE:
            _group_elig_cache.popitem(last=False)

    if include_admin_meta:
        res_with_meta = dict(public_payload)
        res_with_meta["_admin_meta"] = {
            "bshop_ok": bshop_ok,
            "bshop_status": bshop_status or "unavailable",
            "bshop_reason": bshop_reason,
            "membership_ok": membership_ok,
            "ashop_cookie_configured": bool(cookie),
            "ashop_cookie_valid": (not cookie_invalid) if cookie else None,
            "own_group_ids": sorted(own_gids),
        }
        return res_with_meta

    return dict(public_payload)


@router.get("/tools/group-eligibility")
async def check_group_payout_eligibility(
    request: Request,
    username: str = Query(..., min_length=3, max_length=24),
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    if user and user.get("id"):
        rl_key = int(user["id"])
    else:
        fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        ip_raw = fwd or (request.client.host if request.client else "anon")
        rl_key = int(hashlib.sha256(ip_raw.encode("utf-8")).hexdigest()[:12], 16)
    if not rate_limiter.check(rl_key, "group_elig", limit=20, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many checks — please wait a few seconds")

    return await evaluate_group_payout_eligibility(username, bypass_cache=False, include_admin_meta=False)


@router.get("/leaderboard")
async def get_buyers_leaderboard(
    period: str = Query("weekly"),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not rate_limiter.check(uid, "leaderboard", limit=20, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests — please wait a moment")
    uname_me = (user["username"] or "").strip().lstrip("@").lower()
    per = period.strip().lower()
    if per not in ("weekly", "monthly", "all"):
        per = "weekly"

    now_m = time.monotonic()
    cached_lb = _leaderboard_cache.get(per)
    if cached_lb is not None and (now_m - cached_lb[1]) < 60.0:
        visible = cached_lb[0]["visible"]
        hidden_ids = cached_lb[0]["hidden_ids"]
    else:
        now_dt = now_mmt()
        cutoff = None
        if per == "weekly":
            cutoff = now_dt - datetime.timedelta(days=7)
        elif per == "monthly":
            cutoff = now_dt - datetime.timedelta(days=30)

        async with aiosqlite.connect(DB_PATH) as db:
            cur_c = await db.execute(
                """
                SELECT tg_user_id, LOWER(COALESCE(username, '')),
                       COALESCE(NULLIF(custom_display_name, ''), NULLIF(full_name, ''), COALESCE(username, '')),
                       COALESCE(username, ''),
                       COALESCE(hide_from_leaderboard, 0),
                       COALESCE(custom_avatar_path, '')
                FROM customers
                """
            )
            cust_by_id: dict[int, tuple[str, str, int, str]] = {}
            cust_by_uname: dict[str, tuple[int, str, str, int, str]] = {}
            hidden_ids: set[int] = set()
            for c_id, c_u_low, c_disp, c_u, c_hide, c_av in await cur_c.fetchall():
                av_url = _avatar_public_url(c_av)
                if c_id:
                    cust_by_id[int(c_id)] = (str(c_disp or "").strip(), str(c_u or "").strip(), int(c_hide or 0), av_url)
                    if int(c_hide or 0):
                        hidden_ids.add(int(c_id))
                if c_u_low:
                    cust_by_uname[c_u_low] = (int(c_id or 0), str(c_disp or "").strip(), str(c_u or "").strip(), int(c_hide or 0), av_url)

            cur_o = await db.execute(
                """
                SELECT COALESCE(customer_chat_id, 0), COALESCE(customer, ''), COALESCE(sale_price, 0), start_time
                FROM orders
                WHERE UPPER(status) = 'COMPLETED' AND COALESCE(sale_price, 0) > 0
                """
            )
            o_rows = await cur_o.fetchall()

        totals: dict[str, dict[str, Any]] = {}
        for c_chat_id, cust_raw, sale_mmk, st_time in o_rows:
            if cutoff is not None:
                dt = _parse_iso_mmt(st_time)
                if dt is None or dt < cutoff:
                    continue

            cid_int = int(c_chat_id or 0)
            c_u = str(cust_raw or "").strip().lstrip("@")
            c_u_low = c_u.lower()
            if c_u_low in ("", "unknown", "tiktok", "tiktok buyer") and cid_int <= 0:
                continue

            resolved_uid = cid_int
            if resolved_uid <= 0 and c_u_low in cust_by_uname:
                resolved_uid = cust_by_uname[c_u_low][0]

            key = f"id:{resolved_uid}" if resolved_uid > 0 else f"u:{c_u_low}"
            if key not in totals:
                disp_name = ""
                u_handle = c_u
                hidden = 0
                av_u = ""
                if resolved_uid > 0 and resolved_uid in cust_by_id:
                    disp_name, db_u, hidden, av_u = cust_by_id[resolved_uid]
                    u_handle = db_u or c_u
                elif c_u_low in cust_by_uname:
                    _, disp_name, db_u, hidden, av_u = cust_by_uname[c_u_low]
                    u_handle = db_u or c_u
                if not disp_name:
                    disp_name = f"@{u_handle}" if u_handle else "AShop Buyer"
                totals[key] = {
                    "key": key,
                    "tg_user_id": resolved_uid,
                    "display_name": disp_name,
                    "username": u_handle,
                    "avatar_url": av_u,
                    "total_spent_mmk": 0,
                    "order_count": 0,
                    "hidden": bool(hidden),
                }
            totals[key]["total_spent_mmk"] += int(sale_mmk or 0)
            totals[key]["order_count"] += 1

        # Merge legacy username-only rows into their resolved tg_user_id bucket if both exist
        for k in [k for k in list(totals.keys()) if k.startswith("u:")]:
            u_low = k[2:]
            if u_low in cust_by_uname and cust_by_uname[u_low][0] > 0:
                id_key = f"id:{cust_by_uname[u_low][0]}"
                if id_key in totals:
                    u_entry = totals.pop(k)
                    totals[id_key]["total_spent_mmk"] += u_entry["total_spent_mmk"]
                    totals[id_key]["order_count"] += u_entry["order_count"]

        visible = [v for v in totals.values() if not v["hidden"]]
        visible.sort(key=lambda x: (-x["total_spent_mmk"], -x["order_count"], x["display_name"].lower()))
        _leaderboard_cache[per] = ({"visible": visible, "hidden_ids": hidden_ids}, time.monotonic())

    top_buyers = []
    my_rank = None
    for idx, entry in enumerate(visible, 1):
        is_me = (entry["tg_user_id"] == uid) or (bool(uname_me) and entry["username"].lower() == uname_me)
        row_out = {
            "rank": idx,
            "display_name": entry["display_name"],
            "username": entry["username"],
            "avatar_url": entry.get("avatar_url") or "",
            "total_spent_mmk": entry["total_spent_mmk"],
            "order_count": entry["order_count"],
            "is_me": is_me,
        }
        if idx <= 20:
            top_buyers.append(row_out)
        if is_me and my_rank is None:
            my_rank = row_out

    return {
        "period": per,
        "top_buyers": top_buyers,
        "my_rank": my_rank,
        "me_hidden": uid in hidden_ids,
    }


# ==========================================
# BLOX FRUITS 1-OF-1 VAULT ROUTES (Phase 2)
# ==========================================
async def _get_bf_markup_mmk() -> int:
    raw = await get_config("bf_markup_mmk", "0")
    try:
        return max(0, int(round(float(raw or 0))))
    except ValueError:
        return 0


_BF_LIST_CARD_FIELDS = (
    "account_id", "account_code", "display_title", "title", "subtitle",
    "account_type", "rarity_tier", "level", "sea", "race", "race_stage",
    "v4_ready", "v4_full_gear", "base_price_mmk", "display_price_mmk",
    "retail_price_mmk", "available", "hero_item", "highlight_items", "featured_score",
)


def _project_bf_list_card(acct: dict[str, Any]) -> dict[str, Any]:
    """Lean list-card projection (~400B vs ~16KB raw) — strips inventory, valuation, and raw URLs."""
    return {k: acct.get(k) for k in _BF_LIST_CARD_FIELDS if k in acct}


async def _fetch_bf_catalog_from_bshop(markup: int) -> list[dict[str, Any]]:
    """Fetches page 1 then remaining pages concurrently via asyncio.gather."""
    all_accounts: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    first_res = await bshop_bf_list_accounts(params={"page": 1, "page_size": 50, "sort": "price_asc"})
    page_payloads: list[Any] = [first_res]
    total_pages = min(10, int(first_res.get("total_pages") or 1)) if isinstance(first_res, dict) else 1
    if total_pages > 1:
        rest = await asyncio.gather(
            *[
                bshop_bf_list_accounts(params={"page": p_num, "page_size": 50, "sort": "price_asc"})
                for p_num in range(2, total_pages + 1)
            ],
            return_exceptions=True,
        )
        for item in rest:
            if isinstance(item, dict):
                page_payloads.append(item)

    for raw_res in page_payloads:
        raw_accounts = raw_res.get("accounts") if isinstance(raw_res, dict) else []
        for a in (raw_accounts or []):
            if not isinstance(a, dict):
                continue
            norm = normalize_bf_account(a, markup)
            aid = int(norm.get("account_id") or 0)
            if not aid or aid in seen_ids:
                continue
            if not norm.get("available", True):
                continue
            seen_ids.add(aid)
            all_accounts.append(norm)

    with _bf_cache_lock:
        _bf_catalog_cache[markup] = (all_accounts, time.monotonic())
        _bf_catalog_cache.move_to_end(markup)
        while len(_bf_catalog_cache) > _BF_CATALOG_CACHE_MAX:
            _bf_catalog_cache.popitem(last=False)
    return all_accounts


async def _refresh_bf_catalog_bg(markup: int) -> None:
    try:
        await _fetch_bf_catalog_from_bshop(markup)
    except Exception as exc:
        print(f"[BF SWR REFRESH WARN] {exc}")
    finally:
        _bf_catalog_refreshing.discard(markup)


async def _get_cached_bf_available_catalog(markup: int | None = None, *, force: bool = False) -> list[dict[str, Any]]:
    """Stale-while-revalidate BF catalog cache (30s fresh, 300s stale, bounded maxsize=8)."""
    if markup is None:
        markup = await _get_bf_markup_mmk()
    now_m = time.monotonic()
    if not force:
        with _bf_cache_lock:
            hit = _bf_catalog_cache.get(markup)
            if hit is not None:
                age = now_m - hit[1]
                _bf_catalog_cache.move_to_end(markup)
                if age < _BF_CATALOG_TTL_SEC:
                    return hit[0]
                if age < _BF_CATALOG_STALE_MAX_SEC:
                    if markup not in _bf_catalog_refreshing:
                        _bf_catalog_refreshing.add(markup)
                        try:
                            asyncio.create_task(_refresh_bf_catalog_bg(markup))
                        except RuntimeError:
                            _bf_catalog_refreshing.discard(markup)
                    return hit[0]

    return await _fetch_bf_catalog_from_bshop(markup)


def invalidate_bf_catalog_cache(account_id: int | None = None) -> None:
    """Clears cached BF catalog/facets (and targeted or all detail entries) immediately on hold/sale/markup changes."""
    global _bf_facets_cache
    with _bf_cache_lock:
        _bf_catalog_cache.clear()
        _bf_facets_cache = None
        if account_id is not None:
            _bf_detail_cache.pop(int(account_id), None)
        else:
            _bf_detail_cache.clear()


async def warm_bf_catalog_cache() -> None:
    """Best-effort startup warmup so /bootstrap has real bf_available_count immediately."""
    if not is_bshop_configured(require_secret=False):
        return
    try:
        await _get_cached_bf_available_catalog()
    except Exception as exc:
        print(f"[BF WARMUP WARN] {exc}")


@router.get("/blox-fruits/facets")
async def get_bf_facets(
    request: Request,
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    global _bf_facets_cache
    rl_key = _rl_subject_key(user, request)
    if not rate_limiter.check(rl_key, "bf_facets", limit=30, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests")
    if not is_bshop_configured(require_secret=False):
        raise HTTPException(status_code=503, detail="Blox Fruits Vault is not available yet")
    now_m = time.monotonic()
    with _bf_cache_lock:
        if _bf_facets_cache is not None and (now_m - _bf_facets_cache[1]) < _BF_CATALOG_TTL_SEC:
            return _bf_facets_cache[0]
    try:
        catalog = await _get_cached_bf_available_catalog()
        _, facet_counts = filter_and_sort_bf_accounts(catalog, {})
        data: dict[str, Any] = {
            **facet_counts,
            "total_active": facet_counts["total_available"],
        }
    except BShopAPIError:
        try:
            raw = dict(await bshop_bf_get_facets())
            raw.pop("price_range", None)
            data = raw
        except BShopAPIError as exc2:
            raise HTTPException(status_code=502, detail=exc2.friendly_message())
    with _bf_cache_lock:
        _bf_facets_cache = (data, time.monotonic())
    return data


@router.get("/blox-fruits/values")
async def get_bf_values(
    request: Request,
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    global _bf_values_cache
    rl_key = _rl_subject_key(user, request)
    if not rate_limiter.check(rl_key, "bf_values", limit=30, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests")
    if not is_bshop_configured(require_secret=False):
        raise HTTPException(status_code=503, detail="Blox Fruits Vault is not available yet")
    now_m = time.monotonic()
    with _bf_cache_lock:
        if _bf_values_cache is not None and (now_m - _bf_values_cache[1]) < 300.0:
            return _bf_values_cache[0]
    try:
        data = dict(await bshop_bf_get_values())
    except BShopAPIError as exc:
        raise HTTPException(status_code=502, detail=exc.friendly_message())
    with _bf_cache_lock:
        _bf_values_cache = (data, time.monotonic())
    return data


@router.get("/blox-fruits/accounts")
async def list_bf_accounts(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    search: str = Query("", max_length=64),
    q: str = Query("", max_length=64),
    account_type: str = Query("", max_length=64),
    sea: str = Query("", max_length=16),
    min_level: int | None = Query(None, ge=0),
    race: str = Query("", max_length=64),
    fruit: str = Query("", max_length=80),
    eaten_fruit: str = Query("", max_length=80),
    stored_fruit: str = Query("", max_length=80),
    item: str = Query("", max_length=80),
    fighting_style: str = Query("", max_length=60),
    weapon: str = Query("", max_length=60),
    v4_full_gear: bool | None = Query(None),
    sort: str = Query("featured", max_length=32),
    min_price: int | None = Query(None, ge=0),
    max_price: int | None = Query(None, ge=0),
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    rl_key = _rl_subject_key(user, request)
    if not rate_limiter.check(rl_key, "bf_list", limit=60, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests")
    if not is_bshop_configured(require_secret=False):
        raise HTTPException(status_code=503, detail="Blox Fruits Vault is not available yet")

    markup = await _get_bf_markup_mmk()
    try:
        catalog = await _get_cached_bf_available_catalog(markup)
    except BShopAPIError as exc:
        raise HTTPException(status_code=502, detail=exc.friendly_message())

    item_combined = ",".join(x.strip() for x in (item, fighting_style, weapon) if (x or "").strip())
    filter_params: dict[str, Any] = {
        "q": (q or search).strip(),
        "account_type": account_type.strip(),
        "sea": sea.strip(),
        "min_level": min_level,
        "race": race.strip(),
        "fruit": fruit.strip(),
        "eaten_fruit": eaten_fruit.strip(),
        "stored_fruit": stored_fruit.strip(),
        "item": item_combined,
        "v4_full_gear": v4_full_gear,
        "sort": (sort or "featured").strip(),
    }
    filtered, facet_counts = filter_and_sort_bf_accounts(catalog, filter_params)
    if min_price is not None:
        filtered = [a for a in filtered if int(a.get("display_price_mmk") or 0) >= min_price]
    if max_price is not None:
        filtered = [a for a in filtered if int(a.get("display_price_mmk") or 0) <= max_price]

    total = len(filtered)
    offset = (page - 1) * page_size
    page_items = [_project_bf_list_card(a) for a in filtered[offset : offset + page_size]]
    total_pages = max(1, math.ceil(total / page_size)) if page_size > 0 else 1
    has_more = (offset + page_size) < total

    return {
        "items": page_items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "has_more": has_more,
        "facet_counts": facet_counts,
    }


@router.get("/blox-fruits/gamepasses")
async def list_bf_gamepasses(
    request: Request,
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    rl_key = _rl_subject_key(user, request)
    if not rate_limiter.check(rl_key, "bf_gamepasses", limit=60, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests")
    async with open_db() as db:
        cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
    rate = await get_bf_gp_rate_mmk()
    cat = build_bf_gp_catalog(rate)
    lim_enabled = cfg.get("bf_limited_enabled", "1") == "1"
    lim_ends_at = str(cfg.get("bf_limited_ends_at", "") or "").strip()
    bf_state = _resolve_stock_state(cfg, "BF_GAMEPASS", None)
    if not lim_enabled:
        cat["limited_items"] = []
        cat["counts"]["limited"] = 0
        cat["counts"]["total"] = cat["counts"]["gamepasses"] + cat["counts"]["perm_fruits"]
    cat["stock_state"] = bf_state
    cat["eta_text"] = _resolve_eta_text(cfg, "BF_GAMEPASS", bf_state)
    cat["limited_enabled"] = lim_enabled
    cat["limited_ends_at"] = lim_ends_at
    return cat


@router.get("/blox-fruits/accounts/{account_id}")
async def get_bf_account_detail(
    account_id: int,
    request: Request,
    user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    rl_key = _rl_subject_key(user, request)
    if not rate_limiter.check(rl_key, "bf_detail", limit=40, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests")
    if account_id <= 0:
        raise HTTPException(status_code=400, detail="Invalid account ID")
    if not is_bshop_configured(require_secret=False):
        raise HTTPException(status_code=503, detail="Blox Fruits Vault is not available yet")

    markup = await _get_bf_markup_mmk()
    now_m = time.monotonic()
    with _bf_cache_lock:
        hit = _bf_detail_cache.get(account_id)
        if hit is not None and (now_m - hit[1]) < 20.0 and hit[0].get("_m") == markup:
            _bf_detail_cache.move_to_end(account_id)
            return hit[0]["data"]

    try:
        raw_acc = await bshop_bf_get_account(account_id)
    except BShopAPIError as exc:
        raise HTTPException(status_code=404 if exc.status_code == 404 else 502, detail=exc.friendly_message())
    norm = normalize_bf_account(raw_acc, markup)
    with _bf_cache_lock:
        _bf_detail_cache[account_id] = ({"_m": markup, "data": norm}, time.monotonic())
        while len(_bf_detail_cache) > _BF_DETAIL_CACHE_MAX:
            _bf_detail_cache.popitem(last=False)
    return norm


# ==========================================
# CREATOR CODES (ATTRIBUTION ONLY, 0% BUYER DISCOUNT)
# ==========================================
@router.get("/creator-codes/validate")
async def validate_creator_code_endpoint(
    code: str = Query(..., min_length=1, max_length=32),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not rate_limiter.check(uid, "creator_validate", limit=30, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many checks — please wait a few seconds")

    norm = code.strip().upper()
    if not norm:
        return {"valid": False, "code": "", "creator_name": "", "suggestion": None, "message": "Enter a creator code"}

    async with open_db() as db:
        rows = await (
            await db.execute("SELECT code, creator_name FROM creator_codes WHERE is_active = 1")
        ).fetchall()
    active_map: dict[str, str] = {str(c).strip().upper(): str(n or c).strip() for c, n in rows if c}

    if norm in active_map:
        return {
            "valid": True,
            "code": norm,
            "creator_name": active_map[norm],
            "suggestion": None,
            "message": "",
        }

    matches = difflib.get_close_matches(norm, list(active_map.keys()), n=1, cutoff=0.72)
    if matches:
        best = matches[0]
        return {
            "valid": False,
            "code": norm,
            "creator_name": "",
            "suggestion": {"code": best, "creator_name": active_map[best]},
            "message": f"Did you mean {best}?",
        }

    return {
        "valid": False,
        "code": norm,
        "creator_name": "",
        "suggestion": None,
        "message": "Creator code not found",
    }


# ==========================================
# UNIFIED NOTIFICATION INBOX
# ==========================================
@router.get("/inbox")
async def get_unified_inbox(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    async with open_db() as db:
        n_rows = await (
            await db.execute(
                """
                SELECT id, kind, ref_id, title_en, title_my, body_en, body_my,
                       deep_link_type, deep_link_id, COALESCE(is_read, 0), created_at
                FROM user_notifications
                WHERE tg_user_id = ? AND kind != 'ADMIN_REPLY'
                ORDER BY id DESC LIMIT 60
                """,
                (uid,),
            )
        ).fetchall()
        notifications = [
            {
                "id": int(r[0]),
                "kind": str(r[1] or "INFO"),
                "ref_id": str(r[2] or ""),
                "title_en": str(r[3] or ""),
                "title_my": str(r[4] or r[3] or ""),
                "body_en": str(r[5] or ""),
                "body_my": str(r[6] or r[5] or ""),
                "deep_link_type": str(r[7] or ""),
                "deep_link_id": str(r[8] or ""),
                "is_read": bool(int(r[9] or 0)),
                "created_at": str(r[10] or ""),
            }
            for r in n_rows
        ]
        t_rows = await (
            await db.execute(
                """
                SELECT sm.ref_id, sm.text, sm.sender_role, sm.created_at,
                       (
                           SELECT COUNT(*) FROM support_messages s2
                           WHERE UPPER(s2.ref_id) = UPPER(sm.ref_id)
                             AND s2.sender_role = 'admin'
                             AND COALESCE(s2.read_by_buyer, 0) = 0
                       ) AS unread_cnt
                FROM support_messages sm
                WHERE sm.tg_user_id = ?
                  AND sm.id IN (
                      SELECT MAX(id) FROM support_messages WHERE tg_user_id = ? GROUP BY UPPER(ref_id)
                  )
                ORDER BY sm.id DESC LIMIT 30
                """,
                (uid, uid),
            )
        ).fetchall()
        threads = [
            {
                "ref_id": r[0],
                "last_text": r[1],
                "last_sender_role": r[2],
                "last_at": r[3],
                "unread_count": int(r[4] or 0),
            }
            for r in t_rows
        ]
        u_notif_row = await (
            await db.execute(
                "SELECT COUNT(*) FROM user_notifications WHERE tg_user_id = ? AND kind != 'ADMIN_REPLY' AND COALESCE(is_read, 0) = 0",
                (uid,),
            )
        ).fetchone()
        u_msg_row = await (
            await db.execute(
                "SELECT COUNT(*) FROM support_messages WHERE tg_user_id = ? AND sender_role = 'admin' AND COALESCE(read_by_buyer, 0) = 0",
                (uid,),
            )
        ).fetchone()
        u_notif = int((u_notif_row[0] if u_notif_row else 0) or 0)
        u_msg = int((u_msg_row[0] if u_msg_row else 0) or 0)
    return {
        "notifications": notifications,
        "threads": threads,
        "unread_notifications_count": u_notif,
        "unread_messages_count": u_msg,
        "total_unread_count": u_notif + u_msg,
    }


@router.post("/notifications/{notif_id}/read")
async def mark_notification_read(
    notif_id: int,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    async with open_db() as db:
        await db.execute(
            "UPDATE user_notifications SET is_read = 1 WHERE id = ? AND tg_user_id = ?",
            (int(notif_id), uid),
        )
        await db.commit()
    return {"ok": True}


@router.post("/notifications/read-all")
async def mark_all_notifications_read(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    async with open_db() as db:
        cur = await db.execute(
            "UPDATE user_notifications SET is_read = 1 WHERE tg_user_id = ? AND COALESCE(is_read, 0) = 0",
            (uid,),
        )
        marked = int(cur.rowcount or 0)
        await db.commit()
    return {"ok": True, "marked": marked}


# ==========================================
# REFERRAL CODE GENERATE & REDEEM
# ==========================================
@router.post("/referral/generate")
async def generate_referral_code(
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    require_verified_user(user)
    uid = int(user["id"])
    if not rate_limiter.check(uid, "referral_generate", limit=5, window_sec=60):
        raise HTTPException(status_code=429, detail="Too many requests — please wait a minute")
    async with open_db() as db:
        await ensure_customer_row(db, uid, user.get("username") or "", user.get("full_name") or "")
        if await get_customer_completed_order_count(db, uid) < 1:
            raise HTTPException(
                status_code=403,
                detail="Complete your first order to unlock your referral link & earn 3% Wallet Credit.",
            )
        code = await ensure_customer_referral_code(db, uid)
        await db.commit()
    return {"ok": True, "referral_code": code}


@router.post("/referral/redeem")
async def redeem_referral_code(
    body: RedeemReferralRequest,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    require_verified_user(user)
    uid = int(user["id"])
    if not rate_limiter.check(uid, "referral_redeem", limit=5, window_sec=600):
        raise HTTPException(status_code=429, detail="Too many attempts — please wait 10 minutes")

    raw = body.code.strip().upper()
    if raw.startswith("REF_"):
        raw_tok = raw[4:].strip()
    else:
        raw_tok = raw
    if not raw_tok:
        raise HTTPException(status_code=400, detail="Enter a valid referral code")

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            await ensure_customer_row(db, uid, user.get("username") or "", user.get("full_name") or "")
            me_row = await (
                await db.execute(
                    "SELECT COALESCE(referred_by, 0), COALESCE(total_orders, 0) FROM customers WHERE tg_user_id = ?",
                    (uid,),
                )
            ).fetchone()
            if me_row and int(me_row[0] or 0) > 0:
                await db.rollback()
                raise HTTPException(status_code=409, detail="You have already redeemed a referral code")

            ord_cnt_row = await (
                await db.execute(
                    "SELECT COUNT(*) FROM orders WHERE customer_chat_id = ? AND status = 'COMPLETED'",
                    (uid,),
                )
            ).fetchone()
            if (me_row and int(me_row[1] or 0) >= 1) or int((ord_cnt_row[0] if ord_cnt_row else 0) or 0) >= 1:
                await db.rollback()
                raise HTTPException(status_code=409, detail="Referral codes can only be used before your first completed order")

            if raw_tok.isdigit():
                ref_row = await (
                    await db.execute(
                        "SELECT tg_user_id, COALESCE(custom_display_name, ''), COALESCE(full_name, ''), COALESCE(username, ''), COALESCE(referred_by, 0) FROM customers WHERE tg_user_id = ? LIMIT 1",
                        (int(raw_tok),),
                    )
                ).fetchone()
            else:
                ref_row = await (
                    await db.execute(
                        "SELECT tg_user_id, COALESCE(custom_display_name, ''), COALESCE(full_name, ''), COALESCE(username, ''), COALESCE(referred_by, 0) FROM customers WHERE UPPER(COALESCE(referral_code, '')) = ? LIMIT 1",
                        (raw_tok,),
                    )
                ).fetchone()

            if not ref_row:
                await db.rollback()
                raise HTTPException(status_code=404, detail="Referral code not found")

            ref_uid = int(ref_row[0] or 0)
            if ref_uid == uid:
                await db.rollback()
                raise HTTPException(status_code=400, detail="You cannot redeem your own referral code")
            if int(ref_row[4] or 0) == uid:
                await db.rollback()
                raise HTTPException(status_code=400, detail="Circular referral is not allowed")
            if await get_customer_completed_order_count(db, ref_uid) < 1:
                await db.rollback()
                raise HTTPException(status_code=400, detail="This referral link is not unlocked yet")

            upd = await db.execute(
                "UPDATE customers SET referred_by = ? WHERE tg_user_id = ? AND COALESCE(referred_by, 0) = 0",
                (ref_uid, uid),
            )
            if upd.rowcount != 1:
                await db.rollback()
                raise HTTPException(status_code=409, detail="Referral code was already applied")

            cfg_rows = dict(
                await (
                    await db.execute(
                        "SELECT key, value FROM bot_config WHERE key IN ('toggle_referral_reward', 'referral_reward_coins')"
                    )
                ).fetchall()
            )
            rew_enabled = str(cfg_rows.get("toggle_referral_reward", "0") or "0").strip() == "1"
            try:
                rew_mmk = int(cfg_rows.get("referral_reward_coins", "500") or 500) if rew_enabled else 0
            except ValueError:
                rew_mmk = 500 if rew_enabled else 0
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

    ref_name = str(ref_row[1] or ref_row[2] or (f"@{ref_row[3]}" if ref_row[3] else f"User {ref_uid}")).strip()
    return {
        "ok": True,
        "referrer_name": ref_name,
        "reward_enabled": rew_enabled,
        "reward_mmk": rew_mmk,
    }


# ==========================================
# IN-APP ADMIN PANEL (ADMIN-ONLY)
# ==========================================
class AdminActionRequest(BaseModel):
    action: str = Field(..., min_length=2, max_length=32)
    note: str = Field(default="", max_length=200)
    force_confirm: bool = False
    giftcard_code: str = Field(default="", max_length=240)
    refund_mmk: int | None = Field(default=None, ge=0, le=50_000_000)


class AdminControlsRequest(BaseModel):
    maintenance: bool | None = None
    kpay_enabled: bool | None = None
    active_kpay_collector: str | None = None
    plus_in_stock: bool | None = None
    gp_in_stock: bool | None = None
    gc_in_stock: bool | None = None
    gc_500_in_stock: bool | None = None
    stock_mode_plus: str | None = None
    stock_mode_gp: str | None = None
    stock_mode_gc: str | None = None
    stock_mode_gc_500: str | None = None
    stock_mode_bf_gp: str | None = None
    stock_qty_plus: int | None = None
    stock_qty_gp: int | None = None
    stock_qty_gc: int | None = None
    stock_qty_gc_500: int | None = None
    bshop_sync_plus_stock: bool | None = None
    ashop_sync_gp_stock: bool | None = None
    show_delivery_etas: bool | None = None
    eta_plus: str | None = None
    eta_group: str | None = None
    eta_giftcard: str | None = None
    eta_bf_gp: str | None = None
    eta_preorder: str | None = None
    bf_gp_rate_mmk: int | None = None
    bf_limited_enabled: bool | None = None
    bf_limited_ends_at: str | None = None
    roblox_group_ids: str | None = None
    group_wait_note: str | None = None
    first_app_bonus_enabled: bool | None = None
    first_app_bonus_pct: int | None = None
    referral_enabled: bool | None = None
    review_cashback_enabled: bool | None = None
    review_reward_mmk: int | None = None
    tier1_rate: float | None = None
    tier2_rate: float | None = None
    tier3_rate: float | None = None
    plus_buy_rate: float | None = None
    gp_sell_rate: float | None = None
    gp_buy_rate: float | None = None
    gc_10_sell: int | None = None
    gc_10_buy: int | None = None
    gc_500_sell: int | None = None
    gc_500_buy: int | None = None
    bf_gp_buy_rate: float | None = None


def _require_admin_user(user: dict[str, Any]) -> int:
    uid = int(user["id"])
    if not is_admin(uid, uid):
        raise HTTPException(status_code=403, detail="Admin access required")
    return uid


def _serialize_admin_controls(cfg: dict[str, str]) -> dict[str, Any]:
    def _int_val(k: str, d: int) -> int:
        try:
            return int(float(cfg.get(k, str(d)) or d))
        except ValueError:
            return d

    def _flt_val(k: str, d: float) -> float:
        try:
            return float(cfg.get(k, str(d)) or d)
        except ValueError:
            return d

    return {
        "maintenance": cfg.get("toggle_maintenance", "0") == "1",
        "kpay_enabled": cfg.get("toggle_kpay_enabled", "1") == "1",
        "active_kpay_collector": (cfg.get("default_payment_collector") or "FRIEND").strip().upper(),
        "friend_kpay_name": cfg.get("friend_kpay_name", "Sitt Nyein Aung"),
        "friend_kpay_phone": cfg.get("friend_kpay_phone", ""),
        "my_kpay_name": cfg.get("my_kpay_name", "Mg Wai Yan Phyo"),
        "my_kpay_phone": cfg.get("my_kpay_phone", ""),
        "plus_in_stock": cfg.get("toggle_plus_in_stock", "1") == "1",
        "gp_in_stock": cfg.get("toggle_gp_in_stock", "1") == "1",
        "gc_in_stock": cfg.get("toggle_gc_available", "1") == "1",
        "gc_500_in_stock": cfg.get("toggle_gc_500_available", "1") == "1",
        "stock_mode_plus": _get_configured_stock_mode(cfg, "PLUS"),
        "stock_mode_gp": _get_configured_stock_mode(cfg, "GROUP"),
        "stock_mode_gc": _get_configured_stock_mode(cfg, "GIFTCARD"),
        "stock_mode_gc_500": _get_configured_stock_mode(cfg, "GIFTCARD_500"),
        "stock_mode_bf_gp": _get_configured_stock_mode(cfg, "BF_GAMEPASS"),
        "stock_qty_plus": _int_val("stock_qty_plus", -1),
        "stock_qty_gp": _int_val("stock_qty_gp", -1),
        "stock_qty_gc": _int_val("stock_qty_gc", -1),
        "stock_qty_gc_500": _int_val("stock_qty_gc_500", -1),
        "bshop_sync_plus_stock": cfg.get("bshop_sync_plus_stock", "1") == "1",
        "ashop_sync_gp_stock": cfg.get("ashop_sync_gp_stock", "1") == "1",
        "show_delivery_etas": cfg.get("show_delivery_etas", "1") == "1",
        "eta_plus": str(cfg.get("eta_plus", "5–15 min") or "5–15 min"),
        "eta_group": str(cfg.get("eta_group", "5–15 min") or "5–15 min"),
        "eta_giftcard": str(cfg.get("eta_giftcard", "5–15 min") or "5–15 min"),
        "eta_bf_gp": str(cfg.get("eta_bf_gp", "15 min–2 h") or "15 min–2 h"),
        "eta_preorder": str(cfg.get("eta_preorder", "1–6 h") or "1–6 h"),
        "bf_gp_rate_mmk": _int_val("bf_gp_rate_mmk", 35),
        "bf_limited_enabled": cfg.get("bf_limited_enabled", "1") == "1",
        "bf_limited_ends_at": str(cfg.get("bf_limited_ends_at", "") or "").strip(),
        "roblox_group_ids": str(cfg.get("roblox_group_ids", "") or "").strip(),
        "group_wait_note": str(cfg.get("group_wait_note", "Stay in our Roblox group for 15 days before payout.") or "").strip(),
        "ashop_cookie_configured": bool(get_ashop_roblox_cookie()),
        "first_app_bonus_enabled": cfg.get("toggle_app_first_bonus", "1") == "1",
        "first_app_bonus_pct": _int_val("app_first_bonus_pct", 5),
        "referral_enabled": cfg.get("toggle_referral_reward", "1") == "1",
        "referral_pct": _flt_val("referral_reward_pct", 3.0),
        "review_cashback_enabled": cfg.get("toggle_review_cashback", "1") == "1",
        "review_reward_mmk": _int_val("review_reward_coins", 200),
        "tier1_rate": _flt_val("tier1_rate", 64.0),
        "tier2_rate": _flt_val("tier2_rate", 64.0),
        "tier3_rate": _flt_val("tier3_rate", 64.0),
        "plus_buy_rate": _flt_val("plus_buy_rate", 46.0),
        "gp_sell_rate": _flt_val("gp_sell_rate", 56.0),
        "gp_buy_rate": _flt_val("gp_buy_rate", 36.0),
        "gc_10_sell": _int_val("gc_10_sell", 66000),
        "gc_10_buy": _int_val("gc_10_buy", 53900),
        "gc_500_sell": _int_val("gc_500_sell", 35000),
        "gc_500_buy": _int_val("gc_500_buy", 29500),
        "bf_gp_buy_rate": _flt_val("bf_gp_buy_rate", 0.0),
    }


@router.get("/admin/overview")
async def admin_panel_overview(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    _require_admin_user(user)
    today_prefix = now_mmt().strftime("%Y-%m-%d")

    async with open_db() as db:
        cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())

        t_row = await (
            await db.execute(
                """
                SELECT COUNT(*),
                       COALESCE(SUM(sale_price), 0),
                       COALESCE(SUM(sale_price - cost_price), 0),
                       COALESCE(SUM(CASE WHEN COALESCE(method, 'PLUS') NOT IN ('GIFTCARD', 'BLOXFRUIT', 'BF_GAMEPASS') THEN robux_amount ELSE 0 END), 0)
                FROM orders
                WHERE status = 'COMPLETED' AND substr(COALESCE(end_time, start_time), 1, 10) = ?
                """,
                (today_prefix,),
            )
        ).fetchone()
        today_stats = {
            "orders_count": int(t_row[0] or 0) if t_row else 0,
            "sales_mmk": int(t_row[1] or 0) if t_row else 0,
            "profit_mmk": int(t_row[2] or 0) if t_row else 0,
            "robux_sold": int(t_row[3] or 0) if t_row else 0,
        }

        chk_rows = await (
            await db.execute(
                """
                SELECT checkout_id, tg_user_id, tg_username, tg_full_name, status,
                       quoted_total_mmk, COALESCE(wallet_used_mmk, 0), paid_to,
                       items_json, verification_summary_json, created_at
                FROM miniapp_checkouts
                WHERE status = 'PENDING_REVIEW'
                ORDER BY created_at DESC LIMIT 30
                """
            )
        ).fetchall()
        rc_map: dict[str, list[int]] = {}
        chk_ids = [str(r[0]) for r in chk_rows]
        if chk_ids:
            ph = ",".join("?" for _ in chk_ids)
            rc_all = await (
                await db.execute(
                    f"SELECT checkout_id, id FROM miniapp_receipts WHERE checkout_id IN ({ph}) AND is_active = 1 ORDER BY id ASC",
                    tuple(chk_ids),
                )
            ).fetchall()
            for r_cid, r_id in rc_all:
                rc_map.setdefault(str(r_cid), []).append(int(r_id))
        pending_checkouts = []
        for r in chk_rows:
            try:
                it_list = json.loads(r[8] or "[]")
            except Exception:
                it_list = []
            try:
                ver_obj = json.loads(r[9] or "{}")
            except Exception:
                ver_obj = {}
            pending_checkouts.append({
                "checkout_id": r[0],
                "tg_user_id": int(r[1] or 0),
                "buyer": r[2] or r[3] or str(r[1]),
                "status": r[4],
                "quoted_total_mmk": int(r[5] or 0),
                "wallet_used_mmk": int(r[6] or 0),
                "paid_to": r[7] or "FRIEND",
                "items": it_list,
                "is_preorder": any(bool(it.get("is_preorder")) for it in it_list),
                "receipt_ids": rc_map.get(str(r[0]), []),
                "warnings": list(ver_obj.get("warnings") or []),
                "detected_total_mmk": int(ver_obj.get("detected_total_mmk") or 0),
                "created_at": r[10] or "",
            })

        top_rows = await (
            await db.execute(
                """
                SELECT topup_id, tg_user_id, tg_username, tg_full_name, amount_mmk,
                       paid_to, verification_json, created_at,
                       COALESCE(receipt_file_id, ''), COALESCE(local_staging_path, '')
                FROM wallet_topups
                WHERE status = 'PENDING_REVIEW'
                ORDER BY created_at DESC LIMIT 30
                """
            )
        ).fetchall()
        pending_topups = []
        for r in top_rows:
            try:
                vo = json.loads(r[6] or "{}")
            except Exception:
                vo = {}
            has_rc = bool((r[8] and r[8] != "staged") or r[9])
            pending_topups.append({
                "topup_id": r[0],
                "tg_user_id": int(r[1] or 0),
                "buyer": r[2] or r[3] or str(r[1]),
                "amount_mmk": int(r[4] or 0),
                "paid_to": r[5] or "FRIEND",
                "has_receipt": has_rc,
                "warnings": list(vo.get("warnings") or []),
                "detected_mmk": int(vo.get("resolved_amount_mmk") or 0),
                "created_at": r[7] or "",
            })

        ord_rows = await (
            await db.execute(
                """
                SELECT ref_id, customer, roblox_user, robux_amount, sale_price,
                       status, method, source, start_time, COALESCE(supplier_status, ''),
                       COALESCE(item_label, ''), COALESCE(bonus_robux, 0), COALESCE(promo_tag, ''),
                       COALESCE(checkout_id, ''), COALESCE(supplier_error, ''),
                       COALESCE(delivered_robux, 0), COALESCE(first_done_time, ''),
                       COALESCE(paused_at, ''), COALESCE(paid_to, 'FRIEND'),
                       COALESCE(supplier, ''), COALESCE(supplier_order_number, ''),
                       COALESCE(bf_title, ''), COALESCE(bf_account_code, ''),
                       COALESCE(cost_price, 0), COALESCE(profit, 0),
                       COALESCE(allow_buyer_partial_refund, 0)
                FROM orders
                WHERE status IN ('PENDING', 'PARTIAL', 'ON_HOLD')
                ORDER BY (UPPER(COALESCE(source, 'TELEGRAM')) = 'MINIAPP') DESC, start_time DESC LIMIT 80
                """
            )
        ).fetchall()
        pending_orders = [
            {
                "ref_id": r[0],
                "customer": r[1] or "",
                "roblox_user": r[2] or "",
                "robux_amount": int(r[3] or 0),
                "sale_price": int(r[4] or 0),
                "status": r[5],
                "method": r[6] or "PLUS",
                "source": r[7] or "TELEGRAM",
                "start_time": r[8] or "",
                "supplier_status": r[9] or "",
                "item_label": r[10] or "",
                "bonus_robux": int(r[11] or 0),
                "is_preorder": ("PREORDER" in str(r[12] or "").upper()) or ("[PRE-ORDER]" in str(r[10] or "").upper()),
                "checkout_id": r[13] or "",
                "supplier_error": r[14] or "",
                "delivered_robux": int(r[15] or 0),
                "first_done_time": r[16] or "",
                "paused_at": r[17] or "",
                "paid_to": r[18] or "FRIEND",
                "supplier": r[19] or "",
                "supplier_order_number": r[20] or "",
                "bf_title": r[21] or "",
                "bf_account_code": r[22] or "",
                "cost_price": int(r[23] or 0),
                "profit": int(r[24] or 0),
                "allow_buyer_partial_refund": bool(r[25]) if len(r) > 25 else False,
            }
            for r in ord_rows
        ]

        unr_chat_row = await (
            await db.execute(
                "SELECT COUNT(DISTINCT UPPER(ref_id)) FROM support_messages WHERE sender_role = 'buyer' AND COALESCE(read_by_admin, 0) = 0"
            )
        ).fetchone()
        unread_chats_count = int(unr_chat_row[0] or 0) if unr_chat_row else 0

    bshop_snap, ashop_gp_snap = await asyncio.gather(
        _get_live_bshop_plus_stock(force=True),
        _get_live_ashop_gp_stock(force=True),
    )
    return {
        "app_version": (cfg.get("app_version") or "v1.0").strip() or "v1.0",
        "today": today_stats,
        "counts": {
            "pending_checkouts": len(pending_checkouts),
            "pending_topups": len(pending_topups),
            "pending_orders": sum(1 for o in pending_orders if o["status"] in ("PENDING", "PARTIAL")),
            "pending_orders_app": sum(1 for o in pending_orders if str(o.get("source") or "").upper() == "MINIAPP"),
            "pending_orders_tg": sum(1 for o in pending_orders if str(o.get("source") or "").upper() != "MINIAPP"),
            "on_hold_orders": sum(1 for o in pending_orders if o["status"] == "ON_HOLD"),
            "unread_chats": unread_chats_count,
        },
        "bshop": {
            "configured": bool(bshop_snap.get("configured")),
            "balance_mmk": bshop_snap.get("balance_mmk"),
            "plus_online": bshop_snap.get("online"),
            "plus_available_robux": bshop_snap.get("available_robux"),
            "plus_status": bshop_snap.get("status") or "unknown",
        },
        "ashop_gp": {
            "configured": bool(ashop_gp_snap.get("configured")),
            "available_robux": ashop_gp_snap.get("available_robux"),
            "group_id": ashop_gp_snap.get("group_id"),
            "status": ashop_gp_snap.get("status") or "unknown",
        },
        "controls": _serialize_admin_controls(cfg),
        "pending_checkouts": pending_checkouts,
        "pending_topups": pending_topups,
        "pending_orders": pending_orders,
    }


@router.post("/admin/orders/{ref_id}/action")
async def admin_order_action(
    ref_id: str,
    body: AdminActionRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    uid = _require_admin_user(user)
    clean_ref = ref_id.strip().upper()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"
    actor_name = user.get("username") or user.get("full_name") or str(uid)
    act = body.action.strip().lower()
    bot = get_telegram_bot()
    if act == "done":
        ok, msg, _ = await complete_order_by_ref(bot, clean_ref, triggered_by=actor_name)
        return {"ok": bool(ok), "message": msg}
    if act == "bshop_send":
        ok, msg = await submit_order_to_bshop(bot, clean_ref)
        return {"ok": bool(ok), "message": msg}
    if act == "hold":
        ok, msg = await pause_order_timer_by_ref(ref_id=clean_ref, actor_id=uid)
        return {"ok": bool(ok), "message": msg}
    if act == "resume":
        ok, msg = await resume_held_order_by_ref(clean_ref, actor_id=uid)
        return {"ok": bool(ok), "message": msg}
    if act == "giftdone":
        if not body.giftcard_code.strip():
            raise HTTPException(status_code=400, detail="Gift card PIN code is required")
        ok, msg, _ = await complete_giftcard_order_by_ref(bot, clean_ref, body.giftcard_code.strip(), triggered_by=actor_name)
        return {"ok": bool(ok), "message": msg}
    if act == "bf_retry":
        ok, msg = await retry_failed_bf_order(bot, clean_ref, actor_id=uid)
        return {"ok": bool(ok), "message": msg}
    if act == "bf_refund":
        async with open_db() as db:
            c_row = await (
                await db.execute("SELECT COALESCE(checkout_id, '') FROM orders WHERE UPPER(ref_id) = UPPER(?) LIMIT 1", (clean_ref,))
            ).fetchone()
        cid = str((c_row[0] if c_row else "") or "").strip().upper()
        if not cid:
            return {"ok": False, "message": "Missing checkout ID for refund"}
        res = await refund_failed_bf_checkout_to_wallet(bot, cid, actor_id=uid)
        if res.get("ok"):
            return {"ok": True, "message": f"Refunded +{int(res.get('refunded_mmk', 0)):,} Ks to Wallet ({cid})"}
        return {"ok": False, "message": str(res.get("error") or "Refund failed")}
    if act == "partial_refund_wallet":
        ok, msg = await close_partial_order_with_refund(
            bot,
            ref_id=clean_ref,
            refund_mmk_override=body.refund_mmk,
            credit_to_wallet=True,
            cancel_bshop_first=True,
            actor_id=uid,
            reason=body.note.strip() or f"Admin partial close by {actor_name}",
        )
        return {"ok": bool(ok), "message": msg}
    if act == "enable_partial_refund":
        ok, msg = await enable_buyer_partial_refund_by_ref(bot, clean_ref, actor_id=uid)
        return {"ok": bool(ok), "message": msg}
    raise HTTPException(status_code=400, detail="Unsupported order action")


@router.post("/admin/controls")
async def admin_update_controls(
    body: AdminControlsRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    global _store_meta_cache, _bshop_stock_cache, _ashop_gp_stock_cache
    verify_csrf_origin(request, allow_missing=True)
    _require_admin_user(user)
    updates: list[tuple[str, str]] = []
    if body.maintenance is not None:
        updates.append(("toggle_maintenance", "1" if body.maintenance else "0"))
    if body.kpay_enabled is not None:
        updates.append(("toggle_kpay_enabled", "1" if body.kpay_enabled else "0"))
    if body.active_kpay_collector is not None:
        col = body.active_kpay_collector.strip().upper()
        if col not in ("FRIEND", "ME"):
            raise HTTPException(status_code=400, detail="Invalid collector (use FRIEND or ME)")
        updates.append(("default_payment_collector", col))
    if body.plus_in_stock is not None:
        updates.append(("toggle_plus_in_stock", "1" if body.plus_in_stock else "0"))
        updates.append(("stock_mode_plus", "in_stock" if body.plus_in_stock else "out_of_stock"))
    if body.gp_in_stock is not None:
        updates.append(("toggle_gp_in_stock", "1" if body.gp_in_stock else "0"))
        updates.append(("stock_mode_gp", "in_stock" if body.gp_in_stock else "out_of_stock"))
    if body.gc_in_stock is not None:
        updates.append(("toggle_gc_available", "1" if body.gc_in_stock else "0"))
        updates.append(("stock_mode_gc", "in_stock" if body.gc_in_stock else "out_of_stock"))
    if body.gc_500_in_stock is not None:
        updates.append(("toggle_gc_500_available", "1" if body.gc_500_in_stock else "0"))
        updates.append(("stock_mode_gc_500", "in_stock" if body.gc_500_in_stock else "out_of_stock"))
    for fld, m_key in (
        (body.stock_mode_plus, "PLUS"),
        (body.stock_mode_gp, "GROUP"),
        (body.stock_mode_gc, "GIFTCARD"),
        (body.stock_mode_gc_500, "GIFTCARD_500"),
        (body.stock_mode_bf_gp, "BF_GAMEPASS"),
    ):
        if fld is not None:
            norm_m = fld.strip().lower()
            if norm_m not in _VALID_STOCK_MODES:
                raise HTTPException(status_code=400, detail=f"Invalid stock mode: {fld}")
            mode_k, leg_k = _STOCK_MODE_KEYS[m_key]
            updates.append((mode_k, norm_m))
            if leg_k:
                updates.append((leg_k, "0" if norm_m == "out_of_stock" else "1"))
    restocked_buckets: list[str] = []
    if body.stock_qty_plus is not None:
        q = max(-1, min(10_000_000, int(body.stock_qty_plus)))
        updates.append(("stock_qty_plus", str(q)))
        if q == 0:
            updates.append(("toggle_plus_in_stock", "0"))
        elif q > 0:
            updates.append(("toggle_plus_in_stock", "1"))
            if body.stock_mode_plus is None and body.plus_in_stock is None:
                restocked_buckets.append("PLUS")
    if body.stock_qty_gp is not None:
        q = max(-1, min(10_000_000, int(body.stock_qty_gp)))
        updates.append(("stock_qty_gp", str(q)))
        if q == 0:
            updates.append(("toggle_gp_in_stock", "0"))
        elif q > 0:
            updates.append(("toggle_gp_in_stock", "1"))
            if body.stock_mode_gp is None and body.gp_in_stock is None:
                restocked_buckets.append("GROUP")
    if body.stock_qty_gc is not None:
        q = max(-1, min(100_000, int(body.stock_qty_gc)))
        updates.append(("stock_qty_gc", str(q)))
        if q == 0:
            updates.append(("toggle_gc_available", "0"))
        elif q > 0:
            updates.append(("toggle_gc_available", "1"))
            if body.stock_mode_gc is None and body.gc_in_stock is None:
                restocked_buckets.append("GIFTCARD")
    if body.stock_qty_gc_500 is not None:
        q = max(-1, min(100_000, int(body.stock_qty_gc_500)))
        updates.append(("stock_qty_gc_500", str(q)))
        if q == 0:
            updates.append(("toggle_gc_500_available", "0"))
        elif q > 0:
            updates.append(("toggle_gc_500_available", "1"))
            if body.stock_mode_gc_500 is None and body.gc_500_in_stock is None:
                restocked_buckets.append("GIFTCARD_500")
    if body.bshop_sync_plus_stock is not None:
        updates.append(("bshop_sync_plus_stock", "1" if body.bshop_sync_plus_stock else "0"))
        _bshop_stock_cache = None
    if body.ashop_sync_gp_stock is not None:
        updates.append(("ashop_sync_gp_stock", "1" if body.ashop_sync_gp_stock else "0"))
        _ashop_gp_stock_cache = None
    if body.show_delivery_etas is not None:
        updates.append(("show_delivery_etas", "1" if body.show_delivery_etas else "0"))
    for k_eta, v_eta in (
        ("eta_plus", body.eta_plus),
        ("eta_group", body.eta_group),
        ("eta_giftcard", body.eta_giftcard),
        ("eta_bf_gp", body.eta_bf_gp),
        ("eta_preorder", body.eta_preorder),
    ):
        if v_eta is not None:
            updates.append((k_eta, v_eta.strip()[:40]))
    if body.bf_gp_rate_mmk is not None and 1 <= body.bf_gp_rate_mmk <= 500:
        updates.append(("bf_gp_rate_mmk", str(int(body.bf_gp_rate_mmk))))
    if body.bf_limited_enabled is not None:
        updates.append(("bf_limited_enabled", "1" if body.bf_limited_enabled else "0"))
    if body.bf_limited_ends_at is not None:
        updates.append(("bf_limited_ends_at", body.bf_limited_ends_at.strip()[:40]))
    clear_group_cache = False
    if body.roblox_group_ids is not None:
        clean_gids = ",".join(str(g) for g in parse_roblox_group_ids(body.roblox_group_ids))
        updates.append(("roblox_group_ids", clean_gids[:1000]))
        clear_group_cache = True
    if body.group_wait_note is not None:
        updates.append(("group_wait_note", body.group_wait_note.strip()[:200]))
    if body.first_app_bonus_enabled is not None:
        updates.append(("toggle_app_first_bonus", "1" if body.first_app_bonus_enabled else "0"))
    if body.first_app_bonus_pct is not None:
        updates.append(("app_first_bonus_pct", str(max(0, min(50, int(body.first_app_bonus_pct))))))
    if body.referral_enabled is not None:
        updates.append(("toggle_referral_reward", "1" if body.referral_enabled else "0"))
    if body.review_cashback_enabled is not None:
        updates.append(("toggle_review_cashback", "1" if body.review_cashback_enabled else "0"))
    if body.review_reward_mmk is not None:
        updates.append(("review_reward_coins", str(max(0, min(10_000, int(body.review_reward_mmk))))))
    if body.tier1_rate is not None and 1 <= body.tier1_rate <= 500:
        updates.append(("tier1_rate", f"{body.tier1_rate:g}"))
    if body.tier2_rate is not None and 1 <= body.tier2_rate <= 500:
        updates.append(("tier2_rate", f"{body.tier2_rate:g}"))
    if body.tier3_rate is not None and 1 <= body.tier3_rate <= 500:
        updates.append(("tier3_rate", f"{body.tier3_rate:g}"))
    if body.plus_buy_rate is not None and 1 <= body.plus_buy_rate <= 500:
        updates.append(("plus_buy_rate", f"{body.plus_buy_rate:g}"))
    if body.gp_sell_rate is not None and 1 <= body.gp_sell_rate <= 500:
        updates.append(("gp_sell_rate", f"{body.gp_sell_rate:g}"))
    if body.gp_buy_rate is not None and 1 <= body.gp_buy_rate <= 500:
        updates.append(("gp_buy_rate", f"{body.gp_buy_rate:g}"))
    if body.gc_10_sell is not None and 1000 <= body.gc_10_sell <= 500_000:
        updates.append(("gc_10_sell", str(int(body.gc_10_sell))))
    if body.gc_10_buy is not None and 1000 <= body.gc_10_buy <= 500_000:
        updates.append(("gc_10_buy", str(int(body.gc_10_buy))))
    if body.gc_500_sell is not None and 1000 <= body.gc_500_sell <= 500_000:
        updates.append(("gc_500_sell", str(int(body.gc_500_sell))))
    if body.gc_500_buy is not None and 1000 <= body.gc_500_buy <= 500_000:
        updates.append(("gc_500_buy", str(int(body.gc_500_buy))))
    if body.bf_gp_buy_rate is not None and 0 <= body.bf_gp_buy_rate <= 500:
        updates.append(("bf_gp_buy_rate", f"{body.bf_gp_buy_rate:g}"))

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        existing_cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
        for b_key in restocked_buckets:
            mode_k, _ = _STOCK_MODE_KEYS[b_key]
            if str(existing_cfg.get(mode_k) or "").strip().lower() == "out_of_stock":
                updates.append((mode_k, "in_stock"))
        for k, v in updates:
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES (?, ?)", (k, v))
        await db.commit()
        cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())

    _store_meta_cache = None
    if clear_group_cache:
        with _rblx_group_lock:
            _rblx_group_cache.clear()
    return {"ok": True, "controls": _serialize_admin_controls(cfg)}


class AdminRobloxCookieRequest(BaseModel):
    action: str = Field(default="save")  # save | test | clear
    cookie: str = Field(default="", max_length=4000)


async def verify_ashop_roblox_cookie(cookie: str) -> dict[str, Any]:
    """
    Validates a .ROBLOSECURITY cookie against Roblox and verifies it has 'Spend group funds'
    permission on the first configured AShop own group (e.g. 574707928). Never logs or returns cookie.
    """
    clean = str(cookie or "").replace("\r", "").replace("\n", "").strip()
    if not clean or len(clean) < 20:
        return {"valid": False, "error": "Cookie looks empty or too short."}
    hdrs = {"Cookie": f".ROBLOSECURITY={clean}"}
    try:
        st_u, body_u = await roblox_http_request(
            "GET",
            "https://users.roblox.com/v1/users/authenticated",
            timeout=10,
            extra_headers=hdrs,
        )
    except Exception as exc:
        return {"valid": False, "error": f"Unable to reach Roblox auth check ({exc})."}
    if st_u != 200 or not body_u:
        return {"valid": False, "error": f"Roblox rejected cookie (HTTP {st_u})."}
    try:
        u_data = json.loads(body_u) or {}
        account_id = int(u_data.get("id") or 0)
        account_name = str(u_data.get("name") or "").strip()
        display_name = str(u_data.get("displayName") or account_name).strip()
    except Exception:
        return {"valid": False, "error": "Unexpected response from Roblox auth check."}
    if not account_id or not account_name:
        return {"valid": False, "error": "Roblox did not return an authenticated user."}

    own_gids = get_ashop_own_group_ids()
    gid = int(own_gids[0]) if own_gids else 574707928
    try:
        st_g, body_g = await roblox_http_request(
            "GET",
            f"https://economy.roblox.com/v1/groups/{gid}/users-payout-eligibility?userIds={account_id}",
            timeout=10,
            extra_headers=hdrs,
        )
    except Exception as exc:
        return {"valid": False, "account_name": account_name, "account_id": account_id, "error": f"Signed in as @{account_name}, but group check failed ({exc})."}

    if st_g == 200 and body_g:
        try:
            g_data = json.loads(body_g) or {}
            if "usersGroupPayoutEligibility" in g_data:
                return {
                    "valid": True,
                    "account_id": account_id,
                    "account_name": account_name,
                    "display_name": display_name,
                    "group_id": gid,
                }
        except Exception:
            pass
    return {
        "valid": False,
        "account_id": account_id,
        "account_name": account_name,
        "error": f"Signed in as @{account_name}, but this account lacks 'Spend group funds' permission in Group #{gid} (HTTP {st_g}).",
    }


@router.post("/admin/roblox-cookie")
async def admin_manage_roblox_cookie(
    body: AdminRobloxCookieRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    global _roblox_cookie_alert_ts, _ashop_gp_stock_cache
    verify_csrf_origin(request, allow_missing=True)
    _require_admin_user(user)
    act = (body.action or "save").strip().lower()
    if act not in ("save", "test", "clear"):
        raise HTTPException(status_code=400, detail="Invalid action (use save, test, or clear)")

    if act == "clear":
        set_ashop_roblox_cookie("")
        with _group_elig_lock:
            _group_elig_cache.clear()
        _roblox_cookie_alert_ts = 0.0
        _ashop_gp_stock_cache = None
        return {"ok": True, "configured": False, "message": "Roblox cookie cleared."}

    if act == "test":
        existing = get_ashop_roblox_cookie()
        if not existing:
            return {"ok": False, "configured": False, "message": "No Roblox cookie configured."}
        res = await verify_ashop_roblox_cookie(existing)
        return {
            "ok": bool(res.get("valid")),
            "configured": True,
            **{k: v for k, v in res.items() if k != "valid"},
            "message": (
                f"Active & verified for @{res['account_name']} (Group #{res['group_id']})"
                if res.get("valid")
                else str(res.get("error") or "Cookie invalid")
            ),
        }

    # act == "save"
    candidate = (body.cookie or "").replace("\r", "").replace("\n", "").strip()
    if not candidate:
        raise HTTPException(status_code=400, detail="Paste a .ROBLOSECURITY cookie first.")
    res = await verify_ashop_roblox_cookie(candidate)
    if not res.get("valid"):
        raise HTTPException(status_code=400, detail=str(res.get("error") or "Invalid Roblox cookie."))

    set_ashop_roblox_cookie(candidate)
    with _group_elig_lock:
        _group_elig_cache.clear()
    _roblox_cookie_alert_ts = 0.0
    _ashop_gp_stock_cache = None
    return {
        "ok": True,
        "configured": True,
        "account_name": res["account_name"],
        "account_id": res["account_id"],
        "group_id": res["group_id"],
        "message": f"Verified & saved cookie for @{res['account_name']} (Group #{res['group_id']})",
    }


async def _load_receipt_image_bytes(local_path: str, tg_file_id: str) -> bytes | None:
    lp = (local_path or "").strip()
    if lp and os.path.isfile(lp):
        try:
            with open(lp, "rb") as f:
                data = f.read(10 * 1024 * 1024 + 1)
            if len(data) <= 10 * 1024 * 1024 and data:
                return data
        except Exception:
            pass
    fid = (tg_file_id or "").strip()
    if fid and fid != "staged":
        data = await _fetch_tg_file_bytes(fid)
        if data and len(data) <= 10 * 1024 * 1024:
            return data
    return None


@router.get("/admin/receipts/{receipt_id}/image")
async def admin_get_checkout_receipt_image(
    receipt_id: int,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> Response:
    _require_admin_user(user)
    async with open_db() as db:
        row = await (
            await db.execute(
                "SELECT COALESCE(local_staging_path, ''), COALESCE(tg_file_id, '') FROM miniapp_receipts WHERE id = ? LIMIT 1",
                (int(receipt_id),),
            )
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Receipt not found")
    img_bytes = await _load_receipt_image_bytes(row[0], row[1])
    if not img_bytes:
        raise HTTPException(status_code=404, detail="Receipt image unavailable")
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/admin/topups/{topup_id}/image")
async def admin_get_topup_receipt_image(
    topup_id: str,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> Response:
    _require_admin_user(user)
    async with open_db() as db:
        row = await (
            await db.execute(
                "SELECT COALESCE(local_staging_path, ''), COALESCE(receipt_file_id, '') FROM wallet_topups WHERE UPPER(topup_id) = ? LIMIT 1",
                (topup_id.strip().upper(),),
            )
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Top-up not found")
    img_bytes = await _load_receipt_image_bytes(row[0], row[1])
    if not img_bytes:
        raise HTTPException(status_code=404, detail="Top-up receipt image unavailable")
    return Response(
        content=img_bytes,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/admin/metrics")
async def admin_ops_metrics(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    _require_admin_user(user)
    now_dt = now_mmt()
    day_keys = [(now_dt - datetime.timedelta(days=i)).strftime("%Y-%m-%d") for i in range(6, -1, -1)]
    today_key = day_keys[-1]
    start_7d = day_keys[0]

    async with open_db() as db:
        daily_rows = await (
            await db.execute(
                """
                SELECT substr(COALESCE(end_time, start_time), 1, 10) AS d,
                       COUNT(*),
                       COALESCE(SUM(sale_price), 0),
                       COALESCE(SUM(sale_price - cost_price), 0),
                       COALESCE(SUM(CASE WHEN COALESCE(method, 'PLUS') NOT IN ('GIFTCARD', 'BLOXFRUIT', 'BF_GAMEPASS') THEN robux_amount ELSE 0 END), 0)
                FROM orders
                WHERE status = 'COMPLETED'
                  AND substr(COALESCE(end_time, start_time), 1, 10) >= ?
                GROUP BY d
                """,
                (start_7d,),
            )
        ).fetchall()
        daily_map = {
            str(r[0]): {
                "date": str(r[0]),
                "orders_count": int(r[1] or 0),
                "sales_mmk": int(r[2] or 0),
                "profit_mmk": int(r[3] or 0),
                "robux_sold": int(r[4] or 0),
            }
            for r in daily_rows
        }
        daily_breakdown = [
            daily_map.get(dk, {"date": dk, "orders_count": 0, "sales_mmk": 0, "profit_mmk": 0, "robux_sold": 0})
            for dk in day_keys
        ]
        today_m = daily_breakdown[-1]
        new_today_r = await (
            await db.execute(
                "SELECT COUNT(*) FROM customers WHERE substr(COALESCE(first_order_at, ''), 1, 10) = ?",
                (today_key,),
            )
        ).fetchone()
        new_7d_r = await (
            await db.execute(
                "SELECT COUNT(*) FROM customers WHERE substr(COALESCE(first_order_at, ''), 1, 10) >= ?",
                (start_7d,),
            )
        ).fetchone()
        ha_rows = await (
            await db.execute(
                """
                SELECT TRIM(heard_about) AS src, COUNT(*) AS cnt
                FROM customers
                WHERE COALESCE(TRIM(heard_about), '') != ''
                GROUP BY src
                ORDER BY cnt DESC
                LIMIT 6
                """
            )
        ).fetchall()
        chk_c = int((await (await db.execute("SELECT COUNT(*) FROM miniapp_checkouts WHERE status = 'PENDING_REVIEW'")).fetchone())[0] or 0)
        top_c = int((await (await db.execute("SELECT COUNT(*) FROM wallet_topups WHERE status = 'PENDING_REVIEW'")).fetchone())[0] or 0)
        ord_c = int((await (await db.execute("SELECT COUNT(*) FROM orders WHERE status IN ('PENDING', 'PARTIAL')")).fetchone())[0] or 0)
        unr_c = int((await (await db.execute("SELECT COUNT(DISTINCT UPPER(ref_id)) FROM support_messages WHERE sender_role = 'buyer' AND COALESCE(read_by_admin, 0) = 0")).fetchone())[0] or 0)

    return {
        "today": {**today_m, "new_users": int(new_today_r[0] or 0) if new_today_r else 0},
        "last_7d": {
            "orders_count": sum(d["orders_count"] for d in daily_breakdown),
            "sales_mmk": sum(d["sales_mmk"] for d in daily_breakdown),
            "profit_mmk": sum(d["profit_mmk"] for d in daily_breakdown),
            "robux_sold": sum(d["robux_sold"] for d in daily_breakdown),
            "new_users": int(new_7d_r[0] or 0) if new_7d_r else 0,
        },
        "daily_breakdown": daily_breakdown,
        "pending_counts": {
            "approvals_checkouts": chk_c,
            "approvals_topups": top_c,
            "pending_orders": ord_c,
            "unread_chats": unr_c,
        },
        "heard_about_top": [{"source": str(r[0]), "count": int(r[1] or 0)} for r in ha_rows],
    }


@router.get("/admin/customers")
async def admin_search_customers(
    q: str = Query(default="", max_length=80),
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    _require_admin_user(user)
    clean_q = q.strip().lstrip("@")
    async with open_db() as db:
        if not clean_q:
            rows = await (
                await db.execute(
                    """
                    SELECT tg_user_id, COALESCE(full_name, ''), COALESCE(username, ''),
                           COALESCE(wallet_balance_mmk, 0), COALESCE(total_orders, 0),
                           COALESCE(total_spent_mmk, 0), COALESCE(referral_code, ''),
                           COALESCE(heard_about, ''), COALESCE(first_order_at, '')
                    FROM customers
                    ORDER BY total_spent_mmk DESC, tg_user_id DESC
                    LIMIT 20
                    """
                )
            ).fetchall()
        else:
            like = f"%{clean_q}%"
            uid_exact = int(clean_q) if clean_q.isdigit() else -1
            rows = await (
                await db.execute(
                    """
                    SELECT DISTINCT c.tg_user_id, COALESCE(c.full_name, ''), COALESCE(c.username, ''),
                           COALESCE(c.wallet_balance_mmk, 0), COALESCE(c.total_orders, 0),
                           COALESCE(c.total_spent_mmk, 0), COALESCE(c.referral_code, ''),
                           COALESCE(c.heard_about, ''), COALESCE(c.first_order_at, '')
                    FROM customers c
                    LEFT JOIN miniapp_saved_roblox s ON s.tg_user_id = c.tg_user_id
                    WHERE c.tg_user_id = ?
                       OR LOWER(COALESCE(c.username, '')) LIKE LOWER(?)
                       OR LOWER(COALESCE(c.full_name, '')) LIKE LOWER(?)
                       OR LOWER(COALESCE(c.custom_display_name, '')) LIKE LOWER(?)
                       OR LOWER(COALESCE(s.roblox_username, '')) LIKE LOWER(?)
                    ORDER BY c.total_spent_mmk DESC
                    LIMIT 20
                    """,
                    (uid_exact, like, like, like, like),
                )
            ).fetchall()

        results = []
        for r in rows:
            cuid = int(r[0])
            ref_cnt_r = await (
                await db.execute("SELECT COUNT(*) FROM customers WHERE referred_by = ?", (cuid,))
            ).fetchone()
            ord_rows = await (
                await db.execute(
                    """
                    SELECT ref_id, status, method, sale_price, robux_amount, COALESCE(start_time, '')
                    FROM orders
                    WHERE customer_chat_id = ?
                    ORDER BY start_time DESC LIMIT 5
                    """,
                    (cuid,),
                )
            ).fetchall()
            results.append({
                "tg_user_id": cuid,
                "full_name": r[1] or "",
                "tg_username": r[2] or "",
                "wallet_balance_mmk": int(r[3] or 0),
                "total_orders": int(r[4] or 0),
                "total_spent_mmk": int(r[5] or 0),
                "referral_code": r[6] or "",
                "referral_count": int(ref_cnt_r[0] or 0) if ref_cnt_r else 0,
                "heard_about": r[7] or "",
                "member_since": r[8] or "",
                "recent_orders": [
                    {
                        "ref_id": o[0],
                        "status": o[1],
                        "method": o[2] or "PLUS",
                        "sale_price": int(o[3] or 0),
                        "robux_amount": int(o[4] or 0),
                        "start_time": o[5] or "",
                    }
                    for o in ord_rows
                ],
            })
    return {"customers": results}


@router.post("/admin/backup")
async def admin_trigger_backup(
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    _require_admin_user(user)
    bot = get_telegram_bot()
    if bot is None:
        raise HTTPException(status_code=503, detail="Telegram bot is not ready")
    target_gid = await get_backup_chat_id() or ADMIN_USER_ID
    if not target_gid:
        raise HTTPException(status_code=400, detail="No backup group configured")
    backup_path, size_bytes = await create_online_db_backup()
    try:
        keep_n = max(1, int(await get_config("auto_backup_keep_count", "14") or 14))
        prune_old_backups(os.path.dirname(backup_path), keep_count=keep_n)
        ts_lbl = now_mmt().strftime("%Y-%m-%d %H:%M:%S MMT")
        with open(backup_path, "rb") as f:
            await bot.send_document(
                chat_id=target_gid,
                document=f,
                filename=os.path.basename(backup_path),
                caption=(
                    f"🗄️ <b>AShop Database Backup (Manual App Trigger)</b>\n"
                    f"🕒 Time: <code>{ts_lbl}</code>\n"
                    f"📦 Size: <code>{size_bytes / 1024:.1f} KB</code>"
                ),
                parse_mode="HTML",
            )
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Backup send failed: {exc}")
    return {"ok": True, "group_id": int(target_gid), "size_kb": round(size_bytes / 1024, 1)}


class PushSubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=12, max_length=1000)
    p256dh: str = Field(..., min_length=16, max_length=256)
    auth: str = Field(..., min_length=12, max_length=128)


class PushUnsubscribeRequest(BaseModel):
    endpoint: str = Field(..., min_length=12, max_length=1000)


@router.get("/push/vapid-key")
async def get_push_vapid_key() -> dict[str, str]:
    from web_push import get_or_create_vapid_keys
    _, pub_b64 = await get_or_create_vapid_keys()
    return {"public_key": pub_b64}


@router.post("/push/subscribe")
async def subscribe_web_push(
    body: PushSubscribeRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    uid = int(user["id"])
    ep = body.endpoint.strip()
    if not ep.startswith("https://"):
        raise HTTPException(status_code=400, detail="Push endpoint must use HTTPS")
    ua = str(request.headers.get("user-agent") or "")[:240]
    now_iso = now_mmt_iso()
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            """
            INSERT INTO push_subscriptions (tg_user_id, endpoint, p256dh, auth, user_agent, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(endpoint) DO UPDATE SET
                tg_user_id = excluded.tg_user_id,
                p256dh = excluded.p256dh,
                auth = excluded.auth,
                user_agent = excluded.user_agent,
                updated_at = excluded.updated_at
            """,
            (uid, ep, body.p256dh.strip(), body.auth.strip(), ua, now_iso, now_iso),
        )
        # Keep at most 5 devices per user
        await db.execute(
            """
            DELETE FROM push_subscriptions
            WHERE tg_user_id = ?
              AND id NOT IN (
                  SELECT id FROM push_subscriptions WHERE tg_user_id = ? ORDER BY updated_at DESC, id DESC LIMIT 5
              )
            """,
            (uid, uid),
        )
        await db.commit()
    return {"ok": True}


@router.post("/push/unsubscribe")
async def unsubscribe_web_push(
    body: PushUnsubscribeRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    uid = int(user["id"])
    async with open_db() as db:
        await db.execute(
            "DELETE FROM push_subscriptions WHERE tg_user_id = ? AND endpoint = ?",
            (uid, body.endpoint.strip()),
        )
        await db.commit()
    return {"ok": True}

