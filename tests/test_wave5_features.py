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

    def test_bf_refund_clears_on_hold_and_logs_partner_debt(self) -> None:
        async def _seed_and_refund():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, 999002, "bf_buyer", "BF Buyer")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_mmk', '10000')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_partner_ledger', '1')")
                await db.execute(
                    """
                    INSERT INTO miniapp_checkouts (
                        checkout_id, tg_user_id, tg_username, tg_full_name, items_json,
                        quoted_total_mmk, wallet_used_mmk, paid_to, status, expires_at, created_at, updated_at
                    ) VALUES ('CHK-BF-RF1', 999002, 'bf_buyer', 'BF Buyer', '[]', 11550, 0, 'FRIEND', 'APPROVED', '2027-01-02T00:00:00+06:30', '2027-01-01T09:00:00+06:30', '2027-01-01T09:00:00+06:30')
                    """
                )
                await db.execute(
                    """
                    INSERT INTO orders (
                        ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                        start_time, status, method, paid_to, settled, customer_chat_id,
                        checkout_id, supplier, supplier_status, bf_account_id, source
                    ) VALUES ('#ORD-BF-RF1', 'bf_buyer', 'BF-211', 0, 11550, 8925,
                              '2027-01-01T09:05:00+06:30', 'ON_HOLD', 'BLOXFRUIT', 'FRIEND', 1, 999002,
                              'CHK-BF-RF1', 'BSHOP', 'bf_failed', 211, 'MINIAPP')
                    """
                )
                await db.commit()
            res = await orders_crm.refund_failed_bf_checkout_to_wallet(None, "CHK-BF-RF1", actor_id=1)
            async with config_db.open_db() as db:
                o_row = await (await db.execute("SELECT status, supplier_status FROM orders WHERE ref_id = '#ORD-BF-RF1'")).fetchone()
                c_row = await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = 999002")).fetchone()
                p_row = await (await db.execute("SELECT value FROM bot_config WHERE key = 'partner_balance_mmk'")).fetchone()
                n_row = await (await db.execute("SELECT COUNT(*) FROM user_notifications WHERE tg_user_id = 999002 AND kind = 'ORDER_REFUNDED'")).fetchone()
            return res, o_row, c_row, p_row, n_row

        res, o_row, c_row, p_row, n_row = asyncio.run(_seed_and_refund())
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("refunded_mmk"), 11550)
        self.assertEqual(tuple(o_row), ("CANCELLED", "bf_refunded"))
        self.assertEqual(int(c_row[0]), 11550)
        self.assertEqual(int(p_row[0]), 21550)
        self.assertEqual(int(n_row[0]), 1)

    def test_no_undefined_nameerrors_in_web_auth_and_orders_crm(self) -> None:
        with open(os.path.join(os.path.dirname(orders_crm.__file__), "orders_crm.py"), encoding="utf-8") as fh:
            oc_src = fh.read()
        self.assertNotIn("MINIAPP_URL", oc_src)
        with open(os.path.join(os.path.dirname(orders_crm.__file__), "web_auth.py"), encoding="utf-8") as fh:
            wa_src = fh.read()
        link_fn = wa_src.split("async def link_telegram_to_web_account", 1)[1].split("async def logout_web", 1)[0]
        self.assertNotIn("ev_type", link_fn)

    def test_app_events_redacts_secrets(self) -> None:
        async def _run():
            await config_db.log_app_event(
                "test_ev", level="warn", tg_user_id=123, ref_id="CHK-T1",
                detail={"password": "pw", "credentials": {"u": "x"}, "cookie": "abc", "giftcard_code": "1234", "safe": "ok"},
            )
            async with config_db.open_db() as db:
                row = await (await db.execute("SELECT event_type, level, detail_json FROM app_events WHERE ref_id = 'CHK-T1' ORDER BY id DESC LIMIT 1")).fetchone()
            return row

        row = asyncio.run(_run())
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "test_ev")
        self.assertEqual(row[1], "warn")
        self.assertNotIn("pw", row[2])
        self.assertNotIn("abc", row[2])
        self.assertNotIn("1234", row[2])
        self.assertIn("REDACTED", row[2])
        self.assertIn('"safe": "ok"', row[2])

    def test_web_push_rfc8291_encrypt_decrypt_and_vapid_jwt(self) -> None:
        import json as _json
        import struct
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        import web_push

        priv_pem, pub_b64 = asyncio.run(web_push.get_or_create_vapid_keys())
        self.assertTrue(priv_pem.startswith("-----BEGIN PRIVATE KEY-----"))
        self.assertEqual(len(web_push._b64u_decode(pub_b64)), 65)

        # Verify VAPID ES256 JWT signature round-trip
        auth_hdr = web_push.build_vapid_auth_header("https://fcm.googleapis.com/fcm/send/abc", priv_pem, pub_b64)
        self.assertTrue(auth_hdr.startswith("vapid t="))
        jwt_tok = auth_hdr.split("t=", 1)[1].split(",", 1)[0]
        h_b64, c_b64, s_b64 = jwt_tok.split(".")
        raw_sig = web_push._b64u_decode(s_b64)
        self.assertEqual(len(raw_sig), 64)
        r = int.from_bytes(raw_sig[:32], "big")
        s = int.from_bytes(raw_sig[32:], "big")
        pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), web_push._b64u_decode(pub_b64))
        pub_key.verify(encode_dss_signature(r, s), f"{h_b64}.{c_b64}".encode("ascii"), ec.ECDSA(hashes.SHA256()))

        # Verify RFC 8291 aes128gcm round-trip decryption as the browser UA
        ua_priv = ec.generate_private_key(ec.SECP256R1())
        ua_pub_bytes = ua_priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        auth_secret = os.urandom(16)
        payload = _json.dumps({"title": "Order Done", "body": "Ready!"}).encode("utf-8")
        enc = web_push.encrypt_web_push_payload(payload, web_push._b64u_encode(ua_pub_bytes), web_push._b64u_encode(auth_secret))

        salt = enc[:16]
        rs, idlen = struct.unpack("!IB", enc[16:21])
        self.assertEqual(rs, 4096)
        self.assertEqual(idlen, 65)
        as_pub_bytes = enc[21 : 21 + idlen]
        ciphertext = enc[21 + idlen :]
        as_pub_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub_bytes)
        shared = ua_priv.exchange(ec.ECDH(), as_pub_key)
        ikm = HKDF(hashes.SHA256(), 32, salt=auth_secret, info=b"WebPush: info\x00" + ua_pub_bytes + as_pub_bytes).derive(shared)
        cek = HKDF(hashes.SHA256(), 16, salt=salt, info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
        nonce = HKDF(hashes.SHA256(), 12, salt=salt, info=b"Content-Encoding: nonce\x00").derive(ikm)
        plain = AESGCM(cek).decrypt(nonce, ciphertext, None)
        self.assertEqual(plain, payload + b"\x02")

    def test_push_subscribe_unsubscribe_endpoints_and_bf_refund_kpay(self) -> None:
        sent_kpay = []

        class _FakeBot:
            async def send_photo(self, **kwargs):
                sent_kpay.append(kwargs)

            async def send_message(self, **kwargs):
                sent_kpay.append(kwargs)

        r_key = self.client.get("/api/miniapp/push/vapid-key")
        self.assertEqual(r_key.status_code, 200, r_key.text)
        self.assertTrue(len(r_key.json()["public_key"]) > 40)

        r_sub = self.client.post(
            "/api/miniapp/push/subscribe",
            json={"endpoint": "https://fcm.googleapis.com/fcm/send/dev1", "p256dh": "B" * 87, "auth": "A" * 22},
        )
        self.assertEqual(r_sub.status_code, 200, r_sub.text)
        r_unsub = self.client.post(
            "/api/miniapp/push/unsubscribe",
            json={"endpoint": "https://fcm.googleapis.com/fcm/send/dev1"},
        )
        self.assertEqual(r_unsub.status_code, 200, r_unsub.text)

        async def _run():
            async with config_db.open_db() as db:
                web_unlinked = config_db.WEB_UID_BASE + 501
                await config_db.ensure_customer_row(db, web_unlinked, "webu", "Web User")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('kpay_group_id', '-5387002195')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_kpay_group', '1')")
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('toggle_partner_ledger', '1')")
                await db.execute(
                    """
                    INSERT INTO miniapp_checkouts (
                        checkout_id, tg_user_id, tg_username, tg_full_name, items_json,
                        quoted_total_mmk, wallet_used_mmk, paid_to, status, expires_at, created_at, updated_at
                    ) VALUES ('CHK-BF-KP1', ?, 'webu', 'Web User', '[]', 11550, 0, 'FRIEND', 'APPROVED', '2027-01-02T00:00:00+06:30', '2027-01-01T09:00:00+06:30', '2027-01-01T09:00:00+06:30')
                    """,
                    (web_unlinked,),
                )
                await db.execute(
                    """
                    INSERT INTO miniapp_receipts (checkout_id, tg_user_id, image_sha256, tg_file_id, resolved_txn_id, is_active, created_at)
                    VALUES ('CHK-BF-KP1', ?, 'sha-kp1', 'FID-KP1', 'TXN999', 1, '2027-01-01T09:00:00+06:30')
                    """,
                    (web_unlinked,),
                )
                await db.execute(
                    """
                    INSERT INTO orders (
                        ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                        start_time, status, method, paid_to, settled, customer_chat_id,
                        checkout_id, supplier, supplier_status, bf_account_id, source
                    ) VALUES ('#ORD-BF-KP1', 'webu', 'BF-211', 0, 11550, 8925,
                              '2027-01-01T09:05:00+06:30', 'ON_HOLD', 'BLOXFRUIT', 'FRIEND', 1, ?,
                              'CHK-BF-KP1', 'BSHOP', 'bf_failed', 211, 'MINIAPP')
                    """,
                    (web_unlinked,),
                )
                await db.commit()
            return await orders_crm.refund_failed_bf_checkout_to_wallet(_FakeBot(), "CHK-BF-KP1", actor_id=1)

        rf = asyncio.run(_run())
        self.assertTrue(rf.get("ok"), rf)
        self.assertEqual(len(sent_kpay), 1)
        self.assertEqual(sent_kpay[0]["chat_id"], -5387002195)
        self.assertEqual(sent_kpay[0]["photo"], "FID-KP1")
        self.assertIn("TXN999", sent_kpay[0]["caption"])

    def test_ocr_idle_unload_and_bf_batch_code_mirror(self) -> None:
        import time
        import kpay_ocr

        kpay_ocr._ocr_engine = object()
        kpay_ocr._ocr_init_attempted = True
        kpay_ocr._ocr_last_used_mono = time.monotonic() - 300.0
        self.assertTrue(kpay_ocr.unload_idle_ocr_engine(idle_sec=180.0))
        self.assertIsNone(kpay_ocr._ocr_engine)
        self.assertFalse(kpay_ocr.unload_idle_ocr_engine(idle_sec=180.0))

        norm1 = miniapp_api.normalize_bf_account({"account_id": 312, "batch_code": "BF-WSRB-18820683", "retail_price_mmk": 10000})
        self.assertEqual(norm1["account_code"], "BF-WSRB-18820683")
        norm2 = miniapp_api.normalize_bf_account({"account_id": 312, "retail_price_mmk": 10000})
        self.assertEqual(norm2["account_code"], "BF-312")


if __name__ == "__main__":
    unittest.main()
