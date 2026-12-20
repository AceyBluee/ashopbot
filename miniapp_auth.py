"""
Telegram Mini App WebApp initData cryptographic authenticator and bounded rate limiter.
"""

from __future__ import annotations

from collections import OrderedDict, deque
import hashlib
import hmac
import json
import threading
import time
from typing import Any
from urllib.parse import parse_qsl

from fastapi import Header, HTTPException

from config_db import BOT_TOKEN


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
    }


def extract_bearer_tma(authorization: str | None) -> str:
    auth = (authorization or "").strip()
    if not auth:
        raise HTTPException(status_code=401, detail="Authorization header required")
    parts = auth.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "tma" or not parts[1].strip():
        raise HTTPException(status_code=401, detail="Expected 'Authorization: tma <initData>'")
    return parts[1].strip()


def get_current_tg_user(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    raw_init = extract_bearer_tma(authorization)
    return verify_telegram_init_data(raw_init)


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
