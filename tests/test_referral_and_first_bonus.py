import asyncio
import datetime
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient

import config_db
import kpay_ocr
import miniapp_api
import miniapp_auth
import orders_crm


class TestReferralAndFirstBonus(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ashop_ref_bonus_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self._orig_db = config_db.DB_PATH
        self._orig_ma_db = miniapp_api.DB_PATH
        self._orig_oc_db = orders_crm.DB_PATH

        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        orders_crm.DB_PATH = self.db_path

        await config_db.init_db()

        async with aiosqlite.connect(self.db_path) as db:
            for k, v in (
                ("toggle_referral_reward", "1"),
                ("referral_reward_mode", "percent"),
                ("referral_reward_pct", "3"),
                ("referral_min_order_mmk", "5000"),
                ("referral_reward_cap_mmk", "3000"),
                ("referral_scope", "first_order"),
                ("referral_payout_target", "referrer_only"),
                ("toggle_app_first_bonus", "1"),
                ("app_first_bonus_pct", "5"),
                ("tier1_rate", "64"),
                ("tier2_rate", "64"),
                ("tier3_rate", "64"),
                ("plus_buy_rate", "46"),
                ("gp_sell_rate", "46"),
                ("gp_buy_rate", "36"),
                ("gc_sell_rate", "42000"),
                ("gc_buy_rate", "38000"),
                ("toggle_plus_in_stock", "1"),
                ("toggle_gp_in_stock", "1"),
                ("toggle_gc_available", "1"),
                ("toggle_kpay_enabled", "1"),
            ):
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES (?, ?)", (k, v))
            await db.commit()

        miniapp_api._store_meta_cache = None

    async def asyncTearDown(self):
        config_db.DB_PATH = self._orig_db
        miniapp_api.DB_PATH = self._orig_ma_db
        orders_crm.DB_PATH = self._orig_oc_db
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _make_client_for(self, uid: int, username: str = "testuser", full_name: str = "Test User") -> TestClient:
        app = FastAPI()
        app.include_router(miniapp_api.router)

        async def _fake_user():
            return {
                "id": uid,
                "first_name": full_name.split()[0],
                "last_name": "",
                "full_name": full_name,
                "username": username,
                "photo_url": "",
                "language_code": "en",
                "auth_type": "telegram_miniapp",
                "auth_provider": "telegram",
                "email_verified": True,
                "is_web_only": False,
            }

        app.dependency_overrides[miniapp_auth.get_current_tg_user] = _fake_user
        app.dependency_overrides[miniapp_auth.get_optional_tg_user] = _fake_user
        return TestClient(app)

    async def _insert_completed_order(
        self,
        uid: int,
        ref_id: str,
        roblox_user: str,
        sale_price: int,
        robux_amount: int = 200,
        method: str = "PLUS",
        source: str = "MINIAPP",
    ):
        now_iso = config_db.now_mmt_iso()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (
                    ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                    start_time, end_time, status, method, paid_to, settled,
                    customer_chat_id, source, checkout_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, 'ME', 1, ?, ?, ?)
                """,
                (
                    ref_id,
                    f"u{uid}",
                    roblox_user,
                    robux_amount,
                    sale_price,
                    int(sale_price * 0.7),
                    now_iso,
                    now_iso,
                    method,
                    uid,
                    source,
                    "" if source == "TELEGRAM" else f"CHK-{ref_id}",
                ),
            )
            await db.commit()

    def test_extract_kpay_sender_key(self):
        ocr_text = (
            "E-Receipt\n"
            "Transfer From\n"
            "Aung Kyaw (******4567)\n"
            "Transfer To\n"
            "Sitt Nyein Aung (******1232)\n"
            "Amount\n"
            "-12,800 Ks\n"
        )
        key = kpay_ocr.extract_kpay_sender_key(ocr_text, "")
        self.assertEqual(key, "kpay:aungkyaw|4567")

        # Must ignore shop recipient accounts
        only_rec = "Transfer To\nSitt Nyein Aung (******1232)\nAmount -10,000 Ks\n"
        self.assertEqual(kpay_ocr.extract_kpay_sender_key(only_rec, ""), "")

        # QR JSON sender extraction
        qr_json = json.dumps({"sender_phone": "09987654321", "amount": 12800})
        self.assertEqual(kpay_ocr.extract_kpay_sender_key("", qr_json), "kpay:phone|09987654321")

    async def test_a_zero_order_user_locked_from_referral(self):
        uid = 10001
        client = self._make_client_for(uid, "newbie", "New User")
        r_boot = client.get("/api/miniapp/bootstrap")
        self.assertEqual(r_boot.status_code, 200)
        b_user = r_boot.json()["user"]
        self.assertFalse(b_user["referral_unlocked"])
        self.assertEqual(b_user["referral_code"], "")

        r_gen = client.post("/api/miniapp/referral/generate")
        self.assertEqual(r_gen.status_code, 403)
        self.assertIn("first order", r_gen.json()["detail"].lower())

        # Even if a friend somehow had referred_by=10001 (0 orders), payout must be blocked
        async with aiosqlite.connect(self.db_path) as db:
            await config_db.ensure_customer_row(db, 10002, "friend", "Friend")
            await db.execute("UPDATE customers SET referred_by = ? WHERE tg_user_id = ?", (uid, 10002))
            await db.commit()
        await self._insert_completed_order(10002, "#ORD-20261229-1002", "FriendRblx", 12800)
        res = await config_db.record_customer_completed_order(
            tg_user_id=10002, username="friend", roblox_user="FriendRblx", robux_amount=200, sale_price=12800, order_ref_id="#ORD-20261229-1002"
        )
        self.assertIsNone(res["referral_awarded"])
        async with aiosqlite.connect(self.db_path) as db:
            bal = (await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (uid,))).fetchone())[0]
            self.assertEqual(bal, 0)

    async def test_b_unlocked_referrer_earns_384_once_with_plus_bonus(self):
        ref_uid = 20001
        buyer_uid = 20002

        # Referrer completes 1st order (DM/Telegram order) to unlock referral link
        async with aiosqlite.connect(self.db_path) as db:
            await config_db.ensure_customer_row(db, ref_uid, "refuser", "Ref User")
            await db.commit()
        await self._insert_completed_order(ref_uid, "#ORD-20261229-2001", "RefMain", 6400, 100, source="TELEGRAM")
        await config_db.record_customer_completed_order(
            tg_user_id=ref_uid, username="refuser", roblox_user="RefMain", robux_amount=100, sale_price=6400, order_ref_id="#ORD-20261229-2001"
        )

        ref_client = self._make_client_for(ref_uid, "refuser", "Ref User")
        gen_resp = ref_client.post("/api/miniapp/referral/generate")
        self.assertEqual(gen_resp.status_code, 200)
        code = gen_resp.json()["referral_code"]
        self.assertTrue(len(code) >= 4)

        # Verify returning DM buyer IS eligible for +5% first app Plus bonus
        async with aiosqlite.connect(self.db_path) as db:
            self.assertTrue(await config_db.is_user_eligible_for_app_first_bonus(db, ref_uid))

        # Buyer redeems referrer's code
        buyer_client = self._make_client_for(buyer_uid, "buyer2", "Buyer Two")
        red_resp = buyer_client.post("/api/miniapp/referral/redeem", json={"code": code})
        self.assertEqual(red_resp.status_code, 200)

        # Buyer creates a 200 R$ Plus checkout (12,800 MMK) -> gets +10 Bonus R$ (5%)
        async def _fake_lookup(u):
            return {"username": u, "display_name": u, "id": 777001 if u.lower() == "buyeracc" else 777002, "avatar_url": ""}

        with patch.object(miniapp_api, "_lookup_roblox_user_live", side_effect=_fake_lookup):
            chk_resp = buyer_client.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-plus", "amount": 200, "roblox_username": "BuyerAcc"}]},
            )
        self.assertEqual(chk_resp.status_code, 200, chk_resp.text)
        cid = chk_resp.json()["checkout_id"]
        async with aiosqlite.connect(self.db_path) as db:
            ij = (await (await db.execute("SELECT items_json FROM miniapp_checkouts WHERE checkout_id = ?", (cid,))).fetchone())[0]
            items = json.loads(ij)
            self.assertEqual(items[0]["bonus_robux"], 10)
            self.assertEqual(items[0]["promo_tag"], "APP_FIRST_5PCT")
            self.assertEqual(items[0]["sale_price"], 12800)
            await db.execute("UPDATE miniapp_checkouts SET status = 'PENDING_REVIEW' WHERE checkout_id = ?", (cid,))
            await db.commit()

        # Approve checkout and ensure order gets 210 R$ (200 + 10 bonus) and claim row inserted
        app_res = await orders_crm.approve_miniapp_checkout(None, cid, actor_id=1, actor_name="Admin", force_confirm=True)
        self.assertTrue(app_res["ok"] or len(app_res.get("created_orders", [])) == 1)
        ord_ref = app_res["created_orders"][0]["ref_id"]
        async with aiosqlite.connect(self.db_path) as db:
            o_row = await (await db.execute(
                "SELECT robux_amount, bonus_robux, promo_tag, sale_price FROM orders WHERE ref_id = ?", (ord_ref,)
            )).fetchone()
            self.assertEqual(tuple(o_row), (210, 10, "APP_FIRST_5PCT", 12800))
            await db.execute("UPDATE orders SET status = 'COMPLETED' WHERE ref_id = ?", (ord_ref,))
            await db.commit()

        # Complete order -> 3% of 12,800 = 384 MMK credited ONCE to referrer
        r1 = await config_db.record_customer_completed_order(
            tg_user_id=buyer_uid, username="buyer2", roblox_user="BuyerAcc", robux_amount=210, sale_price=12800, order_ref_id=ord_ref
        )
        self.assertIsNotNone(r1["referral_awarded"])
        self.assertEqual(r1["referral_awarded"]["coins"], 384)

        # Call a second time to verify idempotency (strictly once)
        r2 = await config_db.record_customer_completed_order(
            tg_user_id=buyer_uid, username="buyer2", roblox_user="BuyerAcc", robux_amount=210, sale_price=12800, order_ref_id=ord_ref
        )
        self.assertIsNone(r2["referral_awarded"])

        async with aiosqlite.connect(self.db_path) as db:
            bal = (await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (ref_uid,))).fetchone())[0]
            led_rows = await (await db.execute(
                "SELECT delta_mmk, tx_type FROM wallet_ledger WHERE tg_user_id = ? AND tx_type = 'REFERRAL_CASHBACK'",
                (ref_uid,),
            )).fetchall()
        self.assertEqual(bal, 384)
        self.assertEqual(len(led_rows), 1)
        self.assertEqual(led_rows[0][0], 384)

    async def test_c_self_referrals_blocked(self):
        ref_uid = 30001
        await self._insert_completed_order(ref_uid, "#ORD-20261229-3001", "SharedRblx", 10000)
        await config_db.record_customer_completed_order(
            tg_user_id=ref_uid, username="owner", roblox_user="SharedRblx", robux_amount=150, sale_price=10000, order_ref_id="#ORD-20261229-3001"
        )
        ref_client = self._make_client_for(ref_uid, "owner", "Owner")
        code = ref_client.post("/api/miniapp/referral/generate").json()["referral_code"]

        # 1. Same tg_user_id blocked at redeem (400 self-referral or 409 already completed 1st order)
        r_self = ref_client.post("/api/miniapp/referral/redeem", json={"code": code})
        self.assertIn(r_self.status_code, (400, 409))

        # 2. Same Roblox username blocked at payout
        alt_rblx = 30002
        async with aiosqlite.connect(self.db_path) as db:
            await config_db.ensure_customer_row(db, alt_rblx, "alt1", "Alt One")
            await db.execute("UPDATE customers SET referred_by = ? WHERE tg_user_id = ?", (ref_uid, alt_rblx))
            await db.commit()
        await self._insert_completed_order(alt_rblx, "#ORD-20261229-3002", "sharedrblx", 12800)
        res_rblx = await config_db.record_customer_completed_order(
            tg_user_id=alt_rblx, username="alt1", roblox_user="sharedrblx", robux_amount=200, sale_price=12800, order_ref_id="#ORD-20261229-3002"
        )
        self.assertIsNone(res_rblx["referral_awarded"])

        # 3. Matching KBZPay sender blocked at payout
        alt_kpay = 30003
        now_iso = config_db.now_mmt_iso()
        exp_iso = (config_db.now_mmt() + datetime.timedelta(minutes=30)).isoformat()
        async with aiosqlite.connect(self.db_path) as db:
            await config_db.ensure_customer_row(db, alt_kpay, "alt2", "Alt Two")
            await db.execute("UPDATE customers SET referred_by = ? WHERE tg_user_id = ?", (ref_uid, alt_kpay))
            await db.execute(
                """
                INSERT INTO miniapp_checkouts (checkout_id, tg_user_id, status, quoted_total_mmk, paid_to, items_json, created_at, expires_at, updated_at)
                VALUES ('CHK-REF-1', ?, 'APPROVED', 10000, 'FRIEND', '[]', ?, ?, ?)
                """,
                (ref_uid, now_iso, exp_iso, now_iso),
            )
            await db.execute(
                """
                INSERT INTO miniapp_receipts (checkout_id, tg_user_id, image_sha256, verify_status, sender_key, ocr_raw, is_active, created_at)
                VALUES ('CHK-REF-1', ?, 'sha_ref_1', 'OCR_ONLY', 'kpay:samepayer|9988', 'Transfer From Same Payer (******9988)', 1, ?)
                """,
                (ref_uid, now_iso),
            )
            await db.execute(
                """
                INSERT INTO miniapp_checkouts (checkout_id, tg_user_id, status, quoted_total_mmk, paid_to, items_json, created_at, expires_at, updated_at)
                VALUES ('CHK-ALT-2', ?, 'APPROVED', 12800, 'FRIEND', '[]', ?, ?, ?)
                """,
                (alt_kpay, now_iso, exp_iso, now_iso),
            )
            await db.execute(
                """
                INSERT INTO miniapp_receipts (checkout_id, tg_user_id, image_sha256, verify_status, sender_key, ocr_raw, is_active, created_at)
                VALUES ('CHK-ALT-2', ?, 'sha_alt_2', 'OCR_ONLY', 'kpay:samepayer|9988', 'Transfer From Same Payer (******9988)', 1, ?)
                """,
                (alt_kpay, now_iso),
            )
            await db.commit()

        await self._insert_completed_order(alt_kpay, "#ORD-20261229-3003", "CompletelyDifferent", 12800)
        res_kp = await config_db.record_customer_completed_order(
            tg_user_id=alt_kpay, username="alt2", roblox_user="CompletelyDifferent", robux_amount=200, sale_price=12800, order_ref_id="#ORD-20261229-3003"
        )
        self.assertIsNone(res_kp["referral_awarded"])

    async def test_d_first_bonus_plus_only_and_blocks_same_roblox_account(self):
        async def _fake_lookup(u):
            return {"username": u, "display_name": u, "id": 888111, "avatar_url": ""}

        u1 = self._make_client_for(40001, "acc1", "Acc One")
        u2 = self._make_client_for(40002, "acc2", "Acc Two")

        # GROUP order gets 0% bonus
        with patch.object(miniapp_api, "_lookup_roblox_user_live", side_effect=_fake_lookup):
            r_gp = u1.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-group", "amount": 200, "roblox_username": "FarmerUser"}]},
            )
        self.assertEqual(r_gp.status_code, 200, r_gp.text)
        async with aiosqlite.connect(self.db_path) as db:
            ij = (await (await db.execute("SELECT items_json FROM miniapp_checkouts WHERE checkout_id = ?", (r_gp.json()["checkout_id"],))).fetchone())[0]
            self.assertEqual(json.loads(ij)[0]["bonus_robux"], 0)
            await db.execute("UPDATE miniapp_checkouts SET status = 'CANCELLED' WHERE checkout_id = ?", (r_gp.json()["checkout_id"],))
            await db.commit()

        # GIFTCARD order gets 0% bonus
        r_gc = u1.post(
            "/api/miniapp/checkouts",
            json={"items": [{"product_id": "robux-giftcard", "amount": 1, "roblox_username": ""}]},
        )
        self.assertEqual(r_gc.status_code, 200, r_gc.text)
        async with aiosqlite.connect(self.db_path) as db:
            ij_gc = (await (await db.execute("SELECT items_json FROM miniapp_checkouts WHERE checkout_id = ?", (r_gc.json()["checkout_id"],))).fetchone())[0]
            self.assertEqual(json.loads(ij_gc)[0]["bonus_robux"], 0)
            await db.execute("UPDATE miniapp_checkouts SET status = 'CANCELLED' WHERE checkout_id = ?", (r_gc.json()["checkout_id"],))
            await db.commit()

        # Account 1 claims +5% bonus on FarmerUser via PLUS
        with patch.object(miniapp_api, "_lookup_roblox_user_live", side_effect=_fake_lookup):
            r_p1 = u1.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-plus", "amount": 200, "roblox_username": "FarmerUser"}]},
            )
        self.assertEqual(r_p1.status_code, 200, r_p1.text)
        cid1 = r_p1.json()["checkout_id"]
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute("UPDATE miniapp_checkouts SET status = 'PENDING_REVIEW' WHERE checkout_id = ?", (cid1,))
            await db.commit()
        await orders_crm.approve_miniapp_checkout(None, cid1, actor_id=1, actor_name="Admin", force_confirm=True)

        # Account 2 tries to claim +5% bonus on the SAME Roblox username -> blocked (bonus=0)
        with patch.object(miniapp_api, "_lookup_roblox_user_live", side_effect=_fake_lookup):
            lu = u2.get("/api/miniapp/roblox/lookup?username=FarmerUser")
            self.assertEqual(lu.status_code, 200)
            self.assertFalse(lu.json()["first_app_bonus_available"])
            r_p2 = u2.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-plus", "amount": 200, "roblox_username": "FarmerUser"}]},
            )
        self.assertEqual(r_p2.status_code, 200, r_p2.text)
        async with aiosqlite.connect(self.db_path) as db:
            ij2 = (await (await db.execute("SELECT items_json FROM miniapp_checkouts WHERE checkout_id = ?", (r_p2.json()["checkout_id"],))).fetchone())[0]
            self.assertEqual(json.loads(ij2)[0]["bonus_robux"], 0)


if __name__ == "__main__":
    unittest.main()
