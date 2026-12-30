import asyncio
import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import config_db
import miniapp_api
import miniapp_auth
import orders_crm
import receipt_gen


def _make_jpeg(color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (600, 900), color).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class TestWave3Upgrades(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="ashop_wave3_")
        self.db_path = os.path.join(self.tmpdir, "test.db")
        self._orig_db = config_db.DB_PATH
        self._orig_ma_db = miniapp_api.DB_PATH
        self._orig_oc_db = orders_crm.DB_PATH
        self._orig_admin_ids = set(config_db.ADMIN_USER_IDS)

        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        orders_crm.DB_PATH = self.db_path
        config_db.ADMIN_USER_IDS.add(99999)

        await config_db.init_db()
        async with aiosqlite.connect(self.db_path) as db:
            for k, v in (
                ("app_orders_group_id", "-5383235255"),
                ("order_group_id", "-5155962845"),
                ("toggle_order_group", "1"),
                ("toggle_review_cashback", "1"),
                ("review_reward_coins", "200"),
                ("bshop_sync_plus_stock", "1"),
                ("toggle_plus_in_stock", "1"),
                ("toggle_gc_available", "1"),
                ("tier1_rate", "64"),
                ("tier2_rate", "64"),
                ("tier3_rate", "64"),
            ):
                await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES (?, ?)", (k, v))
            await db.commit()
        miniapp_api._store_meta_cache = None

    async def asyncTearDown(self):
        config_db.DB_PATH = self._orig_db
        miniapp_api.DB_PATH = self._orig_ma_db
        orders_crm.DB_PATH = self._orig_oc_db
        config_db.ADMIN_USER_IDS.clear()
        config_db.ADMIN_USER_IDS.update(self._orig_admin_ids)
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def _client_for(self, uid: int, username: str = "u", full_name: str = "User") -> TestClient:
        app = FastAPI()
        app.include_router(miniapp_api.router)

        async def _fake_user():
            return {
                "id": uid,
                "first_name": full_name,
                "last_name": "",
                "full_name": full_name,
                "username": username,
                "photo_url": "",
                "language_code": "en",
                "auth_type": "telegram_miniapp",
                "auth_provider": "telegram",
                "email_verified": True,
                "is_web_only": False,
            }

        app.dependency_overrides[miniapp_auth.get_current_tg_user] = _fake_user
        app.dependency_overrides[miniapp_auth.get_optional_tg_user] = _fake_user
        return TestClient(app)

    async def test_no_christmas_icon_or_red_pill_for_app_first_bonus(self):
        txt = await orders_crm.build_friend_dispatch_text(
            "#ORD-TEST-1", "CoolPlayer", 210, 12800, 9660, 3140, "FRIEND",
            promo_tag="APP_FIRST_5PCT", bonus_robux=10,
        )
        self.assertNotIn("🎄", txt)
        self.assertIn("First App +5% Bonus", txt)
        self.assertIn("🎁", txt)

        # Receipt pill color must NOT be red (220,38,38) for APP_FIRST_5PCT
        captured = []
        orig_draw = receipt_gen._draw_promo_badge

        def _spy(*args, **kwargs):
            captured.append((args, kwargs))
            return orig_draw(*args, **kwargs)

        with patch.object(receipt_gen, "_draw_promo_badge", side_effect=_spy):
            buf = await receipt_gen.generate_order_receipt_image(
                "#ORD-TEST-1", "CoolPlayer", 210, 12800, status="COMPLETED",
                method="PLUS", shop_name="AShop", promo_tag="APP_FIRST_5PCT", bonus_robux=10,
            )
        self.assertTrue(buf.getvalue())
        self.assertEqual(len(captured), 1)
        pill_text = captured[0][0][3]
        pill_fill = captured[0][0][4]
        self.assertEqual(pill_text, "FIRST APP +5%")
        self.assertNotEqual(pill_fill[:3], (220, 38, 38))

    async def test_heard_about_persists_and_shows_on_bootstrap(self):
        c = self._client_for(50101, "survey_u", "Survey User")
        with patch.object(miniapp_api, "notify_heard_about", return_value=None):
            r = c.post("/api/miniapp/profile", json={"heard_about": "TikTok"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["heard_about"], "TikTok")
        rb = c.get("/api/miniapp/bootstrap")
        self.assertEqual(rb.status_code, 200)
        self.assertEqual(rb.json()["user"]["heard_about"], "TikTok")
        self.assertTrue(rb.json()["store"]["review_cashback_enabled"])
        self.assertEqual(rb.json()["store"]["review_reward_mmk"], 200)

    async def test_admin_panel_auth_and_controls(self):
        non_admin = self._client_for(12345, "normal", "Normal User")
        self.assertEqual(non_admin.get("/api/miniapp/admin/overview").status_code, 403)
        self.assertEqual(non_admin.post("/api/miniapp/admin/controls", json={"maintenance": True}).status_code, 403)

        admin = self._client_for(99999, "boss", "Boss")
        ov = admin.get("/api/miniapp/admin/overview")
        self.assertEqual(ov.status_code, 200, ov.text)
        self.assertEqual(ov.json()["controls"]["review_reward_mmk"], 200)

        upd = admin.post(
            "/api/miniapp/admin/controls",
            json={"stock_qty_gc": 7, "active_kpay_collector": "ME", "review_reward_mmk": 200},
        )
        self.assertEqual(upd.status_code, 200, upd.text)
        self.assertEqual(upd.json()["controls"]["stock_qty_gc"], 7)
        self.assertEqual(upd.json()["controls"]["active_kpay_collector"], "ME")

    async def test_completed_miniapp_order_routes_to_app_orders_group(self):
        sent_chats = []

        class _FakeBot:
            async def send_photo(self, chat_id, photo, caption="", parse_mode=None, reply_markup=None):
                sent_chats.append(int(chat_id))

            async def send_message(self, chat_id, text="", parse_mode=None, reply_markup=None):
                sent_chats.append(int(chat_id))

        now_iso = config_db.now_mmt_iso()
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                                    start_time, status, method, paid_to, settled, customer_chat_id, source, checkout_id)
                VALUES ('#ORD-APP-99', 'buyer', 'AppPlayer', 200, 12800, 9200, ?, 'PENDING', 'PLUS', 'ME', 1, 70001, 'MINIAPP', 'CHK-APP-99')
                """,
                (now_iso,),
            )
            await db.commit()

        with patch.object(orders_crm, "send_customer_done_review_message", return_value=None), \
             patch.object(orders_crm, "generate_order_receipt_image", return_value=io.BytesIO(_make_jpeg())):
            ok, _, _ = await orders_crm.complete_order_by_ref(_FakeBot(), "#ORD-APP-99", triggered_by="Admin")
        self.assertTrue(ok)
        self.assertIn(-5383235255, sent_chats)


if __name__ == "__main__":
    unittest.main()
