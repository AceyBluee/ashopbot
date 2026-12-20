"""
Unit tests for Blox Fruits 1-of-1 Vault (Phase 1–2):
- normalize_bf_account strips wholesale fields/credentials, unwraps {'account': ...}, applies markup & warranties
- bshop_bf_get_account unwraps nested {'account': ...}
- get_bf_facets strips wholesale price_range
- list_bf_accounts passes params=params to bshop_bf_list_accounts
- Checkout Path B creates holds, rolls back Hold #1 on Hold #2 failure, rejects >2 accounts, releases on cancel
- Checkout Path A (100% wallet) auto-buys via bshop_bf_create_order and auto-refunds on failure
- Owner-only GET /orders/{id} exposes bf_credentials ONLY to owner on COMPLETED order; list endpoint never leaks them
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import aiosqlite
from fastapi import HTTPException

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("BOT_TOKEN", "123456:TEST_BOT_TOKEN_FOR_HMAC")
os.environ.setdefault("DOWNLOAD_TOKEN_SECRET", "unit-test-download-signing-secret")

import orders_crm
import bshop_client
import config_db
import miniapp_api


def _sample_bshop_account(account_id: int = 329, retail_mmk: int = 32500, wholesale_mmk: int = 27625, purchasable: bool = True):
    return {
        "account_id": account_id,
        "display_title": "Lv.2800 God CDK · Kitsune",
        "subtitle": "Sea 3 • Godhuman • Cursed Dual Katana",
        "account_type": "GOD_CDK",
        "rarity_tier": "mythic",
        "price_mmk": wholesale_mmk,
        "retail_price_mmk": retail_mmk,
        "discount_percent": 15,
        "credentials": {"username": "secret_user", "password": "secret_password"},
        "inventory": {
            "level": 2800,
            "sea": 3,
            "race": "Human",
            "race_stage": "V1",
            "v4_ready": False,
            "v4_full_gear": False,
            "fragments": 17636,
            "beli": 58243308,
            "bounty_honor": 0,
            "equipped_fruit": "Flame",
            "stored_fruits": ["Kitsune", "T-Rex"],
            "perm_fruits": [],
            "fighting_styles": ["Godhuman", "Black Leg"],
            "swords": ["Cursed Dual Katana", "Tushita"],
            "guns": ["Skull Guitar"],
            "accessories": ["Valkyrie Helm"],
            "gamepasses": [],
        },
        "reservation": {
            "status": "available" if purchasable else "sold",
            "held_by_me": False,
            "reserved_until": None,
            "purchasable": purchasable,
        },
        "valuation": {"total_value_m": 1498.89},
        "highlights": [
            {"item": "Kitsune", "type": "fruit", "label": "Kitsune", "icon_kind": "fruit", "icon_url": "https://example.com/k.png"}
        ],
    }


class TestBloxFruitsV1(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmpdir.name, "test_bf.db")
        self._orig_config_db = config_db.DB_PATH
        self._orig_miniapp_db = miniapp_api.DB_PATH
        self._orig_orders_db = orders_crm.DB_PATH
        config_db.DB_PATH = self._db_path
        miniapp_api.DB_PATH = self._db_path
        orders_crm.DB_PATH = self._db_path
        config_db.invalidate_config_cache()
        miniapp_api.rate_limiter._buckets.clear()
        with miniapp_api._bf_cache_lock:
            miniapp_api._bf_facets_cache = None
            miniapp_api._bf_values_cache = None
            miniapp_api._bf_list_cache.clear()
            miniapp_api._bf_detail_cache.clear()
        await config_db.init_db()
        await config_db.set_config("bf_markup_mmk", "2500")
        self.buyer = {"id": 9001001, "username": "bfbuyer", "first_name": "BF", "full_name": "BF Buyer"}
        self.other = {"id": 9001002, "username": "otheruser", "first_name": "Other", "full_name": "Other User"}

    async def asyncTearDown(self):
        config_db.DB_PATH = self._orig_config_db
        miniapp_api.DB_PATH = self._orig_miniapp_db
        orders_crm.DB_PATH = self._orig_orders_db
        config_db.invalidate_config_cache()
        self._tmpdir.cleanup()

    def test_01_normalize_strips_wholesale_and_unwraps_nested(self):
        raw_nested = {"account": _sample_bshop_account(329, retail_mmk=32500, wholesale_mmk=27625)}
        norm = miniapp_api.normalize_bf_account(raw_nested, bf_markup_mmk=2500)
        for forbidden in ("price_mmk", "discount_percent", "cost_price", "wholesale_price_mmk", "credentials"):
            self.assertNotIn(forbidden, norm)
        self.assertEqual(norm["account_id"], 329)
        self.assertEqual(norm["account_code"], "BF-329")
        self.assertEqual(norm["base_price_mmk"], 35000)
        self.assertEqual(norm["title"], "Lv.2800 God CDK · Kitsune")
        self.assertEqual(norm["level"], 2800)
        self.assertEqual(norm["race"], "Human")
        self.assertEqual(norm["stored_fruits"], ["Kitsune", "T-Rex"])
        self.assertTrue(norm["available"])
        self.assertEqual(norm["warranty_options"]["none"]["total_mmk"], 35000)
        self.assertEqual(norm["warranty_options"]["basic_24h"]["total_mmk"], 38500)
        self.assertEqual(norm["warranty_options"]["full_7d"]["total_mmk"], 45500)

    async def test_02_get_account_unwraps_and_facets_strip_price_range(self):
        fake_req = AsyncMock(return_value=bshop_client.BShopResult({"account": _sample_bshop_account(444)}))
        with patch.object(bshop_client, "_request", fake_req):
            acc = await bshop_client.bshop_bf_get_account(444)
        self.assertEqual(acc["account_id"], 444)
        self.assertNotIn("account", acc)

        fake_facets = AsyncMock(return_value={"total_active": 164, "races": [{"value": "Human", "count": 140}], "price_range": {"min": 2125, "max": 27625}})
        with patch.object(miniapp_api, "is_bshop_configured", return_value=True), \
             patch.object(miniapp_api, "bshop_bf_get_facets", fake_facets):
            res = await miniapp_api.get_bf_facets(user=self.buyer)
        self.assertEqual(res["total_active"], 164)
        self.assertNotIn("price_range", res)

    async def test_03_list_bf_accounts_passes_params_dict(self):
        seen = {}

        async def _fake_list(params=None, **kwargs):
            seen["params"] = params
            seen["kwargs"] = kwargs
            return {"accounts": [_sample_bshop_account(329)], "total": 1, "page": 2, "page_size": 10, "total_pages": 1}

        class _Req:
            headers = {}

        with patch.object(miniapp_api, "is_bshop_configured", return_value=True), \
             patch.object(miniapp_api, "bshop_bf_list_accounts", side_effect=_fake_list):
            res = await miniapp_api.list_bf_accounts(
                request=_Req(),
                page=2,
                page_size=10,
                search="Kitsune",
                account_type="",
                race="Human",
                fruit="",
                fighting_style="",
                weapon="",
                v4_full_gear=None,
                sort="price_asc",
                min_price=None,
                max_price=None,
                user=self.buyer,
            )
        self.assertEqual(seen["params"]["page"], 2)
        self.assertEqual(seen["params"]["q"], "Kitsune")
        self.assertEqual(seen["params"]["race"], "Human")
        self.assertEqual(seen["kwargs"], {})
        self.assertEqual(len(res["accounts"]), 1)
        self.assertNotIn("price_mmk", res["accounts"][0])

    async def test_04_checkout_rejects_over_2_and_rolls_back_partial_holds(self):
        # >2 accounts rejected
        with patch.object(miniapp_api, "is_bshop_configured", return_value=True):
            with self.assertRaises(HTTPException) as ctx_max:
                await miniapp_api.create_miniapp_checkout(
                    miniapp_api.CreateCheckoutRequest(
                        items=[
                            miniapp_api.CheckoutItemIn(product_id="bloxfruit", bf_account_id=1, warranty_tier="none"),
                            miniapp_api.CheckoutItemIn(product_id="bloxfruit", bf_account_id=2, warranty_tier="none"),
                            miniapp_api.CheckoutItemIn(product_id="bloxfruit", bf_account_id=3, warranty_tier="none"),
                        ]
                    ),
                    user=self.buyer,
                )
        self.assertEqual(ctx_max.exception.status_code, 400)

        # Hold #1 succeeds, Hold #2 fails -> Hold #1 MUST be released
        released = []

        async def _fake_get_acc(aid: int):
            return _sample_bshop_account(aid, retail_mmk=20000, wholesale_mmk=17000)

        async def _fake_hold(aid: int):
            if aid == 102:
                raise bshop_client.BShopAPIError(409, "LISTING_RESERVED", "Already held")
            return {"expires_at": "2099-01-01T00:00:00+00:00"}

        async def _fake_release(aid: int):
            released.append(aid)
            return {"ok": True}

        with patch.object(miniapp_api, "is_bshop_configured", return_value=True), \
             patch.object(miniapp_api, "bshop_bf_get_account", side_effect=_fake_get_acc), \
             patch.object(miniapp_api, "bshop_bf_create_hold", side_effect=_fake_hold), \
             patch.object(miniapp_api, "bshop_bf_release_hold", side_effect=_fake_release):
            with self.assertRaises(HTTPException) as ctx_hold:
                await miniapp_api.create_miniapp_checkout(
                    miniapp_api.CreateCheckoutRequest(
                        items=[
                            miniapp_api.CheckoutItemIn(product_id="bloxfruit", bf_account_id=101, warranty_tier="basic_24h"),
                            miniapp_api.CheckoutItemIn(product_id="bloxfruit", bf_account_id=102, warranty_tier="basic_24h"),
                        ]
                    ),
                    user=self.buyer,
                )
        self.assertEqual(ctx_hold.exception.status_code, 409)
        self.assertEqual(released, [101])

    async def test_05_wallet_instant_buy_failure_auto_refunds(self):
        async with aiosqlite.connect(self._db_path) as db:
            await config_db.credit_wallet_mmk(
                db, self.buyer["id"], 60000, tx_type="TOPUP", ref_id="TOP-BF-INIT", note="seed"
            )
            await db.commit()

        async def _fake_get_acc(aid: int):
            return _sample_bshop_account(aid, retail_mmk=20000, wholesale_mmk=17000)

        async def _fake_buy(*args, **kwargs):
            raise bshop_client.BShopAPIError(409, "ACCOUNT_SOLD", "Just sold")

        with patch.object(miniapp_api, "is_bshop_configured", return_value=True), \
             patch.object(miniapp_api, "bshop_bf_get_account", side_effect=_fake_get_acc), \
             patch.object(orders_crm, "bshop_bf_create_order", side_effect=_fake_buy), \
             patch.object(miniapp_api, "get_telegram_bot", return_value=None):
            res = await miniapp_api.create_miniapp_checkout(
                miniapp_api.CreateCheckoutRequest(
                    items=[miniapp_api.CheckoutItemIn(product_id="bloxfruit", bf_account_id=501, warranty_tier="none")],
                    use_wallet=True,
                    client_request_id="bf-wallet-fail-1",
                ),
                user=self.buyer,
            )
            self.assertTrue(res.get("instant_approved", False))
        async with aiosqlite.connect(self._db_path) as db:
            bal = (await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (self.buyer["id"],))).fetchone())[0]
            ord_row = await (await db.execute("SELECT status, supplier_status FROM orders WHERE bf_account_id = 501")).fetchone()
            led_row = await (await db.execute("SELECT tx_type, delta_mmk FROM wallet_ledger WHERE tg_user_id = ? AND tx_type = 'CHECKOUT_BF_FAILED_REFUND'", (self.buyer["id"],))).fetchone()
        self.assertEqual(bal, 60000)
        self.assertEqual(ord_row, ("ON_HOLD", "bf_failed"))
        self.assertIsNotNone(led_row)
        self.assertEqual(led_row[1], 22500)

    async def test_06_credentials_owner_only_on_detail_never_on_list(self):
        creds_json = json.dumps({"username": "bf_real_user", "password": "bf_real_password"})
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (
                    ref_id, roblox_user, robux_amount, method, status, sale_price, cost_price, profit,
                    customer_chat_id, customer, bf_account_id, bf_account_code, bf_title,
                    bf_credentials_json, warranty_tier, start_time, end_time
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "#ORD-20261220-7777", "BF-329", 1, "BLOXFRUIT", "COMPLETED", 38500, 27625, 10875,
                    self.buyer["id"], "bfbuyer", 329, "BF-329", "Lv.2800 God CDK · Kitsune",
                    creds_json, "basic_24h", "2026-12-20T10:00:00+06:30", "2026-12-20T10:01:00+06:30",
                ),
            )
            await db.commit()

        # List endpoint must NEVER expose bf_credentials
        listed = await miniapp_api.list_miniapp_orders(status_filter="all", user=self.buyer)
        self.assertEqual(len(listed["items"]), 1)
        self.assertNotIn("bf_credentials", listed["items"][0])
        self.assertNotIn("bf_real_password", json.dumps(listed))

        # Detail endpoint returns credentials ONLY to owner
        detail = await miniapp_api.get_miniapp_order_detail("#ORD-20261220-7777", user=self.buyer)
        self.assertEqual(detail["bf_credentials"]["username"], "bf_real_user")
        self.assertEqual(detail["bf_credentials"]["password"], "bf_real_password")

        # Another user gets 403/404
        with self.assertRaises(HTTPException) as ctx_other:
            await miniapp_api.get_miniapp_order_detail("#ORD-20261220-7777", user=self.other)
        self.assertIn(ctx_other.exception.status_code, (403, 404))


if __name__ == "__main__":
    unittest.main(verbosity=2)
