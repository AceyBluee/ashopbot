import asyncio
import hashlib
import hmac
import json
import math
import os
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient

import bf_gamepasses
import config_db
import miniapp_api
import miniapp_auth
import orders_crm
import receipt_gen
import web_api


TEST_BOT_TOKEN = "123456:TEST_TOKEN_BF_GAMEPASSES"


def _make_init_data(user_obj: dict, bot_token: str = TEST_BOT_TOKEN) -> str:
    fields = {
        "auth_date": str(int(time.time())),
        "query_id": "AAEAAAE",
        "user": json.dumps(user_obj, separators=(",", ":")),
    }
    data_check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check.encode("utf-8"), hashlib.sha256).hexdigest()
    fields["hash"] = sig
    return urlencode(fields)


class TestBfGamepasses(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test_bf_gp.db")
        self.orig_cfg_db = config_db.DB_PATH
        self.orig_ma_db = miniapp_api.DB_PATH
        self.orig_oc_db = orders_crm.DB_PATH
        self.orig_ma_token = miniapp_api.BOT_TOKEN
        self.orig_auth_token = miniapp_auth.BOT_TOKEN

        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        orders_crm.DB_PATH = self.db_path
        config_db._config_cache_loaded = False
        config_db._config_cache_db_path = ""
        config_db._config_cache = {}
        miniapp_api._store_meta_cache = None
        miniapp_api.BOT_TOKEN = TEST_BOT_TOKEN
        miniapp_auth.BOT_TOKEN = TEST_BOT_TOKEN
        miniapp_auth.rate_limiter._buckets.clear()

        asyncio.run(config_db.init_db())
        self.buyer = {"id": 99001122, "first_name": "TestBuyer", "username": "testbuyer"}
        self.headers = {"Authorization": f"tma {_make_init_data(self.buyer)}"}
        self.client = TestClient(web_api.app)

    def tearDown(self):
        config_db.DB_PATH = self.orig_cfg_db
        miniapp_api.DB_PATH = self.orig_ma_db
        orders_crm.DB_PATH = self.orig_oc_db
        config_db._config_cache_loaded = False
        config_db._config_cache_db_path = ""
        config_db._config_cache = {}
        miniapp_api._store_meta_cache = None
        miniapp_api.BOT_TOKEN = self.orig_ma_token
        miniapp_auth.BOT_TOKEN = self.orig_auth_token
        self._tmp.cleanup()

    def test_01_catalog_counts_and_pricing_formula(self):
        cat = bf_gamepasses.build_bf_gp_catalog(35)
        self.assertEqual(cat["rate_mmk"], 35)
        self.assertEqual(cat["counts"]["gamepasses"], 8)
        self.assertEqual(cat["counts"]["perm_fruits"], 36)
        self.assertEqual(cat["counts"]["limited"], 6)
        self.assertEqual(cat["counts"]["total"], 50)

        all_items = {it["id"]: it for it in (*cat["gamepasses"], *cat["perm_fruits"])}
        for it in all_items.values():
            expected = math.ceil((it["robux"] * 35) / 50) * 50
            self.assertEqual(it["price_mmk"], expected, f"Mismatch on {it['id']}")

        self.assertEqual(all_items["refund_stats"]["price_mmk"], 2650)
        self.assertEqual(all_items["fast_boats"]["price_mmk"], 12250)
        self.assertEqual(all_items["perm_eagle"]["price_mmk"], 34150)
        self.assertEqual(all_items["perm_ghost"]["price_mmk"], 44650)
        self.assertEqual(all_items["perm_shadow"]["price_mmk"], 84900)
        self.assertEqual(all_items["perm_kitsune"]["price_mmk"], 140000)
        self.assertEqual(all_items["perm_dragon"]["price_mmk"], 175000)

    def test_02_rate_config_updates_endpoint_immediately(self):
        r1 = self.client.get("/api/miniapp/blox-fruits/gamepasses", headers=self.headers)
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["counts"]["total"], 50)
        self.assertEqual(d1["rate_mmk"], 35)
        dragon_35 = next(x for x in d1["perm_fruits"] if x["id"] == "perm_dragon")["price_mmk"]
        self.assertEqual(dragon_35, 175000)

        asyncio.run(config_db.set_config("bf_gp_rate_mmk", "40"))
        r2 = self.client.get("/api/miniapp/blox-fruits/gamepasses", headers=self.headers)
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual(d2["rate_mmk"], 40)
        dragon_40 = next(x for x in d2["perm_fruits"] if x["id"] == "perm_dragon")["price_mmk"]
        self.assertEqual(dragon_40, 200000)

    def test_03_zero_trust_checkout_rejections(self):
        # Unknown gp_item_id
        r_bad_id = self.client.post(
            "/api/miniapp/checkouts",
            headers=self.headers,
            json={
                "items": [{
                    "product_id": "bfgp-does_not_exist",
                    "method": "BF_GAMEPASS",
                    "gp_item_id": "does_not_exist",
                    "roblox_username": "ValidPlayer",
                    "quantity": 1,
                }]
            },
        )
        self.assertEqual(r_bad_id.status_code, 400)

        # Missing / invalid roblox_username
        r_no_user = self.client.post(
            "/api/miniapp/checkouts",
            headers=self.headers,
            json={
                "items": [{
                    "product_id": "bfgp-fast_boats",
                    "method": "BF_GAMEPASS",
                    "gp_item_id": "fast_boats",
                    "roblox_username": "",
                    "quantity": 1,
                }]
            },
        )
        self.assertEqual(r_no_user.status_code, 400)

    def test_04_wallet_checkout_ignores_forged_price_and_never_calls_bshop(self):
        async def _seed_wallet():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, self.buyer["id"], "testbuyer", "TestBuyer")
                await config_db.credit_wallet_mmk(db, self.buyer["id"], 200000, "TOPUP", ref_id="TOP-SEED-1")
                await db.commit()

        asyncio.run(_seed_wallet())

        fake_roblox = {
            "id": 7771234,
            "username": "BloxKingMM",
            "display_name": "BloxKing",
            "avatar_url": "https://tr.rbxcdn.com/example.png",
        }
        with (
            patch.object(miniapp_api, "_lookup_roblox_user_live", new=AsyncMock(return_value=fake_roblox)),
            patch.object(miniapp_api, "bshop_bf_create_hold", new=AsyncMock()) as m_hold,
            patch.object(orders_crm, "bshop_bf_create_order", new=AsyncMock()) as m_bf_order,
            patch.object(orders_crm, "submit_order_to_bshop", new=AsyncMock()) as m_plus_order,
        ):
            r = self.client.post(
                "/api/miniapp/checkouts",
                headers=self.headers,
                json={
                    "use_wallet": True,
                    "items": [{
                        "product_id": "bfgp-perm_kitsune",
                        "method": "BF_GAMEPASS",
                        "gp_item_id": "perm_kitsune",
                        "roblox_username": "BloxKingMM",
                        "quantity": 1,
                        "sale_price": 1,  # forged client price must be ignored
                        "price_mmk": 1,
                    }],
                },
            )
            self.assertEqual(r.status_code, 200, r.text)
            body = r.json()
            self.assertEqual(body["wallet_used_mmk"], 140000)
            self.assertEqual(body["quoted_total_mmk"], 0)
            self.assertTrue(body["instant_approved"])
            m_hold.assert_not_called()
            m_bf_order.assert_not_called()
            m_plus_order.assert_not_called()

        # Verify created order is PENDING (admin must gift in-game first) and stores item_label
        async def _check_order():
            async with config_db.open_db() as db:
                row = await (await db.execute(
                    "SELECT status, method, roblox_user, robux_amount, sale_price, item_label FROM orders ORDER BY start_time DESC LIMIT 1"
                )).fetchone()
                return row

        row = asyncio.run(_check_order())
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "PENDING")
        self.assertEqual(row[1], "BF_GAMEPASS")
        self.assertEqual(row[2], "BloxKingMM")
        self.assertEqual(row[3], 4000)
        self.assertEqual(row[4], 140000)
        self.assertEqual(row[5], "Permanent Kitsune")

    def test_05_receipt_and_crm_guards(self):
        png_io = asyncio.run(
            receipt_gen.generate_order_receipt_image(
                ref_id="#ORD-20261220-7777",
                roblox_user="BloxKingMM",
                robux_amount=4000,
                sale_price=140000,
                status="COMPLETED",
                method="BF_GAMEPASS",
                item_label="Permanent Kitsune",
                shop_name="AShop",
            )
        )
        data = png_io.getvalue()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(data), 5000)

        self.assertFalse(asyncio.run(orders_crm.should_dispatch_method_to_friend("BF_GAMEPASS")))
        kb = orders_crm.build_order_card_keyboard("#ORD-20261220-7777", "BF_GAMEPASS", "BloxKingMM", "Permanent Kitsune")
        self.assertIsNotNone(kb)
        cb_data = [btn.callback_data for row in kb.inline_keyboard for btn in row]
        self.assertFalse(any(cb and cb.startswith("bshop_send_") for cb in cb_data))
        self.assertTrue(any(cb and cb.startswith("fulfill_") for cb in cb_data))
        self.assertTrue(any(cb and cb.startswith("order_pause_") for cb in cb_data))

    def test_06_profile_stats_roblox_lookup_and_cust_breakdown(self):
        async def _seed_orders():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, self.buyer["id"], "testbuyer", "TestBuyer")
                await config_db.credit_wallet_mmk(db, self.buyer["id"], 12000, "TOPUP", ref_id="TOP-STAT-1")
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, status, method, customer_chat_id, item_label)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, ?, ?)
                    """,
                    ("#ORD-S1", "testbuyer", "PlayerOne", 500, 28500, 23000, 5500, "2026-12-20T10:00:00+06:30", "PLUS", self.buyer["id"], ""),
                )
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, status, method, customer_chat_id, item_label)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, ?, ?)
                    """,
                    ("#ORD-S2", "testbuyer", "PlayerOne", 4000, 140000, 0, 140000, "2026-12-20T11:00:00+06:30", "BF_GAMEPASS", self.buyer["id"], "Permanent Kitsune"),
                )
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, status, method, customer_chat_id, item_label)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'COMPLETED', ?, ?, ?)
                    """,
                    ("#ORD-S3", "testbuyer", "FriendAcc:200, PlayerOne:300", 500, 23000, 18000, 5000, "2026-12-20T12:00:00+06:30", "GROUP", self.buyer["id"], ""),
                )
                await db.commit()

        asyncio.run(_seed_orders())

        r = self.client.get("/api/miniapp/profile/stats", headers=self.headers)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["total_orders"], 3)
        self.assertEqual(body["total_robux"], 1000)  # excludes BF_GAMEPASS 4000 R$
        self.assertEqual(body["total_spent_mmk"], 191500)
        self.assertEqual(body["wallet_balance_mmk"], 12000)
        methods = {m["method"]: m for m in body["by_method"]}
        self.assertEqual(methods["PLUS"]["robux"], 500)
        self.assertEqual(methods["GROUP"]["robux"], 500)
        self.assertEqual(methods["BF_GAMEPASS"]["spent_mmk"], 140000)
        rblx_map = {x["roblox_username"]: x for x in body["by_roblox_user"]}
        self.assertEqual(rblx_map["PlayerOne"]["robux"], 800)  # 500 + 300
        self.assertEqual(rblx_map["FriendAcc"]["robux"], 200)
        self.assertIn("BF_GAMEPASS", rblx_map["PlayerOne"]["methods"])

        # Customer profile breakdown helper + HTML formatter
        prof = asyncio.run(config_db.lookup_customer_profile(str(self.buyer["id"])))
        self.assertIsNotNone(prof)
        self.assertEqual(prof["wallet_balance_mmk"], 12000)
        self.assertIn("PLUS", prof["method_breakdown"])
        self.assertIn("GROUP", prof["method_breakdown"])
        self.assertIn("BF_GAMEPASS", prof["method_breakdown"])
        html_out = orders_crm.format_customer_profile_html(prof)
        self.assertIn("By Method", html_out)
        self.assertIn("By Roblox User", html_out)
        self.assertIn("PlayerOne", html_out)

        # Verify _lookup_roblox_user_live uses roblox_http_request cleanly
        miniapp_api._rblx_profile_cache.clear()
        async def _fake_rblx(method, url, json_body=None, timeout=6):
            if "usernames/users" in url:
                return 200, json.dumps({"data": [{"id": 156, "name": "builderman", "displayName": "Builderman"}]}).encode()
            return 200, json.dumps({"data": [{"imageUrl": "https://tr.rbxcdn.com/bm.png"}]}).encode()

        with patch.object(miniapp_api, "roblox_http_request", new=AsyncMock(side_effect=_fake_rblx)):
            lk = asyncio.run(miniapp_api._lookup_roblox_user_live("Builderman"))
            self.assertIsNotNone(lk)
            self.assertEqual(lk["id"], 156)
            self.assertEqual(lk["avatar_url"], "https://tr.rbxcdn.com/bm.png")

    def test_07_chunked_upload_and_cross_user_isolation(self):
        import base64
        miniapp_api._upload_chunk_sessions.clear()
        payload = b"\x89PNG\r\n\x1a\n" + (b"ABCD1234" * 1500)  # ~12 KB > 2 chunks of 5400 B
        chunk_sz = 5400
        parts = [payload[i:i + chunk_sz] for i in range(0, len(payload), chunk_sz)]
        uid_key = "test_chunk_01"
        for i, p in enumerate(parts):
            r = self.client.post(
                "/api/miniapp/uploads/chunk",
                headers=self.headers,
                json={
                    "upload_id": uid_key,
                    "chunk_index": i,
                    "total_chunks": len(parts),
                    "data_b64": base64.b64encode(p).decode("ascii"),
                },
            )
            self.assertEqual(r.status_code, 200, r.text)

        # Different user must NOT be able to consume buyer's upload (scoped by uid:upload_id -> 410)
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as ctx:
            miniapp_api._consume_chunked_upload(999999999, uid_key)
        self.assertEqual(ctx.exception.status_code, 410)

        # Owner consumes exact original bytes cleanly
        assembled = miniapp_api._consume_chunked_upload(self.buyer["id"], uid_key)
        self.assertEqual(assembled, payload)

    def test_08_apply_wallet_to_existing_checkout_partial_and_full(self):
        async def _seed():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, self.buyer["id"], "testbuyer", "TestBuyer")
                await config_db.credit_wallet_mmk(db, self.buyer["id"], 20000, "TOPUP", ref_id="TOP-APPW-1")
                await db.commit()

        asyncio.run(_seed())
        fake_roblox = {
            "id": 8881234,
            "username": "WalletBuyerMM",
            "display_name": "WalletBuyer",
            "avatar_url": "",
        }
        with patch.object(miniapp_api, "_lookup_roblox_user_live", new=AsyncMock(return_value=fake_roblox)):
            # Create unpaid BF gamepass checkout worth 35,000 Ks (2x Mastery = 450 * 35 -> wait pick Perm Rocket / 2x Money)
            r_chk = self.client.post(
                "/api/miniapp/checkouts",
                headers=self.headers,
                json={
                    "use_wallet": False,
                    "items": [{
                        "product_id": "bfgp-2x_money",
                        "method": "BF_GAMEPASS",
                        "gp_item_id": "2x_money",
                        "roblox_username": "WalletBuyerMM",
                        "quantity": 2,
                    }],
                },
            )
            self.assertEqual(r_chk.status_code, 200, r_chk.text)
            chk = r_chk.json()
            cid = chk["checkout_id"]
            full_total = chk["quoted_total_mmk"]
            self.assertGreater(full_total, 20000)

        # Partial apply (20,000 Ks)
        r_part = self.client.post(f"/api/miniapp/checkouts/{cid}/apply-wallet", headers=self.headers)
        self.assertEqual(r_part.status_code, 200, r_part.text)
        b_part = r_part.json()
        self.assertEqual(b_part["wallet_applied_mmk"], 20000)
        self.assertEqual(b_part["quoted_total_mmk"], full_total - 20000)
        self.assertEqual(b_part["new_wallet_balance_mmk"], 0)
        self.assertFalse(b_part["instant_approved"])

        # Top up rest and apply full -> instant approval!
        async def _topup_rest():
            async with config_db.open_db() as db:
                await config_db.credit_wallet_mmk(db, self.buyer["id"], full_total, "TOPUP", ref_id="TOP-APPW-2")
                await db.commit()

        asyncio.run(_topup_rest())
        with (
            patch.object(orders_crm, "bshop_bf_create_order", new=AsyncMock()),
            patch.object(orders_crm, "submit_order_to_bshop", new=AsyncMock()),
        ):
            r_full = self.client.post(f"/api/miniapp/checkouts/{cid}/apply-wallet", headers=self.headers)
            self.assertEqual(r_full.status_code, 200, r_full.text)
            b_full = r_full.json()
            self.assertEqual(b_full["quoted_total_mmk"], 0)
            self.assertTrue(b_full["instant_approved"])
            self.assertEqual(b_full["new_wallet_balance_mmk"], 20000)
            self.assertGreaterEqual(len(b_full["created_order_refs"]), 1)

    def test_09_duplicate_vouch_guard_and_env_admin_revocation(self):
        # Duplicate review guard must return False instead of raising IntegrityError
        ok1 = asyncio.run(
            config_db.record_customer_vouch(
                tg_user_id=self.buyer["id"],
                stars=5,
                review_text="Fast!",
                ref_id="#ORD-DUP-REV-1",
            )
        )
        ok2 = asyncio.run(
            config_db.record_customer_vouch(
                tg_user_id=self.buyer["id"],
                stars=4,
                review_text="Second try",
                ref_id="#ORD-DUP-REV-1",
            )
        )
        self.assertTrue(ok1)
        self.assertFalse(ok2)

        # Secondary .env admin revocation works while primary owner stays protected
        primary_id = config_db.ADMIN_USER_ID
        secondary_id = 777666555
        with (
            patch.object(config_db, "ADMIN_USER_IDS", {primary_id, secondary_id}),
            patch.object(config_db, "_dynamic_admin_ids", set()),
            patch.object(config_db, "_revoked_admin_ids", set()),
        ):
            self.assertTrue(config_db.is_owner_or_db_admin(primary_id))
            self.assertTrue(config_db.is_owner_or_db_admin(secondary_id))

            ok_p, _ = asyncio.run(config_db.revoke_env_admin(primary_id))
            self.assertFalse(ok_p)
            self.assertTrue(config_db.is_owner_or_db_admin(primary_id))

            ok_r, _ = asyncio.run(config_db.revoke_env_admin(secondary_id))
            self.assertTrue(ok_r)
            self.assertFalse(config_db.is_owner_or_db_admin(secondary_id))

            ok_res, _ = asyncio.run(config_db.restore_env_admin(secondary_id))
            self.assertTrue(ok_res)
            self.assertTrue(config_db.is_owner_or_db_admin(secondary_id))


if __name__ == "__main__":
    unittest.main()
