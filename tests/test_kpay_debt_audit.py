import asyncio
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import aiosqlite

import config_db
import orders_crm


class TestKpayDebtAudit(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmp.name, "test_staging_audit.db")
        self._p1 = patch.object(config_db, "DB_PATH", self.db_path)
        self._p2 = patch.object(orders_crm, "DB_PATH", self.db_path)
        self._p1.start()
        self._p2.start()
        config_db.invalidate_config_cache()
        asyncio.run(self._init_schema())

    def tearDown(self):
        self._p1.stop()
        self._p2.stop()
        config_db.invalidate_config_cache()
        self._tmp.cleanup()

    async def _init_schema(self):
        await config_db.init_db()
        await config_db.set_config("toggle_own_stock", "1")
        await config_db.set_config("toggle_partner_ledger", "1")
        await config_db.set_config("toggle_kpay_group", "1")
        await config_db.set_config("kpay_group_id", "-100999888")
        await config_db.set_config("partner_balance_mmk", "774727")
        await config_db.set_config("friend_kpay_name", "Partner")

    def test_01_env_isolation_guard(self):
        with self.assertRaises(RuntimeError):
            config_db.assert_env_isolation(app_env="staging", db_path="/home/ashop/ashopbot/ashop_orders.db", port=8002)
        with self.assertRaises(RuntimeError):
            config_db.assert_env_isolation(app_env="production", db_path="/home/ashop/ashopbot-staging/staging_orders.db", port=8000)
        b_stage = config_db.assert_env_isolation(app_env="staging", db_path="/home/ashop/ashopbot-staging/staging_orders.db", port=8002)
        self.assertIn("ENV=STAGING", b_stage)
        b_prod = config_db.assert_env_isolation(app_env="production", db_path="/home/ashop/ashopbot/ashop_orders.db", port=8000)
        self.assertIn("ENV=PRODUCTION", b_prod)

    def test_02_sequential_and_concurrent_kpay_verify_no_double_count(self):
        async def _run():
            orders = [
                ("#ORD-20261222-7061", "ftmt_35", 100, 6500, 4850, "01004373050063896345"),
                ("#ORD-20261222-4436", "Zack19538", 200, 12800, 9700, "01004373060065375516"),
                ("#ORD-20261222-2774", "GIFT_CARD", 1000, 64000, 54400, "01004373000065455470"),
                ("#ORD-20261222-4434", "Cyron71800", 200, 12800, 9700, "01004373060065556856"),
            ]
            expected_prevs = [774727, 781227, 794027, 858027]
            expected_afters = [781227, 794027, 858027, 870827]
            captured = []

            fake_bot = AsyncMock()
            async def _capture_msg(**kw):
                captured.append(kw.get("text") or kw.get("caption") or "")
            fake_bot.send_message = AsyncMock(side_effect=_capture_msg)
            fake_bot.send_photo = AsyncMock(side_effect=_capture_msg)

            for (ref, ruser, rbx, sale, cost, txn), exp_prev, exp_after in zip(orders, expected_prevs, expected_afters):
                res = await config_db.log_order_debt_add(ref, sale, cost, "FRIEND", own_stock=1, settled=0, actor_id=1, note=f"PLUS {ruser}")
                self.assertEqual(res["balance_before"], exp_prev)
                self.assertEqual(res["balance_after"], exp_after)

                prev_excl = await config_db.get_current_partner_debt(exclude_ref=ref)
                self.assertEqual(prev_excl, exp_prev)

                ok = await orders_crm.forward_kpay_receipt_to_friend(
                    fake_bot, ref, sale, "FRIEND", photo_ids=None, kpay_txn_id=txn,
                    cost_price=cost, profit=sale - cost, own_stock=True,
                    method="PLUS", roblox_user=ruser, robux_amount=rbx, settled=0,
                )
                self.assertTrue(ok)
                self.assertIn(f"{exp_prev:,}", captured[-1])
                self.assertIn(f"{exp_after:,}", captured[-1])

            # Concurrent burst test: 6 parallel ORDER_ADD of +1,000 Ks each
            await asyncio.gather(*(
                config_db.log_order_debt_add(f"#ORD-CONC-{i}", 1000, 700, "FRIEND", own_stock=1, settled=0)
                for i in range(6)
            ))
            final_bal = await config_db.get_current_partner_debt()
            self.assertEqual(final_bal, 870827 + 6000)

        asyncio.run(_run())

    def test_03_unique_kpay_txn_index(self):
        async def _run():
            async with config_db.open_db() as db:
                await db.execute(
                    "INSERT INTO orders (ref_id, kpay_txn_id, sale_price, cost_price, profit) VALUES (?, ?, 100, 50, 50)",
                    ("#ORD-T1", "01009999000011112222"),
                )
                # Multiple NULL and empty legacy rows must be allowed
                await db.execute("INSERT INTO orders (ref_id, kpay_txn_id) VALUES (?, NULL)", ("#ORD-N1",))
                await db.execute("INSERT INTO orders (ref_id, kpay_txn_id) VALUES (?, NULL)", ("#ORD-N2",))
                await db.execute("INSERT INTO orders (ref_id, kpay_txn_id) VALUES (?, '')", ("#ORD-E1",))
                await db.execute("INSERT INTO orders (ref_id, kpay_txn_id) VALUES (?, '')", ("#ORD-E2",))
                await db.commit()

                with self.assertRaises(sqlite3.IntegrityError):
                    await db.execute(
                        "INSERT INTO orders (ref_id, kpay_txn_id) VALUES (?, ?)",
                        ("#ORD-T2", "01009999000011112222"),
                    )

        asyncio.run(_run())

    def test_04_giftlog_friend_defaults_unsettled(self):
        p_fr = orders_crm.parse_giftlog_args(["2026-12-21", "@buyer1", "320000", "282000", "fr"], default_collector="ME")
        self.assertIsNotNone(p_fr)
        self.assertEqual(p_fr["paid_to"], "FRIEND")
        self.assertEqual(p_fr["settled"], 0)

        p_me = orders_crm.parse_giftlog_args(["2026-12-21", "@buyer2", "64000", "54000", "me"], default_collector="FRIEND")
        self.assertIsNotNone(p_me)
        self.assertEqual(p_me["paid_to"], "ME")
        self.assertEqual(p_me["settled"], 1)

        p_ov = orders_crm.parse_giftlog_args(["2026-12-21", "@buyer3", "64000", "54000", "fr", "settled"], default_collector="FRIEND")
        self.assertIsNotNone(p_ov)
        self.assertEqual(p_ov["settled"], 1)

    def test_05_partial_refund_and_edit_profit_invariant_plus_debt_sync(self):
        async def _run():
            async with config_db.open_db() as db:
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, delivered_robux, sale_price, cost_price, profit, start_time, status, method, paid_to, settled, own_stock)
                    VALUES (?, ?, ?, 500, 350, 32000, 24250, 7750, '2026-12-20T16:00:00+06:30', 'PARTIAL', 'PLUS', 'FRIEND', 0, 1)
                    """,
                    ("#ORD-REF-1", "Ma_Uni", "Myankllp"),
                )
                await db.commit()

            ok, _ = await orders_crm.close_partial_order_with_refund(None, ref_id="#ORD-REF-1", refund_mmk_override=9600)
            self.assertTrue(ok)
            async with config_db.open_db() as db:
                row = await (await db.execute("SELECT robux_amount, sale_price, cost_price, profit FROM orders WHERE ref_id='#ORD-REF-1'")).fetchone()
            self.assertEqual(row, (350, 22400, 24250, -1850))
            self.assertEqual(row[1] - row[2], row[3])

            # Edit sale & collector -> verify profit invariant AND debt_ledger ORDER_EDIT sync
            bal_0 = await config_db.get_current_partner_debt()
            ok_e, msg_e = await orders_crm.edit_order_field("#ORD-REF-1", "sale", "30000", actor_id=1)
            self.assertTrue(ok_e)
            self.assertIn("Debt adjusted", msg_e)
            bal_1 = await config_db.get_current_partner_debt()
            self.assertEqual(bal_1 - bal_0, 7600)  # 30000 - 22400

            async with config_db.open_db() as db:
                row2 = await (await db.execute("SELECT sale_price, cost_price, profit FROM orders WHERE ref_id='#ORD-REF-1'")).fetchone()
            self.assertEqual(row2[0] - row2[1], row2[2])

            ok_k, _ = await orders_crm.edit_order_field("#ORD-REF-1", "kpay", "me", actor_id=1)
            self.assertTrue(ok_k)
            bal_2 = await config_db.get_current_partner_debt()
            self.assertEqual(bal_2 - bal_1, -30000)

        asyncio.run(_run())

    def test_06_zero_cost_and_negative_profit_warnings(self):
        async def _run():
            w_zero = await orders_crm.build_order_mistake_warnings(300, 16500, 0, "PLUS")
            self.assertIn("ZERO/INVALID COST", w_zero)
            w_neg = await orders_crm.build_order_mistake_warnings(881, 52000, 68507, "PLUS")
            self.assertIn("NEGATIVE PROFIT", w_neg)
            w_gc_zero = await orders_crm.build_order_mistake_warnings(1000, 64000, 0, "GIFTCARD")
            self.assertIn("ZERO/INVALID COST", w_gc_zero)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
