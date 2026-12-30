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


class Wave5FeaturesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "wave5_test.db")
        self._orig_db = config_db.DB_PATH
        self._orig_mapi_db = miniapp_api.DB_PATH
        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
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


if __name__ == "__main__":
    unittest.main()
