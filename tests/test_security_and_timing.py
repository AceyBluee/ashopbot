"""
Security, Order Timing, Partner Running Balance, Multi-Giftcard, Soft Stock, and Backup Tests.
"""

from __future__ import annotations

import datetime
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

import aiosqlite
from fastapi import HTTPException

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("BOT_TOKEN", "123456:TEST_BOT_TOKEN_FOR_HMAC")
os.environ.setdefault("DOWNLOAD_TOKEN_SECRET", "unit-test-download-signing-secret")

import config_db
import kpay_ocr
import miniapp_api
import orders_crm


class TestSecurityAndTiming(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmpdir.name, "test_sec.db")
        self._orig_config_db = config_db.DB_PATH
        self._orig_miniapp_db = miniapp_api.DB_PATH
        self._orig_orders_db = orders_crm.DB_PATH
        config_db.DB_PATH = self._db_path
        miniapp_api.DB_PATH = self._db_path
        orders_crm.DB_PATH = self._db_path
        config_db.invalidate_config_cache()
        miniapp_api.rate_limiter._buckets.clear()
        await config_db.init_db()

    async def asyncTearDown(self):
        config_db.DB_PATH = self._orig_config_db
        miniapp_api.DB_PATH = self._orig_miniapp_db
        orders_crm.DB_PATH = self._orig_orders_db
        config_db.invalidate_config_cache()
        self._tmpdir.cleanup()

    def test_01_sanitize_public_items_strips_cost_price(self):
        cleaned = miniapp_api._sanitize_public_items([
            {"product_id": "plus", "title_en": "Plus", "sale_price": 4500, "cost_price": 3800, "price_mmk": 3800}
        ])
        self.assertNotIn("cost_price", cleaned[0])
        self.assertNotIn("price_mmk", cleaned[0])
        self.assertEqual(cleaned[0]["sale_price"], 4500)

    async def test_02_username_reuse_idor_blocked(self):
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, roblox_user, robux_amount, method, status, sale_price, cost_price, profit, customer_chat_id, customer, start_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("#ORD-20261220-0101", "TargetRbx", 500, "PLUS", "COMPLETED", 20000, 17000, 3000, 111111, "reused_handle", config_db.now_mmt_iso()),
            )
            await db.commit()
        with self.assertRaises(HTTPException) as ctx:
            await miniapp_api.get_miniapp_order_detail(
                "#ORD-20261220-0101",
                user={"id": 222222, "username": "reused_handle", "first_name": "Attacker", "full_name": "Attacker"},
            )
        self.assertIn(ctx.exception.status_code, (403, 404))

    def test_03_kpay_ocr_dual_amount_and_single_token_spoof(self):
        # Dual-amount merge collects both printed totals
        best, all_amts = kpay_ocr._extract_all_mmk_amounts(["Transfer Amount 10,000 Ks", "Total Amount 1,000 Ks"])
        self.assertIn(10000, all_amts)
        self.assertIn(1000, all_amts)

        # Single short token like "Aung" must NOT match full name "Sitt Nyein Aung"
        ok, _ = kpay_ocr._matches_candidate_name("aung", "aung", "Sitt Nyein Aung")
        self.assertFalse(ok)
        ok_full, _ = kpay_ocr._matches_candidate_name("sitt nyein aung", "sittnyeinaung", "Sitt Nyein Aung")
        self.assertTrue(ok_full)

    async def test_04_pause_resume_hold_and_aware_partial_close(self):
        start_aware = (config_db.now_mmt() - datetime.timedelta(minutes=30)).isoformat()
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, roblox_user, robux_amount, delivered_robux, method, status, sale_price, cost_price, profit, customer_chat_id, start_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("#ORD-20261220-0202", "TimerUser", 500, 0, "PLUS", "PENDING", 20000, 17000, 3000, 555001, start_aware),
            )
            await db.commit()

        # Pause then resume
        ok_p, _ = await orders_crm.pause_order_timer_by_ref("#ORD-20261220-0202", actor_id=1)
        self.assertTrue(ok_p)
        ok_r, _ = await orders_crm.resume_order_timer_by_ref("#ORD-20261220-0202", actor_id=1)
        self.assertTrue(ok_r)

        # Hold then resume banks paused_seconds without crashing
        fake_bot = AsyncMock()
        ok_h, _ = await orders_crm.hold_order_by_ref(fake_bot, ref_id="#ORD-20261220-0202", custom_note="waiting")
        self.assertTrue(ok_h)
        ok_rh, _ = await orders_crm.resume_held_order_by_ref("#ORD-20261220-0202", actor_id=1)
        self.assertTrue(ok_rh)

        # Aware timestamp partial delivery + close_partial_order_with_refund must NOT raise TypeError
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "UPDATE orders SET status = 'PARTIAL', delivered_robux = 200, first_done_time = ?, paused_at = ? WHERE ref_id = ?",
                (start_aware, start_aware, "#ORD-20261220-0202"),
            )
            await db.commit()
        ok_c, msg_c = await orders_crm.close_partial_order_with_refund(None, ref_id="#ORD-20261220-0202")
        self.assertTrue(ok_c, msg_c)
        async with aiosqlite.connect(self._db_path) as db:
            cur = await db.execute("SELECT status, duration_seconds FROM orders WHERE ref_id = ?", ("#ORD-20261220-0202",))
            row = await cur.fetchone()
        self.assertEqual(row[0], "COMPLETED")
        self.assertIsNotNone(row[1])
        self.assertGreaterEqual(int(row[1]), 0)

    async def test_05_partner_running_balance_and_delete_reversal(self):
        self.assertFalse(hasattr(config_db, "settle_partner_debt"))
        await config_db.set_config("partner_balance_mmk", "100000")
        res = await config_db.apply_partner_debt_delta(-25000, "SUBDEBT", actor_id=1, note="buy robux")
        self.assertEqual(res["balance_after"], 75000)

        # Add a FRIEND-paid order and delete it -> balance reverses by sale_price
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, roblox_user, robux_amount, method, status, paid_to, own_stock, sale_price, cost_price, profit, start_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("#ORD-20261220-0303", "DelUser", 500, "PLUS", "COMPLETED", "FRIEND", 1, 20000, 17000, 3000, config_db.now_mmt_iso()),
            )
            await db.commit()
        await config_db.apply_partner_debt_delta(20000, "ORDER_SALE", actor_id=1, ref_id="#ORD-20261220-0303")
        ok_del, _ = await orders_crm.delete_order_by_ref("#ord-20261220-0303", actor_id=1)
        self.assertTrue(ok_del)
        bal_str = await config_db.get_config("partner_balance_mmk", "0")
        self.assertEqual(int(bal_str), 75000)

    def test_06_multi_giftcard_label_and_code_parsing(self):
        self.assertEqual(config_db.format_giftcard_item_label(1000), "1,000 Robux Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(2000), "2x 1,000 Robux Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(2), "2x 1,000 Robux Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(2000, short=True), "2x 1,000 R$ Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(500), "500 Robux Gift Card [Global]")
        self.assertEqual(config_db.format_giftcard_item_label(1500), "3x 500 Robux Gift Card [Global]")
        self.assertNotIn("$20", config_db.format_giftcard_item_label(2000))
        codes = config_db.parse_giftcard_codes("RBX1-AAAA-BBBB\n\nRBX2-CCCC-DDDD")
        self.assertEqual(codes, ["RBX1-AAAA-BBBB", "RBX2-CCCC-DDDD"])

    async def test_07_soft_stock_reservation_blocks_oversell(self):
        await config_db.set_config("stock_qty_gc", "1")
        future_iso = (config_db.now_mmt() + datetime.timedelta(minutes=20)).isoformat()
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO miniapp_checkouts (
                    checkout_id, tg_user_id, tg_username, tg_full_name, items_json,
                    quoted_total_mmk, paid_to, status, expires_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "CHK-20261220-9001", 8001, "u1", "User 1",
                    json.dumps([{"product_id": "gc-10", "method": "GIFTCARD", "amount": 1, "sale_price": 45000}]),
                    45000, "FRIEND", "AWAITING_PAYMENT", future_iso, config_db.now_mmt_iso(), config_db.now_mmt_iso(),
                ),
            )
            await db.commit()
            cur_cfg = await db.execute("SELECT key, value FROM bot_config")
            cfg = {r[0]: r[1] for r in await cur_cfg.fetchall()}
            avail = await miniapp_api._get_available_stock_map(db, cfg)
        self.assertEqual(avail["GIFTCARD"], 0)

    async def test_08_online_backup_and_prune(self):
        bdir = os.path.join(self._tmpdir.name, "backups")
        os.makedirs(bdir, exist_ok=True)
        path, size = await config_db.create_online_db_backup(backup_dir=bdir)
        self.assertTrue(os.path.exists(path))
        self.assertGreater(size, 0)
        conn = sqlite3.connect(path)
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        conn.close()

        # Create dummy older backups and verify prune keeps keep_count
        for i in range(5):
            fp = os.path.join(bdir, f"ashop_backup_2026-12-0{i}_00-00-00.db")
            with open(fp, "wb") as f:
                f.write(b"x")
            os.utime(fp, (1700000000 + i * 10, 1700000000 + i * 10))
        removed = config_db.prune_old_backups(bdir, keep_count=2)
        self.assertGreaterEqual(len(removed), 3)

    async def test_09_complete_order_full_and_partial_no_unbound_local(self):
        fake_bot = AsyncMock()
        now_iso = config_db.now_mmt_iso()
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, delivered_robux, method, status, sale_price, cost_price, profit, start_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("#ORD-20261220-0901", "fullbuyer", "FullRbx", 100, 0, "PLUS", "PENDING", 5000, 4200, 800, now_iso),
            )
            await db.execute(
                """
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, delivered_robux, method, status, sale_price, cost_price, profit, start_time)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("#ORD-20261220-0902", "partbuyer", "PartRbx", 500, 0, "PLUS", "PENDING", 24000, 20000, 4000, now_iso),
            )
            await db.commit()

        # Full completion directly from PENDING (previously raised UnboundLocalError: new_delivered)
        ok_f, msg_f, _ = await orders_crm.complete_order_by_ref(fake_bot, "#ORD-20261220-0901", triggered_by="BShop Auto")
        self.assertTrue(ok_f, msg_f)
        async with aiosqlite.connect(self._db_path) as db:
            row_f = await (await db.execute("SELECT status, delivered_robux FROM orders WHERE ref_id = ?", ("#ORD-20261220-0901",))).fetchone()
        self.assertEqual(row_f, ("COMPLETED", 100))

        # Partial completion sets PARTIAL + pauses timer, then full completion finishes cleanly
        ok_p, msg_p, _ = await orders_crm.complete_order_by_ref(fake_bot, "#ORD-20261220-0902", triggered_by="Admin", partial_amount=200)
        self.assertTrue(ok_p, msg_p)
        async with aiosqlite.connect(self._db_path) as db:
            row_p = await (await db.execute("SELECT status, delivered_robux, paused_at FROM orders WHERE ref_id = ?", ("#ORD-20261220-0902",))).fetchone()
        self.assertEqual(row_p[0], "PARTIAL")
        self.assertEqual(row_p[1], 200)
        self.assertIsNotNone(row_p[2])

        ok_f2, msg_f2, _ = await orders_crm.complete_order_by_ref(fake_bot, "#ORD-20261220-0902", triggered_by="BShop Auto")
        self.assertTrue(ok_f2, msg_f2)
        async with aiosqlite.connect(self._db_path) as db:
            row_f2 = await (await db.execute("SELECT status, delivered_robux, paused_at FROM orders WHERE ref_id = ?", ("#ORD-20261220-0902",))).fetchone()
        self.assertEqual(row_f2, ("COMPLETED", 500, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
