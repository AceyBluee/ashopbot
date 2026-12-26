"""
Telegram Mini App WebApp initData & Browser Session Cookie authenticator + bounded rate limiter.
"""

from __future__ import annotations

from collections import OrderedDict, deque
import datetime
import hashlib
import hmac
import json
import os
import threading
import time
from typing import Any
from urllib.parse import parse_qsl, urlparse

from fastapi import Header, HTTPException, Request

from config_db import BOT_TOKEN, MMT_TZ, is_telegram_uid, open_db

SESSION_COOKIE_NAME = "ashop_session"
DEVICE_COOKIE_NAME = "ashop_did"

ALLOWED_CSRF_ORIGINS: frozenset[str] = frozenset({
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
})


def verify_csrf_origin(request: Request, *, allow_missing: bool = False) -> None:
    """Enforces Origin/Referer match on cookie-authenticated mutating requests."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    if not origin:
        ref = (request.headers.get("referer") or "").strip()
        if ref:
            p = urlparse(ref)
            if p.scheme and p.netloc:
                origin = f"{p.scheme}://{p.netloc}".rstrip("/")
    if not origin:
        if allow_missing:
            return
        raise HTTPException(status_code=403, detail="Missing Origin header (CSRF check).")
    if origin in ALLOWED_CSRF_ORIGINS:
        return
    if os.getenv("ALLOW_DEV_CORS", "0").strip().lower() in ("1", "true", "yes"):
        host = (urlparse(origin).hostname or "").lower()
        if host in ("localhost", "127.0.0.1") or host.startswith("192.168."):
            return
    raise HTTPException(status_code=403, detail="Origin not allowed (CSRF check).")


def verify_telegram_init_data(
    raw_init_data: str,
    bot_token: str | None = None,
    max_age_sec: int = 3600,
) -> dict[str, Any]:
    """
    Validates Telegram WebApp initData per official Telegram docs:
    secret_key = HMAC_SHA256("WebAppData", bot_token)
    hash = HMAC_SHA256(secret_key, sorted_data_check_string)
    """
    token = (bot_token if bot_token is not None else BOT_TOKEN or "").strip()
    if not token:
        raise HTTPException(status_code=503, detail="Bot token not configured")

    raw = (raw_init_data or "").strip()
    if not raw:
        raise HTTPException(status_code=401, detail="Missing Telegram initData")

    pairs = parse_qsl(raw, keep_blank_values=True)
    if not pairs:
        raise HTTPException(status_code=401, detail="Malformed Telegram initData")

    data_map = dict(pairs)
    provided_hash = data_map.pop("hash", "").strip().lower()
    if not provided_hash or len(provided_hash) != 64:
        raise HTTPException(status_code=401, detail="Missing or invalid initData signature")

    auth_date_str = data_map.get("auth_date", "").strip()
    if not auth_date_str.isdigit():
        raise HTTPException(status_code=401, detail="Missing initData auth_date")

    auth_ts = int(auth_date_str)
    now_ts = int(time.time())
    if auth_ts > now_ts + 300:
        raise HTTPException(status_code=401, detail="Invalid future auth_date")
    if max_age_sec > 0 and (now_ts - auth_ts) > max_age_sec:
        raise HTTPException(status_code=401, detail="Session expired — please reopen the Mini App")

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(data_map.items()))
    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected_hash, provided_hash):
        raise HTTPException(status_code=401, detail="Invalid Telegram initData signature")

    user_raw = data_map.get("user", "")
    if not user_raw:
        raise HTTPException(status_code=401, detail="Missing user payload in initData")

    try:
        user_obj = json.loads(user_raw)
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid user JSON in initData")

    if (
        not isinstance(user_obj, dict)
        or not isinstance(user_obj.get("id"), int)
        or isinstance(user_obj.get("id"), bool)
        or user_obj["id"] <= 0
    ):
        raise HTTPException(status_code=401, detail="Invalid Telegram user ID")

    first = str(user_obj.get("first_name") or "").strip()
    last = str(user_obj.get("last_name") or "").strip()
    full_name = f"{first} {last}".strip() or str(user_obj.get("username") or user_obj["id"])

    return {
        "id": int(user_obj["id"]),
        "first_name": first,
        "last_name": last,
        "full_name": full_name,
        "username": str(user_obj.get("username") or "").strip().lstrip("@"),
        "photo_url": str(user_obj.get("photo_url") or "").strip(),
        "language_code": str(user_obj.get("language_code") or "en").strip().lower(),
        "auth_date": auth_ts,
        "auth_type": "telegram_miniapp",
        "auth_provider": "telegram",
        "email": "",
        "email_verified": True,
        "linked_tg_id": int(user_obj["id"]),
        "is_web_only": False,
    }


def extract_bearer_tma(authorization: str | None) -> str:
    auth = (authorization or "").strip()
    if not auth:
        raise HTTPException(status_code=401, detail="Authorization header required")
    parts = auth.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "tma" or not parts[1].strip():
        raise HTTPException(status_code=401, detail="Expected 'Authorization: tma <initData>'")
    return parts[1].strip()


async def _load_user_from_session_cookie(request: Request) -> dict[str, Any] | None:
    raw_token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if not raw_token:
        return None
    tok_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    now_dt = datetime.datetime.now(MMT_TZ)
    now_iso = now_dt.isoformat()
    async with open_db() as db:
        row = await (
            await db.execute(
                """
                SELECT s.customer_uid, s.expires_at, s.revoked, s.last_seen_at,
                       COALESCE(c.username, ''), COALESCE(c.full_name, ''), COALESCE(c.custom_display_name, ''),
                       COALESCE(c.email, ''), COALESCE(c.email_verified, 0),
                       COALESCE(c.linked_tg_id, 0), COALESCE(c.auth_provider, 'email')
                FROM web_sessions s
                LEFT JOIN customers c ON c.tg_user_id = s.customer_uid
                WHERE s.token_hash = ?
                LIMIT 1
                """,
                (tok_hash,),
            )
        ).fetchone()
        if not row or int(row[2] or 0) != 0 or str(row[1] or "") < now_iso:
            return None
        # Update last_seen_at lazily (at most once per 10 min)
        try:
            last_dt = datetime.datetime.fromisoformat(str(row[3] or "").replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=MMT_TZ)
            if (now_dt - last_dt).total_seconds() > 600:
                await db.execute("UPDATE web_sessions SET last_seen_at = ? WHERE token_hash = ?", (now_iso, tok_hash))
                await db.commit()
        except Exception:
            pass

    uid = int(row[0])
    uname = str(row[4] or "")
    full_name = str(row[6] or row[5] or uname or str(uid)).strip()
    first = full_name.split(" ", 1)[0] if full_name else ""
    last = full_name.split(" ", 1)[1] if " " in full_name else ""
    email = str(row[7] or "")
    email_verified = bool(int(row[8] or 0)) or is_telegram_uid(uid)
    linked_tg = int(row[9] or 0)
    provider = str(row[10] or ("telegram" if is_telegram_uid(uid) else "email"))
    is_web_only = (not is_telegram_uid(uid)) and (not is_telegram_uid(linked_tg))
    return {
        "id": uid,
        "first_name": first,
        "last_name": last,
        "full_name": full_name,
        "username": uname,
        "photo_url": "",
        "language_code": "en",
        "auth_date": int(time.time()),
        "auth_type": "web_session",
        "auth_provider": provider,
        "email": email,
        "email_verified": email_verified,
        "linked_tg_id": linked_tg if is_telegram_uid(linked_tg) else (uid if is_telegram_uid(uid) else 0),
        "is_web_only": is_web_only,
    }


async def get_current_tg_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    auth = (authorization or "").strip()
    if auth:
        raw_init = extract_bearer_tma(auth)
        return verify_telegram_init_data(raw_init)

    sess_user = await _load_user_from_session_cookie(request)
    if sess_user is not None:
        if request.method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            verify_csrf_origin(request, allow_missing=False)
        return sess_user

    raise HTTPException(status_code=401, detail="Please sign in to continue.")


async def get_optional_tg_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, Any] | None:
    auth = (authorization or "").strip()
    if auth:
        try:
            raw_init = extract_bearer_tma(auth)
            return verify_telegram_init_data(raw_init)
        except HTTPException:
            return None
    return await _load_user_from_session_cookie(request)


def require_verified_user(user: dict[str, Any]) -> None:
    if (
        user.get("auth_type") == "web_session"
        and user.get("auth_provider") == "email"
        and not user.get("email_verified")
    ):
        raise HTTPException(
            status_code=403,
            detail="Please verify your email address before placing orders or using account rewards.",
        )


class SlidingWindowRateLimiter:
    """Lightweight bounded-memory sliding-window rate limiter safe for a 1 GB VPS."""

    def __init__(self, max_keys: int = 2048):
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._buckets: OrderedDict[tuple[int, str], deque[float]] = OrderedDict()

    def check(self, user_id: int, action: str, limit: int, window_sec: int) -> bool:
        now = time.monotonic()
        key = (int(user_id), str(action))
        cutoff = now - float(window_sec)
        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            self._buckets.move_to_end(key)
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                return False
            dq.append(now)
            while len(self._buckets) > self._max_keys:
                self._buckets.popitem(last=False)
            return True


rate_limiter = SlidingWindowRateLimiter()
