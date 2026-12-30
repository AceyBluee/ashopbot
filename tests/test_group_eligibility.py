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

        self.assertEqual(res["overall_status"], "eligible")
        self.assertTrue(res["can_buy_now"])
        self.assertEqual(res["eligible_count"], 1)
        self.assertEqual(res["joined_count"], 2)
        g_map = {g["id"]: g for g in res["groups"]}
        self.assertEqual(g_map[574707928]["status"], "joined_unverified")
        self.assertEqual(g_map[33181437]["status"], "eligible")
        self.assertEqual(g_map[1037533108]["status"], "not_joined")
        raw_json = json.dumps(res).lower()
        self.assertNotIn("bshop_status", raw_json)
        self.assertNotIn("cookie", raw_json)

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


if __name__ == "__main__":
    unittest.main()
