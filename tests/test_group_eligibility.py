import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import config_db
import kpay_ocr
import miniapp_api
import orders_crm


def _mock_groups_list():
    return {
        "groups": [
            {"id": 574707928, "index": 1, "name": "AShop Group", "icon_url": "", "join_url": "https://www.roblox.com/communities/574707928"},
            {"id": 33181437, "index": 2, "name": "Bshop", "icon_url": "", "join_url": "https://www.roblox.com/communities/33181437"},
            {"id": 1037533108, "index": 3, "name": "Grow A garden Players Myanmar", "icon_url": "", "join_url": "https://www.roblox.com/communities/1037533108"},
        ]
    }


class GroupEligibilityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "grp_elig_test.db")
        self._orig_cfg_db = config_db.DB_PATH
        self._orig_mapi_db = miniapp_api.DB_PATH
        self._orig_crm_db = orders_crm.DB_PATH
        self._orig_kpay_db = kpay_ocr.DB_PATH
        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        orders_crm.DB_PATH = self.db_path
        kpay_ocr.DB_PATH = self.db_path
        asyncio.run(config_db.init_db())
        miniapp_api._group_elig_cache.clear()
        miniapp_api._roblox_cookie_alert_ts = 0.0

    def tearDown(self) -> None:
        config_db.DB_PATH = self._orig_cfg_db
        miniapp_api.DB_PATH = self._orig_mapi_db
        orders_crm.DB_PATH = self._orig_crm_db
        kpay_ocr.DB_PATH = self._orig_kpay_db
        self._tmp.cleanup()

    def test_bshop_eligible_and_no_secret_leak(self) -> None:
        async def _fake_rblx(method, url, json_body=None, timeout=8, extra_headers=None):
            if "users/3069626352/groups/roles" in url:
                return 200, json.dumps({"data": [{"group": {"id": 574707928}}, {"group": {"id": 33181437}}]}).encode()
            return 404, b""

        with (
            patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value={"id": 3069626352, "username": "AceyDaCool", "display_name": "Acey", "avatar_url": ""})),
            patch.object(miniapp_api, "list_roblox_groups", AsyncMock(return_value=_mock_groups_list())),
            patch.object(miniapp_api, "roblox_http_request", AsyncMock(side_effect=_fake_rblx)),
            patch.object(miniapp_api, "is_bshop_configured", return_value=True),
            patch.object(miniapp_api, "bshop_check_eligibility_batch", AsyncMock(return_value={"results": [{"username": "AceyDaCool", "status": "eligible", "reason": None}]})),
            patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value=""),
            patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
        ):
            res = asyncio.run(miniapp_api.evaluate_group_payout_eligibility("AceyDaCool", bypass_cache=True))

        # No cookie for primary AShop Group -> joined_unverified (still allowed to buy)
        self.assertEqual(res["primary_group_status"], "joined_unverified")
        self.assertEqual(res["overall_status"], "joined_unverified")
        self.assertTrue(res["can_buy_now"])
        self.assertEqual(res["eligible_count"], 1)
        self.assertEqual(res["joined_count"], 2)
        g_map = {g["id"]: g for g in res["groups"]}
        self.assertTrue(g_map[574707928]["is_primary"])
        self.assertFalse(g_map[33181437]["is_primary"])
        self.assertEqual(g_map[574707928]["status"], "joined_unverified")
        self.assertEqual(g_map[33181437]["status"], "eligible")
        self.assertEqual(g_map[1037533108]["status"], "not_joined")
        raw_json = json.dumps(res).lower()
        self.assertNotIn("bshop_status", raw_json)
        self.assertNotIn("cookie", raw_json)

    def test_primary_group_is_hard_requirement(self) -> None:
        # Case A: Eligible in AShop Group ONLY (0 backup groups joined) -> CAN buy
        async def _fake_primary_only(method, url, json_body=None, timeout=8, extra_headers=None):
            if "users/555/groups/roles" in url:
                return 200, json.dumps({"data": [{"group": {"id": 574707928}}]}).encode()
            if "users-payout-eligibility" in url:
                return 200, json.dumps({"usersGroupPayoutEligibility": {"555": "Eligible"}}).encode()
            return 404, b""

        with (
            patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value={"id": 555, "username": "OnlyPrimary", "display_name": "OnlyPrimary", "avatar_url": ""})),
            patch.object(miniapp_api, "list_roblox_groups", AsyncMock(return_value=_mock_groups_list())),
            patch.object(miniapp_api, "roblox_http_request", AsyncMock(side_effect=_fake_primary_only)),
            patch.object(miniapp_api, "is_bshop_configured", return_value=True),
            patch.object(miniapp_api, "bshop_check_eligibility_batch", AsyncMock(return_value={"results": [{"username": "OnlyPrimary", "status": "not_member", "reason": "Not in group"}]})),
            patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value="fake_cookie_val"),
            patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
        ):
            res_a = asyncio.run(miniapp_api.evaluate_group_payout_eligibility("OnlyPrimary", bypass_cache=True))
        self.assertEqual(res_a["primary_group_status"], "eligible")
        self.assertEqual(res_a["overall_status"], "eligible")
        self.assertTrue(res_a["can_buy_now"])

        # Case B: Eligible in BShop backup groups ONLY, NOT in AShop Group -> CANNOT buy
        async def _fake_backup_only(method, url, json_body=None, timeout=8, extra_headers=None):
            if "users/666/groups/roles" in url:
                return 200, json.dumps({"data": [{"group": {"id": 33181437}}]}).encode()
            if "users-payout-eligibility" in url:
                return 200, json.dumps({"usersGroupPayoutEligibility": {"666": "NotInGroup"}}).encode()
            return 404, b""

        with (
            patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value={"id": 666, "username": "BackupOnly", "display_name": "BackupOnly", "avatar_url": ""})),
            patch.object(miniapp_api, "list_roblox_groups", AsyncMock(return_value=_mock_groups_list())),
            patch.object(miniapp_api, "roblox_http_request", AsyncMock(side_effect=_fake_backup_only)),
            patch.object(miniapp_api, "is_bshop_configured", return_value=True),
            patch.object(miniapp_api, "bshop_check_eligibility_batch", AsyncMock(return_value={"results": [{"username": "BackupOnly", "status": "eligible", "reason": None}]})),
            patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value="fake_cookie_val"),
            patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
        ):
            res_b = asyncio.run(miniapp_api.evaluate_group_payout_eligibility("BackupOnly", bypass_cache=True))
        self.assertEqual(res_b["primary_group_status"], "not_joined")
        self.assertEqual(res_b["overall_status"], "not_joined")
        self.assertFalse(res_b["can_buy_now"])
        self.assertEqual(res_b["eligible_count"], 1)

    def test_phase_b_direct_roblox_statuses(self) -> None:
        cases = [
            ("Eligible", "eligible", True),
            ("InsufficientTenure", "waiting_cooldown", True),
            ("NotInGroup", "not_joined", False),
            ("DeviceRestricted", "restricted", True),
        ]
        for raw_state, expected_status, expected_member in cases:
            async def _fake_rblx(method, url, json_body=None, timeout=8, extra_headers=None, _rs=raw_state):
                if "users/12345/groups/roles" in url:
                    return 200, json.dumps({"data": [{"group": {"id": 574707928}}]}).encode()
                if "users-payout-eligibility" in url:
                    self.assertIn("Cookie", extra_headers or {})
                    return 200, json.dumps({"usersGroupPayoutEligibility": {"12345": _rs}}).encode()
                return 404, b""

            with (
                patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value={"id": 12345, "username": "TestUser", "display_name": "TestUser", "avatar_url": ""})),
                patch.object(miniapp_api, "list_roblox_groups", AsyncMock(return_value={"groups": [_mock_groups_list()["groups"][0]]})),
                patch.object(miniapp_api, "roblox_http_request", AsyncMock(side_effect=_fake_rblx)),
                patch.object(miniapp_api, "is_bshop_configured", return_value=False),
                patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value="fake_secret_cookie_val"),
                patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
            ):
                res = asyncio.run(miniapp_api.evaluate_group_payout_eligibility("TestUser", bypass_cache=True))

            self.assertEqual(res["groups"][0]["status"], expected_status, raw_state)
            self.assertEqual(res["groups"][0]["is_member"], expected_member, raw_state)

    def test_phase_b_expired_cookie_alerts_and_falls_back(self) -> None:
        secret = "SUPER_SECRET_ROBLOSECURITY_TOKEN_123"
        async def _fake_rblx(method, url, json_body=None, timeout=8, extra_headers=None):
            if "users/12345/groups/roles" in url:
                return 200, json.dumps({"data": [{"group": {"id": 574707928}}]}).encode()
            if "users-payout-eligibility" in url:
                return 401, b'{"errors":[{"code":0,"message":"Unauthorized"}]}'
            return 404, b""

        notify_mock = AsyncMock(return_value=True)
        with (
            patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value={"id": 12345, "username": "TestUser", "display_name": "TestUser", "avatar_url": ""})),
            patch.object(miniapp_api, "list_roblox_groups", AsyncMock(return_value={"groups": [_mock_groups_list()["groups"][0]]})),
            patch.object(miniapp_api, "roblox_http_request", AsyncMock(side_effect=_fake_rblx)),
            patch.object(miniapp_api, "is_bshop_configured", return_value=False),
            patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value=secret),
            patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
            patch.object(miniapp_api, "get_telegram_bot", return_value=object()),
            patch.object(miniapp_api, "notify_ops_error", notify_mock),
        ):
            res = asyncio.run(miniapp_api.evaluate_group_payout_eligibility("TestUser", bypass_cache=True, include_admin_meta=True))
            # Let scheduled task run
            asyncio.run(asyncio.sleep(0))

        self.assertEqual(res["groups"][0]["status"], "joined_unverified")
        self.assertFalse(res["_admin_meta"]["ashop_cookie_valid"])
        self.assertNotIn(secret, json.dumps(res))

    def test_zero_groups_joined(self) -> None:
        async def _fake_rblx(method, url, json_body=None, timeout=8, extra_headers=None):
            if "users/1/groups/roles" in url:
                return 200, json.dumps({"data": []}).encode()
            return 404, b""

        with (
            patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value={"id": 1, "username": "Roblox", "display_name": "Roblox", "avatar_url": ""})),
            patch.object(miniapp_api, "list_roblox_groups", AsyncMock(return_value=_mock_groups_list())),
            patch.object(miniapp_api, "roblox_http_request", AsyncMock(side_effect=_fake_rblx)),
            patch.object(miniapp_api, "is_bshop_configured", return_value=True),
            patch.object(miniapp_api, "bshop_check_eligibility_batch", AsyncMock(return_value={"results": [{"username": "Roblox", "status": "not_member", "reason": "Not in group"}]})),
            patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value=""),
            patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
        ):
            res = asyncio.run(miniapp_api.evaluate_group_payout_eligibility("Roblox", bypass_cache=True))

        self.assertEqual(res["overall_status"], "not_joined")
        self.assertFalse(res["can_buy_now"])
        self.assertEqual(res["joined_count"], 0)

    def test_submit_order_to_bshop_group_payout_guards_and_send(self) -> None:
        async def _seed_orders():
            async with config_db.open_db() as db:
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, status, method, start_time)
                    VALUES ('#ORD-GP-SMALL', 'buyer1', 'AceyDaCool', 500, 28000, 27500, 500, 'PENDING', 'GROUP', '2026-12-30T10:00:00+06:30'),
                           ('#ORD-GP-OK', 'buyer2', 'AceyDaCool', 1000, 56000, 55000, 1000, 'PENDING', 'GROUP', '2026-12-30T10:05:00+06:30')
                    """
                )
                await db.commit()
        asyncio.run(_seed_orders())

        create_mock = AsyncMock(return_value={"order_number": "BS-GP-100", "status": "processing", "balance_deducted_mmk": 55000, "new_balance_mmk": 145000})
        status_ok = {"agent_online": True, "group_payout": {"enabled": True, "online": True, "status": "available"}}
        quote_ok = {"can_pay_with_balance": True, "total_amount_mmk": 55000, "dealer_balance_mmk": 200000}

        with (
            patch.object(orders_crm, "is_bshop_configured", return_value=True),
            patch.object(orders_crm, "bshop_get_status", AsyncMock(return_value=status_ok)),
            patch.object(orders_crm, "quote_plus_order", AsyncMock(return_value=quote_ok)),
            patch.object(orders_crm, "bshop_create_order", create_mock),
        ):
            # 1) Under 1,000 R$ blocked cleanly (0 MMK)
            ok_small, msg_small = asyncio.run(orders_crm.submit_order_to_bshop(None, "#ORD-GP-SMALL"))
            self.assertFalse(ok_small)
            self.assertIn("1,000 R$", msg_small)
            create_mock.assert_not_called()

            # 2) Ineligible recipient blocked cleanly (0 MMK)
            with patch.object(orders_crm, "bshop_check_eligibility_batch", AsyncMock(return_value={"all_eligible": False, "results": [{"username": "AceyDaCool", "status": "not_member", "reason": "Not in group"}]})):
                ok_inel, msg_inel = asyncio.run(orders_crm.submit_order_to_bshop(None, "#ORD-GP-OK"))
            self.assertFalse(ok_inel)
            self.assertIn("Eligibility", msg_inel)
            create_mock.assert_not_called()

            # 3) Eligible >= 1,000 R$ dispatches via delivery_channel="group_payout"
            with patch.object(orders_crm, "bshop_check_eligibility_batch", AsyncMock(return_value={"all_eligible": True, "results": [{"username": "AceyDaCool", "status": "eligible"}]})):
                ok_go, msg_go = asyncio.run(orders_crm.submit_order_to_bshop(None, "#ORD-GP-OK"))
            self.assertTrue(ok_go, msg_go)
            self.assertIn("Group Payout", msg_go)
            create_mock.assert_awaited_once()
            self.assertEqual(create_mock.call_args.kwargs["delivery_channel"], "group_payout")
            self.assertTrue(create_mock.call_args.kwargs["idempotency_key"])

    def test_set_ashop_roblox_cookie_and_admin_endpoint(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import miniapp_auth

        env_file = os.path.join(self._tmp.name, ".env")
        with open(env_file, "w", encoding="utf-8") as f:
            f.write("BOT_TOKEN=keep_me\nASHOP_ROBLOX_COOKIE=old_val\nOTHER=1\n")

        orig_env_cookie = os.environ.get("ASHOP_ROBLOX_COOKIE")
        orig_mod_cookie = config_db.ASHOP_ROBLOX_COOKIE
        try:
            config_db.set_ashop_roblox_cookie("new_secret_cookie_1234567890", env_path=env_file)
            self.assertEqual(config_db.get_ashop_roblox_cookie(), "new_secret_cookie_1234567890")
            with open(env_file, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("BOT_TOKEN=keep_me", txt)
            self.assertIn("OTHER=1", txt)
            self.assertNotIn("old_val", txt)
            self.assertEqual(txt.count("ASHOP_ROBLOX_COOKIE="), 1)

            app = FastAPI()
            app.include_router(miniapp_api.router)
            app.dependency_overrides[miniapp_auth.get_current_tg_user] = lambda: {"id": 999, "username": "adm", "full_name": "Adm"}
            client = TestClient(app)

            # Non-admin must get 403
            self.assertEqual(client.post("/api/miniapp/admin/roblox-cookie", json={"action": "test"}).status_code, 403)

            with (
                patch.object(miniapp_api, "is_admin", return_value=True),
                patch.object(miniapp_api, "set_ashop_roblox_cookie") as mock_set,
            ):
                # Invalid / no-permission cookie -> 400 and does NOT overwrite
                with patch.object(miniapp_api, "verify_ashop_roblox_cookie", AsyncMock(return_value={"valid": False, "error": "No permission"})):
                    r_bad = client.post("/api/miniapp/admin/roblox-cookie", json={"action": "save", "cookie": "bad_cookie_12345678901234"})
                    self.assertEqual(r_bad.status_code, 400)
                    mock_set.assert_not_called()

                # Valid cookie -> 200, saves, and NEVER echoes cookie back
                valid_secret = "VALID_SECRET_ROBLOX_COOKIE_987654321"
                with patch.object(miniapp_api, "verify_ashop_roblox_cookie", AsyncMock(return_value={"valid": True, "account_id": 111, "account_name": "AshopAlt", "display_name": "Alt", "group_id": 574707928})):
                    r_ok = client.post("/api/miniapp/admin/roblox-cookie", json={"action": "save", "cookie": valid_secret})
                    self.assertEqual(r_ok.status_code, 200, r_ok.text)
                    self.assertNotIn(valid_secret, r_ok.text)
                    self.assertEqual(r_ok.json()["account_name"], "AshopAlt")
                    mock_set.assert_called_once_with(valid_secret)

                # Clear -> 200
                r_clr = client.post("/api/miniapp/admin/roblox-cookie", json={"action": "clear"})
                self.assertEqual(r_clr.status_code, 200)
                self.assertFalse(r_clr.json()["configured"])
                mock_set.assert_called_with("")

                # _serialize_admin_controls exposes boolean only, never the cookie
                ctrl = miniapp_api._serialize_admin_controls({})
                self.assertIn("ashop_cookie_configured", ctrl)
                self.assertNotIn("new_secret_cookie_1234567890", json.dumps(ctrl))
        finally:
            config_db.ASHOP_ROBLOX_COOKIE = orig_mod_cookie
            if orig_env_cookie is None:
                os.environ.pop("ASHOP_ROBLOX_COOKIE", None)
            else:
                os.environ["ASHOP_ROBLOX_COOKIE"] = orig_env_cookie

    def test_wave55_gc500_global_reminder_gp_stock_and_resell_rates(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import miniapp_auth

        # 1) Global gift card labels & direct-Robux redemption text
        self.assertEqual(config_db.format_giftcard_item_label(500, short=False), "500 Robux Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(1000, short=False), "1,000 Robux Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(1500, short=False), "3x 500 Robux Gift Card [Global]")
        rem = orders_crm.build_giftcard_redemption_reminder(500)
        self.assertIn("500 Robux", rem)
        self.assertNotIn("Convert to Robux", rem)

        # 2) Live AShop Group Robux balance helper
        miniapp_api._ashop_gp_stock_cache = None
        with (
            patch.object(miniapp_api, "get_ashop_roblox_cookie", return_value="alt_cookie_123"),
            patch.object(miniapp_api, "get_ashop_own_group_ids", return_value=[574707928]),
            patch.object(miniapp_api, "roblox_http_request", AsyncMock(return_value=(200, b'{"robux":2448}'))),
        ):
            snap = asyncio.run(miniapp_api._get_live_ashop_gp_stock(force=True))
        self.assertEqual(snap["available_robux"], 2448)
        self.assertEqual(snap["status"], "ok")

        # 3) 500 R$ Global Gift Card checkout charges configured 35,000 Ks sell / 29,500 Ks cost
        #    and Admin Controls updates resell rates + ashop_sync_gp_stock
        async def _seed():
            async with config_db.open_db() as db:
                await config_db.ensure_customer_row(db, 999111, "buyer_gc", "Buyer GC")
                await db.commit()
        asyncio.run(_seed())

        app = FastAPI()
        app.include_router(miniapp_api.router)
        app.dependency_overrides[miniapp_auth.get_current_tg_user] = lambda: {"id": 999111, "username": "buyer_gc", "full_name": "Buyer GC", "auth_type": "telegram_miniapp", "email_verified": True}
        client = TestClient(app)

        r_chk = client.post(
            "/api/miniapp/checkouts",
            json={"items": [{"product_id": "robux-giftcard-500", "amount": 2}]},
        )
        self.assertEqual(r_chk.status_code, 200, r_chk.text)
        body_chk = r_chk.json()
        self.assertEqual(body_chk["quoted_total_mmk"], 70000)

        # Confirm cost_price stored accurately inside miniapp_checkouts (2 * 29,500 = 59,000)
        async def _read_cost():
            async with config_db.open_db() as db:
                row = await (await db.execute("SELECT items_json FROM miniapp_checkouts WHERE checkout_id = ?", (body_chk["checkout_id"],))).fetchone()
                return json.loads(row[0])[0]
        it_saved = asyncio.run(_read_cost())
        self.assertEqual(it_saved["cost_price"], 59000)
        self.assertEqual(it_saved["gc_robux_per_card"], 500)
        self.assertIn("500 Robux Gift Card [Global]", it_saved["item_label"])

        # Admin controls updates resell rates + group sync
        with patch.object(miniapp_api, "is_admin", return_value=True):
            r_adm = client.post(
                "/api/miniapp/admin/controls",
                json={
                    "ashop_sync_gp_stock": False,
                    "plus_buy_rate": 58,
                    "gp_buy_rate": 50,
                    "gc_10_buy": 55000,
                    "gc_500_sell": 36000,
                    "gc_500_buy": 30000,
                    "bf_gp_buy_rate": 32,
                },
            )
        self.assertEqual(r_adm.status_code, 200, r_adm.text)
        c = r_adm.json()["controls"]
        self.assertFalse(c["ashop_sync_gp_stock"])
        self.assertEqual(c["plus_buy_rate"], 58.0)
        self.assertEqual(c["gp_buy_rate"], 50.0)
        self.assertEqual(c["gc_10_buy"], 55000)
        self.assertEqual(c["gc_500_sell"], 36000)
        self.assertEqual(c["gc_500_buy"], 30000)
        self.assertEqual(c["bf_gp_buy_rate"], 32.0)

        # Verify review channel CTA uses bot link, NOT personal username
        fake_bot = type("Bot", (), {"username": "ashopautobot"})()
        self.assertEqual(orders_crm._get_public_buy_app_url(fake_bot), "https://t.me/ashopautobot?start=reviews")


if __name__ == "__main__":
    unittest.main()
