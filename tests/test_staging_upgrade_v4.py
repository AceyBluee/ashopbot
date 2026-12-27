import asyncio
import datetime
import io
import json
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
from fastapi import HTTPException
from PIL import Image

import config_db
import miniapp_api
import orders_crm


def _make_jpeg_bytes(color=(120, 180, 220)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (600, 900), color=color)
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class StagingUpgradeV4Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_v4.db")
        self.staging_dir = os.path.join(self.tmpdir.name, "receipt_staging")
        self._patches = [
            patch.object(config_db, "DB_PATH", self.db_path),
            patch.object(config_db, "RECEIPT_STAGING_DIR", self.staging_dir),
            patch.object(orders_crm, "DB_PATH", self.db_path),
            patch.object(miniapp_api, "DB_PATH", self.db_path),
            patch("kpay_ocr.DB_PATH", self.db_path),
            patch.object(miniapp_api, "BOT_TOKEN", "123:TEST"),
            patch.object(orders_crm, "BOT_TOKEN", "123:TEST"),
        ]
        for p in self._patches:
            p.start()
        config_db.invalidate_config_cache()
        miniapp_api.rate_limiter._buckets.clear()
        await config_db.init_db()
        await config_db.set_config("toggle_own_stock", "1")
        await config_db.set_config("partner_balance_mmk", "0")
        await config_db.set_config("order_group_id", "-100111")
        await config_db.set_config("toggle_order_group", "1")
        await config_db.set_config("kpay_group_id", "-100222")
        await config_db.set_config("toggle_kpay_group", "1")
        await config_db.set_config("toggle_partner_ledger", "1")
        await config_db.set_config("stock_qty_plus", "1000")
        await config_db.set_config("stock_qty_gp", "500")
        await config_db.set_config("stock_qty_gc", "3")
        await config_db.set_config("toggle_plus_in_stock", "1")
        await config_db.set_config("toggle_gp_in_stock", "1")
        await config_db.set_config("toggle_gc_available", "1")

    async def asyncTearDown(self):
        for p in reversed(self._patches):
            p.stop()
        config_db.invalidate_config_cache()
        self.tmpdir.cleanup()

    def _user(self, uid: int = 1001, username: str = "buyer1", full_name: str = "Buyer One"):
        return {
            "id": uid,
            "first_name": full_name.split()[0],
            "last_name": "",
            "full_name": full_name,
            "username": username,
            "photo_url": "",
            "language_code": "en",
        }

    async def test_staged_receipt_upload_zero_telegram_calls_and_reupload_sha_block(self):
        u = self._user()
        jpeg1 = _make_jpeg_bytes((100, 140, 200))
        jpeg2 = _make_jpeg_bytes((105, 145, 205))
        fake_rblx = {"username": "TestBuyer", "display_name": "TestBuyer", "id": 777, "avatar_url": "https://img/a.png"}

        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            chk = await miniapp_api.create_miniapp_checkout(
                miniapp_api.CreateCheckoutRequest(
                    items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="TestBuyer")]
                ),
                user=u,
            )
        cid = chk["checkout_id"]

        scan1 = {
            "image_sha256": "aaa111" * 10,
            "qr_raw": "000201010212",
            "qr_txn_id": "0100999888777",
            "qr_amount_mmk": chk["quoted_total_mmk"],
            "ocr_txn_id": "0100999888777",
            "ocr_amount_mmk": chk["quoted_total_mmk"],
            "raw_text": "KBZPay Transaction 0100999888777 Amount",
            "resolved_txn_id": "0100999888777",
            "resolved_amount_mmk": chk["quoted_total_mmk"],
            "verify_status": "VERIFIED_BOTH",
            "warnings": [],
            "detected_collector": "FRIEND",
        }
        mock_http = MagicMock()
        mock_http.post = AsyncMock()
        with patch.object(miniapp_api, "_get_http_client", return_value=mock_http), \
             patch.object(miniapp_api, "verify_kpay_receipt_cross_check_async", AsyncMock(return_value=scan1)), \
             patch.object(miniapp_api, "_is_confident_kpay_receipt", return_value=True):
            res_up = await miniapp_api._process_checkout_receipt_bytes(cid, jpeg1, u)

        # ZERO Telegram calls during upload!
        self.assertEqual(mock_http.post.call_count, 0)
        rec_id = res_up["receipts"][0]["id"]
        async with aiosqlite.connect(self.db_path) as db:
            sp = (await (await db.execute("SELECT local_staging_path, tg_file_id FROM miniapp_receipts WHERE id = ?", (rec_id,))).fetchone())
        self.assertTrue(os.path.isfile(sp[0]))
        self.assertEqual(sp[1], "")

        # Trash-delete removes staged file from disk
        await miniapp_api._deactivate_checkout_receipt(cid, rec_id, u["id"])
        self.assertFalse(os.path.exists(sp[0]))

        # Re-upload & submit uploads directly to Orders group & cleans staging file
        resp_photo = MagicMock(status_code=200)
        resp_photo.json.return_value = {"ok": True, "result": {"photo": [{"file_id": "TG_SLIP_1"}]}}
        resp_msg = MagicMock(status_code=200)
        resp_msg.json.return_value = {"ok": True, "result": {"message_id": 555}}
        mock_http.post = AsyncMock(side_effect=[resp_photo, resp_msg])

        with patch.object(miniapp_api, "_get_http_client", return_value=mock_http), \
             patch.object(miniapp_api, "get_order_chat_id", AsyncMock(return_value=-100111)), \
             patch.object(miniapp_api, "verify_kpay_receipt_cross_check_async", AsyncMock(return_value=scan1)), \
             patch.object(miniapp_api, "_is_confident_kpay_receipt", return_value=True):
            await miniapp_api._process_checkout_receipt_bytes(cid, jpeg1, u)
            await miniapp_api.submit_checkout_for_review(cid, u)

        self.assertEqual(mock_http.post.call_count, 2)
        for call in mock_http.post.call_args_list:
            chat_val = str((call.kwargs.get("data") or call.kwargs.get("json") or {}).get("chat_id"))
            self.assertEqual(chat_val, "-100111")  # Orders group, NEVER KPay group!

        # Admin requests reupload -> clears slips, marks reupload_rejected=1, resets summary
        bot = MagicMock()
        bot.send_message = AsyncMock()
        await orders_crm.request_miniapp_reupload(bot, cid, actor_id=99)

        # Reuploading EXACT SAME image SHA-256 must fail 409
        with patch.object(miniapp_api, "verify_kpay_receipt_cross_check_async", AsyncMock(return_value=scan1)), \
             patch.object(miniapp_api, "_is_confident_kpay_receipt", return_value=True):
            with self.assertRaises(HTTPException) as ctx:
                await miniapp_api._process_checkout_receipt_bytes(cid, jpeg1, u)
            self.assertEqual(ctx.exception.status_code, 409)

        # Uploading a NEW sharper screenshot of the SAME txn_id succeeds!
        scan2 = {**scan1, "image_sha256": "bbb222" * 10}
        with patch.object(miniapp_api, "verify_kpay_receipt_cross_check_async", AsyncMock(return_value=scan2)), \
             patch.object(miniapp_api, "_is_confident_kpay_receipt", return_value=True):
            res2 = await miniapp_api._process_checkout_receipt_bytes(cid, jpeg2, u)
        self.assertEqual(len(res2["receipts"]), 1)

    async def test_group_debt_tracking_pure_wallet_skips_debt_and_fulfillment_cards(self):
        # GROUP paid to FRIEND must ALWAYS have settled=0 in normal mode too
        await config_db.set_config("toggle_own_stock", "0")
        await config_db.set_config("toggle_auto_dispatch_gp_friend", "0")
        _, _, settled_gp, _ = await orders_crm.resolve_order_debt_fields("GROUP", 28000, 18000, "FRIEND")
        self.assertEqual(settled_gp, 0)

        await config_db.set_config("toggle_own_stock", "1")
        await config_db.set_config("partner_balance_mmk", "0")

        # Pure wallet GIFTCARD order -> skips debt add, posts Fulfillment Card with Enter PIN(s) button
        u = self._user(2002, "walletbuyer", "Wallet Buyer")
        async with config_db.open_db() as db:
            await config_db.ensure_customer_row(db, 2002, "walletbuyer", "Wallet Buyer")
            await config_db.credit_wallet_mmk(db, 2002, 200000, "TOPUP", ref_id="TOP-T1")
            await db.commit()

        bot = MagicMock()
        bot.send_message = AsyncMock()
        bot.send_photo = AsyncMock()
        bot.send_media_group = AsyncMock()

        with patch.object(miniapp_api, "get_telegram_bot", return_value=bot):
            chk_w = await miniapp_api.create_miniapp_checkout(
                miniapp_api.CreateCheckoutRequest(
                    items=[miniapp_api.CheckoutItemIn(product_id="robux-giftcard", amount=2, roblox_username="")],
                    use_wallet=True,
                ),
                user=u,
            )
        self.assertTrue(chk_w["instant_approved"])
        self.assertEqual(await config_db.get_current_partner_debt(), 0)
        # Stock deducted: 3 -> 1
        self.assertEqual(await config_db.get_config("stock_qty_gc"), "1")
        # Fulfillment card sent with Enter PIN(s) button
        card_calls = [c for c in bot.send_message.call_args_list if "GIFT CARD ORDER" in str(c.kwargs.get("text", ""))]
        self.assertTrue(len(card_calls) >= 1)
        rm = card_calls[0].kwargs.get("reply_markup")
        self.assertIsNotNone(rm)
        btn_texts = [b.text for row in rm.inline_keyboard for b in row]
        self.assertTrue(any("Enter PIN" in t for t in btn_texts))

    async def test_multi_receipt_qrs_forwarded_all(self):
        bot = MagicMock()
        bot.send_media_group = AsyncMock()
        bot.send_photo = AsyncMock()
        bot.send_message = AsyncMock()
        import kpay_ocr
        k1 = kpay_ocr.cache_qr_payload("QR_PAYLOAD_ONE_123456")
        k2 = kpay_ocr.cache_qr_payload("QR_PAYLOAD_TWO_789012")
        await orders_crm.forward_kpay_receipt_to_friend(
            bot, "#ORD-20261222-9999", 50000, "FRIEND",
            photo_ids=["FID1", "FID2"], kpay_txn_id="TXN1,TXN2",
            own_stock=True, method="PLUS", roblox_user="Tester", robux_amount=1000,
            settled=0, qr_cache_keys=[k1, k2], prev_debt_override=100000,
        )
        self.assertEqual(bot.send_media_group.call_count, 1)
        media = bot.send_media_group.call_args.kwargs["media"]
        # 2 receipt photos + 2 clean QR PNGs = 4 items!
        self.assertEqual(len(media), 4)

    async def test_pending_review_cap_and_stock_reservation_expiry_independent(self):
        u = self._user(3003, "capbuyer", "Cap Buyer")
        await config_db.set_config("max_pending_review_checkouts", "2")
        fake_rblx = {"username": "CapAcc", "display_name": "CapAcc", "id": 888, "avatar_url": ""}
        past_iso = (config_db.now_mmt() - datetime.timedelta(hours=2)).isoformat()
        now_iso = config_db.now_mmt_iso()

        async with config_db.open_db() as db:
            # Seed 2 PENDING_REVIEW checkouts with expires_at in the PAST
            for i in (1, 2):
                await db.execute(
                    """
                    INSERT INTO miniapp_checkouts (
                        checkout_id, tg_user_id, status, quoted_total_mmk, paid_to,
                        items_json, created_at, expires_at, updated_at
                    ) VALUES (?, ?, 'PENDING_REVIEW', 6000, 'FRIEND', ?, ?, ?, ?)
                    """,
                    (
                        f"CHK-20261222-000{i}", 3003,
                        json.dumps([{"method": "GIFTCARD", "amount": 1}]),
                        now_iso, past_iso, now_iso,
                    ),
                )
            await db.commit()
            cfg = dict(await (await db.execute("SELECT key, value FROM bot_config")).fetchall())
            avail = await miniapp_api._get_available_stock_map(db, cfg)
        # Base gc=3, 2 PENDING_REVIEW (even past expires_at!) -> 1 available
        self.assertEqual(avail["GIFTCARD"], 1)

        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            with self.assertRaises(HTTPException) as ctx:
                await miniapp_api.create_miniapp_checkout(
                    miniapp_api.CreateCheckoutRequest(
                        items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="CapAcc")]
                    ),
                    user=u,
                )
        self.assertEqual(ctx.exception.status_code, 409)

    async def test_chat_anonymity_antispam_and_unified_inbox(self):
        buyer = self._user(4004, "chatbuyer", "Chat Buyer")
        admin = self._user(999999, "owner", "Secret Admin Name")
        now_iso = config_db.now_mmt_iso()
        async with config_db.open_db() as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, customer_chat_id)
                VALUES ('#ORD-20261222-4004', 'chatbuyer', 'ChatUser', 100, 6000, 4500, ?, 'PENDING', 'PLUS', 4004)
                """,
                (now_iso,),
            )
            await db.commit()

        with patch.object(miniapp_api, "is_admin", side_effect=lambda uid, cid=None: uid == 999999), \
             patch.object(miniapp_api, "BOT_TOKEN", ""):
            m_adm = await miniapp_api.post_support_message(
                "#ORD-20261222-4004",
                miniapp_api.SupportMessageRequest(text="We are checking!", as_admin=True),
                user=admin,
            )
            self.assertEqual(m_adm["sender_name"], "AShop [ ADMIN ]")

            await miniapp_api.post_support_message(
                "#ORD-20261222-4004",
                miniapp_api.SupportMessageRequest(text="Hello!"),
                user=buyer,
            )
            # Immediate second send hits 3s cooldown -> 429
            with self.assertRaises(HTTPException) as ctx:
                await miniapp_api.post_support_message(
                    "#ORD-20261222-4004",
                    miniapp_api.SupportMessageRequest(text="Hello again!"),
                    user=buyer,
                )
            self.assertEqual(ctx.exception.status_code, 429)

        # Unified inbox: ADMIN_REPLY is NOT duplicated into notifications list
        await config_db.add_user_notification(
            4004, "ORDER_COMPLETED", "#ORD-20261222-4004",
            "Order Done", "ပြီးပါပြီ", "Delivered", "ပို့ပြီး", "order", "#ORD-20261222-4004"
        )
        inbox = await miniapp_api.get_unified_inbox(user=buyer)
        self.assertEqual(len(inbox["notifications"]), 1)
        self.assertEqual(inbox["unread_notifications_count"], 1)
        await miniapp_api.mark_all_notifications_read(user=buyer)
        inbox2 = await miniapp_api.get_unified_inbox(user=buyer)
        self.assertEqual(inbox2["unread_notifications_count"], 0)

    async def test_review_cashback_off_by_default_and_one_time_when_on(self):
        u = self._user(5005, "revbuyer", "Rev Buyer")
        now_iso = config_db.now_mmt_iso()
        async with config_db.open_db() as db:
            for ref in ("#ORD-20261222-5001", "#ORD-20261222-5002"):
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, end_time, status, method, customer_chat_id)
                    VALUES (?, 'revbuyer', 'RevUser', 100, 6000, 4500, ?, ?, 'COMPLETED', 'PLUS', 5005)
                    """,
                    (ref, now_iso, now_iso),
                )
            await db.commit()

        with patch.object(miniapp_api, "BOT_TOKEN", ""):
            # Default OFF -> 0 awarded
            r0 = await miniapp_api.submit_order_review(
                "#ORD-20261222-5001", miniapp_api.ReviewSubmitRequest(stars=5, review_text="Great!"), user=u
            )
            self.assertEqual(r0["coins_awarded"], 0)

            # Turn ON -> second order gets one-time cashback
            await config_db.set_config("toggle_review_cashback", "1")
            await config_db.set_config("review_reward_coins", "400")
            r1 = await miniapp_api.submit_order_review(
                "#ORD-20261222-5002", miniapp_api.ReviewSubmitRequest(stars=5, review_text="Fast!"), user=u
            )
            self.assertEqual(r1["coins_awarded"], 400)

            # Third order -> already claimed, gets 0
            async with config_db.open_db() as db:
                await db.execute(
                    """
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, end_time, status, method, customer_chat_id)
                    VALUES ('#ORD-20261222-5003', 'revbuyer', 'RevUser', 100, 6000, 4500, ?, ?, 'COMPLETED', 'PLUS', 5005)
                    """,
                    (now_iso, now_iso),
                )
                await db.commit()
            r2 = await miniapp_api.submit_order_review(
                "#ORD-20261222-5003", miniapp_api.ReviewSubmitRequest(stars=5, review_text="Again!"), user=u
            )
            self.assertEqual(r2["coins_awarded"], 0)

    async def test_creator_codes_validate_fuzzy_and_checkout_persist(self):
        u = self._user(6006, "ccbuyer", "CC Buyer")
        async with config_db.open_db() as db:
            await db.execute(
                "INSERT INTO creator_codes (code, creator_name, tg_handle, is_active, created_at) VALUES ('ACEYGAMING', 'Acey Gaming', '@aceyredd', 1, ?)",
                (config_db.now_mmt_iso(),),
            )
            await db.commit()

        v_ok = await miniapp_api.validate_creator_code_endpoint("aceygaming", user=u)
        self.assertTrue(v_ok["valid"])
        self.assertEqual(v_ok["code"], "ACEYGAMING")

        v_typo = await miniapp_api.validate_creator_code_endpoint("ACEYGAMIN", user=u)
        self.assertFalse(v_typo["valid"])
        self.assertEqual(v_typo["suggestion"]["code"], "ACEYGAMING")

        fake_rblx = {"username": "CCAcc", "display_name": "CCAcc", "id": 666, "avatar_url": ""}
        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=fake_rblx)):
            chk = await miniapp_api.create_miniapp_checkout(
                miniapp_api.CreateCheckoutRequest(
                    items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="CCAcc")],
                    creator_code="aceygaming",
                ),
                user=u,
            )
            with self.assertRaises(HTTPException) as ctx:
                await miniapp_api.create_miniapp_checkout(
                    miniapp_api.CreateCheckoutRequest(
                        items=[miniapp_api.CheckoutItemIn(product_id="robux-plus", amount=100, roblox_username="CCAcc")],
                        creator_code="BADCODE999",
                    ),
                    user=u,
                )
            self.assertEqual(ctx.exception.status_code, 400)

        async with config_db.open_db() as db:
            row = await (await db.execute("SELECT creator_code FROM miniapp_checkouts WHERE checkout_id = ?", (chk["checkout_id"],))).fetchone()
        self.assertEqual(row[0], "ACEYGAMING")

    async def test_referral_code_generation_redeem_guards_and_delete_restock(self):
        u1 = self._user(7001, "refone", "Ref One")
        u2 = self._user(7002, "reftwo", "Ref Two")
        async with config_db.open_db() as db:
            await config_db.ensure_customer_row(db, 7001, "refone", "Ref One")
            await config_db.ensure_customer_row(db, 7002, "reftwo", "Ref Two")
            c1 = await config_db.ensure_customer_referral_code(db, 7001)
            await db.commit()
        self.assertEqual(len(c1), 6)

        # Self-referral blocked
        with self.assertRaises(HTTPException) as ctx_s:
            await miniapp_api.redeem_referral_code(miniapp_api.RedeemReferralRequest(code=c1), user=u1)
        self.assertEqual(ctx_s.exception.status_code, 400)

        # Valid redeem (reward toggle is OFF by default)
        res = await miniapp_api.redeem_referral_code(miniapp_api.RedeemReferralRequest(code=c1.lower()), user=u2)
        self.assertTrue(res["ok"])
        self.assertFalse(res["reward_enabled"])
        self.assertEqual(res["reward_mmk"], 0)

        # Duplicate redeem blocked
        with self.assertRaises(HTTPException) as ctx_d:
            await miniapp_api.redeem_referral_code(miniapp_api.RedeemReferralRequest(code=c1), user=u2)
        self.assertEqual(ctx_d.exception.status_code, 409)

        # Delete PENDING order auto-restocks
        await config_db.set_config("stock_qty_gc", "1")
        async with config_db.open_db() as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, own_stock)
                VALUES ('#ORD-20261222-7777', 'b', 'GIFT_CARD', 2000, 116000, 100000, ?, 'PENDING', 'GIFTCARD', 'ME', 1)
                """,
                (config_db.now_mmt_iso(),),
            )
            await db.commit()
        ok_del, _ = await orders_crm.delete_order_by_ref("#ORD-20261222-7777")
        self.assertTrue(ok_del)
        self.assertEqual(await config_db.get_config("stock_qty_gc"), "3")

    async def test_legacy_and_archived_orders_block_review_chat_and_dm(self):
        import datetime

        buyer = self._user(8008, "oldbuyer", "Old Buyer")
        admin = self._user(999999, "owner", "Admin Owner")
        now_dt = config_db.now_mmt()
        now_iso = now_dt.isoformat()
        t_1h = (now_dt - datetime.timedelta(hours=1)).isoformat()
        t_2d = (now_dt - datetime.timedelta(days=2)).isoformat()
        t_20d = (now_dt - datetime.timedelta(days=20)).isoformat()
        t_30d = (now_dt - datetime.timedelta(days=30)).isoformat()
        cutoff_iso = (now_dt - datetime.timedelta(hours=2)).isoformat()
        await config_db.set_config("miniapp_legacy_cutoff_iso", cutoff_iso)

        async with config_db.open_db() as db:
            rows = [
                # Manual #SAL- completed today -> still archived
                ("#SAL-20261106-1379", "oldbuyer", "SalRbx", 400, 20800, 18000, now_iso, now_iso, "COMPLETED", "PLUS", 8008, ""),
                # Pre-cutoff completed #ORD- -> archived (naive timestamp too!)
                ("#ORD-20261101-1001", "oldbuyer", "PreRbx", 300, 16000, 13000, "2026-11-01T12:00:00", "2026-11-01T12:10:00", "COMPLETED", "PLUS", 8008, ""),
                # Aged post-launch Mini App completed (20d ago) -> archived
                ("#ORD-20261201-2002", "oldbuyer", "AgedRbx", 500, 28000, 23000, t_20d, t_20d, "COMPLETED", "PLUS", 8008, "CHK-TEST"),
                # Fresh post-launch completed (1h ago) -> active for review/chat/DM
                ("#ORD-20261227-3003", "oldbuyer", "NewRbx", 500, 28000, 23000, t_1h, t_1h, "COMPLETED", "PLUS", 8008, "CHK-NEW"),
                # Recent pre-cutoff active PARTIAL (2d ago) -> chat allowed, review closed
                ("#ORD-20261225-4004", "oldbuyer", "PartRbx", 500, 28000, 23000, t_2d, "", "PARTIAL", "PLUS", 8008, ""),
                # Ancient pre-cutoff ON_HOLD (30d ago) -> archived
                ("#ORD-20261127-5005", "oldbuyer", "HoldRbx", 500, 28000, 23000, t_30d, "", "ON_HOLD", "PLUS", 8008, ""),
            ]
            for r in rows:
                await db.execute(
                    """
                    INSERT INTO orders (
                        ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                        start_time, end_time, status, method, customer_chat_id, checkout_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    r,
                )
            await db.commit()

        with patch.object(miniapp_api, "_lookup_roblox_user_live", AsyncMock(return_value=None)), \
             patch.object(miniapp_api, "is_admin", side_effect=lambda uid, cid=None: uid == 999999), \
             patch.object(miniapp_api, "BOT_TOKEN", ""):
            listing = await miniapp_api.list_miniapp_orders(status_filter="all", user=buyer)
            by_id = {it["id"]: it for it in listing["items"]}

            for arch_id in ("#SAL-20261106-1379", "#ORD-20261101-1001", "#ORD-20261201-2002", "#ORD-20261127-5005"):
                self.assertTrue(by_id[arch_id]["is_archived"], arch_id)
                self.assertFalse(by_id[arch_id]["can_review"], arch_id)
                self.assertFalse(by_id[arch_id]["can_chat"], arch_id)
                self.assertFalse(by_id[arch_id]["can_send_dm_receipt"], arch_id)
                det = await miniapp_api.get_miniapp_order_detail(arch_id, user=buyer)
                self.assertTrue(det["is_archived"], arch_id)
                self.assertFalse(det["can_review"], arch_id)
                self.assertFalse(det["can_chat"], arch_id)
                self.assertFalse(det["can_send_dm_receipt"], arch_id)

            # Recent pre-cutoff active PARTIAL: chat open, review/DM closed
            self.assertFalse(by_id["#ORD-20261225-4004"]["is_archived"])
            self.assertTrue(by_id["#ORD-20261225-4004"]["can_chat"])
            self.assertFalse(by_id["#ORD-20261225-4004"]["can_review"])
            self.assertFalse(by_id["#ORD-20261225-4004"]["can_send_dm_receipt"])

            # Fresh post-launch completed order: all allowed
            self.assertFalse(by_id["#ORD-20261227-3003"]["is_archived"])
            self.assertTrue(by_id["#ORD-20261227-3003"]["can_review"])
            self.assertTrue(by_id["#ORD-20261227-3003"]["can_chat"])
            self.assertTrue(by_id["#ORD-20261227-3003"]["can_send_dm_receipt"])

            # Server-side 403 enforcement for archived orders
            for blocked_id in ("#SAL-20261106-1379", "#ORD-20261101-1001", "#ORD-20261201-2002"):
                with self.assertRaises(HTTPException) as ctx_rev:
                    await miniapp_api.submit_order_review(
                        blocked_id, miniapp_api.ReviewSubmitRequest(stars=5, review_text="hi"), user=buyer
                    )
                self.assertEqual(ctx_rev.exception.status_code, 403, blocked_id)

                with self.assertRaises(HTTPException) as ctx_chat:
                    await miniapp_api.post_support_message(
                        blocked_id, miniapp_api.SupportMessageRequest(text="help"), user=buyer
                    )
                self.assertEqual(ctx_chat.exception.status_code, 403, blocked_id)

                with self.assertRaises(HTTPException) as ctx_dm:
                    await miniapp_api.send_order_receipt_to_dm(blocked_id, user=buyer)
                self.assertEqual(ctx_dm.exception.status_code, 403, blocked_id)

            # Admin can still reply on archived orders
            adm_msg = await miniapp_api.post_support_message(
                "#ORD-20261101-1001",
                miniapp_api.SupportMessageRequest(text="Admin follow-up note", as_admin=True),
                user=admin,
            )
            self.assertEqual(adm_msg["sender_role"], "admin")

            # Buyer can still review fresh post-launch order
            ok_rev = await miniapp_api.submit_order_review(
                "#ORD-20261227-3003",
                miniapp_api.ReviewSubmitRequest(stars=5, review_text="Awesome!"),
                user=buyer,
            )
            self.assertTrue(ok_rev["ok"])


if __name__ == "__main__":
    unittest.main()
