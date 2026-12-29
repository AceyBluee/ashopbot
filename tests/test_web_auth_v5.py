import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import httpx

import config_db
import miniapp_api
import miniapp_auth
import orders_crm
import web_api
import web_auth


ORIGIN_HEADER = {"Origin": "https://staging-app.ashopmyanmar.com"}


def _sign_telegram_widget(data: dict, bot_token: str) -> dict:
    payload = {k: v for k, v in data.items() if k != "hash" and v is not None}
    check_string = "\n".join(f"{k}={payload[k]}" for k in sorted(payload.keys()))
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    sig = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    return {**payload, "hash": sig}


class WebAuthV5Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_v5.db")
        self.staging_dir = os.path.join(self.tmpdir.name, "receipt_staging")
        self.bot_token = "123456:TESTTOKEN"
        self.google_cid = "test-google-client-id.apps.googleusercontent.com"
        self._patches = [
            patch.object(config_db, "DB_PATH", self.db_path),
            patch.object(config_db, "RECEIPT_STAGING_DIR", self.staging_dir),
            patch.object(config_db, "BOT_TOKEN", self.bot_token),
            patch.object(config_db, "GOOGLE_CLIENT_ID", self.google_cid),
            patch.object(config_db, "RESEND_API_KEY", ""),
            patch.object(orders_crm, "DB_PATH", self.db_path),
            patch.object(orders_crm, "BOT_TOKEN", self.bot_token),
            patch.object(miniapp_api, "DB_PATH", self.db_path),
            patch.object(miniapp_api, "BOT_TOKEN", self.bot_token),
            patch.object(miniapp_api, "GOOGLE_CLIENT_ID", self.google_cid),
            patch.object(miniapp_auth, "BOT_TOKEN", self.bot_token),
            patch.object(web_auth, "DB_PATH", self.db_path),
            patch.object(web_auth, "BOT_TOKEN", self.bot_token),
            patch.object(web_auth, "GOOGLE_CLIENT_ID", self.google_cid),
            patch("kpay_ocr.DB_PATH", self.db_path),
            patch.dict(os.environ, {"GOOGLE_CLIENT_ID": self.google_cid, "RESEND_API_KEY": ""}, clear=False),
        ]
        for p in self._patches:
            p.start()
        config_db.invalidate_config_cache()
        miniapp_api._store_meta_cache = None
        miniapp_api.rate_limiter._buckets.clear()
        miniapp_auth.rate_limiter._buckets.clear()
        web_auth.rate_limiter._buckets.clear()
        await config_db.init_db()
        await config_db.set_config("toggle_miniapp_enabled", "1")
        await config_db.set_config("toggle_plus_in_stock", "1")
        await config_db.set_config("stock_qty_plus", "5000")
        await config_db.set_config("toggle_partner_ledger", "0")
        await config_db.set_config("toggle_dm_done_message", "1")
        self.transport = httpx.ASGITransport(app=web_api.app)

    async def asyncTearDown(self):
        for p in reversed(self._patches):
            p.stop()
        config_db.invalidate_config_cache()
        miniapp_api._store_meta_cache = None
        self.tmpdir.cleanup()

    async def _client(self, ip: str = "203.0.113.10") -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self.transport,
            base_url="https://staging-api.ashopmyanmar.com",
            headers={**ORIGIN_HEADER, "X-Forwarded-For": ip},
        )

    async def test_01_guest_bootstrap_and_auth_config(self):
        async with await self._client() as client:
            r_cfg = await client.get("/api/auth/config")
            self.assertEqual(r_cfg.status_code, 200)
            cfg_data = r_cfg.json()
            self.assertTrue(cfg_data["web_auth_enabled"])
            self.assertEqual(cfg_data["google_client_id"], self.google_cid)

            r_bs = await client.get("/api/miniapp/bootstrap")
            self.assertEqual(r_bs.status_code, 200)
            bs = r_bs.json()
            self.assertFalse(bs["authenticated"])
            self.assertIsNone(bs["user"])
            self.assertTrue(bs["store"]["web_auth_enabled"])
            self.assertTrue(len(bs["products"]) >= 1)

    async def test_02_register_guards_disjoint_uid_and_caps(self):
        async with await self._client("198.51.100.1") as client:
            # Honeypot rejected
            r_hp = await client.post("/api/auth/register", json={
                "full_name": "Spam Bot",
                "email": "bot@example.com",
                "password": "StrongPassword99!",
                "website": "https://spam.example",
            })
            self.assertEqual(r_hp.status_code, 400)

            # Disposable email rejected
            r_disp = await client.post("/api/auth/register", json={
                "full_name": "Temp User",
                "email": "abc@mailinator.com",
                "password": "StrongPassword99!",
            })
            self.assertEqual(r_disp.status_code, 400)

            # Weak password rejected
            r_wk = await client.post("/api/auth/register", json={
                "full_name": "Weak User",
                "email": "weak@example.com",
                "password": "short",
            })
            self.assertIn(r_wk.status_code, (400, 422))

            # Valid registration creates disjoint UID >= WEB_UID_BASE, scrypt hash, cookies, and email_tokens
            sent_mail = {}
            async def _fake_verify_mail(to_email, full_name, otp, verify_url):
                sent_mail["otp"] = otp
                sent_mail["verify_url"] = verify_url
                return {"sent": False, "dry_run": True}

            with patch.object(web_auth, "send_verification_email", side_effect=_fake_verify_mail):
                r_ok = await client.post("/api/auth/register", json={
                    "full_name": "Test Buyer",
                    "email": "test.user+shop@gmail.com",
                    "password": "StrongPassword99!",
                    "fp_hash": "fp_dev1",
                })
            self.assertEqual(r_ok.status_code, 200, r_ok.text)
            body = r_ok.json()
            self.assertTrue(body["ok"])
            self.assertTrue(body["needs_verification"])
            uid1 = int(body["user"]["id"])
            self.assertGreaterEqual(uid1, config_db.WEB_UID_BASE)
            self.assertFalse(config_db.is_telegram_uid(uid1))
            self.assertIn("ashop_session", client.cookies)
            self.assertIn("ashop_did", client.cookies)
            self.assertEqual(len(sent_mail.get("otp", "")), 6)

            async with aiosqlite.connect(self.db_path) as db:
                pw_row = await (await db.execute(
                    "SELECT password_hash FROM user_auth_identities WHERE customer_uid = ? AND provider = 'email'",
                    (uid1,),
                )).fetchone()
                self.assertTrue(str(pw_row[0]).startswith("scrypt$"))
                tok_cnt = int((await (await db.execute(
                    "SELECT COUNT(*) FROM email_tokens WHERE customer_uid = ? AND purpose = 'verify'",
                    (uid1,),
                )).fetchone())[0])
                self.assertEqual(tok_cnt, 1)

            # Gmail canonical duplicate blocked (dots + tag stripped)
            r_dup = await client.post("/api/auth/register", json={
                "full_name": "Dup Buyer",
                "email": "testuser@gmail.com",
                "password": "AnotherStrongPassword99!",
                "fp_hash": "fp_dev2",
            })
            self.assertEqual(r_dup.status_code, 409)

            # Device cap (2 accounts per 7d on same device cookie)
            with patch.object(web_auth, "send_verification_email", new_callable=AsyncMock, return_value={"sent": False, "dry_run": True}):
                r_2 = await client.post("/api/auth/register", json={
                    "full_name": "Second User",
                    "email": "second@example.com",
                    "password": "StrongPassword99!",
                })
                self.assertEqual(r_2.status_code, 200)
                r_3 = await client.post("/api/auth/register", json={
                    "full_name": "Third User",
                    "email": "third@example.com",
                    "password": "StrongPassword99!",
                })
                self.assertEqual(r_3.status_code, 429)

        # IP cap (3 accounts per 24h from same IP even with fresh device cookies)
        with patch.object(web_auth, "send_verification_email", new_callable=AsyncMock, return_value={"sent": False, "dry_run": True}):
            for idx in range(3):
                async with await self._client("198.51.100.77") as c_fresh:
                    resp = await c_fresh.post("/api/auth/register", json={
                        "full_name": f"IP User {idx}",
                        "email": f"ipuser{idx}@example.com",
                        "password": "StrongPassword99!",
                    })
                    self.assertEqual(resp.status_code, 200, resp.text)
            async with await self._client("198.51.100.77") as c_over:
                resp4 = await c_over.post("/api/auth/register", json={
                    "full_name": "IP User 4",
                    "email": "ipuser4@example.com",
                    "password": "StrongPassword99!",
                })
                self.assertEqual(resp4.status_code, 429)

    async def test_03_unverified_gate_otp_attempts_and_link_verify(self):
        captured = {}
        async def _fake_mail(to_email, full_name, otp, verify_url):
            captured["otp"] = otp
            captured["token"] = verify_url.split("verify_token=")[-1]
            return {"sent": False, "dry_run": True}

        async with await self._client("203.0.113.20") as client:
            with patch.object(web_auth, "send_verification_email", side_effect=_fake_mail):
                r_reg = await client.post("/api/auth/register", json={
                    "full_name": "Verify Me",
                    "email": "verifyme@example.com",
                    "password": "StrongPassword99!",
                })
            self.assertEqual(r_reg.status_code, 200)

            # Unverified web session gets 403 on checkout, topup, referral redeem
            r_chk = await client.post("/api/miniapp/checkouts", json={
                "items": [{"product_id": "robux-plus", "amount": 100, "roblox_username": "Builderman"}],
            })
            self.assertEqual(r_chk.status_code, 403)
            r_top = await client.post("/api/miniapp/wallet/topups", json={"amount_mmk": 5000})
            self.assertEqual(r_top.status_code, 403)
            r_ref = await client.post("/api/miniapp/referral/redeem", json={"code": "ABC123"})
            self.assertEqual(r_ref.status_code, 403)

            # 5 wrong OTP attempts invalidate token; 6th attempt returns 429
            wrong_code = "000000" if captured["otp"] != "000000" else "999999"
            for _ in range(5):
                r_bad = await client.post("/api/auth/verify-email", json={"code": wrong_code})
                self.assertEqual(r_bad.status_code, 400)
            r_lock = await client.post("/api/auth/verify-email", json={"code": captured["otp"]})
            self.assertEqual(r_lock.status_code, 429)

            # Resend and verify with valid link token
            with patch.object(web_auth, "send_verification_email", side_effect=_fake_mail):
                r_re = await client.post("/api/auth/resend-verification")
            self.assertEqual(r_re.status_code, 200)
            r_ver = await client.post("/api/auth/verify-email", json={"token": captured["token"]})
            self.assertEqual(r_ver.status_code, 200, r_ver.text)
            self.assertTrue(r_ver.json()["user"]["email_verified"])

            # Now POST /api/miniapp/checkouts is no longer blocked by email verification (403)
            r_chk2 = await client.post("/api/miniapp/checkouts", json={
                "items": [{"product_id": "robux-plus", "amount": 100, "roblox_username": "Builderman"}],
            })
            self.assertNotEqual(r_chk2.status_code, 403)

    async def test_04_login_lockout_csrf_and_password_reset_revokes_sessions(self):
        reset_mail = {}
        async def _fake_reset(to_email, full_name, otp, reset_url):
            reset_mail["otp"] = otp
            reset_mail["token"] = reset_url.split("reset_token=")[-1]
            return {"sent": False, "dry_run": True}

        async with await self._client("203.0.113.30") as c1:
            with patch.object(web_auth, "send_verification_email", new_callable=AsyncMock, return_value={"sent": False, "dry_run": True}):
                r_reg = await c1.post("/api/auth/register", json={
                    "full_name": "Sec User",
                    "email": "secuser@example.com",
                    "password": "OldPassword99!",
                })
            self.assertEqual(r_reg.status_code, 200)
            uid = int(r_reg.json()["user"]["id"])

            # CSRF check blocks mutating cookie request with bad Origin
            r_csrf_bad = await c1.post(
                "/api/auth/logout-all",
                headers={"Origin": "https://evil.example"},
            )
            self.assertEqual(r_csrf_bad.status_code, 403)
            # Missing Origin also blocked on cookie-authenticated mutation
            async with httpx.AsyncClient(
                transport=self.transport,
                base_url="https://staging-api.ashopmyanmar.com",
                cookies=c1.cookies,
            ) as c_no_origin:
                r_csrf_miss = await c_no_origin.post("/api/auth/logout-all")
                self.assertEqual(r_csrf_miss.status_code, 403)

            # Create a second session on another client
            async with await self._client("203.0.113.31") as c2:
                r_ok2 = await c2.post("/api/auth/login", json={
                    "email": "secuser@example.com",
                    "password": "OldPassword99!",
                })
                self.assertEqual(r_ok2.status_code, 200)

                # Reset password revokes ALL prior sessions
                with patch.object(web_auth, "send_password_reset_email", side_effect=_fake_reset):
                    r_fp = await c2.post("/api/auth/forgot-password", json={"email": "secuser@example.com"})
                self.assertEqual(r_fp.status_code, 200)
                r_rst = await c2.post("/api/auth/reset-password", json={
                    "email": "secuser@example.com",
                    "code": reset_mail["otp"],
                    "new_password": "NewPassword123!",
                })
                self.assertEqual(r_rst.status_code, 200, r_rst.text)

                # Old session c1 is now revoked (401)
                r_me_old = await c1.get("/api/auth/me")
                self.assertEqual(r_me_old.status_code, 401)
                # c2 has fresh valid session
                r_me_new = await c2.get("/api/auth/me")
                self.assertEqual(r_me_new.status_code, 200)
                self.assertEqual(int(r_me_new.json()["user"]["id"]), uid)

        # Login lockout after 5 failed attempts
        web_auth.rate_limiter._buckets.clear()
        async with await self._client("203.0.113.35") as c_bf:
            for _ in range(5):
                r_bad = await c_bf.post("/api/auth/login", json={
                    "email": "secuser@example.com",
                    "password": "WrongPassword!",
                })
                self.assertEqual(r_bad.status_code, 401)
            r_locked = await c_bf.post("/api/auth/login", json={
                "email": "secuser@example.com",
                "password": "NewPassword123!",
            })
            self.assertEqual(r_locked.status_code, 429)

    async def test_05_google_oauth_and_telegram_widget_reuse_existing_uid(self):
        # Mock Google tokeninfo response
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {
            "aud": self.google_cid,
            "iss": "https://accounts.google.com",
            "email_verified": "true",
            "exp": str(int(time.time()) + 3600),
            "sub": "google-sub-999111",
            "email": "googlebuyer@gmail.com",
            "name": "Google Buyer",
        }
        fake_http = AsyncMock()
        fake_http.__aenter__.return_value = fake_http
        fake_http.__aexit__.return_value = False
        fake_http.get.return_value = fake_resp

        async with await self._client("203.0.113.40") as client:
            with patch.object(web_auth.httpx, "AsyncClient", return_value=fake_http):
                r_g = await client.post("/api/auth/google", json={"id_token": "x" * 32, "fp_hash": "fp_g1"})
            self.assertEqual(r_g.status_code, 200, r_g.text)
            g_user = r_g.json()["user"]
            self.assertGreaterEqual(int(g_user["id"]), config_db.WEB_UID_BASE)
            self.assertTrue(g_user["email_verified"])
            self.assertEqual(g_user["auth_provider"], "google")

        # Existing Telegram user with wallet balance
        tg_uid = 555777888
        async with aiosqlite.connect(self.db_path) as db:
            await config_db.ensure_customer_row(db, tg_uid, "existing_tg", "Existing TG")
            await config_db.credit_wallet_mmk(db, tg_uid, 12500, "ADMIN_ADJUST", ref_id="SEED-TG", note="Seed")
            await db.commit()

        signed_tg = _sign_telegram_widget({
            "id": tg_uid,
            "first_name": "Existing",
            "last_name": "TG",
            "username": "existing_tg",
            "auth_date": int(time.time()),
        }, self.bot_token)

        async with await self._client("203.0.113.41") as c_tg:
            r_tg = await c_tg.post("/api/auth/telegram-widget", json=signed_tg)
            self.assertEqual(r_tg.status_code, 200, r_tg.text)
            self.assertEqual(int(r_tg.json()["user"]["id"]), tg_uid)
            r_bs = await c_tg.get("/api/miniapp/bootstrap")
            self.assertEqual(r_bs.status_code, 200)
            self.assertEqual(int(r_bs.json()["user"]["wallet_balance_mmk"]), 12500)

    async def test_06_percentage_referral_rewards_and_anti_abuse_blocks(self):
        await config_db.set_config("toggle_referral_reward", "1")
        await config_db.set_config("referral_reward_mode", "percent")
        await config_db.set_config("referral_reward_pct", "2")
        await config_db.set_config("referral_min_order_mmk", "5000")
        await config_db.set_config("referral_reward_cap_mmk", "5000")
        await config_db.set_config("referral_scope", "first_order")
        await config_db.set_config("referral_payout_target", "both")

        ref_uid = 900_000_000_101
        ok_buyer = 900_000_000_102
        dev_buyer = 900_000_000_103
        rblx_buyer = 900_000_000_104
        ip_buyer = 900_000_000_105
        now_iso = config_db.now_mmt_iso()

        async with aiosqlite.connect(self.db_path) as db:
            for u, un in [
                (ref_uid, "referrer"),
                (ok_buyer, "okbuyer"),
                (dev_buyer, "devbuyer"),
                (rblx_buyer, "rblxbuyer"),
                (ip_buyer, "ipbuyer"),
            ]:
                await config_db.ensure_customer_row(db, u, un, un)
            for b in (ok_buyer, dev_buyer, rblx_buyer, ip_buyer):
                await db.execute("UPDATE customers SET referred_by = ? WHERE tg_user_id = ?", (ref_uid, b))
            # Seed referrer signals (+ 1 completed order to satisfy 1-order referral unlock gate)
            await db.execute("UPDATE customers SET roblox_usernames = 'SharedHero' WHERE tg_user_id = ?", (ref_uid,))
            await db.execute(
                """
                INSERT INTO orders (
                    ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                    start_time, end_time, status, method, paid_to, settled, customer_chat_id
                ) VALUES ('#ORD-REF-SEED', 'referrer', 'SharedHero', 200, 12800, 9200, ?, ?, 'COMPLETED', 'PLUS', 'ME', 1, ?)
                """,
                (now_iso, now_iso, ref_uid),
            )
            await db.execute(
                "INSERT INTO auth_device_logs (customer_uid, event_type, ip_hash, ip_subnet, device_id, fp_hash, created_at) VALUES (?, 'register', 'ip_ref', 'sub_ref', 'dev_ref', 'fp_ref', ?)",
                (ref_uid, now_iso),
            )
            # Clean buyer distinct signals
            await db.execute(
                "INSERT INTO auth_device_logs (customer_uid, event_type, ip_hash, ip_subnet, device_id, fp_hash, created_at) VALUES (?, 'register', 'ip_ok', 'sub_ok', 'dev_ok', 'fp_ok', ?)",
                (ok_buyer, now_iso),
            )
            # Abuse 1: shared device/fp
            await db.execute(
                "INSERT INTO auth_device_logs (customer_uid, event_type, ip_hash, ip_subnet, device_id, fp_hash, created_at) VALUES (?, 'register', 'ip_d', 'sub_d', 'dev_ref', 'fp_d', ?)",
                (dev_buyer, now_iso),
            )
            # Abuse 3: shared IP within 24h
            await db.execute(
                "INSERT INTO auth_device_logs (customer_uid, event_type, ip_hash, ip_subnet, device_id, fp_hash, created_at) VALUES (?, 'register', 'ip_ref', 'sub_ref', 'dev_i', 'fp_i', ?)",
                (ip_buyer, now_iso),
            )
            await db.commit()

        # Legitimate buyer: 2% of 20,000 = 400 Ks paid to both referrer AND buyer
        res_ok = await config_db.record_customer_completed_order(
            ok_buyer, "okbuyer", "Ok Buyer", "UniquePlayer1", 300, 20000, now_iso, order_ref_id="#ORD-REF-1",
        )
        self.assertIsNotNone(res_ok["referral_awarded"])
        self.assertEqual(int(res_ok["referral_awarded"]["coins"]), 400)

        # Idempotency: re-calling with same order_ref_id does not double-credit
        await config_db.record_customer_completed_order(
            ok_buyer, "okbuyer", "Ok Buyer", "UniquePlayer1", 300, 20000, now_iso, order_ref_id="#ORD-REF-1",
        )

        # Abuse 1 (shared device) blocked
        res_dev = await config_db.record_customer_completed_order(
            dev_buyer, "devbuyer", "Dev Buyer", "DevPlayer1", 300, 20000, now_iso, order_ref_id="#ORD-REF-2",
        )
        self.assertIsNone(res_dev["referral_awarded"])

        # Abuse 2 (shared Roblox username) blocked
        res_rblx = await config_db.record_customer_completed_order(
            rblx_buyer, "rblxbuyer", "Rblx Buyer", "sharedhero", 300, 20000, now_iso, order_ref_id="#ORD-REF-3",
        )
        self.assertIsNone(res_rblx["referral_awarded"])

        # Abuse 3 (shared IP 24h) blocked
        res_ip = await config_db.record_customer_completed_order(
            ip_buyer, "ipbuyer", "IP Buyer", "IpPlayer1", 300, 20000, now_iso, order_ref_id="#ORD-REF-4",
        )
        self.assertIsNone(res_ip["referral_awarded"])

        async with aiosqlite.connect(self.db_path) as db:
            ref_bal = int((await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (ref_uid,))).fetchone())[0])
            ok_bal = int((await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (ok_buyer,))).fetchone())[0])
        self.assertEqual(ref_bal, 400)
        self.assertEqual(ok_bal, 400)

    async def test_07_web_only_uid_skips_telegram_dm_but_adds_inbox_notif(self):
        web_uid = 900_000_000_555
        self.assertFalse(config_db.is_telegram_uid(web_uid))
        self.assertEqual(await config_db.resolve_telegram_dm_chat_id(web_uid), 0)

        now_iso = config_db.now_mmt_iso()
        async with aiosqlite.connect(self.db_path) as db:
            await config_db.ensure_customer_row(db, web_uid, "", "Web Only")
            await db.execute(
                """
                INSERT INTO wallet_topups (
                    topup_id, tg_user_id, tg_username, tg_full_name, amount_mmk, paid_to,
                    kpay_name_snapshot, kpay_phone_snapshot, status, created_at, expires_at, updated_at
                ) VALUES ('TOP-20261224-5555', ?, '', 'Web Only', 10000, 'ME', 'AShop', '09111', 'PENDING_REVIEW', ?, ?, ?)
                """,
                (web_uid, now_iso, now_iso, now_iso),
            )
            await db.commit()

        mock_bot = AsyncMock()
        res_top = await orders_crm.approve_wallet_topup(mock_bot, "TOP-20261224-5555", actor_id=1, actor_name="Admin", force_confirm=True)
        self.assertTrue(res_top["ok"])
        # No TG DM sent to 900_000_000_555!
        for call in mock_bot.send_message.await_args_list:
            self.assertNotEqual(call.kwargs.get("chat_id"), web_uid)

        # send_customer_done_review_message also safely skips web-only UID
        sent_ok = await orders_crm.send_customer_done_review_message(
            mock_bot, web_uid, ref_id="#ORD-WEB-1", roblox_user="WebPlayer", robux_amount=100, sale_price=6000,
        )
        self.assertFalse(sent_ok)
        for call in mock_bot.send_photo.await_args_list:
            self.assertNotEqual(call.kwargs.get("chat_id"), web_uid)

        async with aiosqlite.connect(self.db_path) as db:
            n_cnt = int((await (await db.execute(
                "SELECT COUNT(*) FROM user_notifications WHERE tg_user_id = ? AND kind = 'TOPUP_APPROVED'",
                (web_uid,),
            )).fetchone())[0])
        self.assertGreaterEqual(n_cnt, 1)


if __name__ == "__main__":
    unittest.main()
