import asyncio
import datetime
import json
import logging
import os
import random
import time
from typing import Any

from urllib.parse import quote as _url_quote

import httpx

from config_db import BSHOP_API_BASE, BSHOP_WHOLESALE_KEY, BSHOP_WHOLESALE_SECRET

logger = logging.getLogger(__name__)

_bshop_http_client: httpx.AsyncClient | None = None
_last_rate_limit: dict[str, Any] | None = None

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

_ERROR_HINTS: dict[str, str] = {
    "INSUFFICIENT_DEALER_BALANCE": "BShop wallet MMK balance is too low. Top up your BShop dealer wallet first.",
    "RECIPIENTS_REQUIRED": "No Roblox recipient username/amount was provided.",
    "RECIPIENTS_INELIGIBLE": "One or more recipients failed pre-flight eligibility check.",
    "BATCH_SIZE_EXCEEDED": "Maximum 200 recipients per BShop order.",
    "RESELLER_QUOTA_EXCEEDED": "Requested Robux units or MMK spend exceeds your active rolling dealer quota limit.",
    "RECIPIENT_AMOUNT_EXCEEDEDS_GROUP_LIMIT": "Single recipient exceeds the 20,000 R$ group payout cap.",
    "RECIPIENT_AMOUNT_EXCEEDS_GROUP_LIMIT": "Single recipient exceeds the 20,000 R$ per-group transaction safety cap.",
    "MIN_ORDER_ROBUX_NOT_MET": "Order Robux amount is below BShop minimum order requirement.",
    "INVALID_DELIVERY_CHANNEL": "Unsupported delivery_channel. Use 'group_payout' or 'plus'.",
    "PLUS_PRODUCT_NOT_CONFIGURED": "No active Plus SKU is configured on BShop for wholesale orders.",
    "PLUS_WHOLESALE_PRICE_NOT_CONFIGURED": "No wholesale Plus price rule is configured for your BShop tier.",
    "PLUS_AGE_CONFIRMATION_REQUIRED": "Roblox Plus requires 16+ verified account with transfer limit available.",
    "INSUFFICIENT_PLUS_STOCK": "BShop Plus shelf stock is currently insufficient for this amount.",
    "PLUS_AUTO_DELIVERY_OFFLINE": "BShop Plus laptop sender is currently offline or paused.",
    "PLUS_PRODUCT_UNAVAILABLE": "BShop Plus SKU is currently disabled or unavailable.",
    "INSUFFICIENT_STOCK": "BShop stock is currently insufficient.",
    "RECIPIENTS_NOT_FOUND": "One or more Roblox usernames do not exist.",
    "UNAUTHORIZED": "Missing or invalid BShop wholesale credentials.",
    "WHOLESALE_API_KEY_OR_AUTH_REQUIRED": "Missing BSHOP_WHOLESALE_KEY in .env.",
    "INVALID_WHOLESALE_API_KEY": "BSHOP_WHOLESALE_KEY is invalid.",
    "WHOLESALE_SECRET_REQUIRED": "Missing BSHOP_WHOLESALE_SECRET in .env.",
    "INVALID_WHOLESALE_SECRET": "BSHOP_WHOLESALE_SECRET is invalid.",
    "WHOLESALE_DEALER_NOT_APPROVED": "BShop dealer account is not approved yet.",
    "WHOLESALE_MODE_REQUIRED": "BShop dealer wholesale mode is required.",
    "IP_NOT_ALLOWED": "Your server IP is blocked by your BShop Allowed IP whitelist. Add your VPS IP in BShop MiniApp.",
    "ORDER_NOT_FOUND": "Order number not found on BShop.",
    "PLUS_BEING_SENT": "BShop staff already started manual delivery for this order — cannot cancel now.",
    "IDEMPOTENCY_KEY_COLLISION": "Idempotency key collision (payload changed on an already-used key).",
    "IDEMPOTENCY_REQUEST_IN_PROGRESS": "Order submission is already in progress on BShop; try checking status shortly.",
    "RATE_LIMIT_EXCEEDED": "BShop API rate limit exceeded. Wait a moment and retry.",
    "GATEWAY_QR_FAILED": "BShop payment gateway QR generation failed.",
    "MAINTENANCE": "BShop API is undergoing maintenance.",
    "INVALID_SANDBOX_AMOUNT": "Sandbox top-up amount is outside allowed bounds (add: 1,000-50M, set: 0-50M).",
    "SANDBOX_BALANCE_CAP_EXCEEDED": "Sandbox mock top-up would exceed 100,000,000 MMK cap. Use mode='set' with amount_mmk=0 to reset.",
    "INVALID_ORDER_STATE": "Staging sandbox action is invalid for the order's current status.",
    "INSUFFICIENT_BALANCE_FOR_HOLD": "BShop dealer balance must cover active Blox Fruits holds plus this account price.",
    "IDEMPOTENCY_KEY_REQUIRED": "BShop Blox Fruits order requires an X-Idempotency-Key header.",
    "INVALID_SANDBOX_PRESET": "Unsupported sandbox seed preset (use mixed, mythic, v4_ready, or god_cdk).",
    "RESELLER_NOT_ENTITLED": "Reseller account is not approved for Blox Fruits wholesale orders/holds.",
    "SANDBOX_BLOX_CAP_EXCEEDED": "Staging sandbox seeded Blox Fruits accounts cap (20) reached.",
    "ACCOUNT_NOT_FOUND": "Blox Fruits account listing was not found on BShop.",
    "HOLD_NOT_FOUND": "No active BShop hold found for this Blox Fruits account.",
    "ACCOUNT_SOLD": "This 1-of-1 Blox Fruits account has already been sold.",
    "LISTING_RESERVED": "This Blox Fruits account is temporarily reserved by another buyer.",
    "TOO_MANY_ACTIVE_HOLDS": "Maximum concurrent BShop holds (5) reached; wait for an unpaid checkout to finish or expire.",
    "HOLD_COOLDOWN_ACTIVE": "5-minute cooldown active after recent hold release/expiry for this account.",
}


class BShopResult(dict):
    """Dict-compatible BShop data payload with attached rate_limit metadata."""

    def __init__(self, data: dict[str, Any] | None = None, *, rate_limit: dict[str, Any] | None = None):
        super().__init__(data or {})
        self.rate_limit = rate_limit


class BShopAPIError(Exception):
    """Structured error raised for BShop Wholesale API v1 failures."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        detail: str = "",
        retry_after: float | None = None,
        rate_limit: dict[str, Any] | None = None,
    ):
        self.status_code = int(status_code or 0)
        self.error_code = str(error_code or "UNKNOWN_ERROR").strip()
        self.detail = str(detail or "").strip()
        self.retry_after = retry_after
        self.rate_limit = rate_limit
        super().__init__(f"[{self.status_code}] {self.error_code}: {self.detail}")

    def friendly_message(self) -> str:
        hint = _ERROR_HINTS.get(self.error_code)
        if hint and self.detail and hint.lower() not in self.detail.lower():
            return f"{hint} ({self.detail})"
        return hint or self.detail or self.error_code


def _resolve_credentials(
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
) -> tuple[str, str, str]:
    base = (
        api_base
        if api_base is not None
        else (os.getenv("BSHOP_API_BASE", BSHOP_API_BASE) or BSHOP_API_BASE)
    )
    key = api_key if api_key is not None else (os.getenv("BSHOP_WHOLESALE_KEY", BSHOP_WHOLESALE_KEY) or BSHOP_WHOLESALE_KEY)
    secret = api_secret if api_secret is not None else (os.getenv("BSHOP_WHOLESALE_SECRET", BSHOP_WHOLESALE_SECRET) or BSHOP_WHOLESALE_SECRET)
    return base.strip().rstrip("/"), key.strip(), secret.strip()


def is_bshop_configured(
    require_secret: bool = False,
    *,
    api_key: str | None = None,
    api_secret: str | None = None,
) -> bool:
    """Returns True when BShop API key (and optionally secret) is configured."""
    _, key, secret = _resolve_credentials(api_key=api_key, api_secret=api_secret)
    if not key:
        return False
    if require_secret and not secret:
        return False
    return True


def is_bshop_staging(api_base: str | None = None) -> bool:
    base, _, _ = _resolve_credentials(api_base=api_base)
    return "staging" in base.lower()


def get_last_rate_limit() -> dict[str, Any] | None:
    return dict(_last_rate_limit) if _last_rate_limit else None


def _get_http_client() -> httpx.AsyncClient:
    global _bshop_http_client
    if _bshop_http_client is None or _bshop_http_client.is_closed:
        _bshop_http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=False,
        )
    return _bshop_http_client


async def close_bshop_http_client() -> None:
    """Closes the shared async HTTP client cleanly on shutdown."""
    global _bshop_http_client
    if _bshop_http_client is not None and not _bshop_http_client.is_closed:
        try:
            await _bshop_http_client.aclose()
        except Exception:
            pass
    _bshop_http_client = None


def parse_ashop_recipients(roblox_user: str, robux_amount: int) -> list[dict[str, Any]]:
    """Converts AShop single or 'u1:200, u2:300' multi-account text to BShop recipients list."""
    raw = (roblox_user or "").strip()
    if not raw or raw.upper() in ("N/A", "GIFT_CARD"):
        raise ValueError("Missing Roblox username.")

    recipients: list[dict[str, Any]] = []
    if ":" in raw:
        for chunk in raw.split(","):
            part = chunk.strip()
            if not part or ":" not in part:
                raise ValueError(f"Invalid multi-account entry: {part or raw}")
            uname, amt_str = part.rsplit(":", 1)
            clean_u = uname.strip().lstrip("@")
            amt_clean = amt_str.strip().replace(",", "").lower().rstrip("r$")
            if not clean_u or not amt_clean.isdigit() or int(amt_clean) <= 0:
                raise ValueError(f"Invalid recipient or amount: {part}")
            recipients.append({"username": clean_u, "amount_robux": int(amt_clean)})
    else:
        clean_u = raw.lstrip("@").strip()
        if not clean_u or int(robux_amount or 0) <= 0:
            raise ValueError("Invalid Roblox username or Robux amount.")
        recipients.append({"username": clean_u, "amount_robux": int(robux_amount)})

    if len(recipients) > 200:
        raise ValueError("Recipient count exceeds BShop limit of 200 per order.")
    return recipients


def _validate_order_recipients(recipients: list[dict[str, Any]], delivery_channel: str) -> None:
    if not recipients:
        raise ValueError("At least one recipient is required.")
    if len(recipients) > 200:
        raise ValueError("Recipient count exceeds BShop limit of 200 per order.")
    chan = (delivery_channel or "group_payout").strip().lower()
    if chan not in ("group_payout", "plus"):
        raise ValueError(f"Unsupported delivery_channel: {delivery_channel}")
    for rec in recipients:
        amt = int(rec.get("amount_robux") or 0)
        uname = str(rec.get("username") or "").strip()
        if not uname or amt <= 0:
            raise ValueError(f"Invalid recipient entry: {rec}")
        if chan == "plus" and amt < 10:
            raise ValueError(f"Roblox Plus minimum is 10 R$ per recipient (got {amt} R$ for {uname}).")
        if chan == "group_payout" and amt > 20_000:
            raise ValueError(f"Group Payout cap is 20,000 R$ per recipient (got {amt} R$ for {uname}).")


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("Retry-After")
    if not raw:
        return None
    try:
        return max(0.05, float(raw.strip()))
    except ValueError:
        return None


def _parse_rate_limit_headers(headers: httpx.Headers) -> dict[str, Any] | None:
    lim = headers.get("X-RateLimit-Limit")
    rem = headers.get("X-RateLimit-Remaining")
    rst = headers.get("X-RateLimit-Reset")
    if lim is None and rem is None and rst is None:
        return None
    out: dict[str, Any] = {}
    for k, v in (("limit", lim), ("remaining", rem), ("reset", rst)):
        if v is not None:
            s = str(v).strip()
            out[k] = int(s) if s.isdigit() else s
    return out


def _parse_error_payload(resp: httpx.Response) -> tuple[str, str]:
    try:
        payload = resp.json()
        if isinstance(payload, dict):
            err = payload.get("error") or payload.get("code") or f"HTTP_{resp.status_code}"
            det = payload.get("detail") or payload.get("message") or ""
            return str(err), str(det)
    except Exception:
        pass
    return f"HTTP_{resp.status_code}", (resp.text or "")[:240]


async def _request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    use_secret: bool = False,
    idempotency_key: str | None = None,
    max_retries: int = 3,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """
    Executes an authenticated request against BShop Wholesale API v1.
    Enforces strict privilege separation: X-Wholesale-Secret is sent ONLY when use_secret=True.
    """
    global _last_rate_limit
    base, key, secret = _resolve_credentials(api_base, api_key, api_secret)
    if not key:
        raise BShopAPIError(401, "WHOLESALE_API_KEY_OR_AUTH_REQUIRED", "BSHOP_WHOLESALE_KEY is not configured.")
    if use_secret and not secret:
        raise BShopAPIError(401, "WHOLESALE_SECRET_REQUIRED", "BSHOP_WHOLESALE_SECRET is not configured.")

    headers: dict[str, str] = {
        "Accept": "application/json",
        "X-Wholesale-Key": key,
    }
    if json_body is not None:
        headers["Content-Type"] = "application/json"
    if use_secret:
        headers["X-Wholesale-Secret"] = secret
    if idempotency_key:
        headers["X-Idempotency-Key"] = idempotency_key

    url = f"{base}/{path.lstrip('/')}"
    http = client or _get_http_client()

    last_exc: BShopAPIError | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = await http.request(method.upper(), url, params=params, json=json_body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = BShopAPIError(0, "NETWORK_ERROR", f"{type(exc).__name__}: {exc}")
            if attempt < max_retries:
                delay = min(10.0, (0.75 * (2**attempt)) + random.uniform(0.0, 0.35))
                await asyncio.sleep(delay)
                continue
            raise last_exc from exc

        retry_after = _parse_retry_after(resp.headers)
        rate_limit = _parse_rate_limit_headers(resp.headers)
        if rate_limit is not None:
            _last_rate_limit = rate_limit

        if resp.status_code == 200:
            try:
                body = resp.json()
            except Exception as exc:
                raise BShopAPIError(200, "INVALID_JSON", f"Non-JSON 200 response: {exc}", rate_limit=rate_limit) from exc
            if isinstance(body, dict) and body.get("ok") is True and "data" in body:
                data_obj = body["data"]
                if isinstance(data_obj, dict):
                    return BShopResult(data_obj, rate_limit=rate_limit)
                return BShopResult({"value": data_obj}, rate_limit=rate_limit)
            if isinstance(body, dict) and body.get("ok") is False:
                err_code = str(body.get("error") or "API_ERROR")
                detail = str(body.get("detail") or body.get("message") or "")
                raise BShopAPIError(resp.status_code, err_code, detail, retry_after, rate_limit=rate_limit)
            raise BShopAPIError(200, "INVALID_ENVELOPE", json.dumps(body)[:240], rate_limit=rate_limit)

        err_code, detail = _parse_error_payload(resp)
        api_err = BShopAPIError(resp.status_code, err_code, detail, retry_after, rate_limit=rate_limit)

        should_retry = (
            resp.status_code in _RETRYABLE_STATUS_CODES
            or (resp.status_code == 409 and err_code == "IDEMPOTENCY_REQUEST_IN_PROGRESS")
        )
        if should_retry and attempt < max_retries:
            if retry_after is not None:
                delay = min(15.0, retry_after + random.uniform(0.05, 0.25))
            elif resp.status_code == 409:
                delay = 2.0 + random.uniform(0.05, 0.3)
            else:
                delay = min(10.0, (0.8 * (2**attempt)) + random.uniform(0.0, 0.4))
            await asyncio.sleep(delay)
            continue

        raise api_err

    if last_exc is not None:
        raise last_exc
    raise BShopAPIError(0, "UNKNOWN_ERROR", "Request failed after retries.")


async def get_status(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Checks real-time laptop agent availability and Plus/Group channel readiness (read-only)."""
    return await _request("GET", "/api/wholesale/status", use_secret=False, api_base=api_base, api_key=api_key, client=client)


async def get_balance(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Fetches dealer MMK balance, live Plus/Group stock, and auto-delivery state (read-only)."""
    return await _request("GET", "/api/wholesale/balance", use_secret=False, api_base=api_base, api_key=api_key, client=client)


async def get_balance_transactions(
    limit: int = 20,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Fetches dealer wallet ledger entries for top-ups, order deductions, and auto-refunds (read-only)."""
    return await _request(
        "GET",
        "/api/wholesale/balance/transactions",
        params={"limit": max(1, min(100, int(limit)))},
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def get_rate(
    delivery_channel: str = "plus",
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Fetches current dealer tier unit rate for delivery_channel ('plus' or 'group_payout') (read-only)."""
    return await _request(
        "GET",
        "/api/wholesale/robux/rate",
        params={"delivery_channel": delivery_channel},
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def get_plus_rate(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Fetches current dealer tier unit rate for delivery_channel='plus' (read-only)."""
    return await get_rate("plus", api_base=api_base, api_key=api_key, client=client)


async def quote_plus_order(
    recipients: list[dict[str, Any]],
    amount_robux: int | None = None,
    delivery_channel: str = "plus",
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Calculates MMK cost and verifies balance sufficiency for a Plus or Group order (read-only)."""
    total_rbx = int(amount_robux) if amount_robux is not None else sum(int(r["amount_robux"]) for r in recipients)
    payload = {
        "delivery_channel": delivery_channel,
        "amount_robux": total_rbx,
        "recipients": recipients,
    }
    return await _request(
        "POST",
        "/api/wholesale/robux/quote",
        json_body=payload,
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def create_order(
    recipients: list[dict[str, Any]],
    idempotency_key: str,
    *,
    delivery_channel: str = "plus",
    plus_age_confirmed: bool = True,
    require_auto_delivery: bool = False,
    pay_with_balance: bool = True,
    validate_eligibility: bool = True,
    notes: str = "",
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Submits a wholesale order (Plus or Group Payout) with X-Wholesale-Secret and X-Idempotency-Key."""
    clean_idem = (idempotency_key or "").strip()
    if not clean_idem:
        raise ValueError("idempotency_key is required for wholesale orders.")
    chan = (delivery_channel or "group_payout").strip().lower()
    _validate_order_recipients(recipients, chan)
    payload: dict[str, Any] = {
        "delivery_channel": chan,
        "recipients": recipients,
        "pay_with_balance": bool(pay_with_balance),
        "validate_eligibility": bool(validate_eligibility),
        "notes": (notes or "")[:200],
    }
    if chan == "plus":
        payload["plus_age_confirmed"] = bool(plus_age_confirmed)
        payload["require_auto_delivery"] = bool(require_auto_delivery)

    return await _request(
        "POST",
        "/api/wholesale/robux/order",
        json_body=payload,
        use_secret=True,
        idempotency_key=clean_idem,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def place_plus_order(
    recipients: list[dict[str, Any]],
    idempotency_key: str,
    notes: str = "",
    require_auto_delivery: bool = True,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Submits a Plus auto-delivery order (requires X-Wholesale-Secret and X-Idempotency-Key)."""
    return await create_order(
        recipients,
        idempotency_key,
        delivery_channel="plus",
        plus_age_confirmed=True,
        require_auto_delivery=require_auto_delivery,
        pay_with_balance=True,
        validate_eligibility=True,
        notes=notes,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def list_orders(
    limit: int = 20,
    delivery_channel: str | None = None,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Lists recent wholesale orders for this dealer account (read-only)."""
    params: dict[str, Any] = {"limit": max(1, min(100, int(limit)))}
    if delivery_channel:
        params["delivery_channel"] = delivery_channel
    return await _request(
        "GET",
        "/api/wholesale/robux/orders",
        params=params,
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def get_order(
    order_number: str,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Fetches order and per-recipient delivery progress from BShop (read-only)."""
    return await _request(
        "GET",
        f"/api/wholesale/robux/orders/{_url_quote(order_number.strip(), safe='')}",
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def cancel_order(
    order_number: str,
    transfer_ids: list[int] | None = None,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """
    Cancels waiting Plus recipient(s) and refunds the unsent MMK immediately (requires X-Wholesale-Secret).
    Raises 409 PLUS_BEING_SENT if BShop staff already started manual sending.
    """
    body: dict[str, Any] | None = None
    if transfer_ids is not None:
        body = {"transfer_ids": [int(tid) for tid in transfer_ids]}
    return await _request(
        "POST",
        f"/api/wholesale/robux/orders/{_url_quote(order_number.strip(), safe='')}/cancel",
        json_body=body,
        use_secret=True,
        max_retries=0,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def check_eligibility_batch(
    recipients: list[str] | list[dict[str, Any]],
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """Bulk pre-flight scan for Group Payout recipient usernames (max 200, read-only)."""
    normalized = [
        {"username": str(r).strip().lstrip("@")} if isinstance(r, str) else r
        for r in recipients
    ][:200]
    return await _request(
        "POST",
        "/api/wholesale/eligibility/batch",
        json_body={"recipients": normalized},
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


# ==========================================
# STAGING SANDBOX UTILITIES (staging-api.bshopmyanmar.com ONLY)
# ==========================================
async def sandbox_info(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    return await _request("GET", "/api/wholesale/sandbox/info", use_secret=False, api_base=api_base, api_key=api_key, client=client)


async def sandbox_topup(
    amount_mmk: int,
    mode: str = "add",
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    return await _request(
        "POST",
        "/api/wholesale/sandbox/balance/topup",
        json_body={"amount_mmk": int(amount_mmk), "mode": str(mode)},
        use_secret=True,
        max_retries=0,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def sandbox_simulate_payment(
    order_number: str,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    return await _request(
        "POST",
        f"/api/wholesale/sandbox/orders/{order_number.strip()}/simulate-payment",
        use_secret=True,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def sandbox_simulate_outcome(
    order_number: str,
    outcome: str,
    reason: str = "",
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    return await _request(
        "POST",
        f"/api/wholesale/sandbox/orders/{order_number.strip()}/simulate-outcome",
        json_body={"outcome": str(outcome), "reason": str(reason or "")},
        use_secret=True,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def sandbox_eligibility_mock(
    recipients: list[dict[str, Any]],
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    return await _request(
        "POST",
        "/api/wholesale/sandbox/eligibility/mock",
        json_body={"recipients": recipients},
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


# ==========================================
# BLOX FRUITS 1-OF-1 ACCOUNTS (PRODUCTION + STAGING)
# ==========================================
async def bshop_bf_get_facets(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/facets (key-only). Unwraps nested {'facets': {...}} if present."""
    res = await _request(
        "GET",
        "/api/wholesale/blox-fruits/facets",
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )
    if isinstance(res, dict) and isinstance(res.get("facets"), dict) and "total_active" not in res:
        inner = dict(res["facets"])
        wrapped = BShopResult(inner)
        if getattr(res, "rate_limit", None) is not None:
            wrapped.rate_limit = res.rate_limit
        return wrapped
    return res


async def bshop_bf_get_values(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/values (key-only)."""
    return await _request(
        "GET",
        "/api/wholesale/blox-fruits/values",
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def bshop_bf_list_accounts(
    params: dict[str, Any] | None = None,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/accounts (key-only)."""
    clean_params = {k: v for k, v in (params or {}).items() if v is not None and str(v).strip() != ""}
    return await _request(
        "GET",
        "/api/wholesale/blox-fruits/accounts",
        params=clean_params or None,
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def bshop_bf_get_account(
    account_id: int,
    include_item_values: bool = True,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/accounts/{account_id} (key-only). Unwraps {'account': {...}} if nested."""
    res = await _request(
        "GET",
        f"/api/wholesale/blox-fruits/accounts/{int(account_id)}",
        params={"include_item_values": "true" if include_item_values else "false"},
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )
    if isinstance(res, dict) and isinstance(res.get("account"), dict) and "account_id" not in res:
        wrapped = BShopResult(dict(res["account"]))
        if getattr(res, "rate_limit", None) is not None:
            wrapped.rate_limit = res.rate_limit
        return wrapped
    return res


async def bshop_bf_list_holds(
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/holds (key-only)."""
    return await _request(
        "GET",
        "/api/wholesale/blox-fruits/holds",
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def bshop_bf_create_hold(
    account_id: int,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """POST /api/wholesale/blox-fruits/holds (15-minute reservation, requires secret)."""
    if os.getenv("BSHOP_DRY_RUN_PURCHASES", "0").strip() == "1":
        logger.warning("[BF DRY RUN] simulated bshop_bf_create_hold for account_id=%s", account_id)
        ts = int(time.time())
        return BShopResult({
            "hold_id": f"DRY-HOLD-{int(account_id)}-{ts}",
            "account_id": int(account_id),
            "expires_at": (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=15)).isoformat(),
            "status": "held",
            "dry_run": True,
        })
    return await _request(
        "POST",
        "/api/wholesale/blox-fruits/holds",
        json_body={"account_id": int(account_id)},
        use_secret=True,
        max_retries=0,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def bshop_bf_release_hold(
    account_id: int,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """DELETE /api/wholesale/blox-fruits/holds/{account_id} (requires secret)."""
    if os.getenv("BSHOP_DRY_RUN_PURCHASES", "0").strip() == "1":
        logger.warning("[BF DRY RUN] simulated bshop_bf_release_hold for account_id=%s", account_id)
        return BShopResult({
            "released": True,
            "account_id": int(account_id),
            "hold_id": f"DRY-HOLD-{int(account_id)}",
            "dry_run": True,
        })
    return await _request(
        "DELETE",
        f"/api/wholesale/blox-fruits/holds/{int(account_id)}",
        use_secret=True,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def bshop_bf_create_order(
    account_id: int,
    idempotency_key: str,
    notes: str = "",
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """POST /api/wholesale/blox-fruits/orders (Dealer Balance-only, requires secret & idempotency key)."""
    clean_idem = (idempotency_key or "").strip()
    if not clean_idem:
        raise ValueError("idempotency_key is required for Blox Fruits orders.")
    if os.getenv("BSHOP_DRY_RUN_PURCHASES", "0").strip() == "1":
        logger.warning("[BF DRY RUN] simulated bshop_bf_create_order for account_id=%s", account_id)
        ts = int(time.time())
        order_no = f"DRY-BF-{int(account_id)}-{ts}"
        return BShopResult({
            "order_number": order_no,
            "supplier_order_number": order_no,
            "status": "completed",
            "credentials": {
                "username": f"staging_demo_{int(account_id)}",
                "password": "DemoPass#StagingOnly",
                "note": "STAGING DRY-RUN — Simulated test order (no real BShop charge)",
            },
            "dry_run": True,
        })
    body: dict[str, Any] = {"account_id": int(account_id)}
    if (notes or "").strip():
        body["notes"] = notes.strip()
    return await _request(
        "POST",
        "/api/wholesale/blox-fruits/orders",
        json_body=body,
        use_secret=True,
        idempotency_key=clean_idem,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def bshop_bf_list_orders(
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/orders (key-only)."""
    params: dict[str, Any] = {"page": max(1, int(page)), "page_size": max(1, min(100, int(page_size)))}
    if status:
        params["status"] = str(status).strip()
    return await _request(
        "GET",
        "/api/wholesale/blox-fruits/orders",
        params=params,
        use_secret=False,
        api_base=api_base,
        api_key=api_key,
        client=client,
    )


async def bshop_bf_get_order(
    order_number: str,
    include_credentials: bool = True,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """GET /api/wholesale/blox-fruits/orders/{order_number} (pass include_credentials=True to send secret)."""
    return await _request(
        "GET",
        f"/api/wholesale/blox-fruits/orders/{_url_quote(order_number.strip(), safe='')}",
        use_secret=bool(include_credentials),
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def bshop_bf_sandbox_seed(
    count: int = 5,
    preset: str = "mixed",
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """POST /api/wholesale/sandbox/blox-fruits/seed (Staging only, requires secret)."""
    return await _request(
        "POST",
        "/api/wholesale/sandbox/blox-fruits/seed",
        json_body={"count": max(1, min(10, int(count))), "preset": str(preset or "mixed")},
        use_secret=True,
        max_retries=0,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )


async def bshop_bf_sandbox_expire_hold(
    account_id: int,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    api_secret: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> BShopResult:
    """POST /api/wholesale/sandbox/blox-fruits/holds/{account_id}/expire (Staging only, requires secret)."""
    return await _request(
        "POST",
        f"/api/wholesale/sandbox/blox-fruits/holds/{int(account_id)}/expire",
        use_secret=True,
        api_base=api_base,
        api_key=api_key,
        api_secret=api_secret,
        client=client,
    )
