"""
Zero-dependency Web Push sender for AShop Myanmar (RFC 8291 aes128gcm + RFC 8292 VAPID ES256).
Uses the already-installed `cryptography` and `httpx` packages to keep 1 GB VPS RAM low.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import time
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import httpx

from config_db import log_app_event, now_mmt_iso, open_db

_push_http_client: httpx.AsyncClient | None = None


def _get_push_http_client() -> httpx.AsyncClient:
    global _push_http_client
    if _push_http_client is None or _push_http_client.is_closed:
        _push_http_client = httpx.AsyncClient(
            timeout=10.0,
            limits=httpx.Limits(max_connections=6, max_keepalive_connections=3),
        )
    return _push_http_client


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(s: str) -> bytes:
    clean = str(s or "").strip()
    pad = "=" * (-len(clean) % 4)
    return base64.urlsafe_b64decode(clean + pad)


def _public_key_bytes_x962(priv_key: ec.EllipticCurvePrivateKey) -> bytes:
    return priv_key.public_key().public_bytes(
        encoding=serialization.Encoding.X962,
        format=serialization.PublicFormat.UncompressedPoint,
    )


async def get_or_create_vapid_keys(db=None) -> tuple[str, str]:
    """Loads persisted VAPID P-256 keys from bot_config, generating once on first use."""
    async def _fetch(conn) -> tuple[str, str]:
        rows = dict(
            await (
                await conn.execute(
                    "SELECT key, value FROM bot_config WHERE key IN ('vapid_private_key_pem', 'vapid_public_key_b64')"
                )
            ).fetchall()
        )
        priv = str(rows.get("vapid_private_key_pem") or "").strip()
        pub = str(rows.get("vapid_public_key_b64") or "").strip()
        if priv and pub:
            return priv, pub

        key = ec.generate_private_key(ec.SECP256R1())
        priv_pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")
        pub_b64 = _b64u_encode(_public_key_bytes_x962(key))
        await conn.execute(
            "INSERT OR REPLACE INTO bot_config (key, value) VALUES ('vapid_private_key_pem', ?)",
            (priv_pem,),
        )
        await conn.execute(
            "INSERT OR REPLACE INTO bot_config (key, value) VALUES ('vapid_public_key_b64', ?)",
            (pub_b64,),
        )
        return priv_pem, pub_b64

    if db is not None:
        return await _fetch(db)
    async with open_db() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        priv_pem, pub_b64 = await _fetch(conn)
        await conn.commit()
        return priv_pem, pub_b64


def build_vapid_auth_header(
    endpoint: str,
    private_pem: str,
    public_b64: str,
    subject: str = "mailto:support@ashopmyanmar.com",
) -> str:
    """Builds RFC 8292 VAPID Authorization header (`vapid t=..., k=...`) using ES256."""
    parsed = urlparse(str(endpoint or ""))
    aud = f"{parsed.scheme}://{parsed.netloc}"
    header_b64 = _b64u_encode(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode("utf-8"))
    claims_b64 = _b64u_encode(
        json.dumps(
            {
                "aud": aud,
                "exp": int(time.time()) + 12 * 3600,
                "sub": subject,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = f"{header_b64}.{claims_b64}".encode("ascii")
    priv_key = serialization.load_pem_private_key(private_pem.encode("ascii"), password=None)
    der_sig = priv_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der_sig)
    raw_sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    jwt = f"{header_b64}.{claims_b64}.{_b64u_encode(raw_sig)}"
    return f"vapid t={jwt}, k={public_b64}"


def encrypt_web_push_payload(payload_bytes: bytes, p256dh_b64: str, auth_b64: str) -> bytes:
    """Encrypts Web Push payload bytes per RFC 8291 (aes128gcm content coding)."""
    ua_public_bytes = _b64u_decode(p256dh_b64)
    auth_secret = _b64u_decode(auth_b64)
    if len(ua_public_bytes) != 65 or ua_public_bytes[0] != 0x04:
        raise ValueError("Invalid p256dh public key")
    if len(auth_secret) < 16:
        raise ValueError("Invalid push auth secret")

    ua_public_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public_bytes)
    as_private_key = ec.generate_private_key(ec.SECP256R1())
    as_public_bytes = _public_key_bytes_x962(as_private_key)
    ecdh_secret = as_private_key.exchange(ec.ECDH(), ua_public_key)

    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + ua_public_bytes + as_public_bytes,
    ).derive(ecdh_secret)

    salt = os.urandom(16)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)

    ciphertext = AESGCM(cek).encrypt(nonce, payload_bytes + b"\x02", None)
    header = salt + struct.pack("!IB", 4096, len(as_public_bytes)) + as_public_bytes
    return header + ciphertext


async def send_web_push_to_user(
    tg_user_id: int,
    title: str,
    body: str,
    url: str = "/orders",
    tag: str = "",
) -> dict[str, int]:
    """Sends encrypted Web Push notifications to all active browser subscriptions for a user."""
    uid = int(tg_user_id or 0)
    if uid <= 0:
        return {"sent": 0, "removed": 0, "failed": 0}

    async with open_db() as db:
        subs = await (
            await db.execute(
                "SELECT id, endpoint, p256dh, auth FROM push_subscriptions WHERE tg_user_id = ?",
                (uid,),
            )
        ).fetchall()
        if not subs:
            return {"sent": 0, "removed": 0, "failed": 0}
        priv_pem, pub_b64 = await get_or_create_vapid_keys(db)
        await db.commit()

    payload_raw = json.dumps(
        {
            "title": str(title or "AShop Myanmar")[:90],
            "body": str(body or "")[:180],
            "url": str(url or "/orders")[:160],
            "tag": str(tag or "ashop")[:64],
            "ts": now_mmt_iso(),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")

    client = _get_push_http_client()
    sent = 0
    removed = 0
    failed = 0
    stale_ids: list[int] = []

    for sub_id, endpoint, p256dh, auth in subs:
        ep = str(endpoint or "").strip()
        if not ep.startswith("https://"):
            stale_ids.append(int(sub_id))
            continue
        try:
            enc_body = encrypt_web_push_payload(payload_raw, str(p256dh), str(auth))
            auth_hdr = build_vapid_auth_header(ep, priv_pem, pub_b64)
            resp = await client.post(
                ep,
                content=enc_body,
                headers={
                    "Authorization": auth_hdr,
                    "Content-Encoding": "aes128gcm",
                    "Content-Type": "application/octet-stream",
                    "TTL": "86400",
                    "Urgency": "high",
                },
            )
            if 200 <= resp.status_code < 300:
                sent += 1
            elif resp.status_code in (404, 410):
                stale_ids.append(int(sub_id))
                removed += 1
            else:
                failed += 1
        except Exception:
            failed += 1

    if stale_ids:
        async with open_db() as db:
            ph = ",".join("?" for _ in stale_ids)
            await db.execute(f"DELETE FROM push_subscriptions WHERE id IN ({ph})", tuple(stale_ids))
            await db.commit()

    await log_app_event(
        "web_push_sent" if sent > 0 else "web_push_failed",
        level="info" if sent > 0 else "warn",
        tg_user_id=uid,
        detail={"sent": sent, "removed": removed, "failed": failed, "tag": tag[:40]},
    )
    return {"sent": sent, "removed": removed, "failed": failed}
