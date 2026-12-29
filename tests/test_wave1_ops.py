import asyncio
import datetime
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config_db
import email_service
import miniapp_api
from miniapp_auth import get_current_tg_user, get_optional_tg_user


class TestWave1Ops(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "test_wave1.db")
        self._orig_config_db = config_db.DB_PATH
        self._orig_ma_db = miniapp_api.DB_PATH
        import orders_crm
        self._orig_crm_db = orders_crm.DB_PATH
        orders_crm.DB_PATH = self.db_path
        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        miniapp_api.clear_store_meta_cache()
        config_db.invalidate_config_cache()
        asyncio.run(config_db.init_db())

    def tearDown(self):
        import orders_crm
        orders_crm.DB_PATH = self._orig_crm_db
        config_db.DB_PATH = self._orig_config_db
        miniapp_api.DB_PATH = self._orig_ma_db
        miniapp_api.clear_store_meta_cache()
        config_db.invalidate_config_cache()
        self._tmpdir.cleanup()

    def test_debt_delta_me_vs_friend(self):
        # Owner KPay (ME) never ADDS debt
        self.assertEqual(config_db.compute_order_debt_delta(30000, 22000, "ME", own_stock=1, settled=0), 0)
        self.assertEqual(config_db.compute_order_debt_delta(30000, 22000, "ME", own_stock=0, settled=0), -22000)
        self.assertEqual(config_db.compute_order_debt_delta(30000, 22000, "ME", own_stock=0, settled=1), 0)
        # Partner KPay (FRIEND) adds full sale (own stock) or profit (partner stock)
        self.assertEqual(config_db.compute_order_debt_delta(30000, 22000, "FRIEND", own_stock=1, settled=0), 30000)
        self.assertEqual(config_db.compute_order_debt_delta(30000, 22000, "FRIEND", own_stock=0, settled=0), 8000)

    def test_email_branding_logo_and_otp_no_script(self):
        html_out = email_service._build_branded_html(
            heading_en="Verify your email",
            heading_my="အီးမေးလ် အတည်ပြုပေးပါ",
            greeting="Hi Acey,",
            body_en="Enter code below.",
            body_my="ကုဒ်ထည့်ပါ။",
            otp_code="482910",
            cta_label="Verify Email",
            cta_url="https://app.ashopmyanmar.com/?verify_token=abc",
            expiry_note_en="Expires in 15 min.",
            expiry_note_my="၁၅ မိနစ်။",
        )
        self.assertIn("https://ashopmyanmar.com/android-chrome-192x192.png", html_out)
        self.assertIn("user-select:all", html_out)
        self.assertIn("482910", html_out)
        self.assertNotIn("<script", html_out.lower())

    def test_bootstrap_stats_match_live_orders_not_stale_customer_counters(self):
        uid = 8305172218
        now_iso = datetime.datetime.now(config_db.MMT_TZ).isoformat()

        async def _seed():
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute(
                    """
                    INSERT INTO customers (
                        tg_user_id, username, full_name, total_orders, total_robux, total_spent_mmk,
                        wallet_balance_mmk, first_order_at, last_order_at, created_at
                    ) VALUES (?, 'alt_user', 'Alt', 4, 750, 40550, 5000, ?, ?, ?)
                    """,
                    (uid, now_iso, now_iso, now_iso),
                )
                await db.execute(
                    """
                    INSERT INTO orders (
                        ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                        start_time, status, method, paid_to, settled, customer_chat_id
                    ) VALUES ('#ORD-20261112-4208', 'alt_user', 'kmklow', 500, 26000, 20000, ?, 'COMPLETED', 'PLUS', 'FRIEND', 0, ?)
                    """,
                    (now_iso, uid),
                )
                await db.commit()

        asyncio.run(_seed())
        app = FastAPI()
        app.include_router(miniapp_api.router)
        fake_user = {
            "id": uid,
            "first_name": "Alt",
            "last_name": "",
            "full_name": "Alt",
            "username": "alt_user",
            "photo_url": "",
            "language_code": "en",
            "auth_type": "telegram_miniapp",
            "auth_provider": "telegram",
            "email": "",
            "email_verified": True,
            "is_web_only": False,
        }
        app.dependency_overrides[get_current_tg_user] = lambda: fake_user
        app.dependency_overrides[get_optional_tg_user] = lambda: fake_user
        client = TestClient(app)
        async def _noop_noti(*_a, **_kw):
            return False

        with patch.object(miniapp_api, "notify_new_user_signup", side_effect=_noop_noti):
            r = client.get("/api/miniapp/bootstrap")
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["user"]["total_orders"], 1)
        self.assertEqual(data["user"]["total_robux"], 500)
        self.assertEqual(data["user"]["total_spent_mmk"], 26000)
        self.assertTrue(data["store"]["kpay_enabled"])

    def test_kpay_toggle_off_blocks_kpay_but_allows_wallet_checkout(self):
        uid = 99112233
        now_iso = datetime.datetime.now(config_db.MMT_TZ).isoformat()

        async def _seed():
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_kpay_enabled', '0')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_gc_available', '1')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('gc_10_sell', '60000')")
                await db.execute(
                    """
                    INSERT INTO customers (
                        tg_user_id, username, full_name, total_orders, total_robux, total_spent_mmk,
                        wallet_balance_mmk, first_order_at, last_order_at, created_at
                    ) VALUES (?, 'buyer1', 'Buyer', 0, 0, 0, 10000, ?, ?, ?)
                    """,
                    (uid, now_iso, now_iso, now_iso),
                )
                await db.commit()
            config_db.invalidate_config_cache()
            miniapp_api.clear_store_meta_cache()

        asyncio.run(_seed())
        app = FastAPI()
        app.include_router(miniapp_api.router)
        fake_user = {
            "id": uid,
            "first_name": "Buyer",
            "last_name": "",
            "full_name": "Buyer",
            "username": "buyer1",
            "photo_url": "",
            "language_code": "en",
            "auth_type": "telegram_miniapp",
            "auth_provider": "telegram",
            "email": "",
            "email_verified": True,
            "is_web_only": False,
        }
        app.dependency_overrides[get_current_tg_user] = lambda: fake_user
        app.dependency_overrides[get_optional_tg_user] = lambda: fake_user
        client = TestClient(app)

        # KPay-only top-up blocked
        rt = client.post("/api/miniapp/wallet/topups", json={"amount_mmk": 10000})
        self.assertEqual(rt.status_code, 400, rt.text)
        self.assertIn("KBZPay", rt.json()["detail"])

        # KPay checkout blocked when wallet < total
        rc = client.post(
            "/api/miniapp/checkouts",
            json={"items": [{"product_id": "robux-giftcard", "amount": 1, "roblox_username": ""}], "use_wallet": True},
        )
        self.assertEqual(rc.status_code, 400, rc.text)
        self.assertIn("KBZPay", rc.json()["detail"])

        # Pure wallet checkout succeeds!
        async def _fund():
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute("UPDATE customers SET wallet_balance_mmk = 70000 WHERE tg_user_id = ?", (uid,))
                await db.commit()

        asyncio.run(_fund())
        async def _fake_approve(*_a, **_kw):
            return {"status": "approved", "created_orders": []}

        with patch("orders_crm.approve_miniapp_checkout", side_effect=_fake_approve):
            rw = client.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-giftcard", "amount": 1, "roblox_username": ""}], "use_wallet": True},
            )
        self.assertEqual(rw.status_code, 200, rw.text)
        self.assertEqual(rw.json()["quoted_total_mmk"], 0)


if __name__ == "__main__":
    unittest.main()
