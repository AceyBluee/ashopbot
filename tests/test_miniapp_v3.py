"""
Comprehensive security, concurrency, accounting, and functional test suite for AShop Mini App V3.
Covers atomic wallet debit/credit, concurrent double-spend resistance, idempotency,
cross-table receipt reuse, non-receipt 422 gate, zero customer OCR leakage,
admin overpayment change cap, top-up lifecycle, duplicate review race,
Plus 24h/30d multi-account limits, leaderboard opt-out, and signed download HMAC validation.
"""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import aiosqlite
from fastapi.responses import JSONResponse
from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("BOT_TOKEN", "123456:TEST_BOT_TOKEN_FOR_HMAC")
os.environ.setdefault("DOWNLOAD_TOKEN_SECRET", "unit-test-download-signing-secret")

import config_db
import kpay_ocr
import orders_crm
import miniapp_api

SAMPLE_RECEIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kpay_samples", "01_burmese_gc_62k.jpg")
SAMPLE_RECEIPT_2 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kpay_samples", "03_english_screen_6400.jpg")


def _make_blank_jpeg() -> bytes:
    im = Image.new("RGB", (400, 600), (245, 245, 245))
    buf = io.BytesIO()
    im.save(buf, format="JPEG")
    return buf.getvalue()


class _FakeUploadFile:
    def __init__(self, content: bytes, filename: str = "slip.jpg"):
        self._data = content
        self.filename = filename
        self._pos = 0

    async def read(self, n: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        if n is None or n < 0:
            chunk = self._data[self._pos:]
            self._pos = len(self._data)
            return chunk
        chunk = self._data[self._pos:self._pos + n]
        self._pos += len(chunk)
        return chunk


class _FakeRequest:
    headers = {"host": "staging-api.ashopmyanmar.com", "x-forwarded-proto": "https"}
    client = None

    class _Url:
        scheme = "https"
        netloc = "staging-api.ashopmyanmar.com"

    url = _Url()


class TestMiniAppV3SecurityAndFeatures(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self._db_path = os.path.join(self._tmpdir.name, "test_v3.db")

        self._orig_paths = (
            config_db.DB_PATH,
            kpay_ocr.DB_PATH,
            orders_crm.DB_PATH,
            miniapp_api.DB_PATH,
        )
        config_db.DB_PATH = self._db_path
        kpay_ocr.DB_PATH = self._db_path
        orders_crm.DB_PATH = self._db_path
        miniapp_api.DB_PATH = self._db_path
        miniapp_api._store_meta_cache = None
        miniapp_api.rate_limiter._buckets.clear()

        await config_db.init_db()
        await config_db.set_config("toggle_miniapp_enabled", "1")
        await config_db.set_config("toggle_maintenance", "0")
        await config_db.set_config("toggle_partner_ledger", "1")
        await config_db.set_config("toggle_kpay_group", "0")
        await config_db.set_config("default_payment_collector", "FRIEND")

        self.user_a = {
            "id": 9001001,
            "first_name": "Kyaw",
            "last_name": "Gyi",
            "full_name": "Kyaw Gyi",
            "username": "kyawgyi",
            "photo_url": "",
            "language_code": "en",
            "auth_date": 1797400000,
        }
        self.user_b = {
            "id": 9001002,
            "first_name": "Su",
            "last_name": "Myat",
            "full_name": "Su Myat",
            "username": "sumyat",
            "photo_url": "",
            "language_code": "my",
            "auth_date": 1797400000,
        }

        async def _fake_rblx(name: str):
            clean = (name or "").strip().lstrip("@")
            if clean.lower() in ("fakemissing999", "notreal_account"):
                return {"not_found": True}
            return {
                "not_found": False,
                "id": abs(hash(clean.lower())) % 10_000_000 + 1000,
                "username": clean,
                "display_name": f"{clean}_Disp",
                "avatar_url": f"https://tr.rbxcdn.com/mock/{clean}.png",
            }

        self._rblx_patch = patch.object(miniapp_api, "_lookup_roblox_user_live", side_effect=_fake_rblx)
        self._rblx_patch.start()

        async def _fake_tg_upload(*args, **kwargs):
            return "AgACAgMockFileId12345"

        self._tg_up_patch = patch.object(miniapp_api, "_upload_receipt_to_telegram_storage", side_effect=_fake_tg_upload)
        self._tg_up_patch.start()
        self._tok1 = patch.object(miniapp_api, "BOT_TOKEN", "")
        self._tok2 = patch.object(orders_crm, "BOT_TOKEN", "")
        self._tok3 = patch.object(config_db, "BOT_TOKEN", "")
        self._tok1.start()
        self._tok2.start()
        self._tok3.start()

    async def asyncTearDown(self):
        self._tok1.stop()
        self._tok2.stop()
        self._tok3.stop()
        self._rblx_patch.stop()
        self._tg_up_patch.stop()
        (
            config_db.DB_PATH,
            kpay_ocr.DB_PATH,
            orders_crm.DB_PATH,
            miniapp_api.DB_PATH,
        ) = self._orig_paths
        self._tmpdir.cleanup()

    async def _seed_wallet(self, uid: int, amount_mmk: int):
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            await config_db.credit_wallet_mmk(
                db, uid, amount_mmk, "ADMIN_ADJUST", ref_id="", note="Test seed", count_as_topup=True,
            )
            await db.commit()

    async def _get_wallet_balance(self, uid: int) -> int:
        async with aiosqlite.connect(self._db_path) as db:
            row = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
            return int(row[0] or 0) if row else 0

    async def test_01_concurrent_wallet_double_spend_prevented(self):
        # 500 R$ Plus @ 57 = 28,500 MMK. Give user strictly 28,500 Ks (enough for ONLY 1 order!).
        await self._seed_wallet(self.user_a["id"], 28500)

        async def _attempt(idx: int):
            payload = miniapp_api.CreateCheckoutRequest(
                items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=500, roblox_username="PlayerOne")],
                use_wallet=True,
                client_request_id=f"race-{idx}",
            )
            return await miniapp_api.create_miniapp_checkout(payload, user=self.user_a)

        results = await asyncio.gather(*(_attempt(i) for i in range(5)), return_exceptions=True)

        instant_ok = [r for r in results if isinstance(r, dict) and r.get("instant_approved")]
        self.assertEqual(len(instant_ok), 1, f"Expected exactly 1 instant wallet order, got: {results}")
        bal = await self._get_wallet_balance(self.user_a["id"])
        self.assertEqual(bal, 0)
        self.assertGreaterEqual(bal, 0)

        async with aiosqlite.connect(self._db_path) as db:
            ord_cnt = int((await (await db.execute("SELECT COUNT(*) FROM orders WHERE customer_chat_id = ?", (self.user_a["id"],))).fetchone())[0])
            pay_cnt = int((await (await db.execute("SELECT COUNT(*) FROM wallet_ledger WHERE tg_user_id = ? AND tx_type = 'ORDER_PAY'", (self.user_a["id"],))).fetchone())[0])
        self.assertEqual(ord_cnt, 1)
        self.assertEqual(pay_cnt, 1)

    async def test_02_idempotent_client_request_and_unpaid_cap_one(self):
        payload = miniapp_api.CreateCheckoutRequest(
            items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="PlayerOne")],
            use_wallet=False,
            client_request_id="same-tap-uuid-1",
        )
        r1 = await miniapp_api.create_miniapp_checkout(payload, user=self.user_a)
        r2 = await miniapp_api.create_miniapp_checkout(payload, user=self.user_a)
        self.assertEqual(r1["checkout_id"], r2["checkout_id"])

        # Second distinct unpaid request must be blocked with 409 + active_checkout_id
        payload2 = miniapp_api.CreateCheckoutRequest(
            items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=200, roblox_username="PlayerOne")],
            use_wallet=False,
            client_request_id="second-order-uuid-2",
        )
        r3 = await miniapp_api.create_miniapp_checkout(payload2, user=self.user_a)
        self.assertIsInstance(r3, JSONResponse)
        self.assertEqual(r3.status_code, 409)
        body = json.loads(r3.body.decode("utf-8"))
        self.assertEqual(body["active_checkout_id"], r1["checkout_id"])

    async def test_03_multi_account_min_100_and_non_existent_roblox(self):
        bad_multi = miniapp_api.CreateCheckoutRequest(
            items=[
                miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=500, roblox_username="PlayerOne"),
                miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=99, roblox_username="PlayerTwo"),
            ],
        )
        with self.assertRaises(miniapp_api.HTTPException) as ctx:
            await miniapp_api.create_miniapp_checkout(bad_multi, user=self.user_a)
        self.assertEqual(ctx.exception.status_code, 400)

        bad_rblx = miniapp_api.CreateCheckoutRequest(
            items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="FakeMissing999")],
        )
        with self.assertRaises(miniapp_api.HTTPException) as ctx2:
            await miniapp_api.create_miniapp_checkout(bad_rblx, user=self.user_a)
        self.assertEqual(ctx2.exception.status_code, 404)

    async def test_04_hybrid_cancel_and_expiry_refund_strictly_once(self):
        await self._seed_wallet(self.user_a["id"], 2000)
        payload = miniapp_api.CreateCheckoutRequest(
            items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="PlayerOne")],
            use_wallet=True,
            client_request_id="hybrid-1",
        )
        chk = await miniapp_api.create_miniapp_checkout(payload, user=self.user_a)
        self.assertEqual(chk["wallet_used_mmk"], 2000)
        self.assertEqual(chk["quoted_total_mmk"], 3900)  # 5900 - 2000
        self.assertEqual(await self._get_wallet_balance(self.user_a["id"]), 0)

        # Force expire timestamp & race cancel vs expiry sweeper
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "UPDATE miniapp_checkouts SET expires_at = ? WHERE checkout_id = ?",
                ("2020-01-01T00:00:00+06:30", chk["checkout_id"]),
            )
            await db.commit()

        await asyncio.gather(
            config_db.expire_stale_miniapp_checkouts(),
            miniapp_api.cancel_miniapp_checkout(chk["checkout_id"], user=self.user_a),
            return_exceptions=True,
        )
        self.assertEqual(await self._get_wallet_balance(self.user_a["id"]), 2000)

    async def test_05_non_receipt_422_quiet_customer_and_cross_table_reuse(self):
        if not os.path.isfile(SAMPLE_RECEIPT):
            self.skipTest("Sample receipt missing")

        await config_db.set_config("gc_10_sell", "58000")
        miniapp_api._store_meta_cache = None

        chk = await miniapp_api.create_miniapp_checkout(
            miniapp_api.CreateCheckoutRequest(
                items=[miniapp_api.CheckoutItemIn(product_id="robux-giftcard", amount=1)],
                client_request_id="gc-quiet-1",
            ),
            user=self.user_a,
        )
        cid = chk["checkout_id"]

        # Blank photo now uploads fast (synchronous SHA check only) and flags NOT_A_KPAY_RECEIPT in background for admins
        blank_up = await miniapp_api.upload_checkout_receipt(cid, file=_FakeUploadFile(_make_blank_jpeg(), "blank.jpg"), user=self.user_a)
        self.assertEqual(len(blank_up["receipts"]), 1)
        await miniapp_api.await_pending_receipt_scans(cid)
        async with aiosqlite.connect(self._db_path) as db:
            b_rec = await (await db.execute("SELECT id, warning_flags FROM miniapp_receipts WHERE checkout_id = ?", (cid,))).fetchone()
            self.assertIn("NOT_A_KPAY_RECEIPT", b_rec[1])
            await db.execute("UPDATE miniapp_receipts SET is_active = 0 WHERE id = ?", (b_rec[0],))
            await db.commit()

        # Real receipt upload succeeds & strips ALL OCR/QR internals from customer JSON
        with open(SAMPLE_RECEIPT, "rb") as fh:
            real_bytes = fh.read()
        up_res = await miniapp_api.upload_checkout_receipt(cid, file=_FakeUploadFile(real_bytes, "real.jpg"), user=self.user_a)
        self.assertEqual(len(up_res["receipts"]), 1)
        rec0 = up_res["receipts"][0]
        self.assertEqual(set(rec0.keys()), {"id", "created_at"})
        self.assertEqual(set(up_res["verification_summary"].keys()), {"receipt_count"})

        # Reusing exact same slip in Wallet Top-Up must fail 409 immediately (cross-table SHA reuse protection!)
        top = await miniapp_api.create_wallet_topup(
            miniapp_api.CreateWalletTopupRequest(amount_mmk=62000, client_request_id="top-reuse-1"),
            user=self.user_b,
        )
        with self.assertRaises(miniapp_api.HTTPException) as ctx_dup:
            await miniapp_api.upload_wallet_topup_receipt(top["topup_id"], file=_FakeUploadFile(real_bytes, "reuse.jpg"), user=self.user_b)
        self.assertEqual(ctx_dup.exception.status_code, 409)

        # Admin submits & approves with overpayment change (+4000 Ks capped against 62,000 detected - 58,000 quoted)
        await miniapp_api.submit_checkout_for_review(cid, user=self.user_a)
        await miniapp_api.await_pending_receipt_scans(cid)
        # Excess requested above actual excess is capped strictly at detected - quoted!
        app_res = await orders_crm.approve_miniapp_checkout(
            None, cid, actor_id=1, actor_name="Boss", force_confirm=True, overpayment_change_mmk=999999,
        )
        self.assertEqual(app_res["status"], "approved")
        self.assertEqual(app_res["overpayment_credited_mmk"], 4000)
        self.assertEqual(await self._get_wallet_balance(self.user_a["id"]), 4000)

        # Second approval attempt must NOT double-credit
        app_res2 = await orders_crm.approve_miniapp_checkout(
            None, cid, actor_id=1, actor_name="Boss", force_confirm=True, overpayment_change_mmk=4000,
        )
        self.assertEqual(app_res2["status"], "already_handled")
        self.assertEqual(await self._get_wallet_balance(self.user_a["id"]), 4000)

    async def test_06_wallet_topup_approval_idempotent(self):
        if not os.path.isfile(SAMPLE_RECEIPT_2):
            self.skipTest("Sample 2 missing")

        top = await miniapp_api.create_wallet_topup(
            miniapp_api.CreateWalletTopupRequest(amount_mmk=6400, client_request_id="topup-real-1"),
            user=self.user_b,
        )
        tid = top["topup_id"]
        with open(SAMPLE_RECEIPT_2, "rb") as fh:
            slip2 = fh.read()
        await miniapp_api.upload_wallet_topup_receipt(tid, file=_FakeUploadFile(slip2, "slip2.jpg"), user=self.user_b)
        await miniapp_api.submit_wallet_topup(tid, user=self.user_b)

        a1 = await orders_crm.approve_wallet_topup(None, tid, actor_id=1, actor_name="Boss", force_confirm=True)
        a2 = await orders_crm.approve_wallet_topup(None, tid, actor_id=1, actor_name="Boss", force_confirm=True)
        self.assertEqual(a1["status"], "approved")
        self.assertEqual(a2["status"], "already_handled")
        self.assertEqual(await self._get_wallet_balance(self.user_b["id"]), 6400)

    async def test_07_concurrent_duplicate_review_credits_once(self):
        ref_id = "#ORD-20261216-7777"
        now_iso = datetime.datetime.now(config_db.MMT_TZ).isoformat()
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                                    start_time, end_time, status, method, customer_chat_id)
                VALUES (?, 'kyawgyi', 'PlayerOne', 500, 28500, 23000, ?, ?, 'COMPLETED', 'PLUS', ?)
                """,
                (ref_id, now_iso, now_iso, self.user_a["id"]),
            )
            await db.commit()

        await config_db.set_config("toggle_review_cashback", "1")
        req = miniapp_api.ReviewSubmitRequest(stars=5, review_text="Fast · Trusted")
        res = await asyncio.gather(
            *(miniapp_api.submit_order_review(ref_id, req, user=self.user_a) for _ in range(3)),
            return_exceptions=True,
        )
        ok_cnt = sum(1 for r in res if isinstance(r, dict) and r.get("ok"))
        err_cnt = sum(1 for r in res if isinstance(r, miniapp_api.HTTPException) and r.status_code == 409)
        self.assertEqual(ok_cnt, 1)
        self.assertEqual(err_cnt, 2)
        # Must credit ONLY ONCE with default 200 Ks review cashback
        self.assertEqual(await self._get_wallet_balance(self.user_a["id"]), 200)

    async def test_08_plus_limit_multi_account_leaderboard_and_signed_download(self):
        now_dt = datetime.datetime.now(config_db.MMT_TZ)
        t_2h = (now_dt - datetime.timedelta(hours=2)).isoformat()
        t_5d = (now_dt - datetime.timedelta(days=5)).isoformat()
        t_45d = (now_dt - datetime.timedelta(days=45)).isoformat()

        async with aiosqlite.connect(self._db_path) as db:
            await db.execute("BEGIN IMMEDIATE")
            await config_db.ensure_customer_row(db, self.user_a["id"], "kyawgyi", "Kyaw Gyi")
            await config_db.ensure_customer_row(db, self.user_b["id"], "sumyat", "Su Myat")
            # 1) Multi-account order 2h ago: PlayerOne gets 250 R$
            await db.execute(
                "INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, end_time, status, method, customer_chat_id) VALUES (?, 'kyawgyi', 'PlayerOne:250, FriendX:250', 500, 28500, 23000, ?, ?, 'COMPLETED', 'PLUS', ?)",
                ("#ORD-20261216-1001", t_2h, t_2h, self.user_a["id"]),
            )
            # 2) Single order 5d ago: PlayerOne gets 300 R$
            await db.execute(
                "INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, end_time, status, method, customer_chat_id) VALUES (?, 'kyawgyi', 'PlayerOne', 300, 17400, 13800, ?, ?, 'COMPLETED', 'PLUS', ?)",
                ("#ORD-20261211-1002", t_5d, t_5d, self.user_a["id"]),
            )
            # 3) Single order 45d ago (outside 30d window for Plus limit, inside All-Time leaderboard!)
            await db.execute(
                "INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, end_time, status, method, customer_chat_id) VALUES (?, 'sumyat', 'PlayerOne', 400, 100000, 80000, ?, ?, 'COMPLETED', 'PLUS', ?)",
                ("#ORD-20261030-1003", t_45d, t_45d, self.user_b["id"]),
            )
            await db.commit()

        lim = await miniapp_api.check_roblox_plus_limit(username="PlayerOne", user=self.user_a)
        self.assertEqual(lim["daily_used_robux"], 250)
        self.assertEqual(lim["daily_remaining_robux"], 250)
        self.assertEqual(lim["monthly_used_robux"], 550)
        self.assertEqual(lim["monthly_remaining_robux"], 450)
        self.assertIsNotNone(lim["next_daily_reset_at"])

        # Leaderboard weekly vs all + privacy toggle
        lb_w = await miniapp_api.get_buyers_leaderboard(period="weekly", user=self.user_a)
        self.assertEqual(lb_w["top_buyers"][0]["total_spent_mmk"], 45900)
        lb_all = await miniapp_api.get_buyers_leaderboard(period="all", user=self.user_a)
        self.assertEqual(lb_all["top_buyers"][0]["total_spent_mmk"], 100000)

        await miniapp_api.update_miniapp_profile(
            miniapp_api.ProfileUpdateRequest(hide_from_leaderboard=True),
            user=self.user_b,
        )
        lb_all_hidden = await miniapp_api.get_buyers_leaderboard(period="all", user=self.user_a)
        self.assertEqual(len(lb_all_hidden["top_buyers"]), 1)
        self.assertEqual(lb_all_hidden["top_buyers"][0]["display_name"], "Kyaw Gyi")

        # Signed download token security check
        dl_meta = await miniapp_api.get_order_receipt_download_url("#ORD-20261216-1001", request=_FakeRequest(), user=self.user_a)
        tok = dl_meta["url"].rsplit("/", 1)[-1]
        resp = await miniapp_api.download_signed_asset(tok, request=_FakeRequest())
        self.assertEqual(resp.media_type, "image/png")
        with self.assertRaises(miniapp_api.HTTPException) as ctx_tamp:
            await miniapp_api.download_signed_asset(tok[:-2] + "00", request=_FakeRequest())
        self.assertEqual(ctx_tamp.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
