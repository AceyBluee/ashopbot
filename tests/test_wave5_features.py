import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import bf_gamepasses
import config_db
import miniapp_api
import miniapp_auth
import orders_crm


class Wave5FeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "wave5_test.db")
        self._orig_db = config_db.DB_PATH
        self._orig_mapi_db = miniapp_api.DB_PATH
        self._orig_orders_db = orders_crm.DB_PATH
        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        orders_crm.DB_PATH = self.db_path
        asyncio.run(config_db.init_db())

        # Override auth dependency cleanly per test
        self.current_user = {
            "id": 999001,
            "username": "buyer_test",
            "full_name": "Buyer Test",
            "first_name": "Buyer",
            "last_name": "Test",
            "auth_type": "telegram_miniapp",
            "auth_provider": "telegram",
            "email_verified": True,
        }
        self.app = FastAPI()
        self.app.include_router(miniapp_api.router)
        self.app.dependency_overrides[miniapp_auth.get_current_tg_user] = lambda: self.current_user
        self.app.dependency_overrides[miniapp_auth.get_optional_tg_user] = lambda: self.current_user
        self.client = TestClient(self.app)
        miniapp_api._store_meta_cache = None
        miniapp_api._bshop_stock_cache = None

    def tearDown(self) -> None:
        config_db.DB_PATH = self._orig_db
        miniapp_api.DB_PATH = self._orig_mapi_db
        orders_crm.DB_PATH = self._orig_orders_db
        self._tmp.cleanup()

    def test_bf_limited_fixed_pricing_and_catalog(self) -> None:
        cat = bf_gamepasses.build_bf_gp_catalog(56)
        lim_map = {it["id"]: it for it in cat["limited_items"]}
        self.assertEqual(lim_map["ultimate_bundle"]["price_mmk"], 300000)
        self.assertEqual(lim_map["toxic_bundle"]["price_mmk"], 150000)
        self.assertEqual(lim_map["elemental_bundle"]["price_mmk"], 90000)
        self.assertEqual(lim_map["chromatic_box_1"]["price_mmk"], 6000)
        self.assertTrue(lim_map["ultimate_bundle"]["description"])

        # calc_bf_item_prices uses fixed prices, NOT robux * 56
        sell, buy = bf_gamepasses.calc_bf_item_prices(lim_map["ultimate_bundle"] | {"sell_price_mmk": 300000, "buy_price_mmk": 259974}, 2, 56, 40)
        self.assertEqual(sell, 600000)
        self.assertEqual(buy, 519948)

        # HTTP endpoint returns limited items + stock_state + eta_text
        r = self.client.get("/api/miniapp/blox-fruits/gamepasses")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertEqual(len(data["limited_items"]), 6)
        self.assertEqual(data["stock_state"], "in_stock")
        self.assertTrue(data["limited_enabled"])

    def test_limited_bundle_checkout_charges_fixed_price_and_respects_toggle(self) -> None:
        async def _seed_user():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, 999001, "buyer_test", "Buyer Test")
                await db.commit()
        asyncio.run(_seed_user())

        fake_rblx = {"username": "TestBuyer", "id": 1234567, "avatar_url": "https://example.com/a.png"}
        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            r = self.client.post(
                "/api/miniapp/checkouts",
                json={
                    "items": [
                        {
                            "product_id": "bfgp-ultimate_bundle",
                            "gp_item_id": "ultimate_bundle",
                            "method": "BF_GAMEPASS",
                            "roblox_username": "TestBuyer",
                            "amount": 1,
                            "quantity": 1,
                        }
                    ]
                },
            )
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["quoted_total_mmk"], 300000)

        # Disable limited items -> should block with 409
        asyncio.run(config_db.set_config("bf_limited_enabled", "0"))
        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            r2 = self.client.post(
                "/api/miniapp/checkouts",
                json={
                    "items": [
                        {
                            "product_id": "bfgp-toxic_bundle",
                            "gp_item_id": "toxic_bundle",
                            "method": "BF_GAMEPASS",
                            "roblox_username": "TestBuyer",
                            "amount": 1,
                            "quantity": 1,
                        }
                    ]
                },
            )
        self.assertEqual(r2.status_code, 409)

    def test_three_state_stock_out_of_stock_and_preorder(self) -> None:
        async def _setup():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, 999001, "buyer_test", "Buyer Test")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('stock_mode_gp', 'out_of_stock')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('stock_qty_gp', '0')")
                await db.commit()
        asyncio.run(_setup())

        fake_rblx = {"username": "TestBuyer", "id": 1234567, "avatar_url": ""}
        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            r_oos = self.client.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-group", "roblox_username": "TestBuyer", "amount": 100}]},
            )
        self.assertEqual(r_oos.status_code, 409)

        # Flip to preorder with 0 finite stock -> allowed and tagged is_preorder=True
        asyncio.run(config_db.set_config("stock_mode_gp", "preorder"))
        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            r_pre = self.client.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-group", "roblox_username": "TestBuyer", "amount": 100}]},
            )
        self.assertEqual(r_pre.status_code, 200, r_pre.text)
        chk = r_pre.json()
        self.assertTrue(chk["items"][0]["is_preorder"])

    def test_admin_endpoints_auth_and_controls(self) -> None:
        # Non-admin must get 403 on all new admin endpoints
        self.assertEqual(self.client.get("/api/miniapp/admin/metrics").status_code, 403)
        self.assertEqual(self.client.get("/api/miniapp/admin/customers").status_code, 403)
        self.assertEqual(self.client.get("/api/miniapp/admin/receipts/1/image").status_code, 403)

        # Admin user succeeds
        with patch.object(miniapp_api, "is_admin", return_value=True):
            r_ctrl = self.client.post(
                "/api/miniapp/admin/controls",
                json={
                    "stock_mode_bf_gp": "preorder",
                    "eta_plus": "3–10 min",
                    "bf_limited_ends_at": "2027-01-05 23:59",
                    "roblox_group_ids": "123456, 789012",
                },
            )
            self.assertEqual(r_ctrl.status_code, 200, r_ctrl.text)
            c = r_ctrl.json()["controls"]
            self.assertEqual(c["stock_mode_bf_gp"], "preorder")
            self.assertEqual(c["eta_plus"], "3–10 min")
            self.assertEqual(c["roblox_group_ids"], "123456,789012")

            r_met = self.client.get("/api/miniapp/admin/metrics")
            self.assertEqual(r_met.status_code, 200)
            self.assertEqual(len(r_met.json()["daily_breakdown"]), 7)

            r_cust = self.client.get("/api/miniapp/admin/customers?q=buyer")
            self.assertEqual(r_cust.status_code, 200)

    def test_support_chat_accepts_support_ref(self) -> None:
        async def _seed():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, 999001, "buyer_test", "Buyer Test")
                await db.commit()
        asyncio.run(_seed())
        with patch.object(miniapp_api, "BOT_TOKEN", ""):
            r_post = self.client.post("/api/miniapp/support/SUPPORT", json={"text": "When is Plus back?"})
            self.assertEqual(r_post.status_code, 200, r_post.text)
            self.assertEqual(r_post.json()["ref_id"], "SUPPORT-999001")
            r_get = self.client.get("/api/miniapp/support/SUPPORT-999001")
            self.assertEqual(r_get.status_code, 200)
            self.assertEqual(len(r_get.json()["messages"]), 1)

    def test_parse_roblox_group_ids_and_cache_clear(self) -> None:
        pasted = """
        GP 1
        https://www.roblox.com/share/g/574707928
        GP 2
        https://www.roblox.com/share/g/33181437
        GP 3 ( NEW )
        https://www.roblox.com/share/g/1037533108
        GP 4 ( NEW )
        https://www.roblox.com/communities/453327573
        GP 5 ( NEW )
        https://www.roblox.com/groups/1071657057
        823506371, 644359988
        475270257;374195991
        574707928
        """
        expected = [
            574707928, 33181437, 1037533108, 453327573,
            1071657057, 823506371, 644359988, 475270257, 374195991,
        ]
        self.assertEqual(config_db.parse_roblox_group_ids(pasted), expected)
        self.assertEqual(config_db.parse_roblox_group_ids("123456, 789012\n345678"), [123456, 789012, 345678])

        # Updating roblox_group_ids via admin/controls accepts URLs/newlines & clears cache
        with miniapp_api._rblx_group_lock:
            miniapp_api._rblx_group_cache[574707928] = ({"id": 574707928, "name": "Stale"}, 999999.0)
        with patch.object(miniapp_api, "is_admin", return_value=True):
            r = self.client.post(
                "/api/miniapp/admin/controls",
                json={"roblox_group_ids": pasted},
            )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(
            r.json()["controls"]["roblox_group_ids"],
            ",".join(str(x) for x in expected),
        )
        with miniapp_api._rblx_group_lock:
            self.assertEqual(len(miniapp_api._rblx_group_cache), 0)

    def test_separated_giftcard_500_and_1000_stock(self) -> None:
        from unittest.mock import MagicMock
        import orders_crm

        async def _seed() -> None:
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, 999001, "buyer_test", "Buyer Test")
                await config_db.credit_wallet_mmk(db, 999001, 200000, "TOPUP", ref_id="TOP-GC-SEP")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('stock_qty_gc_500', '2')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('stock_qty_gc', '5')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('stock_mode_gc_500', 'in_stock')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('stock_mode_gc', 'in_stock')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_gc_500_available', '1')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_gc_available', '1')")
                await db.commit()

        asyncio.run(_seed())
        miniapp_api._store_meta_cache = None

        # 1) Bootstrap exposes distinct stock counts per gift card
        r_boot = self.client.get("/api/miniapp/bootstrap")
        self.assertEqual(r_boot.status_code, 200, r_boot.text)
        prods = {p["product_id"]: p for p in r_boot.json()["products"]}
        self.assertEqual(prods["robux-giftcard-500"]["available_stock"], 2)
        self.assertEqual(prods["robux-giftcard"]["available_stock"], 5)

        # 2) Soft reservation on 500 R$ blocks overselling 500 R$ without affecting 1,000 R$
        r_res500 = self.client.post(
            "/api/miniapp/checkouts",
            json={"items": [{"product_id": "robux-giftcard-500", "amount": 2}]},
        )
        self.assertEqual(r_res500.status_code, 200, r_res500.text)
        cid_res = r_res500.json()["checkout_id"]

        # Cancel is tested after verifying 500 R$ oversell is blocked & 1,000 R$ still allowed
        # First verify _get_available_stock_map directly
        async def _check_avail() -> dict:
            async with config_db.open_db() as db:
                cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
                return await miniapp_api._get_available_stock_map(db, cfg)

        avail_after_hold = asyncio.run(_check_avail())
        self.assertEqual(avail_after_hold["GIFTCARD_500"], 0)
        self.assertEqual(avail_after_hold["GIFTCARD"], 5)

        # Cancel reservation so we can test separate checkout oversell + 1,000 R$ success + approval
        r_cancel = self.client.post(f"/api/miniapp/checkouts/{cid_res}/cancel")
        self.assertEqual(r_cancel.status_code, 200, r_cancel.text)

        # Overselling 500 R$ (qty 3 > 2) returns 409, while 1,000 R$ (qty 3 <= 5) succeeds
        r_over500 = self.client.post(
            "/api/miniapp/checkouts",
            json={"items": [{"product_id": "robux-giftcard-500", "amount": 3}]},
        )
        self.assertEqual(r_over500.status_code, 409)

        r_ok1000 = self.client.post(
            "/api/miniapp/checkouts",
            json={"items": [{"product_id": "robux-giftcard", "amount": 3}]},
        )
        self.assertEqual(r_ok1000.status_code, 200, r_ok1000.text)
        self.assertEqual(self.client.post(f"/api/miniapp/checkouts/{r_ok1000.json()['checkout_id']}/cancel").status_code, 200)

        # 3) Independent 3-state stock switches & restocking from 0 -> >0 without overwriting preorder
        with patch.object(miniapp_api, "is_admin", return_value=True):
            r_oos500 = self.client.post(
                "/api/miniapp/admin/controls",
                json={"stock_mode_gc_500": "out_of_stock"},
            )
            self.assertEqual(r_oos500.status_code, 200, r_oos500.text)
            self.assertEqual(r_oos500.json()["controls"]["stock_mode_gc_500"], "out_of_stock")
            self.assertEqual(r_oos500.json()["controls"]["stock_mode_gc"], "in_stock")

            # 500 R$ blocked, 1,000 R$ still allowed
            self.assertEqual(
                self.client.post("/api/miniapp/checkouts", json={"items": [{"product_id": "robux-giftcard-500", "amount": 1}]}).status_code,
                409,
            )
            r_1k_still = self.client.post("/api/miniapp/checkouts", json={"items": [{"product_id": "robux-giftcard", "amount": 1}]})
            self.assertEqual(r_1k_still.status_code, 200, r_1k_still.text)
            self.client.post(f"/api/miniapp/checkouts/{r_1k_still.json()['checkout_id']}/cancel")

            # Restocking qty > 0 flips out_of_stock back to in_stock
            r_restock = self.client.post("/api/miniapp/admin/controls", json={"stock_qty_gc_500": 2})
            self.assertEqual(r_restock.status_code, 200, r_restock.text)
            self.assertEqual(r_restock.json()["controls"]["stock_mode_gc_500"], "in_stock")
            self.assertEqual(r_restock.json()["controls"]["stock_qty_gc_500"], 2)

            # Preorder mode is preserved when updating stock_qty_gc_500 > 0
            self.client.post("/api/miniapp/admin/controls", json={"stock_mode_gc_500": "preorder"})
            r_pre_qty = self.client.post("/api/miniapp/admin/controls", json={"stock_qty_gc_500": 2})
            self.assertEqual(r_pre_qty.json()["controls"]["stock_mode_gc_500"], "preorder")
            self.client.post("/api/miniapp/admin/controls", json={"stock_mode_gc_500": "in_stock"})

        # 4) Wallet instant approval deducts ONLY stock_qty_gc_500 (2 -> 0, leaving stock_qty_gc at 5)
        fake_bot = MagicMock()
        fake_bot.send_message = AsyncMock()
        fake_bot.send_photo = AsyncMock()
        fake_bot.send_media_group = AsyncMock()
        with patch.object(miniapp_api, "get_telegram_bot", return_value=fake_bot), patch.object(orders_crm, "BOT_TOKEN", ""):
            r_buy500 = self.client.post(
                "/api/miniapp/checkouts",
                json={"items": [{"product_id": "robux-giftcard-500", "amount": 2}], "use_wallet": True},
            )
        self.assertEqual(r_buy500.status_code, 200, r_buy500.text)
        self.assertTrue(r_buy500.json().get("instant_approved"))
        self.assertEqual(asyncio.run(config_db.get_config("stock_qty_gc_500")), "0")
        self.assertEqual(asyncio.run(config_db.get_config("stock_qty_gc")), "5")

        # Deleting that PENDING order restocks ONLY stock_qty_gc_500 (0 -> 2, leaving stock_qty_gc at 5)
        async def _find_order_ref() -> str:
            async with config_db.open_db() as db:
                row = await (await db.execute("SELECT ref_id FROM orders WHERE method = 'GIFTCARD' ORDER BY start_time DESC LIMIT 1")).fetchone()
                return row[0]

        ord_ref = asyncio.run(_find_order_ref())
        ok_del, _ = asyncio.run(orders_crm.delete_order_by_ref(ord_ref))
        self.assertTrue(ok_del)
        self.assertEqual(asyncio.run(config_db.get_config("stock_qty_gc_500")), "2")
        self.assertEqual(asyncio.run(config_db.get_config("stock_qty_gc")), "5")

        # 5) render_stock_summary lists both cards separately
        summary = asyncio.run(orders_crm.render_stock_summary())
        self.assertIn("500 R$ Gift Card", summary)
        self.assertIn("1,000 R$ Gift Card", summary)


if __name__ == "__main__":
    unittest.main()
