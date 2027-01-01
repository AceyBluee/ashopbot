import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import config_db
import miniapp_api
import orders_crm


class PartialRefundAndAdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test_partial.db")
        self._patches = [
            patch.object(config_db, "DB_PATH", self.db_path),
            patch.object(orders_crm, "DB_PATH", self.db_path),
            patch.object(miniapp_api, "DB_PATH", self.db_path),
        ]
        for p in self._patches:
            p.start()
        await config_db.init_db()
        await orders_crm.ensure_kpay_column()

    async def asyncTearDown(self):
        for p in self._patches:
            p.stop()
        self._tmp.cleanup()

    async def _seed_partial_order(self, ref_id: str, uid: int, robux: int, delivered: int, bonus: int, sale: int, cost: int, source: str = "MINIAPP"):
        async with config_db.open_db() as db:
            await config_db.ensure_customer_row(db, uid, "buyer_one", "Buyer One")
            await db.execute(
                """
                INSERT INTO orders (
                    ref_id, customer, roblox_user, robux_amount, delivered_robux,
                    bonus_robux, promo_tag, sale_price, cost_price, profit,
                    start_time, first_done_time, status, method, paid_to,
                    customer_chat_id, source, supplier, supplier_order_number, supplier_status, supplier_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PARTIAL', 'PLUS', 'FRIEND', ?, ?, 'BSHOP', 'BS-TEST-1', 'cancelled', 'Monthly limit reached')
                """,
                (
                    ref_id, "buyer_one", "TestRblx", robux, delivered,
                    bonus, "APP_FIRST_5PCT" if bonus > 0 else "",
                    sale, cost, sale - cost,
                    "2026-12-30T12:18:40+06:30", "2026-12-30T12:20:14+06:30",
                    uid, source,
                ),
            )
            await db.commit()

    async def test_close_partial_credits_wallet_once_and_adjusts_cost(self):
        uid = 777001
        await self._seed_partial_order("#ORD-TEST-5787", uid, robux=525, delivered=500, bonus=25, sale=32000, cost=25463)
        fake_bot = AsyncMock()
        ok, msg = await orders_crm.close_partial_order_with_refund(
            fake_bot,
            ref_id="#ORD-TEST-5787",
            refund_mmk_override=1500,
            credit_to_wallet=True,
            cancel_bshop_first=False,
            actor_id=12345,
            reason="Bonus remainder settled",
        )
        self.assertTrue(ok, msg)
        self.assertIn("+1,500 MMK", msg)

        async with config_db.open_db() as db:
            ord_row = await (await db.execute(
                "SELECT status, robux_amount, delivered_robux, sale_price, cost_price, profit FROM orders WHERE ref_id = '#ORD-TEST-5787'"
            )).fetchone()
            cust_row = await (await db.execute(
                "SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (uid,)
            )).fetchone()
            notif_row = await (await db.execute(
                "SELECT kind, title_en, body_en FROM user_notifications WHERE tg_user_id = ? ORDER BY id DESC LIMIT 1", (uid,)
            )).fetchone()

        self.assertEqual(ord_row[0], "COMPLETED")
        self.assertEqual(ord_row[1], 500)
        self.assertEqual(ord_row[2], 500)
        self.assertEqual(ord_row[3], 30500)
        self.assertEqual(ord_row[4], round(25463 * (500 / 525)))
        self.assertEqual(ord_row[5], ord_row[3] - ord_row[4])
        self.assertEqual(cust_row[0], 1500)
        self.assertEqual(notif_row[0], "ORDER_PARTIAL")
        self.assertIn("AShop Wallet", notif_row[2])

        # Re-running must be rejected (already COMPLETED) — zero double-refund!
        ok2, _ = await orders_crm.close_partial_order_with_refund(
            fake_bot, ref_id="#ORD-TEST-5787", refund_mmk_override=1500, credit_to_wallet=True, cancel_bshop_first=False
        )
        self.assertFalse(ok2)

    async def test_buyer_self_cancel_paid_remainder_and_blocks_bonus_only(self):
        uid = 777002
        await self._seed_partial_order("#ORD-PAID-1000", uid, robux=1000, delivered=500, bonus=0, sale=64000, cost=48500)
        await self._seed_partial_order("#ORD-BONUS-525", uid, robux=525, delivered=500, bonus=25, sale=32000, cost=25463)

        user_ctx = {"id": uid, "username": "buyer_one", "full_name": "Buyer One"}
        req = type("Req", (), {"headers": {}})()

        # Bonus-only remainder must be blocked from buyer self-cashout
        with self.assertRaises(HTTPException) as ctx:
            await miniapp_api.buyer_cancel_partial_order_refund("ORD-BONUS-525", req, user=user_ctx)
        self.assertEqual(ctx.exception.status_code, 409)

        # Paid remainder must refund exact pro-rata 32,000 Ks to AShop Wallet
        with patch.object(miniapp_api, "get_telegram_bot", return_value=None):
            res = await miniapp_api.buyer_cancel_partial_order_refund("ORD-PAID-1000", req, user=user_ctx)
        self.assertTrue(res["ok"])
        self.assertEqual(res["refunded_mmk"], 32000)

        async with config_db.open_db() as db:
            bal = (await (await db.execute("SELECT wallet_balance_mmk FROM customers WHERE tg_user_id = ?", (uid,))).fetchone())[0]
        self.assertEqual(bal, 32000)

    async def test_admin_overview_fields_and_tg_split(self):
        await self._seed_partial_order("#ORD-APP-1", 777003, robux=525, delivered=500, bonus=25, sale=32000, cost=25463, source="MINIAPP")
        await self._seed_partial_order("#ORD-TG-1", 777004, robux=1000, delivered=0, bonus=0, sale=64000, cost=48500, source="TELEGRAM")

        with patch.object(miniapp_api, "_require_admin_user", return_value=1), \
             patch.object(miniapp_api, "_get_live_bshop_plus_stock", AsyncMock(return_value={"configured": False})), \
             patch.object(miniapp_api, "_get_live_ashop_gp_stock", AsyncMock(return_value={"configured": False})):
            ov = await miniapp_api.admin_panel_overview(user={"id": 1, "username": "admin"})

        self.assertEqual(ov["counts"]["pending_orders_app"], 1)
        self.assertEqual(ov["counts"]["pending_orders_tg"], 1)
        app_ord = ov["pending_orders"][0]
        self.assertEqual(app_ord["ref_id"], "#ORD-APP-1")
        self.assertEqual(app_ord["delivered_robux"], 500)
        self.assertEqual(app_ord["first_done_time"], "2026-12-30T12:20:14+06:30")
        self.assertEqual(app_ord["supplier_error"], "Monthly limit reached")
        self.assertEqual(app_ord["cost_price"], 25463)

    async def test_giftcard_500_expects_2_codes_for_2x_cards(self):
        async with config_db.open_db() as db:
            await db.execute(
                """
                INSERT INTO orders (
                    ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
                    start_time, status, method, paid_to, item_label, source
                ) VALUES ('#ORD-GC500-2X', 'buyer', 'GIFT_CARD', 1000, 70000, 59000, 11000,
                          '2027-01-01T12:00:00+06:30', 'PENDING', 'GIFTCARD', 'FRIEND',
                          '2x 500 Robux Gift Card [Global]', 'MINIAPP')
                """
            )
            await db.commit()

        fake_bot = AsyncMock()
        # Sending only 1 code for 2x 500 R$ cards must fail with clear 2x 500 R$ message
        ok1, msg1, _ = await orders_crm.complete_giftcard_order_by_ref(
            fake_bot, "#ORD-GC500-2X", "AAAA-BBBB-CCCC-DDDD"
        )
        self.assertFalse(ok1)
        self.assertIn("2x", msg1)
        self.assertIn("500 R$", msg1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
