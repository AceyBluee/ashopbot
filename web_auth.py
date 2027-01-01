"""
Browser Authentication router for AShop Myanmar Web App (/api/auth/*).
Supports:
  - Email + Password (scrypt, 6-digit OTP + link verification, forgot/reset/change)
  - Continue with Google (ID token verified via Google tokeninfo)
  - Continue with Telegram (Telegram Login Widget HMAC-SHA256)
  - Linking Telegram to an existing web-only account
  - HttpOnly Secure SameSite=Lax cookie sessions (SHA-256 hashed in SQLite)
  - Anti-abuse IP/subnet/device/canonical-email guards
"""

from __future__ import annotations

import asyncio
import base64
import datetime
import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import sqlite3
import time
from typing import Any
from urllib.parse import urlparse

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request, Response
import httpx
from pydantic import BaseModel, Field

from config_db import (
    BOT_TOKEN,
    COOKIE_DOMAIN,
    DB_PATH,
    DISPOSABLE_EMAIL_DOMAINS,
    GOOGLE_CLIENT_ID,
    MMT_TZ,
    WEB_UID_BASE,
    allocate_web_customer_uid,
    canonicalize_email,
    ensure_customer_row,
    get_web_app_url,
    is_telegram_uid,
    log_app_event,
    notify_new_user_signup,
    now_mmt,
    now_mmt_iso,
    open_db,
)
from email_service import send_password_reset_email, send_verification_email
from miniapp_auth import (
    SESSION_COOKIE_NAME,
    DEVICE_COOKIE_NAME,
    get_current_tg_user,
    get_optional_tg_user,
    rate_limiter,
    verify_csrf_origin,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# Guard scrypt (16 MiB per hash) so login floods never OOM a 1 GB VPS
_SCRYPT_SEMAPHORE = asyncio.Semaphore(2)
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1
_DUMMY_SCRYPT_HASH = ""

_SESSION_IDLE_DAYS = 14
_SESSION_MAX_DAYS = 30
_VERIFY_OTP_MINUTES = 15
_RESET_OTP_MINUTES = 30
_MAX_OTP_ATTEMPTS = 5

_COMMON_WEAK_PASSWORDS: frozenset[str] = frozenset({
    "password", "password1", "password123", "12345678", "123456789", "1234567890",
    "qwerty123", "qwertyuiop", "abcdefgh", "iloveyou", "admin123", "ashop123",
    "roblox123", "letmein1", "welcome1", "00000000", "11111111", "87654321",
})

_bot_username_cache = ""


def _hash_secret(raw: str) -> str:
    pepper = (BOT_TOKEN or "ashop-dev-pepper").encode("utf-8")
    return hmac.new(pepper, raw.encode("utf-8"), hashlib.sha256).hexdigest()


def _hash_password_sync(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    salt_b64 = base64.b64encode(salt).decode("ascii")
    dk_b64 = base64.b64encode(dk).decode("ascii")
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt_b64}${dk_b64}"


def _verify_password_sync(password: str, stored_hash: str) -> bool:
    try:
        parts = (stored_hash or "").split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4])
        expected = base64.b64decode(parts[5])
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


async def hash_password(password: str) -> str:
    async with _SCRYPT_SEMAPHORE:
        return await asyncio.to_thread(_hash_password_sync, password)


async def verify_password(password: str, stored_hash: str) -> bool:
    global _DUMMY_SCRYPT_HASH
    if not stored_hash:
        if not _DUMMY_SCRYPT_HASH:
            _DUMMY_SCRYPT_HASH = await hash_password("dummy-timing-guard-password")
        async with _SCRYPT_SEMAPHORE:
            await asyncio.to_thread(_verify_password_sync, password, _DUMMY_SCRYPT_HASH)
        return False
    async with _SCRYPT_SEMAPHORE:
        return await asyncio.to_thread(_verify_password_sync, password, stored_hash)


def _validate_password_strength(password: str, email: str = "") -> None:
    pw = password or ""
    if len(pw) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters long.")
    if len(pw) > 128:
        raise HTTPException(status_code=400, detail="Password must be 128 characters or fewer.")
    low = pw.lower()
    if low in _COMMON_WEAK_PASSWORDS:
        raise HTTPException(status_code=400, detail="Please choose a stronger password.")
    if email:
        local = email.split("@", 1)[0].lower()
        if low == email.lower() or (len(local) >= 4 and low == local):
            raise HTTPException(status_code=400, detail="Password cannot be the same as your email.")


def extract_client_ip(request: Request) -> str:
    for hdr in ("x-real-ip", "cf-connecting-ip", "x-forwarded-for"):
        val = (request.headers.get(hdr) or "").strip()
        if val:
            return val.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "")[:64]


def _ip_subnet_hash(ip_str: str) -> tuple[str, str]:
    clean = (ip_str or "").strip()
    if not clean:
        return "", ""
    ip_h = _hash_secret(f"ip:{clean}")[:32]
    subnet = clean
    try:
        addr = ipaddress.ip_address(clean)
        if isinstance(addr, ipaddress.IPv4Address):
            subnet = str(ipaddress.ip_network(f"{clean}/24", strict=False))
        else:
            subnet = str(ipaddress.ip_network(f"{clean}/48", strict=False))
    except ValueError:
        subnet = clean
    return ip_h, _hash_secret(f"sub:{subnet}")[:32]


def _cookie_domain_for_request(request: Request) -> str | None:
    host = (request.headers.get("host") or request.url.netloc or "").split(":")[0].lower()
    if host.endswith("ashopmyanmar.com") and COOKIE_DOMAIN:
        return COOKIE_DOMAIN
    return None


def _is_https_request(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0].strip().lower()
    if proto == "https":
        return True
    host = (request.headers.get("host") or "").split(":")[0].lower()
    return host.endswith("ashopmyanmar.com")


def _get_or_set_device_id(request: Request, response: Response) -> str:
    existing = re.sub(r"[^A-Za-z0-9_-]", "", (request.cookies.get(DEVICE_COOKIE_NAME) or ""))[:64]
    if existing and len(existing) >= 16:
        return existing
    did = secrets.token_urlsafe(18)
    response.set_cookie(
        key=DEVICE_COOKIE_NAME,
        value=did,
        max_age=365 * 24 * 3600,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        domain=_cookie_domain_for_request(request),
        path="/",
    )
    return did


def _set_session_cookie(request: Request, response: Response, raw_token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=_SESSION_MAX_DAYS * 24 * 3600,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        domain=_cookie_domain_for_request(request),
        path="/",
    )


def _clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        domain=_cookie_domain_for_request(request),
        path="/",
    )


def _rl_ip_key(ip_str: str) -> int:
    return int(hashlib.sha256((ip_str or "unknown").encode("utf-8")).hexdigest()[:12], 16)


def _rl_str_key(val: str) -> int:
    return int(hashlib.sha256((val or "").lower().encode("utf-8")).hexdigest()[:12], 16)


async def _get_bot_username() -> str:
    global _bot_username_cache
    if _bot_username_cache:
        return _bot_username_cache
    if not BOT_TOKEN:
        return ""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            r = await client.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getMe")
            if r.status_code == 200 and (r.json() or {}).get("ok"):
                uname = str(((r.json() or {}).get("result") or {}).get("username") or "").strip().lstrip("@")
                if uname:
                    _bot_username_cache = uname
    except Exception:
        pass
    return _bot_username_cache


async def _create_web_session(
    db: aiosqlite.Connection,
    customer_uid: int,
    request: Request,
    response: Response,
    *,
    device_id: str = "",
    fp_hash: str = "",
    event_type: str = "login",
) -> str:
    raw_tok = secrets.token_urlsafe(32)
    tok_hash = hashlib.sha256(raw_tok.encode("utf-8")).hexdigest()
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    exp_iso = (now_dt + datetime.timedelta(days=_SESSION_MAX_DAYS)).isoformat()
    ip_h, sub_h = _ip_subnet_hash(extract_client_ip(request))
    clean_fp = re.sub(r"[^A-Za-z0-9_-]", "", (fp_hash or ""))[:64]
    ua = (request.headers.get("user-agent") or "")[:240]
    await db.execute(
        """
        INSERT INTO web_sessions (
            token_hash, customer_uid, device_id, fp_hash, ip_hash, ip_subnet,
            user_agent, created_at, last_seen_at, expires_at, revoked
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        (tok_hash, int(customer_uid), device_id, clean_fp, ip_h, sub_h, ua, now_iso, now_iso, exp_iso),
    )
    await db.execute(
        """
        INSERT INTO auth_device_logs (
            customer_uid, event_type, ip_hash, ip_subnet, device_id, fp_hash, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (int(customer_uid), event_type, ip_h, sub_h, device_id, clean_fp, now_iso),
    )
    _set_session_cookie(request, response, raw_tok)
    return raw_tok


async def _issue_email_token(
    db: aiosqlite.Connection,
    customer_uid: int,
    email: str,
    purpose: str,
) -> tuple[str, str]:
    """Invalidates older unused tokens for (uid, purpose) and returns (otp_6digit, raw_link_token)."""
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    ttl_min = _VERIFY_OTP_MINUTES if purpose == "verify" else _RESET_OTP_MINUTES
    exp_iso = (now_dt + datetime.timedelta(minutes=ttl_min)).isoformat()
    otp = f"{secrets.randbelow(1_000_000):06d}"
    link_tok = secrets.token_urlsafe(24)
    await db.execute(
        "UPDATE email_tokens SET used_at = ? WHERE customer_uid = ? AND purpose = ? AND used_at = ''",
        (now_iso, int(customer_uid), purpose),
    )
    await db.execute(
        """
        INSERT INTO email_tokens (
            customer_uid, email, purpose, code_hash, link_token_hash, attempts, expires_at, used_at, created_at
        ) VALUES (?, ?, ?, ?, ?, 0, ?, '', ?)
        """,
        (
            int(customer_uid), email, purpose,
            _hash_secret(f"otp:{purpose}:{customer_uid}:{otp}"),
            _hash_secret(f"lnk:{purpose}:{link_tok}"),
            exp_iso, now_iso,
        ),
    )
    return otp, link_tok


async def _serialize_auth_user(db: aiosqlite.Connection, customer_uid: int) -> dict[str, Any]:
    row = await (
        await db.execute(
            """
            SELECT tg_user_id, COALESCE(username, ''), COALESCE(full_name, ''), COALESCE(custom_display_name, ''),
                   COALESCE(email, ''), COALESCE(email_verified, 0), COALESCE(linked_tg_id, 0),
                   COALESCE(auth_provider, 'telegram'), COALESCE(wallet_balance_mmk, 0)
            FROM customers WHERE tg_user_id = ?
            """,
            (int(customer_uid),),
        )
    ).fetchone()
    if not row:
        return {"id": int(customer_uid)}
    id_rows = await (
        await db.execute("SELECT provider FROM user_auth_identities WHERE customer_uid = ?", (int(customer_uid),))
    ).fetchall()
    providers = sorted({str(r[0]) for r in id_rows if r[0]})
    uid = int(row[0])
    linked_tg = int(row[6] or 0)
    is_web_only = (not is_telegram_uid(uid)) and (not is_telegram_uid(linked_tg))
    if not providers:
        providers = [str(row[7] or ("telegram" if is_telegram_uid(uid) else "email"))]
    return {
        "id": uid,
        "username": str(row[1] or ""),
        "full_name": str(row[3] or row[2] or ""),
        "custom_display_name": str(row[3] or ""),
        "email": str(row[4] or ""),
        "email_verified": bool(int(row[5] or 0)) or is_telegram_uid(uid),
        "linked_tg_id": linked_tg if is_telegram_uid(linked_tg) else 0,
        "auth_provider": str(row[7] or "telegram"),
        "providers": providers,
        "is_web_only": is_web_only,
        "wallet_balance_mmk": int(row[8] or 0),
    }


def _verify_telegram_login_widget(payload: dict[str, Any]) -> dict[str, Any]:
    """Verifies Telegram Login Widget HMAC-SHA256 payload (per official Telegram Login docs)."""
    token = (BOT_TOKEN or "").strip()
    if not token:
        raise HTTPException(status_code=503, detail="Telegram login is not configured")
    provided_hash = str(payload.get("hash") or "").strip().lower()
    if not provided_hash or len(provided_hash) != 64:
        raise HTTPException(status_code=401, detail="Invalid Telegram login signature")
    auth_date = int(payload.get("auth_date") or 0)
    now_ts = int(time.time())
    if auth_date <= 0 or auth_date > now_ts + 300 or (now_ts - auth_date) > 86400:
        raise HTTPException(status_code=401, detail="Telegram login expired — please try again")
    check_fields = {}
    for k in ("id", "first_name", "last_name", "username", "photo_url", "auth_date"):
        v = payload.get(k)
        if v is not None and str(v) != "":
            check_fields[k] = str(v)
    data_check_string = "\n".join(f"{k}={check_fields[k]}" for k in sorted(check_fields.keys()))
    secret_key = hashlib.sha256(token.encode("utf-8")).digest()
    expected_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, provided_hash):
        raise HTTPException(status_code=401, detail="Invalid Telegram login signature")
    tg_id = int(payload.get("id") or 0)
    if not is_telegram_uid(tg_id):
        raise HTTPException(status_code=400, detail="Invalid Telegram user ID")
    first = str(payload.get("first_name") or "").strip()
    last = str(payload.get("last_name") or "").strip()
    return {
        "id": tg_id,
        "first_name": first,
        "last_name": last,
        "full_name": f"{first} {last}".strip() or str(payload.get("username") or tg_id),
        "username": str(payload.get("username") or "").strip().lstrip("@"),
        "photo_url": str(payload.get("photo_url") or "").strip(),
    }


# ==========================================
# PYDANTIC MODELS
# ==========================================
class RegisterRequest(BaseModel):
    full_name: str = Field(..., min_length=2, max_length=40)
    email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=8, max_length=128)
    fp_hash: str = Field(default="", max_length=64)
    website: str = Field(default="", max_length=120)  # honeypot


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)
    password: str = Field(..., min_length=1, max_length=128)
    fp_hash: str = Field(default="", max_length=64)


class VerifyEmailRequest(BaseModel):
    email: str = Field(default="", max_length=160)
    code: str = Field(default="", max_length=12)
    token: str = Field(default="", max_length=128)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=160)


class ResetPasswordRequest(BaseModel):
    email: str = Field(default="", max_length=160)
    code: str = Field(default="", max_length=12)
    token: str = Field(default="", max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)
    fp_hash: str = Field(default="", max_length=64)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)


class GoogleAuthRequest(BaseModel):
    id_token: str = Field(..., min_length=20, max_length=4096)
    fp_hash: str = Field(default="", max_length=64)


class TelegramWidgetRequest(BaseModel):
    id: int
    first_name: str = ""
    last_name: str | None = None
    username: str | None = None
    photo_url: str | None = None
    auth_date: int
    hash: str
    fp_hash: str = Field(default="", max_length=64)


# ==========================================
# ENDPOINTS
# ==========================================
@router.get("/config")
async def auth_config() -> dict[str, Any]:
    return {
        "web_auth_enabled": True,
        "google_client_id": os.getenv("GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID).strip(),
        "telegram_bot_username": await _get_bot_username(),
    }


@router.get("/me")
async def auth_me(user: dict[str, Any] = Depends(get_current_tg_user)) -> dict[str, Any]:
    async with open_db() as db:
        return {"ok": True, "user": await _serialize_auth_user(db, int(user["id"]))}


@router.post("/register")
async def register_email_account(
    body: RegisterRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    if (body.website or "").strip():
        raise HTTPException(status_code=400, detail="Unable to complete registration.")

    try:
        norm_email, canon_email = canonicalize_email(body.email)
    except ValueError:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")

    domain = norm_email.split("@", 1)[1]
    if domain in DISPOSABLE_EMAIL_DOMAINS:
        raise HTTPException(status_code=400, detail="Temporary/disposable email addresses are not allowed.")

    _validate_password_strength(body.password, norm_email)
    clean_name = re.sub(r"\s+", " ", (body.full_name or "").strip())[:40]
    if len(clean_name) < 2:
        raise HTTPException(status_code=400, detail="Please enter your name (2–40 characters).")

    ip_str = extract_client_ip(request)
    ip_h, _ = _ip_subnet_hash(ip_str)
    device_id = _get_or_set_device_id(request, response)
    if not rate_limiter.check(_rl_ip_key(ip_str), "auth_reg_burst", limit=6, window_sec=600):
        raise HTTPException(status_code=429, detail="Too many signup attempts — please wait a few minutes.")

    pw_hash = await hash_password(body.password)
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    cutoff_ip_24h = (now_dt - datetime.timedelta(hours=24)).isoformat()
    cutoff_dev_7d = (now_dt - datetime.timedelta(days=7)).isoformat()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            # IP & device anti-spam caps
            if ip_h:
                ip_cnt = int((await (await db.execute(
                    "SELECT COUNT(*) FROM auth_device_logs WHERE event_type = 'register' AND ip_hash = ? AND created_at >= ?",
                    (ip_h, cutoff_ip_24h),
                )).fetchone())[0] or 0)
                if ip_cnt >= 3:
                    await db.rollback()
                    raise HTTPException(status_code=429, detail="Too many accounts created from this network today. Try again tomorrow.")
            dev_cnt = int((await (await db.execute(
                "SELECT COUNT(*) FROM auth_device_logs WHERE event_type = 'register' AND device_id = ? AND created_at >= ?",
                (device_id, cutoff_dev_7d),
            )).fetchone())[0] or 0)
            if dev_cnt >= 2:
                await db.rollback()
                raise HTTPException(status_code=429, detail="Maximum accounts reached on this device. Please sign in instead.")

            # Canonical email duplicate guard (blocks Gmail dot / +tag aliasing)
            dup = await (await db.execute(
                "SELECT 1 FROM user_auth_identities WHERE canonical_email = ? LIMIT 1",
                (canon_email,),
            )).fetchone()
            if dup:
                await db.rollback()
                raise HTTPException(status_code=409, detail="An account with this email already exists. Please sign in.")

            new_uid = await allocate_web_customer_uid(db)
            await ensure_customer_row(db, new_uid, "", clean_name)
            await db.execute(
                """
                UPDATE customers
                SET email = ?, email_verified = 0, auth_provider = 'email', full_name = ?
                WHERE tg_user_id = ?
                """,
                (norm_email, clean_name, new_uid),
            )
            await db.execute(
                """
                INSERT INTO user_auth_identities (
                    customer_uid, provider, provider_uid, email, canonical_email,
                    password_hash, email_verified, created_at, updated_at
                ) VALUES (?, 'email', ?, ?, ?, ?, 0, ?, ?)
                """,
                (new_uid, canon_email, norm_email, canon_email, pw_hash, now_iso, now_iso),
            )
            otp, link_tok = await _issue_email_token(db, new_uid, norm_email, "verify")
            await _create_web_session(
                db, new_uid, request, response,
                device_id=device_id, fp_hash=body.fp_hash, event_type="register",
            )
            user_out = await _serialize_auth_user(db, new_uid)
            await db.commit()
        except HTTPException:
            raise
        except sqlite3.IntegrityError:
            await db.rollback()
            raise HTTPException(status_code=409, detail="An account with this email already exists.")
        except Exception:
            await db.rollback()
            raise

    verify_url = f"{get_web_app_url()}/?verify_token={link_tok}"
    mail_res = await send_verification_email(norm_email, clean_name, otp, verify_url)
    asyncio.create_task(notify_new_user_signup(new_uid, clean_name, "Email", norm_email))
    await log_app_event("auth_register_email", tg_user_id=new_uid, detail={"provider": "email"})
    return {
        "ok": True,
        "user": user_out,
        "needs_verification": True,
        "email_sent": bool(mail_res.get("sent")),
        "email_dry_run": bool(mail_res.get("dry_run")),
    }


@router.post("/verify-email")
async def verify_email(
    body: VerifyEmailRequest,
    request: Request,
    response: Response,
    current_user: dict[str, Any] | None = Depends(get_optional_tg_user),
) -> dict[str, Any]:
    raw_token = (body.token or "").strip()
    raw_code = re.sub(r"\D", "", (body.code or ""))
    now_iso = now_mmt_iso()

    if not raw_token and len(raw_code) != 6:
        raise HTTPException(status_code=400, detail="Enter the 6-digit verification code.")

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            tok_row = None
            if raw_token:
                lh = _hash_secret(f"lnk:verify:{raw_token}")
                tok_row = await (await db.execute(
                    """
                    SELECT id, customer_uid, email, code_hash, attempts, expires_at
                    FROM email_tokens
                    WHERE purpose = 'verify' AND link_token_hash = ? AND used_at = ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (lh,),
                )).fetchone()
                if not tok_row:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Verification link is invalid or already used.")
                if str(tok_row[5]) < now_iso:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Verification link expired. Please request a new code.")
                target_uid = int(tok_row[1])
                target_email = str(tok_row[2])
            else:
                target_uid = int(current_user["id"]) if current_user else 0
                if target_uid <= 0 and (body.email or "").strip():
                    try:
                        _, c_em = canonicalize_email(body.email)
                    except ValueError:
                        await db.rollback()
                        raise HTTPException(status_code=400, detail="Invalid email address.")
                    r_id = await (await db.execute(
                        "SELECT customer_uid FROM user_auth_identities WHERE provider = 'email' AND canonical_email = ? LIMIT 1",
                        (c_em,),
                    )).fetchone()
                    target_uid = int(r_id[0]) if r_id else 0
                if target_uid <= 0:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Please sign in first or provide your email.")

                tok_row = await (await db.execute(
                    """
                    SELECT id, customer_uid, email, code_hash, attempts, expires_at
                    FROM email_tokens
                    WHERE customer_uid = ? AND purpose = 'verify' AND used_at = ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (target_uid,),
                )).fetchone()
                if not tok_row:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="No active verification code found. Request a new one.")
                if int(tok_row[4] or 0) >= _MAX_OTP_ATTEMPTS:
                    await db.execute("UPDATE email_tokens SET used_at = ? WHERE id = ?", (now_iso, int(tok_row[0])))
                    await db.commit()
                    raise HTTPException(status_code=429, detail="Too many wrong codes. Please request a new code.")
                if str(tok_row[5]) < now_iso:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Verification code expired. Please request a new code.")
                expected_h = str(tok_row[3])
                actual_h = _hash_secret(f"otp:verify:{target_uid}:{raw_code}")
                if not hmac.compare_digest(expected_h, actual_h):
                    await db.execute("UPDATE email_tokens SET attempts = attempts + 1 WHERE id = ?", (int(tok_row[0]),))
                    await db.commit()
                    raise HTTPException(status_code=400, detail="Incorrect verification code.")
                target_email = str(tok_row[2])

            await db.execute("UPDATE email_tokens SET used_at = ? WHERE id = ?", (now_iso, int(tok_row[0])))
            await db.execute(
                "UPDATE user_auth_identities SET email_verified = 1, updated_at = ? WHERE customer_uid = ? AND provider = 'email'",
                (now_iso, target_uid),
            )
            await db.execute(
                "UPDATE customers SET email_verified = 1, email = ? WHERE tg_user_id = ?",
                (target_email, target_uid),
            )
            if not current_user or int(current_user["id"]) != target_uid:
                dev_id = _get_or_set_device_id(request, response)
                await _create_web_session(db, target_uid, request, response, device_id=dev_id, event_type="login")
            user_out = await _serialize_auth_user(db, target_uid)
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

    return {"ok": True, "user": user_out}


@router.post("/resend-verification")
async def resend_verification_email(
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if not rate_limiter.check(uid, "auth_resend_cd", limit=1, window_sec=60):
        raise HTTPException(status_code=429, detail="Please wait 60 seconds before requesting another code.")
    if not rate_limiter.check(uid, "auth_resend_day", limit=5, window_sec=86400):
        raise HTTPException(status_code=429, detail="Daily verification email limit reached.")

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute(
            "SELECT email, email_verified FROM user_auth_identities WHERE customer_uid = ? AND provider = 'email' LIMIT 1",
            (uid,),
        )).fetchone()
        if not row:
            await db.rollback()
            raise HTTPException(status_code=400, detail="No email login linked to this account.")
        if int(row[1] or 0) == 1:
            await db.rollback()
            return {"ok": True, "already_verified": True}
        to_email = str(row[0])
        otp, link_tok = await _issue_email_token(db, uid, to_email, "verify")
        await db.commit()

    verify_url = f"{get_web_app_url()}/?verify_token={link_tok}"
    mail_res = await send_verification_email(to_email, user.get("full_name") or "", otp, verify_url)
    return {"ok": True, "email_sent": bool(mail_res.get("sent")), "email_dry_run": bool(mail_res.get("dry_run"))}


@router.post("/login")
async def login_with_email(
    body: LoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    ip_str = extract_client_ip(request)
    if not rate_limiter.check(_rl_ip_key(ip_str), "auth_login_ip", limit=20, window_sec=900):
        raise HTTPException(status_code=429, detail="Too many login attempts. Please wait 15 minutes.")

    try:
        _, canon_email = canonicalize_email(body.email)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    if not rate_limiter.check(_rl_str_key(canon_email), "auth_login_em", limit=5, window_sec=900):
        raise HTTPException(status_code=429, detail="Too many failed attempts for this email. Wait 15 minutes.")

    async with open_db() as db:
        row = await (await db.execute(
            """
            SELECT customer_uid, password_hash FROM user_auth_identities
            WHERE provider = 'email' AND canonical_email = ? LIMIT 1
            """,
            (canon_email,),
        )).fetchone()

    stored_hash = str(row[1] or "") if row else ""
    pw_ok = await verify_password(body.password, stored_hash)
    if not row or not pw_ok:
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    uid = int(row[0])
    dev_id = _get_or_set_device_id(request, response)
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        await _create_web_session(db, uid, request, response, device_id=dev_id, fp_hash=body.fp_hash, event_type="login")
        user_out = await _serialize_auth_user(db, uid)
        await db.commit()
    await log_app_event("auth_login_email", tg_user_id=uid, detail={"provider": "email"})
    return {"ok": True, "user": user_out}


@router.post("/forgot-password")
async def forgot_password(body: ForgotPasswordRequest, request: Request) -> dict[str, Any]:
    ip_str = extract_client_ip(request)
    if not rate_limiter.check(_rl_ip_key(ip_str), "auth_fp_ip", limit=10, window_sec=900):
        raise HTTPException(status_code=429, detail="Too many requests. Please wait a few minutes.")

    generic_resp = {"ok": True, "message": "If an account exists for that email, we sent a password reset code."}
    try:
        norm_email, canon_email = canonicalize_email(body.email)
    except ValueError:
        return generic_resp

    if not rate_limiter.check(_rl_str_key(canon_email), "auth_fp_em", limit=3, window_sec=900):
        return generic_resp

    send_target: tuple[str, str, str, str] | None = None
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        row = await (await db.execute(
            """
            SELECT i.customer_uid, i.email, COALESCE(c.custom_display_name, c.full_name, '')
            FROM user_auth_identities i
            LEFT JOIN customers c ON c.tg_user_id = i.customer_uid
            WHERE i.provider = 'email' AND i.canonical_email = ?
            LIMIT 1
            """,
            (canon_email,),
        )).fetchone()
        if row:
            uid = int(row[0])
            em = str(row[1] or norm_email)
            nm = str(row[2] or "")
            otp, link_tok = await _issue_email_token(db, uid, em, "reset")
            send_target = (em, nm, otp, f"{get_web_app_url()}/?reset_token={link_tok}")
        await db.commit()

    if send_target:
        await send_password_reset_email(*send_target)
    return generic_resp


@router.post("/reset-password")
async def reset_password(
    body: ResetPasswordRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    _validate_password_strength(body.new_password, body.email)
    raw_token = (body.token or "").strip()
    raw_code = re.sub(r"\D", "", (body.code or ""))
    now_iso = now_mmt_iso()

    if not raw_token and (len(raw_code) != 6 or not (body.email or "").strip()):
        raise HTTPException(status_code=400, detail="Provide your email and 6-digit reset code.")

    new_hash = await hash_password(body.new_password)
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            if raw_token:
                lh = _hash_secret(f"lnk:reset:{raw_token}")
                tok_row = await (await db.execute(
                    """
                    SELECT id, customer_uid, code_hash, attempts, expires_at
                    FROM email_tokens
                    WHERE purpose = 'reset' AND link_token_hash = ? AND used_at = ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (lh,),
                )).fetchone()
                if not tok_row:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Reset link is invalid or already used.")
                if str(tok_row[4]) < now_iso:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Reset link expired. Please request a new one.")
                target_uid = int(tok_row[1])
            else:
                try:
                    _, c_em = canonicalize_email(body.email)
                except ValueError:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Invalid email address.")
                r_id = await (await db.execute(
                    "SELECT customer_uid FROM user_auth_identities WHERE provider = 'email' AND canonical_email = ? LIMIT 1",
                    (c_em,),
                )).fetchone()
                if not r_id:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Invalid or expired reset code.")
                target_uid = int(r_id[0])
                tok_row = await (await db.execute(
                    """
                    SELECT id, customer_uid, code_hash, attempts, expires_at
                    FROM email_tokens
                    WHERE customer_uid = ? AND purpose = 'reset' AND used_at = ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (target_uid,),
                )).fetchone()
                if not tok_row:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Invalid or expired reset code.")
                if int(tok_row[3] or 0) >= _MAX_OTP_ATTEMPTS:
                    await db.execute("UPDATE email_tokens SET used_at = ? WHERE id = ?", (now_iso, int(tok_row[0])))
                    await db.commit()
                    raise HTTPException(status_code=429, detail="Too many wrong codes. Please request a new reset code.")
                if str(tok_row[4]) < now_iso:
                    await db.rollback()
                    raise HTTPException(status_code=400, detail="Reset code expired. Please request a new one.")
                if not hmac.compare_digest(str(tok_row[2]), _hash_secret(f"otp:reset:{target_uid}:{raw_code}")):
                    await db.execute("UPDATE email_tokens SET attempts = attempts + 1 WHERE id = ?", (int(tok_row[0]),))
                    await db.commit()
                    raise HTTPException(status_code=400, detail="Incorrect reset code.")

            await db.execute("UPDATE email_tokens SET used_at = ? WHERE id = ?", (now_iso, int(tok_row[0])))
            await db.execute(
                "UPDATE user_auth_identities SET password_hash = ?, email_verified = 1, updated_at = ? WHERE customer_uid = ? AND provider = 'email'",
                (new_hash, now_iso, target_uid),
            )
            await db.execute("UPDATE customers SET email_verified = 1 WHERE tg_user_id = ?", (target_uid,))
            # Revoke ALL existing browser sessions after password reset!
            await db.execute("UPDATE web_sessions SET revoked = 1 WHERE customer_uid = ?", (target_uid,))
            dev_id = _get_or_set_device_id(request, response)
            await _create_web_session(db, target_uid, request, response, device_id=dev_id, fp_hash=body.fp_hash, event_type="login")
            user_out = await _serialize_auth_user(db, target_uid)
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise

    return {"ok": True, "user": user_out}


@router.post("/change-password")
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    _validate_password_strength(body.new_password, user.get("email") or "")
    async with open_db() as db:
        row = await (await db.execute(
            "SELECT password_hash FROM user_auth_identities WHERE customer_uid = ? AND provider = 'email' LIMIT 1",
            (uid,),
        )).fetchone()
    if not row:
        raise HTTPException(status_code=400, detail="No password login is attached to this account.")
    if not await verify_password(body.current_password, str(row[0] or "")):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")

    new_hash = await hash_password(body.new_password)
    now_iso = now_mmt_iso()
    cur_raw = request.cookies.get(SESSION_COOKIE_NAME) or ""
    cur_hash = hashlib.sha256(cur_raw.encode("utf-8")).hexdigest() if cur_raw else ""
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        await db.execute(
            "UPDATE user_auth_identities SET password_hash = ?, updated_at = ? WHERE customer_uid = ? AND provider = 'email'",
            (new_hash, now_iso, uid),
        )
        if cur_hash:
            await db.execute(
                "UPDATE web_sessions SET revoked = 1 WHERE customer_uid = ? AND token_hash != ?",
                (uid, cur_hash),
            )
        else:
            await db.execute("UPDATE web_sessions SET revoked = 1 WHERE customer_uid = ?", (uid,))
        await db.commit()
    return {"ok": True}


@router.post("/google")
async def login_with_google(
    body: GoogleAuthRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    client_id = os.getenv("GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID).strip()
    if not client_id:
        raise HTTPException(status_code=503, detail="Google Sign-In is not configured yet.")

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": body.id_token})
    except Exception:
        raise HTTPException(status_code=503, detail="Unable to verify Google Sign-In right now.")

    if r.status_code != 200:
        raise HTTPException(status_code=401, detail="Invalid Google Sign-In token.")

    info = r.json() or {}
    if str(info.get("aud") or "") != client_id:
        raise HTTPException(status_code=401, detail="Google token audience mismatch.")
    if str(info.get("iss") or "") not in ("https://accounts.google.com", "accounts.google.com"):
        raise HTTPException(status_code=401, detail="Invalid Google token issuer.")
    if str(info.get("email_verified") or "").lower() != "true":
        raise HTTPException(status_code=401, detail="Google email must be verified.")
    exp_ts = int(info.get("exp") or 0)
    if exp_ts <= int(time.time()):
        raise HTTPException(status_code=401, detail="Google Sign-In token expired.")

    sub = str(info.get("sub") or "").strip()
    raw_email = str(info.get("email") or "").strip()
    name = str(info.get("name") or "").strip()[:40] or raw_email.split("@", 1)[0]
    if not sub or not raw_email:
        raise HTTPException(status_code=401, detail="Incomplete Google account info.")
    norm_email, canon_email = canonicalize_email(raw_email)

    dev_id = _get_or_set_device_id(request, response)
    ip_h, _ = _ip_subnet_hash(extract_client_ip(request))
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            hit = await (await db.execute(
                "SELECT customer_uid FROM user_auth_identities WHERE provider = 'google' AND provider_uid = ? LIMIT 1",
                (sub,),
            )).fetchone()
            ev_type = "oauth"
            if hit:
                target_uid = int(hit[0])
            else:
                # Link to existing verified email identity if canonical email matches
                em_hit = await (await db.execute(
                    "SELECT customer_uid FROM user_auth_identities WHERE canonical_email = ? LIMIT 1",
                    (canon_email,),
                )).fetchone()
                if em_hit:
                    target_uid = int(em_hit[0])
                else:
                    # Anti-spam cap on brand-new Google signups too
                    cutoff_ip = (now_dt - datetime.timedelta(hours=24)).isoformat()
                    if ip_h:
                        ip_cnt = int((await (await db.execute(
                            "SELECT COUNT(*) FROM auth_device_logs WHERE event_type = 'register' AND ip_hash = ? AND created_at >= ?",
                            (ip_h, cutoff_ip),
                        )).fetchone())[0] or 0)
                        if ip_cnt >= 5:
                            await db.rollback()
                            raise HTTPException(status_code=429, detail="Too many new accounts from this network today.")
                    target_uid = await allocate_web_customer_uid(db)
                    await ensure_customer_row(db, target_uid, "", name)
                    ev_type = "register"

                await db.execute(
                    """
                    INSERT OR IGNORE INTO user_auth_identities (
                        customer_uid, provider, provider_uid, email, canonical_email,
                        password_hash, email_verified, created_at, updated_at
                    ) VALUES (?, 'google', ?, ?, ?, '', 1, ?, ?)
                    """,
                    (target_uid, sub, norm_email, canon_email, now_iso, now_iso),
                )
                await db.execute(
                    """
                    UPDATE customers
                    SET email = CASE WHEN email = '' THEN ? ELSE email END,
                        email_verified = 1,
                        auth_provider = CASE WHEN ? = 'register' OR auth_provider = '' THEN 'google' ELSE auth_provider END
                    WHERE tg_user_id = ?
                    """,
                    (norm_email, ev_type, target_uid),
                )

            await _create_web_session(db, target_uid, request, response, device_id=dev_id, fp_hash=body.fp_hash, event_type=ev_type)
            user_out = await _serialize_auth_user(db, target_uid)
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise
    if ev_type == "register":
        asyncio.create_task(notify_new_user_signup(target_uid, name, "Google", norm_email))
    await log_app_event("auth_google_ok", tg_user_id=target_uid, detail={"provider": "google", "event_type": ev_type})
    return {"ok": True, "user": user_out}


@router.post("/telegram-widget")
async def login_with_telegram_widget(
    body: TelegramWidgetRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    verify_csrf_origin(request, allow_missing=True)
    tg_user = _verify_telegram_login_widget(body.model_dump())
    tg_id = int(tg_user["id"])
    dev_id = _get_or_set_device_id(request, response)
    now_iso = now_mmt_iso()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            # Reuse linked web customer if this Telegram ID was previously linked to one
            id_row = await (await db.execute(
                "SELECT customer_uid FROM user_auth_identities WHERE provider = 'telegram' AND provider_uid = ? LIMIT 1",
                (str(tg_id),),
            )).fetchone()
            target_uid = int(id_row[0]) if id_row else tg_id
            existed_cust = await (await db.execute("SELECT 1 FROM customers WHERE tg_user_id = ? LIMIT 1", (target_uid,))).fetchone()
            await ensure_customer_row(db, target_uid, tg_user["username"], tg_user["full_name"])
            if not id_row:
                await db.execute(
                    """
                    INSERT OR IGNORE INTO user_auth_identities (
                        customer_uid, provider, provider_uid, email, canonical_email,
                        password_hash, email_verified, created_at, updated_at
                    ) VALUES (?, 'telegram', ?, '', '', '', 1, ?, ?)
                    """,
                    (target_uid, str(tg_id), now_iso, now_iso),
                )
            await _create_web_session(db, target_uid, request, response, device_id=dev_id, fp_hash=body.fp_hash, event_type="oauth")
            user_out = await _serialize_auth_user(db, target_uid)
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    if not existed_cust:
        ident = f"@{tg_user['username']}" if tg_user["username"] else str(tg_id)
        asyncio.create_task(notify_new_user_signup(target_uid, tg_user["full_name"], "Telegram Web", ident))
    await log_app_event("auth_telegram_ok", tg_user_id=target_uid, detail={"provider": "telegram", "new": not existed_cust})
    return {"ok": True, "user": user_out}


@router.post("/link/telegram")
async def link_telegram_to_web_account(
    body: TelegramWidgetRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    if is_telegram_uid(uid):
        return {"ok": True, "already_telegram": True}
    tg_user = _verify_telegram_login_widget(body.model_dump())
    tg_id = int(tg_user["id"])
    now_iso = now_mmt_iso()

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            existing_id = await (await db.execute(
                "SELECT customer_uid FROM user_auth_identities WHERE provider = 'telegram' AND provider_uid = ? LIMIT 1",
                (str(tg_id),),
            )).fetchone()
            if existing_id and int(existing_id[0]) != uid:
                await db.rollback()
                raise HTTPException(status_code=409, detail="This Telegram account is already linked to another AShop account.")

            tg_cust = await (await db.execute(
                "SELECT total_orders, COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?",
                (tg_id,),
            )).fetchone()
            if tg_cust and (int(tg_cust[0] or 0) > 0 or int(tg_cust[1] or 0) > 0):
                await db.rollback()
                raise HTTPException(
                    status_code=409,
                    detail="That Telegram account already has orders or wallet balance — sign in directly with Telegram instead.",
                )

            await db.execute(
                "UPDATE customers SET linked_tg_id = ?, username = CASE WHEN username = '' THEN ? ELSE username END WHERE tg_user_id = ?",
                (tg_id, tg_user["username"], uid),
            )
            await db.execute(
                """
                INSERT OR IGNORE INTO user_auth_identities (
                    customer_uid, provider, provider_uid, email, canonical_email,
                    password_hash, email_verified, created_at, updated_at
                ) VALUES (?, 'telegram', ?, '', '', '', 1, ?, ?)
                """,
                (uid, str(tg_id), now_iso, now_iso),
            )
            user_out = await _serialize_auth_user(db, uid)
            await db.commit()
        except HTTPException:
            raise
        except Exception:
            await db.rollback()
            raise
    await log_app_event("auth_tg_linked", tg_user_id=uid, detail={"provider": "telegram"})
    return {"ok": True, "user": user_out}


@router.post("/logout")
async def logout_web(request: Request, response: Response) -> dict[str, Any]:
    raw = request.cookies.get(SESSION_COOKIE_NAME) or ""
    if raw:
        th = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        async with open_db() as db:
            await db.execute("UPDATE web_sessions SET revoked = 1 WHERE token_hash = ?", (th,))
            await db.commit()
    _clear_session_cookie(request, response)
    return {"ok": True}


@router.post("/logout-all")
async def logout_all_web(
    request: Request,
    response: Response,
    user: dict[str, Any] = Depends(get_current_tg_user),
) -> dict[str, Any]:
    uid = int(user["id"])
    async with open_db() as db:
        await db.execute("UPDATE web_sessions SET revoked = 1 WHERE customer_uid = ?", (uid,))
        await db.commit()
    _clear_session_cookie(request, response)
    return {"ok": True}
