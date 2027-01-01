"""
Lightweight read-only FastAPI bridge for AShop Myanmar storefront (`ashopmyanmar.com`).
Reads SQLite (`ashop_orders.db`) in WAL + read-only URI mode with a 30s TTL cache.
Strictly omits all customer PII, Telegram IDs, KPay txn IDs, and internal cost/profit data.
"""

from __future__ import annotations

from collections import OrderedDict
import asyncio
import concurrent.futures
from datetime import datetime, timezone
import json
import os
import re
import sqlite3
import statistics
import threading
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
import httpx

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("ASHOP_DB_PATH") or os.getenv("DB_PATH") or os.path.join(BASE_DIR, "ashop_orders.db")
CACHE_TTL_SEC = 30.0

ALLOWED_ORIGINS = [
    "https://ashopmyanmar.com",
    "https://www.ashopmyanmar.com",
    "https://app.ashopmyanmar.com",
    "https://staging-app.ashopmyanmar.com",
    "http://localhost:3000",
    "http://localhost:4173",
    "http://localhost:5173",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:4173",
    "http://127.0.0.1:5173",
]

_ORDER_REF_RE = re.compile(r"^#?(ORD-\d{8}-\d+)$", re.IGNORECASE)
_cache_lock = threading.Lock()
_ttl_cache: dict[str, tuple[float, Any]] = {}

# Bounded LRU cache for Roblox CDN avatar URLs (~110-byte strings, ~50 KB total RAM)
_AVATAR_URL_CACHE_MAX = 128
_AVATAR_POS_TTL_SEC = 6 * 3600.0
_AVATAR_NEG_TTL_SEC = 300.0
_avatar_url_lock = threading.Lock()
_avatar_url_cache: OrderedDict[str, tuple[str | None, float]] = OrderedDict()

_ROBLOX_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

from miniapp_auth import SlidingWindowRateLimiter

_public_rl = SlidingWindowRateLimiter(max_keys=2048)


def _check_public_rl(request_ip: str, bucket: str, limit: int = 30, window_sec: float = 60.0) -> None:
    ip = (request_ip or "").strip() or "unknown"
    if not _public_rl.check(0, f"{bucket}:{ip}", limit=limit, window_sec=int(window_sec)):
        raise HTTPException(status_code=429, detail="Too many requests. Please slow down.")


app = FastAPI(
    title="AShop Myanmar Public Storefront API",
    version="1.2.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

_ALLOW_DEV_CORS = os.getenv("ALLOW_DEV_CORS", "0").strip().lower() in ("1", "true", "yes")
_cors_regex = (
    r"^https?://(localhost|127\.0\.0\.1|192\.168\.\d+\.\d+|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+)(:\d+)?$"
    if _ALLOW_DEV_CORS
    else None
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=_cors_regex,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Accept", "Content-Type", "Authorization"],
    max_age=600,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)

from miniapp_api import router as miniapp_router
from web_auth import router as web_auth_router
from config_db import log_app_event

app.include_router(miniapp_router)
app.include_router(web_auth_router)


@app.middleware("http")
async def _telemetry_middleware(request: Request, call_next):
    path = request.url.path or ""
    method = request.method or ""
    try:
        response = await call_next(request)
    except Exception as exc:
        if path.startswith("/api/"):
            await log_app_event(
                "api_500_error",
                level="error",
                detail={"path": path[:120], "method": method, "error_type": type(exc).__name__, "error": str(exc)[:240]},
            )
        raise
    if path.startswith(("/api/miniapp/", "/api/auth/")):
        sc = int(response.status_code or 0)
        if sc >= 500 or sc in (409, 429):
            await log_app_event(
                "api_http_error" if sc >= 500 else "api_http_warn",
                level="error" if sc >= 500 else "warn",
                detail={"path": path[:120], "method": method, "status": sc},
            )
    return response


def _get_ro_connection() -> sqlite3.Connection:
    abs_path = os.path.abspath(DB_PATH)
    uri = f"file:{abs_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -2000")
    return conn


def _cache_get(key: str) -> tuple[bool, Any]:
    now = time.monotonic()
    with _cache_lock:
        entry = _ttl_cache.get(key)
        if entry and (now - entry[0]) < CACHE_TTL_SEC:
            return True, entry[1]
    return False, None


def _cache_set(key: str, value: Any) -> Any:
    now = time.monotonic()
    with _cache_lock:
        if len(_ttl_cache) > 64:
            expired_keys = [k for k, (ts, _) in _ttl_cache.items() if (now - ts) >= CACHE_TTL_SEC]
            for k in expired_keys:
                _ttl_cache.pop(k, None)
        _ttl_cache[key] = (now, value)
    return value


def _extract_primary_roblox_username(raw: str) -> str:
    if not raw:
        return ""
    s = raw.strip()
    if s.upper() == "N/A" or s.startswith("$"):
        return ""
    if ":" in s and "," in s:
        s = s.split(",", 1)[0].split(":", 1)[0].strip()
    elif ":" in s:
        s = s.split(":", 1)[0].strip()
    s = s.lstrip("@").strip()
    if not re.match(r"^[a-zA-Z0-9_]{3,20}$", s):
        return ""
    return s


_http_client_lock = threading.Lock()
_shared_httpx_client: httpx.Client | None = None


def _get_shared_httpx_client() -> httpx.Client:
    """Returns a bounded keep-alive httpx client for storefront Roblox lookups."""
    global _shared_httpx_client
    with _http_client_lock:
        if _shared_httpx_client is None or _shared_httpx_client.is_closed:
            _shared_httpx_client = httpx.Client(
                timeout=httpx.Timeout(3.0, connect=2.0),
                limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
                follow_redirects=True,
                headers={"User-Agent": _ROBLOX_UA, "Accept": "application/json"},
            )
        return _shared_httpx_client


def _roblox_json(method: str, url: str, body: dict | None = None, timeout: float = 2.5) -> dict | None:
    try:
        client = _get_shared_httpx_client()
        resp = client.request(method.upper(), url, json=body, timeout=timeout)
        if resp.status_code != 200 or not resp.content:
            return None
        return resp.json()
    except Exception:
        return None


def _resolve_roblox_avatar_url(raw_username: str) -> str | None:
    clean = _extract_primary_roblox_username(raw_username)
    if not clean:
        return None

    key = clean.lower()
    now = time.monotonic()
    with _avatar_url_lock:
        cached = _avatar_url_cache.get(key)
        if cached is not None:
            url_val, ts = cached
            ttl = _AVATAR_POS_TTL_SEC if url_val else _AVATAR_NEG_TTL_SEC
            if (now - ts) < ttl:
                _avatar_url_cache.move_to_end(key)
                return url_val
            _avatar_url_cache.pop(key, None)

    url_out: str | None = None
    u_data = _roblox_json(
        "POST",
        "https://users.roblox.com/v1/usernames/users",
        {"usernames": [clean], "excludeBannedUsers": False},
        timeout=2.5,
    )
    users = (u_data or {}).get("data") or []
    if users and users[0].get("id"):
        uid = users[0]["id"]
        t_data = _roblox_json(
            "GET",
            f"https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds={uid}&size=150x150&format=Png&isCircular=false",
            timeout=2.5,
        )
        thumbs = (t_data or {}).get("data") or []
        if thumbs and thumbs[0].get("imageUrl"):
            url_out = str(thumbs[0]["imageUrl"])

    with _avatar_url_lock:
        _avatar_url_cache[key] = (url_out, time.monotonic())
        _avatar_url_cache.move_to_end(key)
        while len(_avatar_url_cache) > _AVATAR_URL_CACHE_MAX:
            _avatar_url_cache.popitem(last=False)

    return url_out


def _censor_roblox_name(username: str) -> str:
    if not username or username.strip().upper() == "N/A":
        return "@Player***"
    raw = username.strip()
    if raw.upper() == "GIFT_CARD" or raw.startswith("$") or "Gift Card" in raw:
        return "Gift Card Buyer"
    if ":" in raw and "," in raw:
        first = raw.split(",", 1)[0].split(":", 1)[0].strip()
        raw = first or "Player"
    elif ":" in raw:
        raw = raw.split(":", 1)[0].strip()
    clean = raw.lstrip("@")
    if len(clean) <= 3:
        return f"@{clean[0]}***"
    return f"@{clean[:3]}***"


def _mask_reviewer_display(full_name: str, username: str) -> str:
    candidate = "".join(ch for ch in (full_name or "") if ch.isalnum() or ch.isspace()).strip()
    if candidate:
        parts = candidate.split()
        if len(parts) >= 2 and parts[1] and parts[1][0].isalnum():
            return f"{parts[0]} {parts[1][0]}."
        if len(candidate) <= 3:
            return f"{candidate[0]}**"
        return f"{candidate[:3]}***"
    clean_u = (username or "").strip().lstrip("@")
    if clean_u:
        return f"@{clean_u[:3]}***" if len(clean_u) > 3 else f"@{clean_u[0]}***"
    return "AShop Buyer"


def _initials_from_label(label: str) -> str:
    letters = [ch for ch in label.upper() if ch.isalnum()]
    if len(letters) >= 2:
        return f"{letters[0]}{letters[1]}"
    if len(letters) == 1:
        return f"{letters[0]}S"
    return "AS"


def _mask_ref(ref_id: str) -> str:
    clean = (ref_id or "").strip().lstrip("#")
    parts = clean.split("-")
    if len(parts) >= 3:
        return f"#ORD-••••-{parts[-1]}"
    if len(clean) >= 4:
        return f"#ORD-••••-{clean[-4:]}"
    return "#ORD-••••"


def _normalize_public_ref(ref_id: str) -> str:
    clean = (ref_id or "").strip()
    return clean if clean.startswith("#") else f"#{clean}"


def _format_method(method: str | None) -> tuple[str, str]:
    m = (method or "GROUP").strip().upper()
    if m == "PLUS":
        return "plus", "Plus Transfer"
    if m == "GIFTCARD":
        return "giftcard", "Gift Card"
    if m == "BLOXFRUIT":
        return "bloxfruit", "Blox Fruits"
    return "group", "Group Payout"


def _format_order_item_label(method_key: str, raw_amount: int) -> str:
    if method_key == "giftcard":
        amt = int(raw_amount or 0)
        if 1 <= amt <= 20:
            return "$10 Gift Card" if amt == 1 else f"{amt}× $10 Card"
        rbx = amt if amt > 0 else 1000
        if rbx % 100 == 0:
            return f"${rbx // 100} Gift Card"
        return f"Gift Card ({rbx:,} R$)"
    return f"{int(raw_amount or 0):,} R$"


from zoneinfo import ZoneInfo

_MYANMAR_TZ = ZoneInfo("Asia/Yangon")


def _format_date_label(iso_str: str | None) -> str:
    if not iso_str or not iso_str.strip():
        return "Recent"
    try:
        raw = iso_str.strip()
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None or dt.utcoffset() is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_MYANMAR_TZ).strftime("%b %d, %Y")
    except ValueError:
        return iso_str[:10]


def _relative_time_labels(iso_str: str | None) -> tuple[str, str]:
    if not iso_str or not iso_str.strip():
        return "Recently", "မကြာသေးမီက"
    try:
        raw = iso_str.strip()
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None or dt.utcoffset() is None:
            dt = dt.replace(tzinfo=timezone.utc)
        local_dt = dt.astimezone(_MYANMAR_TZ)
        now_local = datetime.now(timezone.utc).astimezone(_MYANMAR_TZ)
        days = max(0, (now_local.date() - local_dt.date()).days)
        if days == 0:
            return "Today", "ယနေ့"
        if days == 1:
            return "1d ago", "လွန်ခဲ့သော ၁ ရက်"
        if days < 7:
            return f"{days}d ago", f"လွန်ခဲ့သော {days} ရက်"
        weeks = max(1, days // 7)
        return f"{weeks}w ago", f"လွန်ခဲ့သော {weeks} ပတ်"
    except ValueError:
        return "Recently", "မကြာသေးမီက"


def _read_config_map(conn: sqlite3.Connection) -> dict[str, str]:
    cur = conn.execute("SELECT key, value FROM bot_config")
    return {row["key"]: row["value"] for row in cur.fetchall()}


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def _column_exists(conn: sqlite3.Connection, table_name: str, col_name: str) -> bool:
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return any(r[1] == col_name for r in rows)


def _safe_float(val: str | None, default: float) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


@app.get("/api/health")
def health() -> dict[str, str]:
    try:
        conn = _get_ro_connection()
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return {"status": "ok", "db": "connected"}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"database unavailable: {type(exc).__name__}")


@app.get("/api/stats")
def get_stats() -> dict[str, Any]:
    hit, cached = _cache_get("stats")
    if hit:
        return cached

    conn = _get_ro_connection()
    try:
        ord_row = conn.execute(
            """
            SELECT
                COUNT(*) AS completed_orders,
                COALESCE(SUM(CASE WHEN COALESCE(method, 'GROUP') != 'GIFTCARD' THEN robux_amount ELSE 0 END), 0) AS total_robux
            FROM orders
            WHERE status = 'COMPLETED'
            """
        ).fetchone()

        has_exclude = _column_exists(conn, "orders", "exclude_timer")
        dur_where = (
            "status = 'COMPLETED' AND duration_seconds > 0 AND duration_seconds < 86400 AND COALESCE(exclude_timer, 0) = 0"
            if has_exclude
            else "status = 'COMPLETED' AND duration_seconds > 0 AND duration_seconds < 86400"
        )
        dur_rows = conn.execute(
            f"SELECT duration_seconds FROM orders WHERE {dur_where} ORDER BY COALESCE(end_time, start_time) DESC LIMIT 100"
        ).fetchall()
        durations = [int(r["duration_seconds"]) for r in dur_rows if r["duration_seconds"]]
        median_sec = float(statistics.median(durations)) if durations else 300.0
        median_minutes = max(1, int(round(median_sec / 60.0)))

        review_count = 0
        avg_rating = 4.9
        if _table_exists(conn, "reviews"):
            rev_row = conn.execute(
                """
                SELECT
                    COUNT(*) AS review_count,
                    COALESCE(AVG(stars), 4.9) AS avg_rating
                FROM reviews
                WHERE is_public = 1 AND stars >= 4
                """
            ).fetchone()
            review_count = int(rev_row["review_count"] or 0)
            if review_count > 0:
                avg_rating = round(float(rev_row["avg_rating"] or 4.9), 1)

        if review_count == 0 and _table_exists(conn, "customers"):
            cust_rev = conn.execute(
                """
                SELECT
                    COUNT(*) AS review_count,
                    COALESCE(AVG(vouch_stars), 4.9) AS avg_rating
                FROM customers
                WHERE has_vouched = 1 AND vouch_stars >= 4
                """
            ).fetchone()
            review_count = int(cust_rev["review_count"] or 0)
            if review_count > 0:
                avg_rating = round(float(cust_rev["avg_rating"] or 4.9), 1)

        cfg = _read_config_map(conn)
    finally:
        conn.close()

    completed_orders = int(ord_row["completed_orders"] or 0)
    total_robux = int(ord_row["total_robux"] or 0)
    telegram_vouch_count = max(400, int(round(_safe_float(cfg.get("vouch_comment_count"), 400))))

    payload = {
        "completed_orders": completed_orders,
        "total_robux": total_robux,
        "avg_rating": avg_rating,
        "review_count": review_count,
        "median_delivery_minutes": median_minutes,
        "avg_delivery_minutes": median_minutes,
        "telegram_vouch_count": telegram_vouch_count,
        "rates": {
            "plus_tiered": cfg.get("toggle_plus_tiered", "1") == "1",
            "tier1": _safe_float(cfg.get("tier1_rate"), 59.0),
            "tier2": _safe_float(cfg.get("tier2_rate"), 58.0),
            "tier3": _safe_float(cfg.get("tier3_rate"), 57.0),
            "group": _safe_float(cfg.get("gp_sell_rate"), 46.0),
            "giftcard_10_mmk": int(round(_safe_float(cfg.get("gc_10_sell"), 58000))),
            "giftcard_500_mmk": int(round(_safe_float(cfg.get("gc_500_sell"), 35000))),
            "giftcard_1000_available": (
                cfg.get("toggle_gc_available", "1") == "1"
                and str(cfg.get("stock_mode_gc", "in_stock") or "in_stock").strip().lower() != "out_of_stock"
            ),
            "giftcard_500_available": (
                cfg.get("toggle_gc_500_available", "1") == "1"
                and str(cfg.get("stock_mode_gc_500", "in_stock") or "in_stock").strip().lower() != "out_of_stock"
            ),
            "giftcard_available": (
                (
                    cfg.get("toggle_gc_available", "1") == "1"
                    and str(cfg.get("stock_mode_gc", "in_stock") or "in_stock").strip().lower() != "out_of_stock"
                )
                or (
                    cfg.get("toggle_gc_500_available", "1") == "1"
                    and str(cfg.get("stock_mode_gc_500", "in_stock") or "in_stock").strip().lower() != "out_of_stock"
                )
            ),
        },
    }
    return _cache_set("stats", payload)


@app.get("/api/recent-orders")
def get_recent_orders(limit: int = Query(default=9, ge=1, le=12)) -> dict[str, Any]:
    cache_key = f"recent_orders:{limit}"
    hit, cached = _cache_get(cache_key)
    if hit:
        return cached

    conn = _get_ro_connection()
    try:
        rows = conn.execute(
            """
            SELECT ref_id, roblox_user, robux_amount, sale_price, method, end_time, start_time
            FROM orders
            WHERE status = 'COMPLETED'
              AND robux_amount > 0
              AND sale_price > 0
            ORDER BY COALESCE(end_time, start_time) DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    finally:
        conn.close()

    avatar_targets: list[str] = []
    seen_clean: set[str] = set()
    for row in rows:
        method_key, _ = _format_method(row["method"])
        if method_key == "giftcard":
            continue
        clean = _extract_primary_roblox_username(row["roblox_user"] or "")
        if clean and clean.lower() not in seen_clean:
            seen_clean.add(clean.lower())
            avatar_targets.append(clean)

    avatar_map: dict[str, str | None] = {}
    if avatar_targets:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)
        try:
            futs = {pool.submit(_resolve_roblox_avatar_url, uname): uname.lower() for uname in avatar_targets}
            done, _ = concurrent.futures.wait(futs.keys(), timeout=3.0)
            for fut in done:
                key = futs[fut]
                try:
                    avatar_map[key] = fut.result()
                except Exception:
                    avatar_map[key] = None
        finally:
            pool.shutdown(wait=False)

    orders = []
    for row in rows:
        method_key, method_label = _format_method(row["method"])
        rbx = int(row["robux_amount"] or 0)
        mmk = int(row["sale_price"] or 0)
        pub_ref = _normalize_public_ref(row["ref_id"])
        clean_u = _extract_primary_roblox_username(row["roblox_user"] or "")
        avatar_url = None if (method_key == "giftcard" or not clean_u) else avatar_map.get(clean_u.lower())
        orders.append(
            {
                "id": pub_ref.lstrip("#").lower(),
                "username": _censor_roblox_name(row["roblox_user"] or ""),
                "robux": _format_order_item_label(method_key, rbx),
                "robuxRaw": rbx,
                "mmk": f"{mmk:,} MMK",
                "method": method_label,
                "ref": pub_ref,
                "dateLabel": _format_date_label(row["end_time"] or row["start_time"]),
                "avatarUrl": avatar_url,
            }
        )

    return _cache_set(cache_key, {"orders": orders})


@app.get("/api/reviews")
def get_reviews(limit: int = Query(default=24, ge=1, le=50)) -> dict[str, Any]:
    cache_key = f"reviews:{limit}"
    hit, cached = _cache_get(cache_key)
    if hit:
        return cached

    conn = _get_ro_connection()
    try:
        rows = []
        if _table_exists(conn, "reviews"):
            rows = conn.execute(
                """
                SELECT
                    r.id,
                    r.ref_id,
                    r.username,
                    r.full_name,
                    r.stars,
                    r.review_text,
                    r.created_at,
                    o.roblox_user,
                    o.method,
                    o.robux_amount,
                    o.sale_price
                FROM reviews r
                LEFT JOIN orders o
                  ON REPLACE(UPPER(o.ref_id), '#', '') = REPLACE(UPPER(r.ref_id), '#', '')
                WHERE r.is_public = 1
                  AND r.stars >= 4
                ORDER BY r.created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        if not rows and _table_exists(conn, "customers"):
            cust_rows = conn.execute(
                """
                SELECT
                    tg_user_id,
                    username,
                    full_name,
                    roblox_usernames,
                    vouch_stars,
                    vouch_text,
                    COALESCE(last_vouched_at, last_order_at) AS created_at
                FROM customers
                WHERE has_vouched = 1
                  AND vouch_stars >= 4
                  AND TRIM(COALESCE(vouch_text, '')) != ''
                ORDER BY COALESCE(last_vouched_at, last_order_at) DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            items = []
            for idx, row in enumerate(cust_rows, start=1):
                display_name = _mask_reviewer_display(row["full_name"] or "", row["username"] or "")
                rel_en, rel_my = _relative_time_labels(row["created_at"])
                rblx = (row["roblox_usernames"] or "").split(",")[0].strip()
                items.append(
                    {
                        "id": f"cust-rev-{idx}",
                        "buyerHandle": display_name,
                        "maskedUsername": _censor_roblox_name(rblx or display_name),
                        "initials": _initials_from_label(display_name),
                        "relativeTimeEn": rel_en,
                        "relativeTimeMy": rel_my,
                        "rating": int(row["vouch_stars"] or 5),
                        "methodType": "plus",
                        "methodTag": "VERIFIED BUYER",
                        "methodLabel": "Plus Transfer",
                        "robuxAmount": "Verified",
                        "robuxRaw": 0,
                        "mmkAmount": "KBZPay",
                        "maskedRef": "#ORD-••••-VERIFIED",
                        "fullRef": "#ORD-VERIFIED",
                        "dateLabel": _format_date_label(row["created_at"]),
                        "comment": (row["vouch_text"] or "").strip(),
                    }
                )
            return _cache_set(cache_key, {"reviews": items})
    finally:
        conn.close()

    items = []
    for row in rows:
        display_name = _mask_reviewer_display(row["full_name"] or "", row["username"] or "")
        method_type, method_label = _format_method(row["method"])
        rbx = int(row["robux_amount"] or 0)
        mmk = int(row["sale_price"] or 0)
        pub_ref = _normalize_public_ref(row["ref_id"] or f"ORD-{row['id']}")
        rel_en, rel_my = _relative_time_labels(row["created_at"])
        tag_prefix = "PLUS" if method_type == "plus" else ("GIFT" if method_type == "giftcard" else "GROUP")
        item_label = _format_order_item_label(method_type, rbx) if rbx > 0 else "Verified"

        items.append(
            {
                "id": f"rev-{row['id']}",
                "buyerHandle": display_name,
                "maskedUsername": _censor_roblox_name(row["roblox_user"] or display_name),
                "initials": _initials_from_label(display_name),
                "relativeTimeEn": rel_en,
                "relativeTimeMy": rel_my,
                "rating": int(row["stars"] or 5),
                "methodType": "group" if method_type == "group" else "plus",
                "methodTag": f"{tag_prefix} • {item_label}" if rbx > 0 else tag_prefix,
                "methodLabel": method_label,
                "robuxAmount": item_label,
                "robuxRaw": rbx,
                "mmkAmount": f"{mmk:,} MMK" if mmk > 0 else "KBZPay",
                "maskedRef": _mask_ref(pub_ref),
                "dateLabel": _format_date_label(row["created_at"]),
                "comment": (row["review_text"] or "").strip(),
            }
        )

    return _cache_set(cache_key, {"reviews": items})


from fastapi import Request as _FastAPIRequest


@app.get("/api/order/{ref_id}")
def lookup_order(ref_id: str, request: _FastAPIRequest) -> dict[str, Any]:
    client_ip = (request.headers.get("X-Real-IP") or (request.client.host if request.client else "")).strip()
    _check_public_rl(client_ip, "order_lookup", limit=30, window_sec=60.0)
    match = _ORDER_REF_RE.match(ref_id.strip())
    if not match:
        raise HTTPException(status_code=400, detail="Invalid #ORD reference format")

    canonical = match.group(1).upper()
    with_hash = f"#{canonical}"

    conn = _get_ro_connection()
    try:
        row = conn.execute(
            """
            SELECT ref_id, status, method, roblox_user, robux_amount, delivered_robux, sale_price, start_time, end_time
            FROM orders
            WHERE UPPER(ref_id) IN (?, ?)
            LIMIT 1
            """,
            (canonical, with_hash),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Order not found")

    method_key, method_label = _format_method(row["method"])
    return {
        "ref_id": _normalize_public_ref(row["ref_id"]),
        "status": (row["status"] or "PENDING").upper(),
        "method": method_label,
        "masked_username": _censor_roblox_name(row["roblox_user"] or ""),
        "robux_amount": int(row["robux_amount"] or 0),
        "item_label": _format_order_item_label(method_key, int(row["robux_amount"] or 0)),
        "delivered_robux": int(row["delivered_robux"] or 0),
        "sale_price": int(row["sale_price"] or 0),
        "created_at": _format_date_label(row["start_time"]),
        "completed_at": _format_date_label(row["end_time"]) if row["end_time"] else None,
    }
