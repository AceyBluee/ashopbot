import asyncio
import datetime
import io
import os
import tempfile
import unittest

import aiosqlite
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import config_db
import miniapp_api
from miniapp_auth import get_current_tg_user, get_optional_tg_user


class TestWave2Features(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self._tmpdir.name, "test_wave2.db")
        self._orig_config_db = config_db.DB_PATH
        self._orig_ma_db = miniapp_api.DB_PATH
        config_db.DB_PATH = self.db_path
        miniapp_api.DB_PATH = self.db_path
        miniapp_api.clear_store_meta_cache()
        miniapp_api._leaderboard_cache.clear()
        config_db.invalidate_config_cache()
        asyncio.run(config_db.init_db())

    def tearDown(self):
        config_db.DB_PATH = self._orig_config_db
        miniapp_api.DB_PATH = self._orig_ma_db
        miniapp_api.clear_store_meta_cache()
        miniapp_api._leaderboard_cache.clear()
        config_db.invalidate_config_cache()
        self._tmpdir.cleanup()

    def _make_client(self, uid: int = 12345678, username: str = "testbuyer"):
        app = FastAPI()
        app.include_router(miniapp_api.router)
        fake_user = {
            "id": uid,
            "first_name": "Test",
            "last_name": "Buyer",
            "full_name": "Test Buyer",
            "username": username,
            "photo_url": "",
            "language_code": "en",
            "auth_type": "telegram_miniapp",
            "auth_provider": "telegram",
            "email": "",
            "email_verified": True,
            "is_web_only": False,
        }
        app.dependency_overrides[get_current_tg_user] = lambda: fake_user
        app.dependency_overrides[get_optional_tg_user] = lambda: fake_user
        return TestClient(app)

    def test_avatar_upload_serve_leaderboard_and_remove(self):
        uid = 55566677
        now_iso = datetime.datetime.now(config_db.MMT_TZ).isoformat()

        async def _seed():
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute(
                    """
                    INSERT INTO customers (
                        tg_user_id, username, full_name, total_orders, total_robux, total_spent_mmk,
                        wallet_balance_mmk, first_order_at, last_order_at, created_at
                    ) VALUES (?, 'avuser', 'Avatar User', 1, 500, 30000, 0, ?, ?, ?)
                    """,
                    (uid, now_iso, now_iso, now_iso),
                )
                await db.execute(
                    """
                    INSERT INTO orders (
                        ref_id, customer, roblox_user, robux_amount, sale_price, cost_price,
                        start_time, status, method, paid_to, settled, customer_chat_id
                    ) VALUES ('#ORD-AV-1', 'avuser', 'rbx_av', 500, 30000, 22000, ?, 'COMPLETED', 'PLUS', 'ME', 1, ?)
                    """,
                    (now_iso, uid),
                )
                await db.commit()

        asyncio.run(_seed())
        client = self._make_client(uid=uid, username="avuser")

        # Create a rectangular PNG to verify square center-crop + 256x256 WebP output
        buf = io.BytesIO()
        Image.new("RGB", (600, 400), (2, 132, 199)).save(buf, format="PNG")
        r_up = client.post(
            "/api/miniapp/profile/avatar",
            files={"file": ("avatar.png", buf.getvalue(), "image/png")},
        )
        self.assertEqual(r_up.status_code, 200, r_up.text)
        av_url = r_up.json()["photo_url"]
        self.assertTrue(av_url.startswith("/api/miniapp/avatars/av_"))

        # Serve image back
        r_img = client.get(av_url)
        self.assertEqual(r_img.status_code, 200)
        self.assertEqual(r_img.headers["content-type"], "image/webp")
        with Image.open(io.BytesIO(r_img.content)) as im:
            self.assertEqual(im.size, (256, 256))

        # Path traversal blocked
        r_bad = client.get("/api/miniapp/avatars/..%2Ftest.webp")
        self.assertIn(r_bad.status_code, (400, 404))

        # Bootstrap & Leaderboard carry the uploaded avatar URL
        r_boot = client.get("/api/miniapp/bootstrap")
        self.assertEqual(r_boot.status_code, 200)
        self.assertEqual(r_boot.json()["user"]["photo_url"], av_url)
        self.assertTrue(r_boot.json()["user"]["has_custom_avatar"])

        r_lb = client.get("/api/miniapp/leaderboard?period=all")
        self.assertEqual(r_lb.status_code, 200)
        self.assertEqual(r_lb.json()["top_buyers"][0]["avatar_url"], av_url)
        self.assertEqual(r_lb.json()["my_rank"]["avatar_url"], av_url)

        # Remove avatar
        r_del = client.delete("/api/miniapp/profile/avatar")
        self.assertEqual(r_del.status_code, 200)
        r_boot2 = client.get("/api/miniapp/bootstrap")
        self.assertFalse(r_boot2.json()["user"]["has_custom_avatar"])
        self.assertEqual(client.get(av_url).status_code, 404)

    def test_lang_sync_and_heard_about_column(self):
        uid = 77788899
        client = self._make_client(uid=uid, username="languser")
        r_set = client.patch("/api/miniapp/profile", json={"lang": "mm"})
        self.assertEqual(r_set.status_code, 200, r_set.text)
        self.assertEqual(r_set.json()["saved_lang"], "mm")

        r_boot = client.get("/api/miniapp/bootstrap")
        self.assertEqual(r_boot.status_code, 200)
        self.assertEqual(r_boot.json()["user"]["saved_lang"], "mm")

        async def _save_heard():
            async with aiosqlite.connect(self.db_path) as db:
                await db.execute("UPDATE customers SET heard_about = 'TikTok' WHERE tg_user_id = ?", (uid,))
                await db.commit()
                row = await (await db.execute("SELECT heard_about FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
                return row[0]

        self.assertEqual(asyncio.run(_save_heard()), "TikTok")


if __name__ == "__main__":
    unittest.main()
