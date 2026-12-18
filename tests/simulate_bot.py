import argparse
import asyncio
import datetime
import io
import json
import os
import sys
import tempfile
import time
from types import SimpleNamespace

import aiosqlite
import httpx
from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import bshop_client
import config_db
import kpay_ocr
import main as bot_main
import orders_crm
import receipt_gen

SCRATCH_DIR = os.path.join(
    r"C:\Users\HP\.gemini\antigravity\brain\625f0732-b269-482a-b4c6-d6fdaa092ca4",
    "scratch",
)

ORDER_CHAT_ID = -100111222333
OPS_CHAT_ID = -100444555666
KPAY_CHAT_ID = -100777888999
PUBLIC_CHAN_ID = -100999000111
CUSTOMER_CHAT_ID = 5500112233
ADMIN_ID = int(config_db.ADMIN_USER_ID or 100001)


class MockTGFile:
    def __init__(self, data: bytes):
        self._data = data

    async def download_as_bytearray(self):
        return bytearray(self._data)


class MockBot:
    def __init__(self, file_map: dict[str, bytes] | None = None):
        self.file_map = dict(file_map or {})
        self.sent_messages: list[dict] = []
        self.sent_photos: list[dict] = []
        self.deleted_biz_msgs: list[tuple] = []
        self._msg_seq = 100

    async def get_file(self, file_id: str):
        if file_id not in self.file_map:
            raise FileNotFoundError(f"Mock file missing: {file_id}")
        return MockTGFile(self.file_map[file_id])

    async def send_message(self, chat_id, text, parse_mode=None, reply_markup=None, business_connection_id=None, **kwargs):
        self._msg_seq += 1
        rec = {
            "id": self._msg_seq,
            "chat_id": int(chat_id),
            "text": text,
            "parse_mode": parse_mode,
            "reply_markup": reply_markup,
            "business_connection_id": business_connection_id,
        }
        self.sent_messages.append(rec)
        return SimpleNamespace(message_id=self._msg_seq, chat_id=chat_id, text=text)

    async def send_photo(self, chat_id, photo, caption=None, parse_mode=None, reply_markup=None, business_connection_id=None, **kwargs):
        self._msg_seq += 1
        if hasattr(photo, "read"):
            pos = photo.tell() if hasattr(photo, "tell") else 0
            raw = photo.read()
            if hasattr(photo, "seek"):
                photo.seek(pos)
            sz = len(raw)
        else:
            sz = len(str(photo))
        rec = {
            "id": self._msg_seq,
            "chat_id": int(chat_id),
            "caption": caption or "",
            "size": sz,
            "reply_markup": reply_markup,
            "business_connection_id": business_connection_id,
        }
        self.sent_photos.append(rec)
        return SimpleNamespace(message_id=self._msg_seq, chat_id=chat_id, caption=caption)

    async def send_media_group(self, chat_id, media, **kwargs):
        for idx, m in enumerate(media or []):
            await self.send_photo(chat_id, m.media, caption=getattr(m, "caption", None) if idx == 0 else None)

    async def delete_business_messages(self, business_connection_id, message_ids):
        self.deleted_biz_msgs.append((business_connection_id, list(message_ids)))


def _patch_all_db_paths(tmp_db_path: str):
    config_db.DB_PATH = tmp_db_path
    kpay_ocr.DB_PATH = tmp_db_path
    orders_crm.DB_PATH = tmp_db_path
    orders_crm.PUBLIC_RECEIPT_CHANNEL_ID = PUBLIC_CHAN_ID
    config_db.PUBLIC_RECEIPT_CHANNEL_ID = PUBLIC_CHAN_ID


def _make_blank_png_bytes() -> bytes:
    img = Image.new("RGB", (400, 400), (255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_synthetic_kpay_png(
    *,
    txn_id: str,
    txn_type: str = "Transfer",
    recipient: str = "Mg Wai Yan Phyo (******1111)",
    time_line: str = "10/12/2026 17:45:00",
    amount: str = "-60,000.00 Ks",
) -> bytes:
    img = Image.new("RGB", (720, 1100), (245, 248, 252))
    draw = ImageDraw.Draw(img)
    lines = [
        "KBZ BANK",
        "E-Receipt",
        amount,
        f"Transaction Time  {time_line}",
        f"Transaction No.  {txn_id}",
        f"Transaction Type  {txn_type}",
        f"Transfer To  {recipient}",
        f"Amount  {amount}",
        "Thank you for using KBZPay!",
    ]
    y = 60
    for ln in lines:
        draw.text((40, y), ln, fill=(20, 30, 45))
        y += 80
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def test_kpay_suite():
    print("[TEST 1] Running KPay Real Receipt, QR, Collector & Edge-Case Tests...")
    real_path = os.path.join(ROOT_DIR, "assets", "realkpayexample.jpg")
    logo_path = os.path.join(ROOT_DIR, "ashoplogo.png")
    real_bytes = open(real_path, "rb").read()
    logo_bytes = open(logo_path, "rb").read() if os.path.isfile(logo_path) else _make_blank_png_bytes()
    blank_bytes = _make_blank_png_bytes()

    ref_dt = datetime.datetime(2026, 12, 10, 17, 50, 10, tzinfo=config_db.MMT_TZ)
    res_real = await kpay_ocr.scan_kpay_receipt_bytes_async(
        real_bytes,
        my_names=["Mg Wai Yan Phyo"],
        friend_names=["Sitt Nyein Aung"],
        reference_dt=ref_dt,
    )
    assert res_real["ok"] is True, res_real
    assert res_real["verify_status"] == "VERIFIED_BOTH", res_real["verify_status"]
    assert res_real["qr_engine"].startswith("zxingcpp"), res_real["qr_engine"]
    assert res_real["is_valid_receipt"] is True, res_real
    assert res_real["amount_mmk"] == 64000, res_real["amount_mmk"]
    assert res_real["txn_id"] == "01004361041429997214", res_real["txn_id"]
    assert res_real["txn_id_valid_format"] is True, res_real
    assert (res_real["txn_type"] or "").lower() == "transfer", res_real["txn_type"]
    assert "Sitt Nyein Aung" in (res_real["recipient_name"] or ""), res_real["recipient_raw"]
    assert res_real["detected_collector"] == "FRIEND", res_real["detected_collector"]
    assert res_real["txn_time_str"] == "10/12/2026 17:49:53", res_real["txn_time_str"]
    assert res_real["qr_time_str"] == "10/12/2026 17:49:53", res_real["qr_time_str"]
    assert not res_real["warnings"], res_real["warnings"]

    # Non-receipt checks (logo + blank)
    res_logo = kpay_ocr.scan_kpay_receipt_bytes(logo_bytes)
    assert res_logo["is_valid_receipt"] is False, res_logo
    assert "NOT_A_KPAY_RECEIPT" in res_logo["warnings"], res_logo["warnings"]

    res_blank = kpay_ocr.scan_kpay_receipt_bytes(blank_bytes)
    assert res_blank["is_valid_receipt"] is False, res_blank
    assert "NOT_A_KPAY_RECEIPT" in res_blank["warnings"], res_blank["warnings"]

    # Collector matching helper checks
    assert kpay_ocr.match_kpay_collector("Mg Wai Yan Phyo (******4455)", ["Mg Wai Yan Phyo"], ["Sitt Nyein Aung"]) == "ME"
    assert kpay_ocr.match_kpay_collector("Wai Yan Phyo", ["Mg Wai Yan Phyo"], ["Sitt Nyein Aung"]) == "ME"
    assert kpay_ocr.match_kpay_collector("Sitt Nyein Aung (******1232)", ["Mg Wai Yan Phyo"], ["Sitt Nyein Aung"]) == "FRIEND"
    assert kpay_ocr.match_kpay_collector("Someone Random", ["Mg Wai Yan Phyo"], ["Sitt Nyein Aung"]) == "UNKNOWN"

    # Time drift evaluation checks
    base = datetime.datetime(2026, 12, 10, 18, 0, 0, tzinfo=config_db.MMT_TZ)
    _, _, w_ok, _ = kpay_ocr.evaluate_receipt_time_drift((base - datetime.timedelta(seconds=45)).isoformat(), base)
    assert w_ok is None
    _, _, w_mild, n_mild = kpay_ocr.evaluate_receipt_time_drift((base - datetime.timedelta(hours=3)).isoformat(), base)
    assert w_mild is None and n_mild is not None
    _, _, w_old, _ = kpay_ocr.evaluate_receipt_time_drift((base - datetime.timedelta(hours=12)).isoformat(), base)
    assert w_old == "TIME_DRIFT_OLD"
    _, _, w_fut, _ = kpay_ocr.evaluate_receipt_time_drift((base + datetime.timedelta(minutes=15)).isoformat(), base)
    assert w_fut == "TIME_DRIFT_FUTURE"

    # Synthetic soft-warning checks (bad Txn format, wrong type, unknown receiver)
    bad_png = _make_synthetic_kpay_png(
        txn_id="99991234567890123456",
        txn_type="Cash In",
        recipient="Unknown Person (******0000)",
        time_line="09/12/2026 09:00:00",
    )
    res_bad = kpay_ocr.scan_kpay_receipt_bytes(
        bad_png,
        my_names=["Mg Wai Yan Phyo"],
        friend_names=["Sitt Nyein Aung"],
        reference_dt=base,
    )
    assert res_bad["txn_id_valid_format"] is False, res_bad
    assert "INVALID_TXN_FORMAT" in res_bad["warnings"], res_bad["warnings"]
    assert "UNEXPECTED_TXN_TYPE" in res_bad["warnings"], res_bad["warnings"]
    assert "UNKNOWN_RECIPIENT" in res_bad["warnings"], res_bad["warnings"]
    assert "TIME_DRIFT_OLD" in res_bad["warnings"], res_bad["warnings"]
    print("  -> PASS: KPay real receipt, QR ECI decode, collector match & soft warnings all verified.")


async def test_dm_routing_and_giftcard_suite(tmp_db_path: str):
    print("[TEST 2] Running Mocked Telegram DM .p / Routing / GiftCard / Speed Tests...")
    _patch_all_db_paths(tmp_db_path)
    await config_db.init_db()
    await config_db.set_config("order_group_id", str(ORDER_CHAT_ID))
    await config_db.set_config("noti_group_id", str(OPS_CHAT_ID))
    await config_db.set_config("kpay_group_id", str(KPAY_CHAT_ID))
    await config_db.set_config("toggle_order_group", "1")
    await config_db.set_config("toggle_kpay_group", "1")
    await config_db.set_config("toggle_noti_alerts", "1")
    await config_db.set_config("toggle_public_receipts", "1")
    await config_db.set_config("default_payment_collector", "ME")  # Prove auto-collector flips to FRIEND!

    # Avoid slow external network during latency & unit flow by seeding cached avatar + display name
    fake_av = _make_blank_png_bytes()
    receipt_gen._lru_put(
        receipt_gen._user_id_cache,
        "testplayer",
        {"id": 1234567, "name": "TestPlayer", "displayName": "TestDisplayKing"},
        receipt_gen._USER_ID_CACHE_MAX,
    )
    receipt_gen._lru_put(receipt_gen._avatar_cache, "testplayer", fake_av, receipt_gen._AVATAR_CACHE_MAX)

    real_bytes = open(os.path.join(ROOT_DIR, "assets", "realkpayexample.jpg"), "rb").read()
    # Second receipt image with different Txn ID for override + GC tests
    me_bytes = _make_synthetic_kpay_png(
        txn_id="01009998887776665554",
        recipient="Mg Wai Yan Phyo (******2222)",
        time_line=datetime.datetime.now(config_db.MMT_TZ).strftime("%d/%m/%Y %H:%M:%S"),
    )
    gc_bytes = _make_synthetic_kpay_png(
        txn_id="01007776665554443332",
        recipient="Sitt Nyein Aung (******1232)",
        time_line=datetime.datetime.now(config_db.MMT_TZ).strftime("%d/%m/%Y %H:%M:%S"),
        amount="-62,000.00 Ks",
    )

    bot = MockBot({"fid_real": real_bytes, "fid_me": me_bytes, "fid_gc": gc_bytes})
    ctx = SimpleNamespace(bot=bot)

    def _make_biz_update(text: str, reply_photo_fid: str | None = None, msg_id: int = 1):
        rep = SimpleNamespace(photo=[SimpleNamespace(file_id=reply_photo_fid)]) if reply_photo_fid else None
        bmsg = SimpleNamespace(
            text=text,
            caption=None,
            from_user=SimpleNamespace(id=ADMIN_ID, username="ashopadmin"),
            chat=SimpleNamespace(id=CUSTOMER_CHAT_ID, username="buyer_tg", first_name="Buyer", last_name="One", type="private"),
            business_connection_id="bconn_test_1",
            message_id=msg_id,
            reply_to_message=rep,
        )
        return SimpleNamespace(business_message=bmsg, effective_user=bmsg.from_user, effective_chat=bmsg.chat)

    # 2a. .p 100 testplayer replying to realkpayexample.jpg -> should auto-set FRIEND despite default ME!
    t0 = time.perf_counter()
    await orders_crm.handle_business_message(_make_biz_update(".p 100 testplayer", "fid_real", 10), ctx)
    dt_p = time.perf_counter() - t0
    print(f"  -> .p 100 testplayer mocked E2E time: {dt_p:.2f}s (note: real receipt is ~10/12 so soft age drift note expected)")

    async with aiosqlite.connect(tmp_db_path) as db:
        cur = await db.execute("SELECT ref_id, paid_to, kpay_txn_id, status FROM orders ORDER BY rowid DESC LIMIT 1")
        row_p = await cur.fetchone()
    assert row_p is not None and row_p[1] == "FRIEND", f"Expected auto collector FRIEND, got {row_p}"
    assert row_p[2] == "01004361041429997214"
    ref_auto = row_p[0]

    # Verify Orders Group got card & soft warning was NOT duplicated inside that card
    ord_cards = [m for m in bot.sent_messages if m["chat_id"] == ORDER_CHAT_ID and ref_auto in m["text"]]
    assert len(ord_cards) == 1, ord_cards
    warn_count = ord_cards[0]["text"].count("Receipt is")
    assert warn_count <= 1, f"Duplicate time-drift warning on order card! {ord_cards[0]['text']}"

    # Customer got receipt photo
    cust_photos = [p for p in bot.sent_photos if p["chat_id"] == CUSTOMER_CHAT_ID and ref_auto in p["caption"]]
    assert len(cust_photos) == 1

    # Duplicate Txn ID MUST be hard-blocked!
    before_cnt = len(bot.sent_messages)
    await orders_crm.handle_business_message(_make_biz_update(".p 100 testplayer", "fid_real", 11), ctx)
    assert any("DUPLICATE KPAY RECEIPT" in m["text"] for m in bot.sent_messages[before_cnt:])

    # 2b. Explicit 'me' override MUST win even when receipt recipient is Sitt Nyein Aung (via fid_real? No, use new txn synthetic friend receipt -> explicit me)
    fr_override_bytes = _make_synthetic_kpay_png(
        txn_id="01001112223334445556",
        recipient="Sitt Nyein Aung (******1232)",
        time_line=datetime.datetime.now(config_db.MMT_TZ).strftime("%d/%m/%Y %H:%M:%S"),
    )
    bot.file_map["fid_fr_ovr"] = fr_override_bytes
    await orders_crm.handle_business_message(_make_biz_update(".p 100 testplayer me", "fid_fr_ovr", 12), ctx)
    async with aiosqlite.connect(tmp_db_path) as db:
        cur = await db.execute("SELECT ref_id, paid_to FROM orders WHERE kpay_txn_id = '01001112223334445556'")
        row_ovr = await cur.fetchone()
    assert row_ovr and row_ovr[1] == "ME", f"Explicit 'me' override failed: {row_ovr}"

    # 2c. Complete partial + full -> verify routing goes to ORDER_CHAT_ID and NOT OPS_CHAT_ID!
    bot.sent_photos.clear()
    await orders_crm.complete_order_by_ref(bot, ref_auto, triggered_by="Admin", partial_amount=40)
    await orders_crm.complete_order_by_ref(bot, ref_auto, triggered_by="Admin")
    done_in_orders = [p for p in bot.sent_photos if p["chat_id"] == ORDER_CHAT_ID]
    done_in_ops = [p for p in bot.sent_photos if p["chat_id"] == OPS_CHAT_ID]
    assert len(done_in_orders) == 2, f"Expected 2 completion photos in Orders Group, got {len(done_in_orders)}"
    assert len(done_in_ops) == 0, f"Ops/Noti group should NOT receive completion photos, got {len(done_in_ops)}"

    # 2d. Gift Card regression (.gc -> /done without code fails -> /done with code succeeds -> Orders Group gets completion)
    bot.sent_messages.clear()
    bot.sent_photos.clear()
    await orders_crm.handle_business_message(_make_biz_update(".gc", "fid_gc", 20), ctx)
    async with aiosqlite.connect(tmp_db_path) as db:
        cur = await db.execute("SELECT ref_id, method, status FROM orders WHERE kpay_txn_id = '01007776665554443332'")
        row_gc = await cur.fetchone()
    assert row_gc and row_gc[1] == "GIFTCARD" and row_gc[2] == "PENDING", row_gc
    gc_ref = row_gc[0]

    # /done without code fails cleanly
    fake_replies: list[str] = []

    class _MockCmdMsg:
        def __init__(self, chat_id):
            self.chat = SimpleNamespace(id=chat_id, type="supergroup")

        async def reply_text(self, text, parse_mode=None, reply_markup=None):
            fake_replies.append(text)
            return SimpleNamespace(text=text)

    upd_nocode = SimpleNamespace(
        effective_user=SimpleNamespace(id=ADMIN_ID, username="ashopadmin"),
        effective_chat=SimpleNamespace(id=ORDER_CHAT_ID, type="supergroup"),
        message=_MockCmdMsg(ORDER_CHAT_ID),
    )
    await orders_crm.cmd_done(upd_nocode, SimpleNamespace(bot=bot, args=[gc_ref]))
    assert any("Gift Card Code Required" in t for t in fake_replies), fake_replies

    # /done with code completes cleanly
    await orders_crm.cmd_done(upd_nocode, SimpleNamespace(bot=bot, args=[gc_ref, "RI7-ABCD-1234-9K2"]))
    buyer_msgs = [m["text"] for m in bot.sent_messages if m["chat_id"] == CUSTOMER_CHAT_ID]
    assert any("<code>RI7-ABCD-1234-9K2</code>" in t for t in buyer_msgs), buyer_msgs
    assert not any("\u2014" in t for t in buyer_msgs), "Em-dash found in Burmese buyer guide!"
    assert any(p["chat_id"] == ORDER_CHAT_ID for p in bot.sent_photos), "Orders group missed Gift Card completion!"
    assert not any(p["chat_id"] == OPS_CHAT_ID for p in bot.sent_photos), "Noti group should not receive Gift Card done!"

    # 2e. handle_user_text NoneType safety
    await bot_main.handle_user_text(SimpleNamespace(message=None, effective_user=None, effective_chat=None), ctx)
    print("  -> PASS: DM routing, auto-collector, override, Gift Card flow & NoneType crash fix verified.")


async def test_bshop_lifecycle_suite(tmp_db_path: str):
    print("[TEST 3] Running BShop v1 Lifecycle, Manual-Review, Partial Limit, Cancel/409 & Balance Alert Tests...")
    _patch_all_db_paths(tmp_db_path)
    await config_db.init_db()
    await config_db.set_config("order_group_id", str(ORDER_CHAT_ID))
    await config_db.set_config("noti_group_id", str(OPS_CHAT_ID))
    await config_db.set_config("toggle_order_group", "1")
    await config_db.set_config("toggle_noti_alerts", "1")
    await config_db.set_config("bshop_low_balance_mmk", "15000")
    await config_db.set_config("bshop_low_balance_notified", "0")
    await config_db.set_config("bshop_last_tx_id", "")

    # Pre-seed 3 orders linked to BShop
    async with aiosqlite.connect(tmp_db_path) as db:
        now_iso = datetime.datetime.now().isoformat()
        for ref_id, bshop_no, rbx in (
            ("#ORD-20261210-9001", "BS-PART-1", 1000),
            ("#ORD-20261210-9002", "BS-REV-2", 500),
            ("#ORD-20261210-9003", "BS-CXL-3", 400),
        ):
            await db.execute(
                """
                INSERT INTO orders (
                    ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit,
                    start_time, status, method, paid_to, settled, customer_chat_id,
                    own_stock, source, supplier, supplier_order_number, supplier_status,
                    supplier_sent_robux, supplier_synced_robux
                ) VALUES (?, 'buyer1', 'TestPlayer', ?, 58000, 46000, 12000, ?, 'PENDING', 'PLUS', 'ME', 1, ?, 1, 'TELEGRAM', 'BSHOP', ?, 'processing', ?, 0)
                """,
                (ref_id, rbx, now_iso, CUSTOMER_CHAT_ID, bshop_no, rbx),
            )
        await db.commit()

    # Dynamic mock server state for BShop API
    mock_state = {
        "balance_mmk": 12000,  # Below 15,000 threshold!
        "txs": [
            {"id": "tx-1", "type": "order_debit", "amount_mmk": -46000, "description": "Order BS-REV-2"}
        ],
        "orders": {
            "BS-PART-1": {
                "order_number": "BS-PART-1",
                "status": "processing",
                "plus_transfer": {"state": "cross_day_wait", "amount_sent": 500, "remaining_robux": 500, "cross_day_waits": 1},
                "recipients": [{"recipient_username": "TestPlayer", "amount_robux": 1000, "amount_sent": 500, "plus_state": "partial"}],
            },
            "BS-REV-2": {
                "order_number": "BS-REV-2",
                "status": "failed",
                "plus_transfer": {"state": "failed_auto", "amount_sent": 0, "remaining_robux": 500, "final_reason": "Daily sender limit"},
                "recipients": [{"recipient_username": "TestPlayer", "amount_robux": 500, "amount_sent": 0, "plus_state": "failed", "error_message": "Needs manual review"}],
            },
            "BS-CXL-3": {
                "order_number": "BS-CXL-3",
                "status": "processing",
                "plus_transfer": {"state": "queued", "amount_sent": 0, "remaining_robux": 400},
                "recipients": [{"recipient_username": "TestPlayer", "amount_robux": 400, "amount_sent": 0, "plus_state": "queued"}],
            },
        },
        "cancel_409": False,
    }

    def _mock_transport(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/wholesale/balance":
            return httpx.Response(200, json={"ok": True, "data": {"dealer": {"balance_mmk": mock_state["balance_mmk"]}}})
        if path == "/api/wholesale/balance/transactions":
            return httpx.Response(200, json={"ok": True, "data": {"transactions": mock_state["txs"]}})
        if path == "/api/wholesale/robux/orders":
            return httpx.Response(200, json={"ok": True, "data": {"orders": list(mock_state["orders"].values())}})
        if path.startswith("/api/wholesale/robux/orders/") and path.endswith("/cancel") and request.method == "POST":
            if mock_state["cancel_409"]:
                return httpx.Response(409, json={"ok": False, "error": "PLUS_BEING_SENT", "detail": "Staff is currently sending manually."})
            return httpx.Response(200, json={"ok": True, "data": {"refunded_mmk": 18400, "new_balance_mmk": 30400}})
        if path.startswith("/api/wholesale/robux/orders/"):
            ono = path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"ok": True, "data": mock_state["orders"][ono]})
        return httpx.Response(404, json={"ok": False, "error": "NOT_FOUND"})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(_mock_transport))
    old_client = bshop_client._bshop_http_client
    bshop_client._bshop_http_client = mock_client
    old_env_key = os.environ.get("BSHOP_WHOLESALE_KEY")
    old_env_sec = os.environ.get("BSHOP_WHOLESALE_SECRET")
    os.environ["BSHOP_WHOLESALE_KEY"] = "test_key_sim"
    os.environ["BSHOP_WHOLESALE_SECRET"] = "test_sec_sim"

    try:
        bot = MockBot()
        orders_crm._bshop_slow_poll_ts.clear()
        orders_crm._notified_bshop_failure_sigs.clear()
        orders_crm._notified_bshop_cross_day.clear()

        # Poll 1: BS-PART-1 -> 500 partial synced; BS-REV-2 -> manual_review alert in Noti Group
        res1 = await orders_crm.sync_bshop_active_orders(bot)
        assert res1["partial"] == 1, res1
        assert res1["failed"] == 1, res1
        async with aiosqlite.connect(tmp_db_path) as db:
            cur = await db.execute("SELECT status, delivered_robux, supplier_synced_robux FROM orders WHERE ref_id = '#ORD-20261210-9001'")
            p_row = await cur.fetchone()
            cur2 = await db.execute("SELECT status, supplier_status FROM orders WHERE ref_id = '#ORD-20261210-9002'")
            r_row = await cur2.fetchone()
        assert p_row == ("PARTIAL", 500, 500), p_row
        assert r_row == ("PENDING", "manual_review"), r_row

        # Poll 2 immediately with same 500 -> MUST NOT double-count!
        await orders_crm.sync_bshop_active_orders(bot)
        async with aiosqlite.connect(tmp_db_path) as db:
            cur = await db.execute("SELECT delivered_robux FROM orders WHERE ref_id = '#ORD-20261210-9001'")
            assert (await cur.fetchone())[0] == 500

        # Simulate BShop completing both BS-PART-1 remaining 500 AND BS-REV-2 via manual review!
        mock_state["orders"]["BS-PART-1"]["status"] = "completed"
        mock_state["orders"]["BS-PART-1"]["plus_transfer"] = {"state": "delivered", "amount_sent": 1000, "remaining_robux": 0}
        mock_state["orders"]["BS-PART-1"]["recipients"][0]["status"] = "completed"
        mock_state["orders"]["BS-PART-1"]["recipients"][0]["amount_sent"] = 1000

        mock_state["orders"]["BS-REV-2"]["status"] = "completed"
        mock_state["orders"]["BS-REV-2"]["plus_transfer"] = {"state": "delivered", "amount_sent": 500, "remaining_robux": 0}
        mock_state["orders"]["BS-REV-2"]["recipients"][0]["status"] = "completed"
        mock_state["orders"]["BS-REV-2"]["recipients"][0]["plus_state"] = "delivered"

        # Bypass 60s throttle via direct check / reset ts to verify manual-review auto-completion!
        orders_crm._bshop_slow_poll_ts["#ORD-20261210-9002"] = 0.0
        res3 = await orders_crm.sync_bshop_active_orders(bot)
        assert res3["completed"] == 2, f"Expected both partial->done & manual_review->done to complete: {res3}"
        async with aiosqlite.connect(tmp_db_path) as db:
            cur = await db.execute("SELECT ref_id, status, delivered_robux FROM orders WHERE ref_id IN ('#ORD-20261210-9001', '#ORD-20261210-9002') ORDER BY ref_id")
            done_rows = await cur.fetchall()
        assert done_rows == [("#ORD-20261210-9001", "COMPLETED", 1000), ("#ORD-20261210-9002", "COMPLETED", 500)], done_rows

        # Cancel test: 409 PLUS_BEING_SENT first, then clean refund
        mock_state["cancel_409"] = True
        ok_409, msg_409 = await orders_crm.cancel_bshop_order_by_ref(bot, "#ORD-20261210-9003")
        assert ok_409 is False and "PLUS_BEING_SENT" in msg_409, msg_409
        mock_state["cancel_409"] = False
        ok_cxl, msg_cxl = await orders_crm.cancel_bshop_order_by_ref(bot, "#ORD-20261210-9003")
        assert ok_cxl is True and "18,400 MMK" in msg_cxl, msg_cxl

        # Balance & ledger monitor test
        bal1 = await orders_crm.check_bshop_balance_and_ledger(bot)
        assert bal1["low_alert_sent"] is True
        # Second poll while still low must NOT spam
        bal2 = await orders_crm.check_bshop_balance_and_ledger(bot)
        assert bal2["low_alert_sent"] is False
        # Top-up appears & balance climbs above threshold + 5000 -> topup alert + re-arms low-balance
        mock_state["balance_mmk"] = 50000
        mock_state["txs"].insert(0, {"id": "tx-2", "type": "topup", "amount_mmk": 38000, "description": "KPay topup"})
        bal3 = await orders_crm.check_bshop_balance_and_ledger(bot)
        assert bal3["tx_alerts"] == 1
        assert await config_db.get_config("bshop_low_balance_notified") == "0"
        print("  -> PASS: BShop partial limit, manual-review recovery, cancel/409, low-balance & top-up alerts verified.")
    finally:
        await mock_client.aclose()
        bshop_client._bshop_http_client = old_client
        if old_env_key is None:
            os.environ.pop("BSHOP_WHOLESALE_KEY", None)
        else:
            os.environ["BSHOP_WHOLESALE_KEY"] = old_env_key
        if old_env_sec is None:
            os.environ.pop("BSHOP_WHOLESALE_SECRET", None)
        else:
            os.environ["BSHOP_WHOLESALE_SECRET"] = old_env_sec


async def render_visual_receipt_samples():
    print("[TEST 4] Rendering 4 visual receipt PNGs for inspection...")
    os.makedirs(SCRATCH_DIR, exist_ok=True)
    # Seed distinct display names vs usernames in cache
    av_bytes = _make_blank_png_bytes()
    receipt_gen._lru_put(receipt_gen._user_id_cache, "shadowblade99", {"id": 11, "name": "ShadowBlade99", "displayName": "Lord Shadow"}, receipt_gen._USER_ID_CACHE_MAX)
    receipt_gen._lru_put(receipt_gen._avatar_cache, "shadowblade99", av_bytes, receipt_gen._AVATAR_CACHE_MAX)
    receipt_gen._lru_put(receipt_gen._user_id_cache, "altuser2", {"id": 22, "name": "AltUser2", "displayName": "Pro Gamer"}, receipt_gen._USER_ID_CACHE_MAX)
    receipt_gen._lru_put(receipt_gen._avatar_cache, "altuser2", av_bytes, receipt_gen._AVATAR_CACHE_MAX)

    b1 = await receipt_gen.generate_order_receipt_image("#ORD-20261210-1001", "ShadowBlade99", 500, 29000, status="COMPLETED", method="PLUS", censor=False)
    b2 = await receipt_gen.generate_order_receipt_image("#ORD-20261210-1002", "ShadowBlade99", 500, 29000, status="COMPLETED", method="PLUS", censor=True)
    b3 = await receipt_gen.generate_order_receipt_image("#ORD-20261210-1003", "ShadowBlade99:300, AltUser2:200", 500, 29000, status="PENDING", method="PLUS", censor=True)
    b4 = await receipt_gen.generate_order_receipt_image("#ORD-20261210-1004", "GIFT_CARD", 1000, 62000, status="COMPLETED", method="GIFTCARD", giftcard_code="RI7-ABCD-1234-9K2")

    paths = []
    for fname, buf in (
        ("sim_single_plain.png", b1),
        ("sim_single_public_censored.png", b2),
        ("sim_multi_public.png", b3),
        ("sim_giftcard_voucher.png", b4),
    ):
        p = os.path.join(SCRATCH_DIR, fname)
        with open(p, "wb") as fh:
            fh.write(buf.getvalue())
        paths.append(p)
        print(f"  -> Wrote {p}")
    return paths


async def main_async(args):
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
        tmp_db = tf.name
    try:
        await test_kpay_suite()
        await test_dm_routing_and_giftcard_suite(tmp_db)
        await test_bshop_lifecycle_suite(tmp_db)
        await render_visual_receipt_samples()
        if args.staging:
            if not bshop_client.is_bshop_configured():
                print("[STAGING] Skipped: BSHOP_WHOLESALE_KEY not set in environment.")
            else:
                info = await bshop_client.sandbox_info()
                print(f"[STAGING] Connected to sandbox info: {list(info.keys())}")
        print("\nALL SIMULATION TESTS PASSED!")
    finally:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.remove(tmp_db + suffix)
            except OSError:
                pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--staging", action="store_true", help="Run read-only Staging Sandbox ping if configured")
    asyncio.run(main_async(parser.parse_args()))
