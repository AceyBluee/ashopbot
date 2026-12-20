import asyncio
import datetime
import html
import json
import os
import re
import sqlite3
import time
from dotenv import load_dotenv
import aiosqlite
from telegram import Update
from telegram.ext import Application

# ==========================================
# CONFIGURATION & SECRETS (.ENV)
# ==========================================
load_dotenv()

BOT_START_TIME = time.monotonic()

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
def _parse_admin_user_ids(raw: str) -> list[int]:
    ids: list[int] = []
    for part in (raw or "").split(","):
        tok = part.strip()
        if tok.isdigit() and int(tok) > 0:
            val = int(tok)
            if val not in ids:
                ids.append(val)
    return ids


_ADMIN_USER_ID_LIST = _parse_admin_user_ids(os.getenv("ADMIN_USER_ID", ""))
ADMIN_USER_IDS: set[int] = set(_ADMIN_USER_ID_LIST)
ADMIN_USER_ID: int = _ADMIN_USER_ID_LIST[0] if _ADMIN_USER_ID_LIST else 0

# Runtime cache of enabled dynamic admins persisted in SQLite `admins` table
_dynamic_admin_ids: set[int] = set()
FRIEND_USER_ID = int(os.getenv("FRIEND_USER_ID", "0") or "0")
PRIVATE_GROUP_ID = int(os.getenv("PRIVATE_GROUP_ID", "0") or "0")
FALLBACK_PRIVATE_GROUP_ID = int(os.getenv("FALLBACK_PRIVATE_GROUP_ID", "0") or "0")

MMT_TZ = datetime.timezone(datetime.timedelta(hours=6, minutes=30))


def normalize_channel_id(raw_val) -> int | str:
    """Normalizes Telegram chat/channel IDs without mangling negative group IDs."""
    s = str(raw_val or "").strip()
    if not s or s == "0":
        return 0
    if s.startswith("@"):
        return s
    if s.startswith("-") and s[1:].isdigit():
        return int(s)
    if s.isdigit():
        if len(s) >= 10 and not s.startswith("100"):
            return int(f"-100{s}")
        return int(s)
    return s


def is_valid_http_url(url: str) -> bool:
    u = (url or "").strip()
    return u.startswith("https://") or u.startswith("http://")


def _extract_handle_from_url(url: str) -> str:
    m = re.search(r"t\.me/([A-Za-z0-9_]{3,32})(?:$|/|\?)", (url or "").strip())
    return f"@{m.group(1)}" if m else ""


POST_CHANNEL_ID = normalize_channel_id(os.getenv("POST_CHANNEL_ID", "0"))
TEST_CHANNEL_ID = normalize_channel_id(os.getenv("TEST_CHANNEL_ID", "0"))
PUBLIC_RECEIPT_CHANNEL_ID = normalize_channel_id(os.getenv("PUBLIC_RECEIPT_CHANNEL_ID", "0"))
COMMUNITY_GROUP_ID = normalize_channel_id(os.getenv("COMMUNITY_GROUP_ID", "0"))
NOTI_GROUP_ID = normalize_channel_id(os.getenv("NOTI_GROUP_ID", "0"))
KPAY_GROUP_ID = normalize_channel_id(os.getenv("KPAY_GROUP_ID", "0"))
ORDER_GROUP_ID = normalize_channel_id(os.getenv("ORDER_GROUP_ID", "0"))

SHOP_NAME = os.getenv("SHOP_NAME", "AShop").strip() or "AShop"
ADMIN_NAME = os.getenv("ADMIN_NAME", "Admin").strip() or "Admin"
PARTNER_NAME = os.getenv("PARTNER_NAME", "Partner").strip() or "Partner"

ADMIN_DM_URL = os.getenv("ADMIN_DM_URL", "").strip()
ADMIN_HANDLE = os.getenv("ADMIN_HANDLE", "").strip() or _extract_handle_from_url(ADMIN_DM_URL)
PRICELIST_URL = os.getenv("PRICELIST_URL", "").strip()
REVIEW_POST_URL = os.getenv("REVIEW_POST_URL", "").strip()
FAQ_URL = os.getenv("FAQ_URL", "").strip()
BOT_LINK = os.getenv("BOT_LINK", "").strip()

TIKTOK_URL = os.getenv("TIKTOK_URL", "").strip()
DISCORD_URL = os.getenv("DISCORD_URL", "").strip()
FACEBOOK_URL = os.getenv("FACEBOOK_URL", "").strip()

BSHOP_API_BASE = (os.getenv("BSHOP_API_BASE", "https://api.bshopmyanmar.com") or "https://api.bshopmyanmar.com").strip().rstrip("/")
BSHOP_WHOLESALE_KEY = os.getenv("BSHOP_WHOLESALE_KEY", "").strip()
BSHOP_WHOLESALE_SECRET = os.getenv("BSHOP_WHOLESALE_SECRET", "").strip()

DB_PATH = os.getenv("DB_PATH", "ashop_orders.db").strip() or "ashop_orders.db"
WEB_API_PORT = int(os.getenv("WEB_API_PORT", "8000") or "8000")
MINIAPP_URL = os.getenv("MINIAPP_URL", "").strip()

DEFAULT_DONE_MESSAGE = (
    "Order လုပ်ဆောင်ပြီးပါပြီ ✔️ ဝယ်ယူအားပေးမှုအတွက်ကျေးဇူးတင်ပါတယ်ဗျ\n\n"
    "အဆင်ပြေရင်အောက်က ကြယ်လေးတွေနှိပ်ပြီး Review လေးပေးသွားနိုင်ပါတယ်ဗျ 👍\n\n"
    "❤️❤️❤️"
)

DEFAULT_GIFTCARD_ROBUX = 1000
DEFAULT_GIFTCARD_SALE = 62000
DEFAULT_GIFTCARD_COST = 53900

DEFAULT_PLUS_GUIDE = (
    "⚡ <b>Roblox Plus Transfer Guide</b>\n\n"
    "1️⃣ Group ဝင်စရာမလိုဘဲ ချက်ချင်းလက်ခံရရှိနိုင်သော နည်းလမ်းဖြစ်ပါသည်။\n"
    "2️⃣ မိမိ၏ Roblox Username နှင့် ဝယ်ယူလိုသော Robux ပမာဏကို ပို့ပေးပါ။\n"
    "3️⃣ ငွေလွှဲပြီးပါက Screenshot ပို့ပေးရုံဖြင့် မိနစ်ပိုင်းအတွင်း Robux ရရှိပါမည်။"
)

DEFAULT_ORDER_RECEIVED_NOTE = (
    "Order လက်ခံရရှိပါတယ်ဗျ၊ robux ထည့်ပြီးသွားရင်ပြန်ပြောပေးပါမယ်ဗျ၊ အချိန်အနည်းငယ်ကြာနိုင်ပါတယ်။"
)

DEFAULT_ORDER_HOLD_NOTE = (
    "ငွေလွှဲလက်ခံရရှိပြီးပါပြီဗျ၊ Roblox Account အချက်အလက်လေး စစ်ဆေးစရာရှိလို့ ခဏစောင့်ပေးပါနော် 🙏"
)

DEFAULT_PUBLIC_GREETING = (
    "<b>{shop_name} Robux Official</b>\n\n"
    "Robux ဝယ်ယူရန်နှင့် ဈေးနှုန်းမေးမြန်းရန် Admin ထံ တိုက်ရိုက်ဆက်သွယ်ပေးပါဗျ 👇"
)

DEFAULT_MAINTENANCE_MSG = (
    "🛠️ <b>{shop_name} Bot</b> ခေတ္တပြုပြင်နေပါသဖြင့် ခဏစောင့်ပေးပါနော် 🙏"
)

user_states = {}
admin_post_drafts = {}
admin_forward_cache = {}
pending_vouch_reviews = {}
user_spam_records = {}
spam_lock = asyncio.Lock()

# Throttle duplicate ops alerts: {(category, summary_prefix): last_sent_monotonic}
_ops_alert_throttle: dict[tuple[str, str], float] = {}

from contextlib import asynccontextmanager

# Unified MMT timezone helpers (always UTC+06:30 across bot, API, and DB)
def now_mmt() -> datetime.datetime:
    return datetime.datetime.now(MMT_TZ)


def now_mmt_iso() -> str:
    return datetime.datetime.now(MMT_TZ).isoformat()


def today_mmt_str() -> str:
    return datetime.datetime.now(MMT_TZ).strftime("%Y-%m-%d")


def parse_mmt(ts: str | None) -> datetime.datetime | None:
    """Parses ISO/SQLite timestamp strings into timezone-aware MMT_TZ datetimes."""
    s = str(ts or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.datetime.strptime(s[:len(fmt) + 2], fmt)
                break
            except ValueError:
                continue
        else:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=MMT_TZ)
    return dt.astimezone(MMT_TZ)


# Write-through in-memory cache for bot_config (eliminates repeated SQLite opens on hot paths)
_config_cache: dict[str, str] = {}
_config_cache_loaded: bool = False
_config_cache_db_path: str = ""


def invalidate_config_cache() -> None:
    global _config_cache_loaded, _config_cache_db_path
    _config_cache.clear()
    _config_cache_loaded = False
    _config_cache_db_path = ""


@asynccontextmanager
async def open_db(path: str | None = None):
    """Opens SQLite connection with consistent WAL/NORMAL/busy_timeout PRAGMAs."""
    target = path or DB_PATH
    async with aiosqlite.connect(target) as db:
        await db.execute("PRAGMA synchronous = NORMAL")
        await db.execute("PRAGMA busy_timeout = 5000")
        yield db


def prune_runtime_caches(max_keys: int = 500, ttl_sec: float = 1800.0) -> None:
    """Evicts stale entries from unbounded in-memory dicts to keep 1 GB VPS RAM low."""
    now_ts = time.time()
    # Prune spam records older than 2 minutes
    cutoff_spam = now_ts - 120.0
    for uid in list(user_spam_records.keys()):
        recs = [t for t in user_spam_records.get(uid, []) if t >= cutoff_spam]
        if recs:
            user_spam_records[uid] = recs
        else:
            user_spam_records.pop(uid, None)
    # Cap forward cache
    if len(admin_forward_cache) > max_keys:
        overflow = len(admin_forward_cache) - max_keys
        for k in list(admin_forward_cache.keys())[:overflow]:
            admin_forward_cache.pop(k, None)
    # Cap pending vouch reviews older than 1h
    for cid, st in list(pending_vouch_reviews.items()):
        if isinstance(st, dict) and st.get("expires_at", 0) and now_ts - float(st.get("expires_at", 0)) > ttl_sec:
            pending_vouch_reviews.pop(cid, None)


_active_telegram_bot = None


def set_telegram_bot(bot) -> None:
    """Registers the active python-telegram-bot instance for in-process Mini App API dispatches."""
    global _active_telegram_bot
    _active_telegram_bot = bot


def get_telegram_bot():
    return _active_telegram_bot


# ==========================================
# PREMIUM EMOJI PARSER (:name_1234567890:)
# ==========================================
def render_custom_emojis(text: str) -> str:
    if not text:
        return ""
    return re.sub(
        r":(?:[a-zA-Z0-9_]+_)?(\d{15,22}):",
        r"<tg-emoji emoji-id='\1'>✨</tg-emoji>",
        text
    )


def extract_first_url(text: str) -> str:
    m = re.search(r"(https?://\S+)", text or "")
    return m.group(1) if m else REVIEW_POST_URL


# ==========================================
# ASYNC DATABASE INITIALIZATION & MIGRATION
# ==========================================
async def init_db(application: Application = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode = WAL")
        await db.execute("PRAGMA synchronous = NORMAL")
        await db.execute("PRAGMA busy_timeout = 5000")
        await db.execute('''
            CREATE TABLE IF NOT EXISTS orders (
                ref_id TEXT PRIMARY KEY,
                customer TEXT,
                roblox_user TEXT,
                robux_amount INTEGER,
                sale_price INTEGER,
                cost_price INTEGER,
                profit INTEGER,
                start_time TEXT,
                end_time TEXT,
                duration_seconds INTEGER,
                status TEXT,
                method TEXT DEFAULT 'GROUP',
                paid_to TEXT DEFAULT 'ME',
                settled INTEGER DEFAULT 1,
                receipt_file_id TEXT,
                customer_chat_id INTEGER,
                customer_bconn_id TEXT,
                kpay_txn_id TEXT,
                own_stock INTEGER DEFAULT 0,
                delivered_robux INTEGER DEFAULT 0,
                first_done_time TEXT,
                source TEXT DEFAULT 'TELEGRAM',
                exclude_timer INTEGER DEFAULT 0,
                prev_status TEXT,
                prev_delivered_robux INTEGER,
                supplier TEXT DEFAULT 'LOCAL',
                supplier_order_number TEXT,
                supplier_status TEXT,
                supplier_error TEXT,
                idempotency_key TEXT,
                supplier_sent_robux INTEGER DEFAULT 0,
                checkout_id TEXT,
                giftcard_code TEXT
            )
        ''')

        cursor = await db.execute("PRAGMA table_info(orders)")
        columns = [row[1] for row in await cursor.fetchall()]
        if "method" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN method TEXT DEFAULT 'GROUP'")
            await db.execute("UPDATE orders SET method = 'GROUP' WHERE method IS NULL OR method = ''")
        if "paid_to" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN paid_to TEXT DEFAULT 'ME'")
            await db.execute("UPDATE orders SET paid_to = 'ME' WHERE paid_to IS NULL OR paid_to = ''")
        if "settled" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN settled INTEGER DEFAULT 1")
            await db.execute("UPDATE orders SET settled = 1 WHERE settled IS NULL")
        if "receipt_file_id" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN receipt_file_id TEXT")
        if "customer_chat_id" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN customer_chat_id INTEGER")
        if "customer_bconn_id" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN customer_bconn_id TEXT")
        if "kpay_txn_id" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN kpay_txn_id TEXT")
        if "own_stock" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN own_stock INTEGER DEFAULT 0")
            await db.execute("UPDATE orders SET own_stock = 0 WHERE own_stock IS NULL")
        if "delivered_robux" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN delivered_robux INTEGER DEFAULT 0")
            await db.execute("UPDATE orders SET delivered_robux = CASE WHEN status = 'COMPLETED' THEN robux_amount ELSE 0 END WHERE delivered_robux IS NULL")
        if "first_done_time" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN first_done_time TEXT")
        if "source" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN source TEXT DEFAULT 'TELEGRAM'")
            await db.execute("UPDATE orders SET source = 'TELEGRAM' WHERE source IS NULL OR source = ''")
        if "exclude_timer" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN exclude_timer INTEGER DEFAULT 0")
            await db.execute("UPDATE orders SET exclude_timer = 0 WHERE exclude_timer IS NULL")
        if "prev_status" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN prev_status TEXT")
        if "prev_delivered_robux" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN prev_delivered_robux INTEGER")
        if "supplier" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN supplier TEXT DEFAULT 'LOCAL'")
            await db.execute("UPDATE orders SET supplier = 'LOCAL' WHERE supplier IS NULL OR supplier = ''")
        if "supplier_order_number" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN supplier_order_number TEXT")
        if "supplier_status" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN supplier_status TEXT")
        if "supplier_error" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN supplier_error TEXT")
        if "idempotency_key" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN idempotency_key TEXT")
        if "supplier_sent_robux" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN supplier_sent_robux INTEGER DEFAULT 0")
            await db.execute("UPDATE orders SET supplier_sent_robux = 0 WHERE supplier_sent_robux IS NULL")
        if "checkout_id" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN checkout_id TEXT")
        if "giftcard_code" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN giftcard_code TEXT")
        if "bf_account_id" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN bf_account_id INTEGER")
        if "bf_account_code" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN bf_account_code TEXT DEFAULT ''")
        if "bf_title" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN bf_title TEXT DEFAULT ''")
        if "bf_credentials_json" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN bf_credentials_json TEXT DEFAULT ''")
        if "warranty_tier" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN warranty_tier TEXT DEFAULT 'none'")
        if "warranty_fee_mmk" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN warranty_fee_mmk INTEGER DEFAULT 0")
        if "warranty_expires_at" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN warranty_expires_at TEXT DEFAULT ''")
        if "paused_at" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN paused_at TEXT")
        if "paused_seconds" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN paused_seconds INTEGER DEFAULT 0")
            await db.execute("UPDATE orders SET paused_seconds = 0 WHERE paused_seconds IS NULL")
        if "kpay_txn_ids_json" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN kpay_txn_ids_json TEXT DEFAULT '[]'")
        if "receipt_file_ids_json" not in columns:
            await db.execute("ALTER TABLE orders ADD COLUMN receipt_file_ids_json TEXT DEFAULT '[]'")

        await db.execute('''
            CREATE TABLE IF NOT EXISTS reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ref_id TEXT,
                tg_user_id INTEGER,
                username TEXT,
                full_name TEXT,
                stars INTEGER NOT NULL,
                review_text TEXT DEFAULT '',
                is_public INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            )
        ''')

        await db.execute('''
            CREATE TABLE IF NOT EXISTS customers (
                tg_user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                roblox_usernames TEXT DEFAULT '',
                total_orders INTEGER DEFAULT 0,
                total_robux INTEGER DEFAULT 0,
                total_spent_mmk INTEGER DEFAULT 0,
                first_order_at TEXT,
                last_order_at TEXT,
                has_vouched INTEGER DEFAULT 0,
                vouch_count INTEGER DEFAULT 0,
                vouch_stars INTEGER DEFAULT 0,
                vouch_text TEXT DEFAULT '',
                last_vouched_at TEXT
            )
        ''')

        c_cur = await db.execute("PRAGMA table_info(customers)")
        c_cols = [row[1] for row in await c_cur.fetchall()]
        if "vouch_count" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN vouch_count INTEGER DEFAULT 0")
        if "last_vouched_at" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN last_vouched_at TEXT")
        if "a_coins" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN a_coins INTEGER DEFAULT 0")
        if "referred_by" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN referred_by INTEGER DEFAULT 0")
        if "referral_rewarded" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN referral_rewarded INTEGER DEFAULT 0")
        if "wallet_balance_mmk" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN wallet_balance_mmk INTEGER DEFAULT 0")
        if "wallet_lifetime_topup_mmk" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN wallet_lifetime_topup_mmk INTEGER DEFAULT 0")
        if "wallet_lifetime_spent_mmk" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN wallet_lifetime_spent_mmk INTEGER DEFAULT 0")
        if "custom_display_name" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN custom_display_name TEXT DEFAULT ''")
        if "hide_from_leaderboard" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN hide_from_leaderboard INTEGER DEFAULT 0")
        if "created_at" not in c_cols:
            await db.execute("ALTER TABLE customers ADD COLUMN created_at TEXT DEFAULT ''")
        now_backfill_iso = datetime.datetime.now(MMT_TZ).isoformat()
        await db.execute(
            "UPDATE customers SET created_at = COALESCE(NULLIF(first_order_at, ''), ?) WHERE created_at IS NULL OR created_at = ''",
            (now_backfill_iso,),
        )

        await db.execute('''
            CREATE TABLE IF NOT EXISTS wallet_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tg_user_id INTEGER NOT NULL,
                delta_mmk INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                tx_type TEXT NOT NULL,
                ref_id TEXT DEFAULT '',
                note TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        ''')
        await db.execute("CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user ON wallet_ledger (tg_user_id, id DESC)")
        await db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_ledger_idemp
            ON wallet_ledger (tx_type, UPPER(ref_id))
            WHERE ref_id != '' AND tx_type IN (
                'TOPUP', 'CHANGE_CREDIT', 'REVIEW_CASHBACK',
                'REFERRAL_CASHBACK', 'REFERRAL_WELCOME',
                'CHECKOUT_CANCEL_REFUND', 'CHECKOUT_EXPIRED_REFUND',
                'CHECKOUT_REJECT_REFUND', 'CHECKOUT_BF_FAILED_REFUND',
                'CHECKOUT_BF_SOLD_REFUND', 'ORDER_PAY'
            )
            """
        )

        await db.execute('''
            CREATE TABLE IF NOT EXISTS wallet_topups (
                topup_id TEXT PRIMARY KEY,
                tg_user_id INTEGER NOT NULL,
                tg_username TEXT DEFAULT '',
                tg_full_name TEXT DEFAULT '',
                amount_mmk INTEGER NOT NULL,
                paid_to TEXT DEFAULT 'FRIEND',
                kpay_name_snapshot TEXT DEFAULT '',
                kpay_phone_snapshot TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'AWAITING_PAYMENT',
                receipt_file_id TEXT DEFAULT '',
                receipt_sha256 TEXT DEFAULT '',
                resolved_txn_id TEXT DEFAULT '',
                qr_raw TEXT DEFAULT '',
                verification_json TEXT DEFAULT '{}',
                ops_message_id INTEGER,
                ops_chat_id INTEGER,
                reviewed_by INTEGER,
                review_note TEXT DEFAULT '',
                client_request_id TEXT DEFAULT '',
                is_receipt_active INTEGER DEFAULT 1,
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        ''')
        await db.execute("CREATE INDEX IF NOT EXISTS idx_wallet_topups_user_status ON wallet_topups (tg_user_id, status)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_wallet_topups_hash ON wallet_topups (receipt_sha256) WHERE receipt_sha256 != ''")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_wallet_topups_txn ON wallet_topups (resolved_txn_id) WHERE resolved_txn_id != ''")
        await db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_topups_req
            ON wallet_topups (tg_user_id, client_request_id)
            WHERE client_request_id != ''
            """
        )

        await db.execute('''
            CREATE TABLE IF NOT EXISTS a_coins_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tg_user_id INTEGER NOT NULL,
                delta INTEGER NOT NULL,
                balance_after INTEGER NOT NULL,
                reason TEXT NOT NULL,
                ref_id TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        ''')
        await db.execute("CREATE INDEX IF NOT EXISTS idx_acoins_user ON a_coins_ledger (tg_user_id, id)")

        await db.execute('''
            CREATE TABLE IF NOT EXISTS support_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ref_id TEXT NOT NULL,
                tg_user_id INTEGER NOT NULL,
                sender_role TEXT NOT NULL,
                sender_name TEXT DEFAULT '',
                text TEXT NOT NULL,
                tg_msg_id INTEGER DEFAULT 0,
                read_by_admin INTEGER DEFAULT 0,
                read_by_buyer INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
        ''')
        await db.execute("CREATE INDEX IF NOT EXISTS idx_support_ref ON support_messages (ref_id, id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_support_user ON support_messages (tg_user_id, id)")

        # One-time startup backfill from historical completed orders with customer_chat_id
        cnt_cur = await db.execute("SELECT COUNT(*) FROM customers")
        cust_count = (await cnt_cur.fetchone())[0]
        if cust_count == 0:
            ord_cur = await db.execute('''
                SELECT customer_chat_id, customer, roblox_user, robux_amount, sale_price, start_time, end_time
                FROM orders
                WHERE status = 'COMPLETED' AND customer_chat_id IS NOT NULL AND customer_chat_id > 0
                ORDER BY start_time ASC
            ''')
            hist_rows = await ord_cur.fetchall()
            agg: dict[int, dict] = {}
            for uid, cust_handle, rblx_raw, rbx_amt, sale_mmk, st_t, end_t in hist_rows:
                rec = agg.get(uid)
                if not rec:
                    rec = {
                        "username": "",
                        "rblx_list": [],
                        "total_orders": 0,
                        "total_robux": 0,
                        "total_spent_mmk": 0,
                        "first_order_at": st_t,
                        "last_order_at": end_t or st_t,
                    }
                    agg[uid] = rec
                if cust_handle and cust_handle.lower() != "unknown" and not cust_handle.isdigit():
                    rec["username"] = cust_handle.lstrip("@")
                for rn in extract_clean_roblox_names(rblx_raw or ""):
                    if rn.lower() not in [x.lower() for x in rec["rblx_list"]]:
                        rec["rblx_list"].append(rn)
                rec["total_orders"] += 1
                rec["total_robux"] += int(rbx_amt or 0)
                rec["total_spent_mmk"] += int(sale_mmk or 0)
                if st_t and (not rec["first_order_at"] or st_t < rec["first_order_at"]):
                    rec["first_order_at"] = st_t
                latest_t = end_t or st_t
                if latest_t and (not rec["last_order_at"] or latest_t > rec["last_order_at"]):
                    rec["last_order_at"] = latest_t

            for uid, rec in agg.items():
                await db.execute('''
                    INSERT OR IGNORE INTO customers (
                        tg_user_id, username, full_name, roblox_usernames,
                        total_orders, total_robux, total_spent_mmk,
                        first_order_at, last_order_at, has_vouched, vouch_count
                    ) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, 0, 0)
                ''', (
                    uid,
                    rec["username"],
                    ", ".join(rec["rblx_list"]),
                    rec["total_orders"],
                    rec["total_robux"],
                    rec["total_spent_mmk"],
                    rec["first_order_at"],
                    rec["last_order_at"],
                ))

        await db.execute('''
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                lang TEXT
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS bot_config (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS custom_buttons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                url TEXT
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS admins (
                user_id INTEGER PRIMARY KEY,
                label TEXT DEFAULT '',
                enabled INTEGER DEFAULT 1,
                added_by INTEGER DEFAULT 0,
                added_at TEXT NOT NULL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS debt_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT,
                actor_id INTEGER,
                event_type TEXT,
                ref_id TEXT,
                delta INTEGER,
                balance_before INTEGER,
                balance_after INTEGER,
                note TEXT
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS miniapp_catalog (
                product_id TEXT PRIMARY KEY,
                category_id TEXT NOT NULL,
                category_name_en TEXT NOT NULL,
                category_name_my TEXT NOT NULL,
                title_en TEXT NOT NULL,
                title_my TEXT NOT NULL,
                method TEXT NOT NULL,
                badge_en TEXT DEFAULT '',
                badge_my TEXT DEFAULT '',
                in_stock INTEGER DEFAULT 1,
                sort_order INTEGER DEFAULT 0,
                icon_key TEXT DEFAULT 'robux-coin'
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS miniapp_checkouts (
                checkout_id TEXT PRIMARY KEY,
                tg_user_id INTEGER NOT NULL,
                tg_username TEXT DEFAULT '',
                tg_full_name TEXT DEFAULT '',
                status TEXT NOT NULL,
                quoted_total_mmk INTEGER NOT NULL,
                paid_to TEXT NOT NULL,
                kpay_name_snapshot TEXT DEFAULT '',
                kpay_phone_snapshot TEXT DEFAULT '',
                items_json TEXT NOT NULL,
                verification_summary_json TEXT DEFAULT '{}',
                ops_message_id INTEGER,
                ops_chat_id INTEGER,
                reviewed_by INTEGER,
                review_note TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS miniapp_receipts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checkout_id TEXT NOT NULL,
                tg_user_id INTEGER NOT NULL,
                image_sha256 TEXT NOT NULL,
                tg_file_id TEXT DEFAULT '',
                qr_raw TEXT DEFAULT '',
                qr_txn_id TEXT,
                qr_amount_mmk INTEGER,
                ocr_txn_id TEXT,
                ocr_amount_mmk INTEGER,
                ocr_raw TEXT DEFAULT '',
                resolved_txn_id TEXT,
                resolved_amount_mmk INTEGER,
                verify_status TEXT DEFAULT 'UNREADABLE',
                warning_flags TEXT DEFAULT '[]',
                is_active INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS miniapp_saved_roblox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tg_user_id INTEGER NOT NULL,
                roblox_username TEXT NOT NULL,
                roblox_user_id INTEGER,
                avatar_url TEXT DEFAULT '',
                last_used_at TEXT NOT NULL,
                UNIQUE(tg_user_id, roblox_username)
            )
        ''')
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ma_checkouts_user_status ON miniapp_checkouts (tg_user_id, status)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ma_receipts_checkout ON miniapp_receipts (checkout_id, is_active)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ma_receipts_sha ON miniapp_receipts (image_sha256, is_active)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ma_receipts_txn ON miniapp_receipts (resolved_txn_id, is_active)")

        ma_cols = {r[1] for r in await (await db.execute("PRAGMA table_info(miniapp_checkouts)")).fetchall()}
        if "business_connection_id" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN business_connection_id TEXT DEFAULT ''")
        if "source" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN source TEXT DEFAULT 'MINIAPP'")
        if "a_coins_used" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN a_coins_used INTEGER DEFAULT 0")
        if "promo_code" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN promo_code TEXT DEFAULT ''")
        if "wallet_used_mmk" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN wallet_used_mmk INTEGER DEFAULT 0")
        if "overpayment_credited_mmk" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN overpayment_credited_mmk INTEGER DEFAULT 0")
        if "client_request_id" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN client_request_id TEXT DEFAULT ''")
        if "bf_hold_account_ids_json" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN bf_hold_account_ids_json TEXT DEFAULT '[]'")
        if "bf_hold_expires_at" not in ma_cols:
            await db.execute("ALTER TABLE miniapp_checkouts ADD COLUMN bf_hold_expires_at TEXT DEFAULT ''")
        await db.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_ma_checkouts_req
            ON miniapp_checkouts (tg_user_id, client_request_id)
            WHERE client_request_id != ''
            """
        )
        try:
            await db.execute(
                """
                DELETE FROM reviews
                WHERE ref_id IS NOT NULL AND ref_id != ''
                  AND id NOT IN (
                      SELECT MAX(id) FROM reviews
                      WHERE ref_id IS NOT NULL AND ref_id != ''
                      GROUP BY UPPER(ref_id)
                  )
                """
            )
            await db.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_reviews_ref_unique
                ON reviews (UPPER(ref_id))
                WHERE ref_id IS NOT NULL AND ref_id != ''
                """
            )
        except Exception as exc_rev_idx:
            print(f"[DB INIT] reviews unique index note: {exc_rev_idx}")

        await db.execute('''
            CREATE TABLE IF NOT EXISTS dm_sessions (
                tg_user_id INTEGER PRIMARY KEY,
                business_connection_id TEXT DEFAULT '',
                state TEXT DEFAULT 'IDLE',
                draft_json TEXT DEFAULT '{}',
                last_welcome_at TEXT DEFAULT '',
                paused_until TEXT DEFAULT '',
                active_menu_msg_id INTEGER,
                updated_at TEXT NOT NULL
            )
        ''')

        await db.execute('''
            CREATE TABLE IF NOT EXISTS collab_dm_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                sender_name TEXT DEFAULT '',
                direction TEXT NOT NULL,
                text TEXT DEFAULT '',
                message_id INTEGER DEFAULT 0,
                business_connection_id TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        ''')
        await db.execute("CREATE INDEX IF NOT EXISTS idx_collab_dm_chat_id ON collab_dm_messages (chat_id, id)")
        # Secondary indexes for fast order lookups, expiry sweeps, debt, and KPay dedup
        await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_status_start ON orders (status, start_time)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_supplier_status ON orders (supplier, status)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_kpay_txn ON orders (kpay_txn_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_cust_status_start ON orders (customer_chat_id, status, start_time DESC)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_checkout_id ON orders (checkout_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_orders_start_time ON orders (start_time)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_ma_checkouts_status_exp ON miniapp_checkouts (status, expires_at)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_wt_topups_status_exp ON wallet_topups (status, expires_at)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_customers_uname_low ON customers (LOWER(username))")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_reviews_tg_uid ON reviews (tg_user_id)")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_reviews_pub_created ON reviews (is_public, created_at)")

        catalog_seeds = [
            ('robux-plus', 'robux', 'Robux', 'Robux', 'Roblox Plus Transfer', 'Roblox Plus Transfer', 'PLUS', 'Instant • 1–5 min', 'အမြန် • ၁–၅ မိနစ်', 1, 10, 'robux-coin'),
            ('robux-group', 'robux', 'Robux', 'Robux', 'Robux Group Payout', 'Robux Group Payout', 'GROUP', 'Lowest Rate • 15d Group', 'အသက်သာဆုံး • ၁၅ ရက် Group', 1, 20, 'robux-coin'),
            ('robux-giftcard', 'robux', 'Robux', 'Robux', '$10 Roblox Gift Card', '$10 Roblox Gift Card', 'GIFTCARD', 'Global Code • 10–30 min', 'တရားဝင်ကုဒ် • ၁၀–၃၀ မိနစ်', 1, 30, 'roblox-mark'),
        ]
        await db.executemany('''
            INSERT OR IGNORE INTO miniapp_catalog (
                product_id, category_id, category_name_en, category_name_my,
                title_en, title_my, method, badge_en, badge_my, in_stock, sort_order, icon_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', catalog_seeds)

        # Seed default custom buttons only for non-empty valid URLs
        cursor = await db.execute("SELECT COUNT(*) FROM custom_buttons")
        row = await cursor.fetchone()
        if row and row[0] == 0:
            candidate_btns = [
                ("💰 Robux ဈေးနှုန်း", PRICELIST_URL),
                ("💬 Reviews", REVIEW_POST_URL),
                ("🛒 Buy Now", ADMIN_DM_URL),
            ]
            default_btns = [(n, u) for n, u in candidate_btns if is_valid_http_url(u)]
            if default_btns:
                await db.executemany("INSERT INTO custom_buttons (name, url) VALUES (?, ?)", default_btns)

        default_configs = [
            ('shop_name', SHOP_NAME),
            ('admin_name', ADMIN_NAME),
            ('admin_handle', ADMIN_HANDLE),
            ('admin_dm_url', ADMIN_DM_URL),
            ('tier1_rate', '59'),
            ('tier2_rate', '58'),
            ('tier3_rate', '57'),
            ('plus_buy_rate', '46'),
            ('gp_sell_rate', '46'),
            ('gp_buy_rate', '36'),
            ('gc_10_sell', str(DEFAULT_GIFTCARD_SALE)),
            ('gc_10_buy', str(DEFAULT_GIFTCARD_COST)),
            ('toggle_gc_available', '1'),
            ('vouch_comment_count', '400'),
            ('friend_tg_id', str(FRIEND_USER_ID)),
            ('friend_business_conn_id', ''),
            ('partner_balance_offset', '0'),
            ('friend_kpay_name', PARTNER_NAME),
            ('my_kpay_name', ADMIN_NAME),
            ('order_done_text', DEFAULT_DONE_MESSAGE),
            ('plus_guide_text', DEFAULT_PLUS_GUIDE),
            ('dm_order_received_text', DEFAULT_ORDER_RECEIVED_NOTE),
            ('dm_order_hold_text', DEFAULT_ORDER_HOLD_NOTE),
            ('dm_public_greeting_text', DEFAULT_PUBLIC_GREETING),
            ('dm_maintenance_text', DEFAULT_MAINTENANCE_MSG),
            ('toggle_plus_tiered', '1'),
            ('toggle_partner_ledger', '1'),
            ('toggle_own_stock', '0'),
            ('toggle_auto_dispatch_friend', '1'),
            ('toggle_auto_dispatch_gp_friend', '0'),
            ('toggle_partner_can_complete', '0'),
            ('toggle_dm_order_receipt', '1'),
            ('toggle_dm_done_message', '1'),
            ('vouch_group_id', str(COMMUNITY_GROUP_ID) if COMMUNITY_GROUP_ID else '0'),
            ('vouch_post_msg_id', '0'),
            ('vouch_post_url', REVIEW_POST_URL),
            ('noti_group_id', str(NOTI_GROUP_ID) if NOTI_GROUP_ID else '0'),
            ('toggle_noti_alerts', '1'),
            ('kpay_group_id', str(KPAY_GROUP_ID) if KPAY_GROUP_ID else '0'),
            ('toggle_kpay_group', '1' if KPAY_GROUP_ID else '0'),
            ('order_group_id', str(ORDER_GROUP_ID) if ORDER_GROUP_ID else '0'),
            ('order_group_title', ''),
            ('toggle_order_group', '1' if ORDER_GROUP_ID else '0'),
            ('warn_max_robux', '10000'),
            ('warn_rate_tolerance_pct', '20'),
            ('default_payment_collector', 'FRIEND'),
            ('post_channel_id', str(POST_CHANNEL_ID)),
            ('test_channel_id', str(TEST_CHANNEL_ID)),
            ('toggle_maintenance', '0'),
            ('toggle_public_receipts', '1'),
            ('toggle_forward_to_log', '1'),
            ('friend_kpay_phone', ''),
            ('my_kpay_phone', ''),
            ('friend_kpay_qr_file_id', ''),
            ('my_kpay_qr_file_id', ''),
            ('miniapp_url', MINIAPP_URL),
            ('toggle_miniapp_enabled', '1'),
            ('toggle_plus_in_stock', '1'),
            ('toggle_gp_in_stock', '1'),
            ('stock_qty_plus', '-1'),
            ('stock_qty_gp', '-1'),
            ('stock_qty_gc', '-1'),
            ('auto_backup_enabled', '1'),
            ('auto_backup_interval_hours', '6'),
            ('auto_backup_keep_count', '14'),
            ('stale_checkout_alert_mins', '20'),
            ('stale_order_alert_mins', '90'),
            ('partner_balance_mmk', '0'),
            ('bshop_low_balance_mmk', '15000'),
            ('bshop_low_balance_notified', '0'),
            ('bshop_last_tx_id', ''),
            ('my_kpay_match_names', 'Mg Wai Yan Phyo'),
            ('friend_kpay_match_names', 'Sitt Nyein Aung'),
            ('my_kpay_last4', '2010'),
            ('friend_kpay_last4', '1232'),
            ('collab_dm_user_id', ''),
            ('collab_business_conn_id', ''),
            ('support_group_id', '0'),
            ('review_channel_id', '0'),
            ('review_reward_coins', '300'),
            ('referral_reward_coins', '500'),
            ('roblox_group_ids', ''),
            ('bf_markup_mmk', '0'),
        ]
        for k, v in default_configs:
            await db.execute("INSERT OR IGNORE INTO bot_config (key, value) VALUES (?, ?)", (k, v))

        # Ensure idx_wallet_ledger_idemp covers Blox Fruits + instant checkout refund tx_types
        bf_idx_mig = await (await db.execute("SELECT value FROM bot_config WHERE key = 'wallet_idemp_bf_v2'")).fetchone()
        if not bf_idx_mig or bf_idx_mig[0] != '1':
            await db.execute("DROP INDEX IF EXISTS idx_wallet_ledger_idemp")
            await db.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_ledger_idemp
                ON wallet_ledger (tx_type, UPPER(ref_id))
                WHERE ref_id != '' AND tx_type IN (
                    'TOPUP', 'CHANGE_CREDIT', 'REVIEW_CASHBACK',
                    'REFERRAL_CASHBACK', 'REFERRAL_WELCOME',
                    'CHECKOUT_CANCEL_REFUND', 'CHECKOUT_EXPIRED_REFUND',
                    'CHECKOUT_REJECT_REFUND', 'CHECKOUT_BF_FAILED_REFUND',
                    'CHECKOUT_BF_SOLD_REFUND', 'CHECKOUT_INSTANT_FAILED_REFUND',
                    'ORDER_PAY'
                )
                """
            )
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('wallet_idemp_bf_v2', '1')")

        # One-time Partner Debt v2 migration: fold legacy unsettled orders + offset into running partner_balance_mmk
        p_mig = await (await db.execute("SELECT value FROM bot_config WHERE key = 'partner_balance_v2'")).fetchone()
        if not p_mig or p_mig[0] != '1':
            off_row = await (await db.execute("SELECT value FROM bot_config WHERE key = 'partner_balance_offset'")).fetchone()
            try:
                legacy_off = int(round(float((off_row[0] if off_row else "0") or 0)))
            except ValueError:
                legacy_off = 0
            f_row = await (await db.execute('''
                SELECT COALESCE(SUM(
                    CASE WHEN COALESCE(own_stock, 0) = 1 THEN sale_price
                         ELSE (sale_price - cost_price)
                    END
                ), 0)
                FROM orders
                WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0
                  AND COALESCE(paid_to, 'ME') = 'FRIEND'
            ''')).fetchone()
            m_row = await (await db.execute('''
                SELECT COALESCE(SUM(
                    CASE WHEN COALESCE(own_stock, 0) = 1 THEN 0
                         ELSE cost_price
                    END
                ), 0)
                FROM orders
                WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0
                  AND COALESCE(paid_to, 'ME') = 'ME'
            ''')).fetchone()
            live_bal = int(legacy_off) + int((f_row[0] if f_row else 0) or 0) - int((m_row[0] if m_row else 0) or 0)
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_mmk', ?)", (str(live_bal),))
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_offset', '0')")
            await db.execute("UPDATE orders SET settled = 1 WHERE COALESCE(settled, 0) = 0")
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_v2', '1')")

        # One-time A-Coins -> AShop Wallet MMK migration (idempotent)
        mig_row = await (await db.execute("SELECT value FROM bot_config WHERE key = 'wallet_migrated_v1'")).fetchone()
        if not mig_row or mig_row[0] != '1':
            await db.execute(
                """
                UPDATE customers
                SET wallet_balance_mmk = COALESCE(a_coins, 0)
                WHERE COALESCE(wallet_balance_mmk, 0) = 0 AND COALESCE(a_coins, 0) > 0
                """
            )
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('wallet_migrated_v1', '1')")

        # Populate dynamic admin runtime cache from SQLite
        adm_cur = await db.execute("SELECT user_id FROM admins WHERE enabled = 1")
        adm_rows = await adm_cur.fetchall()
        _dynamic_admin_ids.clear()
        for (aid,) in adm_rows:
            if aid and int(aid) > 0:
                _dynamic_admin_ids.add(int(aid))

        await db.commit()
        invalidate_config_cache()


async def _ensure_config_cache() -> dict[str, str]:
    global _config_cache_loaded, _config_cache_db_path
    if _config_cache_loaded and _config_cache_db_path == DB_PATH:
        return _config_cache
    async with open_db() as db:
        cur = await db.execute("SELECT key, value FROM bot_config")
        rows = await cur.fetchall()
    _config_cache.clear()
    for k, v in rows:
        _config_cache[str(k)] = str(v) if v is not None else ""
    _config_cache_loaded = True
    _config_cache_db_path = DB_PATH
    return _config_cache


async def get_config(key: str, default: str = "") -> str:
    cache = await _ensure_config_cache()
    if key in cache:
        return cache[key]
    async with open_db() as db:
        cursor = await db.execute("SELECT value FROM bot_config WHERE key = ?", (key,))
        row = await cursor.fetchone()
    if row:
        val = str(row[0]) if row[0] is not None else ""
        cache[key] = val
        return val
    return default


async def set_config(key: str, value: str):
    sval = str(value)
    async with open_db() as db:
        await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES (?, ?)", (key, sval))
        await db.commit()
    if _config_cache_loaded and _config_cache_db_path == DB_PATH:
        _config_cache[key] = sval


async def is_feature_enabled(key: str, default: str = '1') -> bool:
    val = await get_config(key, default)
    return val == '1'


async def get_user_lang(user_id: int) -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT lang FROM user_settings WHERE user_id = ?", (user_id,))
        row = await cursor.fetchone()
        return row[0] if row else "MM"


async def set_user_lang(user_id: int, lang: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO user_settings (user_id, lang) VALUES (?, ?)", (user_id, lang))
        await db.commit()


# ==========================================
# CONFIGURABLE IDENTITY & GROUP TARGETS
# ==========================================
async def get_shop_name() -> str:
    val = (await get_config('shop_name', SHOP_NAME)).strip()
    return val or SHOP_NAME


async def get_admin_name() -> str:
    val = (await get_config('admin_name', '')).strip()
    if val:
        return val
    kpay_me = (await get_config('my_kpay_name', ADMIN_NAME)).strip()
    return kpay_me or ADMIN_NAME


async def get_partner_name() -> str:
    val = (await get_config('friend_kpay_name', PARTNER_NAME)).strip()
    return val or PARTNER_NAME


async def get_admin_dm_url() -> str:
    val = (await get_config('admin_dm_url', ADMIN_DM_URL)).strip()
    return val or ADMIN_DM_URL


async def get_admin_handle() -> str:
    val = (await get_config('admin_handle', ADMIN_HANDLE)).strip()
    if val:
        return val if val.startswith("@") else f"@{val}"
    dm_url = await get_admin_dm_url()
    return _extract_handle_from_url(dm_url)


async def get_kpay_label(paid_to: str) -> str:
    if paid_to == "FRIEND":
        return await get_partner_name()
    return (await get_config('my_kpay_name', ADMIN_NAME)).strip() or ADMIN_NAME


async def get_kpay_collector_match_names() -> tuple[list[str], list[str]]:
    """Returns configured (my_names, friend_names) lists for KPay Transfer To auto-detection."""
    def _split_names(raw: str) -> list[str]:
        return [part.strip() for part in str(raw or "").split(",") if part.strip()]

    my_names = _split_names(await get_config("my_kpay_match_names", "Mg Wai Yan Phyo"))
    my_cfg = (await get_config("my_kpay_name", "")).strip()
    if my_cfg and my_cfg.lower() not in ("me", "admin", "n/a") and my_cfg not in my_names:
        my_names.append(my_cfg)
    if not my_names:
        my_names = ["Mg Wai Yan Phyo"]

    friend_names = _split_names(await get_config("friend_kpay_match_names", "Sitt Nyein Aung"))
    fr_cfg = (await get_config("friend_kpay_name", "")).strip()
    if fr_cfg and fr_cfg.lower() not in ("friend", "partner", "n/a") and fr_cfg not in friend_names:
        friend_names.append(fr_cfg)
    if not friend_names:
        friend_names = ["Sitt Nyein Aung"]

    return my_names, friend_names


async def get_kpay_collector_last4() -> tuple[str, str]:
    """Returns expected KPay masked phone last-4 digits for (ME, FRIEND)."""
    my_raw = await get_config("my_kpay_last4", "2010")
    fr_raw = await get_config("friend_kpay_last4", "1232")
    my_digits = re.sub(r"[^\d]", "", str(my_raw or ""))[-4:]
    fr_digits = re.sub(r"[^\d]", "", str(fr_raw or ""))[-4:]
    return my_digits, fr_digits


def _parse_int_chat_id(raw: str) -> int:
    s = str(raw or "").strip()
    if not s or s == "0":
        return 0
    if s.startswith("-") and s[1:].isdigit():
        return int(s)
    if s.isdigit():
        return int(s)
    return 0


async def get_noti_group_id() -> int:
    raw = await get_config('noti_group_id', str(NOTI_GROUP_ID) if NOTI_GROUP_ID else '0')
    cid = _parse_int_chat_id(raw)
    if cid != 0:
        return cid
    return _parse_int_chat_id(str(NOTI_GROUP_ID))


async def get_kpay_group_id() -> int:
    raw = await get_config('kpay_group_id', str(KPAY_GROUP_ID) if KPAY_GROUP_ID else '0')
    cid = _parse_int_chat_id(raw)
    if cid != 0:
        return cid
    return _parse_int_chat_id(str(KPAY_GROUP_ID))


async def get_order_group_id() -> int:
    raw = await get_config('order_group_id', str(ORDER_GROUP_ID) if ORDER_GROUP_ID else '0')
    cid = _parse_int_chat_id(raw)
    if cid != 0:
        return cid
    return _parse_int_chat_id(str(ORDER_GROUP_ID))


async def is_order_group_enforced() -> tuple[bool, int]:
    """Returns (True, group_id) when Order Group lock is enabled and bound."""
    gid = await get_order_group_id()
    if gid != 0 and await is_feature_enabled('toggle_order_group', default='0'):
        return True, gid
    return False, 0


async def get_order_chat_id() -> int:
    """Destination for placed-order tracking cards (Order Group when ON, else Ops/Noti Group)."""
    enforced, gid = await is_order_group_enforced()
    if enforced and gid != 0:
        return gid
    return await get_ops_chat_id()


async def get_ops_chat_id() -> int:
    """
    Group-first destination for all background alerts, logs, and internal Business DM cards:
    1. Configured Ops/Noti Group (`noti_group_id` from DB / `NOTI_GROUP_ID`)
    2. `PRIVATE_GROUP_ID` from `.env`
    3. `FALLBACK_PRIVATE_GROUP_ID` from `.env`
    4. Primary `ADMIN_USER_ID` ONLY if no group ID is configured at all.
    """
    noti_id = await get_noti_group_id()
    if noti_id != 0:
        return noti_id
    if PRIVATE_GROUP_ID != 0:
        return PRIVATE_GROUP_ID
    if FALLBACK_PRIVATE_GROUP_ID != 0:
        return FALLBACK_PRIVATE_GROUP_ID
    return ADMIN_USER_ID


# ==========================================
# DYNAMIC ADMIN MANAGEMENT (SQLITE + CACHE)
# ==========================================
async def list_db_admins() -> list[tuple[int, str, int, int, str]]:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(
            "SELECT user_id, COALESCE(label, ''), COALESCE(enabled, 1), COALESCE(added_by, 0), COALESCE(added_at, '') "
            "FROM admins ORDER BY added_at ASC"
        )
        return await cur.fetchall()


async def add_db_admin(user_id: int, label: str = "", added_by: int = 0) -> tuple[bool, str]:
    uid = int(user_id)
    if uid <= 0:
        return False, "❌ Invalid Telegram user ID."
    if uid in ADMIN_USER_IDS:
        return False, f"👑 <code>{uid}</code> is already a root (.env) admin."
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    clean_lbl = (label or "").strip()[:40]
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            INSERT INTO admins (user_id, label, enabled, added_by, added_at)
            VALUES (?, ?, 1, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                enabled = 1,
                label = CASE WHEN excluded.label != '' THEN excluded.label ELSE admins.label END
            """,
            (uid, clean_lbl, int(added_by or 0), now_iso),
        )
        await db.commit()
    _dynamic_admin_ids.add(uid)
    lbl_note = f" ({html.escape(clean_lbl)})" if clean_lbl else ""
    return True, f"✅ Admin <code>{uid}</code>{lbl_note} added &amp; enabled."


async def toggle_db_admin(user_id: int) -> tuple[bool, str, bool]:
    """Toggles a DB admin's enabled flag. Root .env admins cannot be disabled."""
    uid = int(user_id)
    if uid in ADMIN_USER_IDS:
        return False, f"🔒 <code>{uid}</code> is a root (.env) admin and cannot be disabled.", True
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("SELECT enabled FROM admins WHERE user_id = ?", (uid,))
        row = await cur.fetchone()
        if not row:
            return False, f"❌ Admin <code>{uid}</code> not found in DB.", False
        new_en = 0 if int(row[0] or 0) == 1 else 1
        await db.execute("UPDATE admins SET enabled = ? WHERE user_id = ?", (new_en, uid))
        await db.commit()
    if new_en == 1:
        _dynamic_admin_ids.add(uid)
    else:
        _dynamic_admin_ids.discard(uid)
    return True, f"{'🟢 Enabled' if new_en == 1 else '🔴 Disabled'} admin <code>{uid}</code>.", bool(new_en)


async def remove_db_admin(user_id: int) -> tuple[bool, str]:
    """Removes a DB admin. Root .env admins cannot be removed."""
    uid = int(user_id)
    if uid in ADMIN_USER_IDS:
        return False, f"🔒 <code>{uid}</code> is a root (.env) admin and cannot be removed."
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("DELETE FROM admins WHERE user_id = ?", (uid,))
        await db.commit()
        deleted = cur.rowcount
    _dynamic_admin_ids.discard(uid)
    if deleted == 0:
        return False, f"❌ Admin <code>{uid}</code> not found in DB."
    return True, f"🗑️ Removed admin <code>{uid}</code>."


# ==========================================
# OPS NOTIFICATION GROUP ALERTER
# ==========================================
async def notify_ops_error(
    bot,
    category: str,
    summary: str,
    detail: str = "",
    throttle_sec: float = 30.0,
) -> bool:
    """Sends a concise structured error alert to the Ops/Noti Group (or fallback only if no group is set)."""
    if bot is None:
        return False
    if not await is_feature_enabled('toggle_noti_alerts', default='1'):
        return False

    cat = (category or "ERROR").upper().strip()
    throttle_key = (cat, (summary or "")[:80])
    now_m = time.monotonic()
    last_sent = _ops_alert_throttle.get(throttle_key, 0.0)
    if throttle_sec > 0 and (now_m - last_sent) < throttle_sec:
        return False
    _ops_alert_throttle[throttle_key] = now_m

    # Prevent unbounded dict growth
    if len(_ops_alert_throttle) > 200:
        cutoff = now_m - 300.0
        for k in [k for k, v in _ops_alert_throttle.items() if v < cutoff]:
            _ops_alert_throttle.pop(k, None)

    target_chat = await get_ops_chat_id()
    if not target_chat:
        return False

    now_mmt = datetime.datetime.now(MMT_TZ).strftime("%Y-%m-%d %H:%M:%S MMT")
    detail_clean = (detail or "").strip()
    if len(detail_clean) > 1200:
        detail_clean = detail_clean[:1200] + "\n... [truncated]"

    msg = (
        f"🚨 <b>[{html.escape(cat)}]</b> <i>{now_mmt}</i>\n"
        f"{html.escape(summary or 'Error occurred')}"
    )
    if detail_clean:
        msg += f"\n<pre>{html.escape(detail_clean)}</pre>"

    try:
        await bot.send_message(
            chat_id=target_chat,
            text=msg,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
        return True
    except Exception as e:
        print(f"[OPS NOTI SEND ERR to {target_chat}] {e}")
        return False


# ==========================================
# CUSTOMER PROFILE & VOUCH HISTORY HELPERS
# ==========================================
def extract_clean_roblox_names(roblox_user_str: str) -> list[str]:
    if not roblox_user_str or roblox_user_str.strip().upper() in ("N/A", "GIFT_CARD"):
        return []
    names = []
    for part in roblox_user_str.split(","):
        u = part.split(":", 1)[0].strip()
        u_low = u.lower()
        if (
            u
            and u.upper() not in ("N/A", "GIFT_CARD")
            and "gift card" not in u_low
            and not u.startswith("$")
            and u_low not in [x.lower() for x in names]
        ):
            names.append(u)
    return names


_IDEMPOTENT_WALLET_TX_TYPES = {
    "TOPUP",
    "CHANGE_CREDIT",
    "REVIEW_CASHBACK",
    "REFERRAL_CASHBACK",
    "REFERRAL_WELCOME",
    "CHECKOUT_CANCEL_REFUND",
    "CHECKOUT_EXPIRED_REFUND",
    "CHECKOUT_REJECT_REFUND",
    "CHECKOUT_BF_FAILED_REFUND",
    "CHECKOUT_BF_SOLD_REFUND",
    "CHECKOUT_INSTANT_FAILED_REFUND",
    "ORDER_PAY",
}


async def ensure_customer_row(
    db: aiosqlite.Connection,
    tg_user_id: int,
    username: str = "",
    full_name: str = "",
) -> None:
    """Ensures a customer profile row exists with created_at set, updating non-empty handle/name."""
    uid = int(tg_user_id)
    if uid <= 0:
        return
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    clean_u = (username or "").strip().lstrip("@")
    if clean_u.lower() == "unknown" or clean_u.isdigit():
        clean_u = ""
    clean_f = (full_name or "").strip()
    await db.execute(
        """
        INSERT OR IGNORE INTO customers (
            tg_user_id, username, full_name, roblox_usernames,
            total_orders, total_robux, total_spent_mmk, first_order_at, last_order_at,
            has_vouched, vouch_count, a_coins, wallet_balance_mmk,
            wallet_lifetime_topup_mmk, wallet_lifetime_spent_mmk,
            custom_display_name, hide_from_leaderboard, created_at,
            referred_by, referral_rewarded
        ) VALUES (?, ?, ?, '', 0, 0, 0, '', ?, 0, 0, 0, 0, 0, 0, '', 0, ?, 0, 0)
        """,
        (uid, clean_u, clean_f, now_iso, now_iso),
    )
    if clean_u or clean_f:
        await db.execute(
            """
            UPDATE customers
            SET username = CASE WHEN ? != '' THEN ? ELSE username END,
                full_name = CASE WHEN ? != '' THEN ? ELSE full_name END,
                created_at = CASE WHEN created_at IS NULL OR created_at = '' THEN COALESCE(NULLIF(first_order_at, ''), ?) ELSE created_at END
            WHERE tg_user_id = ?
            """,
            (clean_u, clean_u, clean_f, clean_f, now_iso, uid),
        )


async def credit_wallet_mmk(
    db: aiosqlite.Connection,
    tg_user_id: int,
    amount_mmk: int,
    tx_type: str,
    ref_id: str = "",
    note: str = "",
    *,
    count_as_topup: bool = False,
    reverse_spent: bool = False,
) -> int:
    """
    Atomically credits AShop Wallet MMK inside the caller's BEGIN IMMEDIATE transaction.
    Idempotent for single-shot tx_types keyed by (tx_type, UPPER(ref_id)).
    """
    uid = int(tg_user_id)
    amt = int(amount_mmk)
    tx_u = str(tx_type or "CREDIT").strip().upper()
    ref_clean = str(ref_id or "").strip()[:64]
    if uid <= 0 or amt <= 0:
        if uid > 0:
            r = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
            return int(r[0] or 0) if r else 0
        return 0

    await ensure_customer_row(db, uid)
    if ref_clean and tx_u in _IDEMPOTENT_WALLET_TX_TYPES:
        dup = await (
            await db.execute(
                "SELECT 1 FROM wallet_ledger WHERE tx_type = ? AND UPPER(ref_id) = UPPER(?) LIMIT 1",
                (tx_u, ref_clean),
            )
        ).fetchone()
        if dup:
            r = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
            return int(r[0] or 0) if r else 0

    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    row = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
    curr = int(row[0] or 0) if row else 0
    nxt = curr + amt

    # Insert idempotent ledger row first so unique constraint blocks any concurrent double-credit
    try:
        await db.execute(
            """
            INSERT INTO wallet_ledger (tg_user_id, delta_mmk, balance_after, tx_type, ref_id, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, amt, nxt, tx_u, ref_clean, (note or "")[:180], now_iso),
        )
    except sqlite3.IntegrityError:
        r = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
        return int(r[0] or 0) if r else curr

    topup_inc = amt if count_as_topup else 0
    spent_dec = amt if reverse_spent else 0
    await db.execute(
        """
        UPDATE customers
        SET wallet_balance_mmk = COALESCE(wallet_balance_mmk, 0) + ?,
            a_coins = COALESCE(wallet_balance_mmk, 0) + ?,
            wallet_lifetime_topup_mmk = COALESCE(wallet_lifetime_topup_mmk, 0) + ?,
            wallet_lifetime_spent_mmk = MAX(0, COALESCE(wallet_lifetime_spent_mmk, 0) - ?)
        WHERE tg_user_id = ?
        """,
        (amt, amt, topup_inc, spent_dec, uid),
    )
    return nxt


async def debit_wallet_mmk(
    db: aiosqlite.Connection,
    tg_user_id: int,
    amount_mmk: int,
    tx_type: str,
    ref_id: str = "",
    note: str = "",
    *,
    count_as_spent: bool = True,
) -> int:
    """
    Atomically debits AShop Wallet MMK using an atomic >= balance guard inside caller's transaction.
    Raises ValueError('INSUFFICIENT_WALLET_BALANCE') if funds are insufficient (never clamps).
    """
    uid = int(tg_user_id)
    amt = int(amount_mmk)
    tx_u = str(tx_type or "DEBIT").strip().upper()
    ref_clean = str(ref_id or "").strip()[:64]
    if uid <= 0 or amt <= 0:
        raise ValueError("INVALID_DEBIT_AMOUNT")

    await ensure_customer_row(db, uid)
    if ref_clean and tx_u in _IDEMPOTENT_WALLET_TX_TYPES:
        dup = await (
            await db.execute(
                "SELECT 1 FROM wallet_ledger WHERE tx_type = ? AND UPPER(ref_id) = UPPER(?) LIMIT 1",
                (tx_u, ref_clean),
            )
        ).fetchone()
        if dup:
            raise ValueError("DUPLICATE_WALLET_DEBIT")

    row_pre = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
    curr = int(row_pre[0] or 0) if row_pre else 0
    if curr < amt:
        raise ValueError("INSUFFICIENT_WALLET_BALANCE")
    nxt = curr - amt
    now_iso = datetime.datetime.now(MMT_TZ).isoformat()
    try:
        await db.execute(
            """
            INSERT INTO wallet_ledger (tg_user_id, delta_mmk, balance_after, tx_type, ref_id, note, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (uid, -amt, nxt, tx_u, ref_clean, (note or "")[:180], now_iso),
        )
    except sqlite3.IntegrityError:
        raise ValueError("DUPLICATE_WALLET_DEBIT")

    spent_inc = amt if count_as_spent else 0
    cur = await db.execute(
        """
        UPDATE customers
        SET wallet_balance_mmk = COALESCE(wallet_balance_mmk, 0) - ?,
            a_coins = COALESCE(wallet_balance_mmk, 0) - ?,
            wallet_lifetime_spent_mmk = COALESCE(wallet_lifetime_spent_mmk, 0) + ?
        WHERE tg_user_id = ? AND COALESCE(wallet_balance_mmk, 0) >= ?
        """,
        (amt, amt, spent_inc, uid, amt),
    )
    if cur.rowcount != 1:
        raise ValueError("INSUFFICIENT_WALLET_BALANCE")

    row = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
    return int(row[0] or 0) if row else nxt


async def adjust_user_acoins(
    db: aiosqlite.Connection,
    tg_user_id: int,
    delta: int,
    reason: str,
    ref_id: str = "",
) -> int:
    """Compatibility wrapper routing A-Coin adjustments to AShop Wallet MMK."""
    uid = int(tg_user_id)
    d = int(delta)
    if uid <= 0:
        return 0
    if d > 0:
        return await credit_wallet_mmk(db, uid, d, reason, ref_id=ref_id, note=reason)
    if d < 0:
        try:
            return await debit_wallet_mmk(db, uid, abs(d), reason, ref_id=ref_id, note=reason)
        except ValueError:
            r = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
            return int(r[0] or 0) if r else 0
    r = await (await db.execute("SELECT COALESCE(wallet_balance_mmk, 0) FROM customers WHERE tg_user_id = ?", (uid,))).fetchone()
    return int(r[0] or 0) if r else 0


async def record_customer_completed_order(
    tg_user_id: int | None,
    username: str = "",
    full_name: str = "",
    roblox_user: str = "",
    robux_amount: int = 0,
    sale_price: int = 0,
    order_time: str = ""
) -> dict | None:
    if not tg_user_id or int(tg_user_id) <= 0:
        return None

    uid = int(tg_user_id)
    now_iso = order_time or now_mmt_iso()
    clean_uname = (username or "").strip().lstrip("@")
    if clean_uname.lower() == "unknown" or clean_uname.isdigit():
        clean_uname = ""
    clean_fname = (full_name or "").strip()
    new_rblx = extract_clean_roblox_names(roblox_user)

    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT username, full_name, roblox_usernames, total_orders, total_robux, total_spent_mmk, first_order_at, has_vouched, vouch_count, last_vouched_at, COALESCE(referred_by, 0), COALESCE(referral_rewarded, 0) "
            "FROM customers WHERE tg_user_id = ?",
            (uid,)
        )
        row = await cur.fetchone()
        referral_awarded = None
        if row:
            ex_uname, ex_fname, ex_rblx, _tot_ord, _tot_rbx, _tot_mmk, first_at, has_v, v_cnt, last_v, ref_by, ref_rew = row
            final_uname = clean_uname or (ex_uname or "")
            final_fname = clean_fname or (ex_fname or "")
            merged_rblx = extract_clean_roblox_names(ex_rblx or "")
            for rn in new_rblx:
                if rn.lower() not in [x.lower() for x in merged_rblx]:
                    merged_rblx.append(rn)
            first_final = first_at or now_iso

            await db.execute('''
                UPDATE customers
                SET username = ?, full_name = ?, roblox_usernames = ?,
                    total_orders = COALESCE(total_orders, 0) + 1,
                    total_robux = COALESCE(total_robux, 0) + ?,
                    total_spent_mmk = COALESCE(total_spent_mmk, 0) + ?,
                    first_order_at = ?, last_order_at = ?
                WHERE tg_user_id = ?
            ''', (
                final_uname, final_fname, ", ".join(merged_rblx),
                int(robux_amount or 0), int(sale_price or 0),
                first_final, now_iso, uid
            ))
            tot_row = await (await db.execute(
                "SELECT total_orders, total_robux, total_spent_mmk FROM customers WHERE tg_user_id = ?",
                (uid,),
            )).fetchone()
            new_tot_ord, new_tot_rbx, new_tot_mmk = (int(tot_row[0] or 0), int(tot_row[1] or 0), int(tot_row[2] or 0)) if tot_row else (1, int(robux_amount or 0), int(sale_price or 0))

            if int(ref_by or 0) > 0 and int(ref_by) != uid and int(ref_rew or 0) == 0 and int(sale_price or 0) >= 3000:
                cfg_row = await (await db.execute("SELECT value FROM bot_config WHERE key = 'referral_reward_coins'")).fetchone()
                try:
                    reward_amt = max(0, int((cfg_row[0] if cfg_row else "500") or 500))
                except ValueError:
                    reward_amt = 500
                cur_rew = await db.execute(
                    "UPDATE customers SET referral_rewarded = 1 WHERE tg_user_id = ? AND COALESCE(referral_rewarded, 0) = 0",
                    (uid,),
                )
                if cur_rew.rowcount == 1 and reward_amt > 0:
                    await credit_wallet_mmk(
                        db, int(ref_by), reward_amt, "REFERRAL_CASHBACK",
                        ref_id=f"REF-{uid}", note=f"Referral bonus for user {uid}",
                    )
                    await credit_wallet_mmk(
                        db, uid, reward_amt, "REFERRAL_WELCOME",
                        ref_id=f"REFW-{uid}", note=f"Welcome referral bonus from {ref_by}",
                    )
                    referral_awarded = {"referrer_id": int(ref_by), "buyer_id": uid, "coins": reward_amt}

            await db.commit()
            return {
                "tg_user_id": uid,
                "username": final_uname,
                "full_name": final_fname,
                "roblox_usernames": ", ".join(merged_rblx),
                "total_orders": new_tot_ord,
                "total_robux": new_tot_rbx,
                "total_spent_mmk": new_tot_mmk,
                "has_vouched": int(has_v or 0),
                "vouch_count": int(v_cnt or 0),
                "last_vouched_at": last_v,
                "referral_awarded": referral_awarded,
            }
        else:
            rblx_joined = ", ".join(new_rblx)
            await db.execute('''
                INSERT INTO customers (
                    tg_user_id, username, full_name, roblox_usernames,
                    total_orders, total_robux, total_spent_mmk,
                    first_order_at, last_order_at, has_vouched, vouch_count
                ) VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, 0, 0)
            ''', (
                uid, clean_uname, clean_fname, rblx_joined,
                int(robux_amount or 0), int(sale_price or 0),
                now_iso, now_iso
            ))
            await db.commit()
            return {
                "tg_user_id": uid,
                "username": clean_uname,
                "full_name": clean_fname,
                "roblox_usernames": rblx_joined,
                "total_orders": 1,
                "total_robux": int(robux_amount or 0),
                "total_spent_mmk": int(sale_price or 0),
                "has_vouched": 0,
                "vouch_count": 0,
                "last_vouched_at": None,
                "referral_awarded": None,
            }


async def revert_customer_completed_order(
    tg_user_id: int | None,
    robux_amount: int = 0,
    sale_price: int = 0,
):
    """Rolls back customer order counters when a COMPLETED order is undone."""
    if not tg_user_id or int(tg_user_id) <= 0:
        return
    uid = int(tg_user_id)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            UPDATE customers
            SET total_orders = MAX(0, COALESCE(total_orders, 0) - 1),
                total_robux = MAX(0, COALESCE(total_robux, 0) - ?),
                total_spent_mmk = MAX(0, COALESCE(total_spent_mmk, 0) - ?)
            WHERE tg_user_id = ?
        ''', (max(0, int(robux_amount or 0)), max(0, int(sale_price or 0)), uid))
        await db.commit()


async def record_customer_vouch(
    tg_user_id: int,
    stars: int,
    review_text: str = "",
    username: str = "",
    full_name: str = "",
    ref_id: str = "",
    is_public: bool = True,
):
    if not tg_user_id or int(tg_user_id) <= 0:
        return

    uid = int(tg_user_id)
    now_iso = now_mmt_iso()
    clean_uname = (username or "").strip().lstrip("@")
    if clean_uname.lower() == "unknown" or clean_uname.isdigit():
        clean_uname = ""
    clean_fname = (full_name or "").strip()
    clean_rev = (review_text or "").strip()

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO reviews (ref_id, tg_user_id, username, full_name, stars, review_text, is_public, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (ref_id or "", uid, clean_uname, clean_fname, int(stars), clean_rev, 1 if is_public else 0, now_iso))

        cur = await db.execute("SELECT username, full_name, vouch_count FROM customers WHERE tg_user_id = ?", (uid,))
        row = await cur.fetchone()
        if row:
            final_u = clean_uname or (row[0] or "")
            final_f = clean_fname or (row[1] or "")
            new_cnt = int(row[2] or 0) + 1
            await db.execute('''
                UPDATE customers
                SET username = ?, full_name = ?, has_vouched = 1,
                    vouch_count = ?, vouch_stars = ?, vouch_text = ?, last_vouched_at = ?
                WHERE tg_user_id = ?
            ''', (final_u, final_f, new_cnt, int(stars), clean_rev, now_iso, uid))
        else:
            await db.execute('''
                INSERT INTO customers (
                    tg_user_id, username, full_name, roblox_usernames,
                    total_orders, total_robux, total_spent_mmk,
                    first_order_at, last_order_at,
                    has_vouched, vouch_count, vouch_stars, vouch_text, last_vouched_at
                ) VALUES (?, ?, ?, '', 0, 0, 0, ?, ?, 1, 1, ?, ?, ?)
            ''', (uid, clean_uname, clean_fname, now_iso, now_iso, int(stars), clean_rev, now_iso))
        await db.commit()


async def lookup_customer_profile(query_str: str) -> dict | None:
    q = (query_str or "").strip().lstrip("@")
    if not q:
        return None

    async with aiosqlite.connect(DB_PATH) as db:
        row = None
        if q.isdigit():
            cur = await db.execute(
                "SELECT tg_user_id, username, full_name, roblox_usernames, total_orders, total_robux, total_spent_mmk, first_order_at, last_order_at, has_vouched, vouch_count, vouch_stars, vouch_text, last_vouched_at "
                "FROM customers WHERE tg_user_id = ?",
                (int(q),)
            )
            row = await cur.fetchone()

        if not row:
            cur = await db.execute(
                "SELECT tg_user_id, username, full_name, roblox_usernames, total_orders, total_robux, total_spent_mmk, first_order_at, last_order_at, has_vouched, vouch_count, vouch_stars, vouch_text, last_vouched_at "
                "FROM customers WHERE LOWER(username) = LOWER(?) LIMIT 1",
                (q,)
            )
            row = await cur.fetchone()

        if not row:
            cur = await db.execute(
                "SELECT tg_user_id, username, full_name, roblox_usernames, total_orders, total_robux, total_spent_mmk, first_order_at, last_order_at, has_vouched, vouch_count, vouch_stars, vouch_text, last_vouched_at "
                "FROM customers WHERE LOWER(roblox_usernames) LIKE ?",
                (f"%{q.lower()}%",)
            )
            candidates = await cur.fetchall()
            for cand in candidates:
                r_names = [x.lower() for x in extract_clean_roblox_names(cand[3] or "")]
                if q.lower() in r_names:
                    row = cand
                    break
            if not row and candidates:
                row = candidates[0]

        if row:
            return {
                "source": "customers",
                "tg_user_id": row[0],
                "username": row[1] or "",
                "full_name": row[2] or "",
                "roblox_usernames": row[3] or "",
                "total_orders": int(row[4] or 0),
                "total_robux": int(row[5] or 0),
                "total_spent_mmk": int(row[6] or 0),
                "first_order_at": row[7] or "",
                "last_order_at": row[8] or "",
                "has_vouched": int(row[9] or 0),
                "vouch_count": int(row[10] or 0),
                "vouch_stars": int(row[11] or 0),
                "vouch_text": row[12] or "",
                "last_vouched_at": row[13] or "",
            }

        # Fallback: aggregate from legacy orders without a saved customer_chat_id
        cur_ord = await db.execute('''
            SELECT customer, roblox_user, robux_amount, sale_price, start_time, end_time, customer_chat_id
            FROM orders
            WHERE status = 'COMPLETED'
              AND (LOWER(customer) = LOWER(?) OR LOWER(roblox_user) LIKE ?)
            ORDER BY start_time ASC
        ''', (q, f"%{q.lower()}%"))
        ord_rows = await cur_ord.fetchall()
        if not ord_rows:
            return None

        rblx_acc = []
        tot_ord = 0
        tot_rbx = 0
        tot_mmk = 0
        first_at = ord_rows[0][4]
        last_at = ord_rows[-1][5] or ord_rows[-1][4]
        found_uid = None
        found_uname = q

        for c_handle, r_user, rbx, sale, st_t, end_t, c_uid in ord_rows:
            if c_uid and not found_uid:
                found_uid = c_uid
            if c_handle and c_handle.lower() != "unknown":
                found_uname = c_handle
            for rn in extract_clean_roblox_names(r_user or ""):
                if rn.lower() not in [x.lower() for x in rblx_acc]:
                    rblx_acc.append(rn)
            tot_ord += 1
            tot_rbx += int(rbx or 0)
            tot_mmk += int(sale or 0)

        return {
            "source": "orders_legacy",
            "tg_user_id": found_uid or 0,
            "username": found_uname,
            "full_name": "",
            "roblox_usernames": ", ".join(rblx_acc),
            "total_orders": tot_ord,
            "total_robux": tot_rbx,
            "total_spent_mmk": tot_mmk,
            "first_order_at": first_at or "",
            "last_order_at": last_at or "",
            "has_vouched": 0,
            "vouch_count": 0,
            "vouch_stars": 0,
            "vouch_text": "",
            "last_vouched_at": "",
        }


# ==========================================
# STRING, ADMIN & VALIDATION HELPERS
# ==========================================
def validate_and_clean_username(raw: str):
    clean = raw.strip()
    if clean.startswith("@"):
        clean = clean[1:].strip()
    if "roblox.com/users/" in clean:
        parts = [p for p in clean.split("/") if p]
        clean = parts[-1]

    if re.match(r"^[a-zA-Z0-9_]{3,20}$", clean):
        return True, clean
    return False, clean


def censor_roblox_name(username: str) -> str:
    if not username or username == "N/A":
        return "N/A"
    if username.strip().upper() == "GIFT_CARD":
        return "GIFT_CARD"
    if ":" in username and "," in username:
        parts = []
        for p in username.split(","):
            u = p.split(":")[0].strip()
            parts.append(censor_roblox_name(u))
        return ", ".join(parts)
    if len(username) <= 4:
        return username[0] + "***" + username[-1]
    return username[:3] + ("*" * (len(username) - 5)) + username[-2:]


def format_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    mins, secs = divmod(seconds, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m {secs}s"
    return f"{mins}m {secs}s"


def is_owner_or_db_admin(user_id: int | None) -> bool:
    return user_id is not None and (user_id in ADMIN_USER_IDS or user_id in _dynamic_admin_ids)


def is_admin(user_id: int | None, chat_id: int = 0) -> bool:
    if is_owner_or_db_admin(user_id):
        return True
    # Fail closed: require explicit configured admin IDs (allow anonymous group admin only inside ops group)
    allowed_groups = [g for g in (PRIVATE_GROUP_ID, FALLBACK_PRIVATE_GROUP_ID) if g != 0]
    if chat_id != 0 and chat_id in allowed_groups and user_id == 1087968824:
        return True
    return False


async def get_friend_id() -> int:
    raw = await get_config('friend_tg_id', str(FRIEND_USER_ID))
    return int(raw) if str(raw).isdigit() else FRIEND_USER_ID


async def is_partner_fulfill_enabled() -> bool:
    return await is_feature_enabled('toggle_partner_can_complete', default='0')


async def is_friend_or_admin(user_id: int, chat_id: int = 0) -> bool:
    f_id = await get_friend_id()
    return is_admin(user_id, chat_id) or (f_id > 0 and user_id == f_id)


async def can_fulfill_orders(user_id: int | None, chat_id: int = 0) -> bool:
    """Checks whether a user can mark orders done/partial via commands or inline buttons."""
    if is_admin(user_id, chat_id):
        return True
    f_id = await get_friend_id()
    if f_id > 0 and user_id == f_id:
        return await is_partner_fulfill_enabled()
    return False


# ==========================================
# ANTI-SPAM RATE LIMITER
# ==========================================
async def check_anti_spam(user_id: int, chat_id: int, lang: str, update: Update) -> bool:
    if is_admin(user_id, chat_id) or await is_friend_or_admin(user_id, chat_id):
        return False

    now = time.time()
    async with spam_lock:
        record = user_spam_records.get(user_id, {"last_time": 0, "strikes": 0, "muted_until": 0})
        if now < record["muted_until"]:
            return True

        elapsed = now - record["last_time"]
        if elapsed < 2.5:
            record["strikes"] += 1
            record["last_time"] = now

            if record["strikes"] == 1:
                record["muted_until"] = now + 4.0
                user_spam_records[user_id] = record
                warn = "⚠️ Please slow down." if lang == "EN" else "⚠️ ခေတ္တစောင့်ပြီးမှ ပြန်နှိပ်ပေးပါ။"
                if update.message:
                    await update.message.reply_text(warn)
                elif update.callback_query:
                    await update.callback_query.answer(warn, show_alert=True)
                return True
            else:
                record["muted_until"] = now + 20.0
                user_spam_records[user_id] = record
                warn = "🚫 Too many requests. Please wait 20 seconds." if lang == "EN" else "🚫 စာများ အလွန်အမင်း ပို့နေသဖြင့် ၂၀ စက္ကန့် စောင့်ပေးပါ။"
                if update.message:
                    await update.message.reply_text(warn)
                elif update.callback_query:
                    await update.callback_query.answer(warn, show_alert=True)
                return True

        record["last_time"] = now
        record["strikes"] = 0
        record["muted_until"] = 0
        user_spam_records[user_id] = record
        return False


# ==========================================
# PRICING, MULTI-ACCOUNT & DEBT MATH LOGIC
# ==========================================
async def calculate_robux_price(amount: int, method: str = "PLUS"):
    if method == "GROUP":
        gp_sell = float(await get_config('gp_sell_rate', '46'))
        return int(round(amount * gp_sell)), gp_sell

    t3_rate = float(await get_config('tier3_rate', '57'))

    if await is_feature_enabled('toggle_plus_tiered'):
        t1_rate = float(await get_config('tier1_rate', '59'))
        t2_rate = float(await get_config('tier2_rate', '58'))

        if amount < 200:
            rate = t1_rate
        elif amount < 400:
            rate = t2_rate
        elif amount < 500:
            rate = (t2_rate + t3_rate) / 2.0
        else:
            rate = t3_rate
    else:
        rate = t3_rate

    total_mmk = int(round(amount * rate))
    return total_mmk, rate


async def get_method_rates(method: str, amount: int = 500) -> tuple[float, float]:
    m = str(method or "PLUS").upper().strip()
    if m == "GIFTCARD":
        sell_r = float(await get_config('gc_10_sell', str(DEFAULT_GIFTCARD_SALE)))
        buy_r = float(await get_config('gc_10_buy', str(DEFAULT_GIFTCARD_COST)))
        return sell_r, buy_r
    if m == "PLUS":
        _, sell_r = await calculate_robux_price(amount, "PLUS")
        buy_r = float(await get_config('plus_buy_rate', '46'))
    else:
        sell_r = float(await get_config('gp_sell_rate', '46'))
        buy_r = float(await get_config('gp_buy_rate', '36'))
    return sell_r, buy_r


def parse_multi_account_tokens(tokens: list[str]) -> tuple[list[tuple[str, int]], int] | None:
    if not tokens:
        return None
    pairs = []
    total_robux = 0
    for t in tokens:
        m = re.match(r"^([a-zA-Z0-9_]{3,20})[:=](\d+)$", t.strip().replace(",", ""))
        if not m:
            return None
        u_name = m.group(1)
        amt = int(m.group(2))
        if amt <= 0:
            return None
        pairs.append((u_name, amt))
        total_robux += amt
    return (pairs, total_robux) if pairs else None


def clean_giftcard_code(raw: str) -> str:
    """Strips zero-width chars, newlines, and stray whitespace from a gift card code."""
    s = str(raw or "")
    for zw in ("\u200b", "\u200c", "\u200d", "\ufeff"):
        s = s.replace(zw, "")
    return "".join(s.split())


def mask_giftcard_code(code: str) -> str:
    """Masks middle characters of a gift card code while preserving outer 3+3 chars."""
    clean = clean_giftcard_code(code)
    if not clean:
        return ""
    alnum = [c for c in clean if c.isalnum()]
    n = len(alnum)
    if n <= 3:
        return "X" * n
    if n <= 6:
        idx = 0
        out = []
        for ch in clean:
            if ch.isalnum():
                out.append(ch if (idx == 0 or idx == n - 1) else "X")
                idx += 1
            else:
                out.append(ch)
        return "".join(out)
    if "-" in clean:
        idx = 0
        out = []
        for ch in clean:
            if ch.isalnum():
                out.append(ch if (idx < 3 or idx >= n - 3) else "X")
                idx += 1
            else:
                out.append(ch)
        return "".join(out)
    return f"{''.join(alnum[:3])}-XXXX-XXXX-{''.join(alnum[-3:])}"


def get_giftcard_robux_equiv(robux_amount: int) -> int:
    """Normalizes legacy card-count (1..20) and Robux-equivalent (>=100) gift card values."""
    amt = int(robux_amount or 0)
    if amt <= 0:
        return DEFAULT_GIFTCARD_ROBUX
    if 1 <= amt <= 20:
        return amt * 1000
    return amt


def parse_giftcard_codes(raw: str) -> list[str]:
    """Splits one or more gift card codes separated by newlines, commas, semicolons, or whitespace."""
    s = str(raw or "")
    for zw in ("\u200b", "\u200c", "\u200d", "\ufeff"):
        s = s.replace(zw, "")
    tokens = [tok.strip() for tok in re.split(r"[\r\n,;\s]+", s) if tok.strip()]
    return [t for t in tokens if sum(1 for c in t if c.isalnum()) >= 4]


def mask_giftcard_codes_list(codes: list[str]) -> list[str]:
    """Masks each gift card code individually for vouchers/logs."""
    return [mask_giftcard_code(c) for c in codes if str(c or "").strip()]


def format_giftcard_item_label(robux_amount: int, short: bool = False) -> str:
    """Formats a human-readable gift card item label (e.g. '2x $10 Gift Card', never '$20')."""
    amt = int(robux_amount or 0)
    if 1 <= amt <= 20:
        qty = amt
        rbx = qty * 1000
    else:
        rbx = amt if amt > 0 else DEFAULT_GIFTCARD_ROBUX
        if rbx >= 1000 and rbx % 1000 == 0:
            qty = rbx // 1000
        elif rbx % 100 == 0:
            usd = rbx // 100
            return (
                f"${usd} Gift Card ({rbx:,} R$)"
                if short
                else f"${usd} Roblox Digital Gift Card - {rbx:,} Robux"
            )
        else:
            return (
                f"Gift Card ({rbx:,} R$)"
                if short
                else f"Roblox Digital Gift Card - {rbx:,} Robux"
            )
    if qty == 1:
        return "$10 Gift Card (1,000 R$)" if short else "$10 Roblox Digital Gift Card - 1,000 Robux"
    return (
        f"{qty}x $10 Gift Card ({rbx:,} R$)"
        if short
        else f"{qty}x $10 Roblox Digital Gift Card - {rbx:,} Robux"
    )


def format_user_amount_lines(
    roblox_user_str: str,
    total_robux: int,
    method: str = "PLUS",
    display_names: dict[str, str] | None = None,
) -> str:
    if str(method or "").upper().strip() == "GIFTCARD":
        label = format_giftcard_item_label(total_robux, short=True)
        return f"🎁 <b>{html.escape(label)}</b>"
    dn_map = {str(k).strip().lstrip("@").lower(): str(v).strip() for k, v in (display_names or {}).items() if v}
    if ":" in roblox_user_str and "," in roblox_user_str:
        lines = []
        for part in roblox_user_str.split(","):
            part = part.strip()
            if ":" in part:
                u, a = part.split(":", 1)
                u_clean = u.strip()
                dn = dn_map.get(u_clean.lstrip("@").lower())
                dn_part = f" (Display: <b>{html.escape(dn)}</b>)" if dn else ""
                lines.append(f"<code>{html.escape(u_clean)}</code>{dn_part} — <b>{int(a):,} R$</b>")
        if lines:
            return "\n".join(lines)
    u_key = str(roblox_user_str or "").split(":", 1)[0].strip().lstrip("@").lower()
    dn = dn_map.get(u_key)
    dn_part = f" (Display: <b>{html.escape(dn)}</b>)" if dn else ""
    return f"<code>{html.escape(roblox_user_str)}</code>{dn_part} — <b>{total_robux:,} R$</b>"


_DEBT_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)k?$")


def parse_debt_amount(
    raw: str,
    allow_negative: bool = True,
    allow_zero: bool = True,
) -> int | None:
    """Parses MMK debt amounts like '50k', '12.5k', '50,000', '-15k', or '0'."""
    s = (raw or "").lower().replace(",", "").strip()
    for suffix in ("mmk", "ks"):
        if s.endswith(suffix):
            s = s[:-len(suffix)].strip()
    if not s or not _DEBT_NUM_RE.match(s):
        return None
    mult = 1000 if s.endswith("k") else 1
    num_str = s[:-1] if mult == 1000 else s
    try:
        val = int(round(float(num_str) * mult))
    except (ValueError, OverflowError):
        return None
    if not allow_negative and val < 0:
        return None
    if not allow_zero and val == 0:
        return None
    return val


def compute_order_debt_delta(
    sale_price: int,
    cost_price: int,
    paid_to: str,
    own_stock: int | bool,
    settled: int,
) -> int:
    """Computes the partner debt delta contributed by an unsettled order."""
    if int(settled) != 0:
        return 0
    if paid_to == "FRIEND":
        return int(sale_price) if bool(own_stock) else (int(sale_price) - int(cost_price))
    if paid_to == "ME":
        return 0 if bool(own_stock) else -int(cost_price)
    return 0


async def _ensure_debt_ledger_table(db: aiosqlite.Connection) -> None:
    await db.execute('''
        CREATE TABLE IF NOT EXISTS debt_ledger (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            actor_id INTEGER,
            event_type TEXT,
            ref_id TEXT,
            delta INTEGER,
            balance_before INTEGER,
            balance_after INTEGER,
            note TEXT
        )
    ''')


async def append_debt_ledger(
    event_type: str,
    delta: int,
    balance_before: int,
    balance_after: int,
    actor_id: int = 0,
    ref_id: str = "",
    note: str = "",
) -> None:
    """Appends an immutable audit entry to the debt_ledger table."""
    ts = datetime.datetime.now(MMT_TZ).strftime("%Y-%m-%d %H:%M:%S")
    async with aiosqlite.connect(DB_PATH) as db:
        await _ensure_debt_ledger_table(db)
        await db.execute(
            '''
            INSERT INTO debt_ledger (timestamp, actor_id, event_type, ref_id, delta, balance_before, balance_after, note)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (ts, int(actor_id or 0), str(event_type), str(ref_id or ""), int(delta), int(balance_before), int(balance_after), str(note or "")),
        )
        await db.commit()


async def _apply_debt_delta_on_conn(
    db: aiosqlite.Connection,
    delta: int,
    event_type: str,
    actor_id: int = 0,
    ref_id: str = "",
    note: str = "",
) -> dict:
    """Atomically updates partner_balance_mmk and appends debt_ledger inside caller's BEGIN IMMEDIATE tx."""
    await _ensure_debt_ledger_table(db)
    row = await (await db.execute("SELECT value FROM bot_config WHERE key = 'partner_balance_mmk'")).fetchone()
    try:
        bal_before = int(round(float((row[0] if row else "0") or 0)))
    except ValueError:
        bal_before = 0
    d = int(delta)
    bal_after = bal_before + d
    await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_mmk', ?)", (str(bal_after),))
    ts = datetime.datetime.now(MMT_TZ).strftime("%Y-%m-%d %H:%M:%S")
    await db.execute(
        '''
        INSERT INTO debt_ledger (timestamp, actor_id, event_type, ref_id, delta, balance_before, balance_after, note)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (ts, int(actor_id or 0), str(event_type), str(ref_id or ""), d, bal_before, bal_after, str(note or "")),
    )
    return {
        "balance_before": bal_before,
        "balance_after": bal_after,
        "delta": d,
        "new_base": bal_after,
    }


async def apply_partner_debt_delta(
    delta: int,
    event_type: str,
    actor_id: int = 0,
    ref_id: str = "",
    note: str = "",
    db: aiosqlite.Connection | None = None,
) -> dict:
    """Atomically adjusts running partner_balance_mmk and appends a debt_ledger row."""
    if db is not None:
        res = await _apply_debt_delta_on_conn(db, delta, event_type, actor_id=actor_id, ref_id=ref_id, note=note)
        if _config_cache_loaded and _config_cache_db_path == DB_PATH:
            _config_cache["partner_balance_mmk"] = str(res["balance_after"])
        return res
    async with open_db() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        try:
            res = await _apply_debt_delta_on_conn(conn, delta, event_type, actor_id=actor_id, ref_id=ref_id, note=note)
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
    if _config_cache_loaded and _config_cache_db_path == DB_PATH:
        _config_cache["partner_balance_mmk"] = str(res["balance_after"])
    return res


async def log_order_debt_add(
    ref_id: str,
    sale_price: int,
    cost_price: int,
    paid_to: str,
    own_stock: int | bool,
    settled: int = 0,
    actor_id: int = 0,
    note: str = "",
    db: aiosqlite.Connection | None = None,
) -> None:
    """Applies an order's partner debt delta directly to running partner_balance_mmk + debt_ledger."""
    if not await is_feature_enabled("toggle_partner_ledger", default="1"):
        return
    # Compute delta based on collector & own_stock (ignore legacy settled flag if caller passed 0)
    if paid_to == "FRIEND":
        delta = int(sale_price) if bool(own_stock) else (int(sale_price) - int(cost_price))
    elif paid_to == "ME":
        delta = 0 if bool(own_stock) else -int(cost_price)
    else:
        delta = 0
    if delta == 0:
        return
    await apply_partner_debt_delta(
        delta,
        "ORDER_ADD",
        actor_id=actor_id,
        ref_id=ref_id,
        note=note,
        db=db,
    )


async def get_debt_base() -> int:
    return await get_current_partner_debt()


async def get_current_partner_debt(exclude_ref: str = "") -> int:
    raw = await get_config('partner_balance_mmk', '0')
    try:
        return int(round(float(raw or 0)))
    except ValueError:
        return 0


async def set_exact_partner_debt(target_amount: int, actor_id: int = 0, note: str = "") -> dict:
    """Atomically sets running partner_balance_mmk to target_amount and logs MANUAL_SET."""
    async with open_db() as conn:
        await conn.execute("BEGIN IMMEDIATE")
        try:
            await _ensure_debt_ledger_table(conn)
            row = await (await conn.execute("SELECT value FROM bot_config WHERE key = 'partner_balance_mmk'")).fetchone()
            try:
                bal_before = int(round(float((row[0] if row else "0") or 0)))
            except ValueError:
                bal_before = 0
            target = int(target_amount)
            delta = target - bal_before
            await conn.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_mmk', ?)", (str(target),))
            ts = datetime.datetime.now(MMT_TZ).strftime("%Y-%m-%d %H:%M:%S")
            await conn.execute(
                '''
                INSERT INTO debt_ledger (timestamp, actor_id, event_type, ref_id, delta, balance_before, balance_after, note)
                VALUES (?, ?, 'MANUAL_SET', '', ?, ?, ?, ?)
                ''',
                (ts, int(actor_id or 0), delta, bal_before, target, str(note or "")),
            )
            await conn.commit()
        except Exception:
            await conn.rollback()
            raise
    if _config_cache_loaded and _config_cache_db_path == DB_PATH:
        _config_cache["partner_balance_mmk"] = str(target)
    return {
        "balance_before": bal_before,
        "balance_after": target,
        "delta": delta,
        "new_base": target,
        "unsettled_delta": 0,
    }


async def adjust_partner_debt(
    delta: int,
    event_type: str,
    actor_id: int = 0,
    note: str = "",
) -> dict:
    """Atomically adjusts running partner_balance_mmk by delta and logs event_type."""
    return await apply_partner_debt_delta(delta, event_type, actor_id=actor_id, note=note)


async def get_debt_ledger_entries(limit: int = 15) -> list[tuple]:
    """Returns up to limit (1..50) recent entries from debt_ledger newest-first."""
    clamped = max(1, min(50, int(limit or 15)))
    async with aiosqlite.connect(DB_PATH) as db:
        await _ensure_debt_ledger_table(db)
        cur = await db.execute(
            '''
            SELECT id, timestamp, actor_id, event_type, ref_id, delta, balance_before, balance_after, note
            FROM debt_ledger
            ORDER BY id DESC
            LIMIT ?
            ''',
            (clamped,),
        )
        return await cur.fetchall()


def format_debt_equation_line(
    prev_debt: int,
    sale_price: int,
    cost_price: int,
    profit: int,
    paid_to: str,
    own_stock: bool = False,
    partner_name: str = "Partner",
    admin_name: str = "Admin",
) -> str:
    if own_stock:
        delta = sale_price if paid_to == "FRIEND" else 0
    else:
        delta = profit if paid_to == "FRIEND" else -cost_price
    new_debt = prev_debt + delta

    p_lbl = html.escape(partner_name or "Partner")
    a_lbl = html.escape(admin_name or "Admin")

    if new_debt >= 0:
        who = f"{p_lbl} owes"
        if prev_debt >= 0:
            op = "+" if delta >= 0 else "-"
            return f"Debt ({who}): {prev_debt:,} {op} {abs(delta):,} = <b>{new_debt:,} Ks</b>"
        return f"Debt ({who}): -{abs(prev_debt):,} + {abs(delta):,} = <b>{new_debt:,} Ks</b>"
    else:
        who = f"{a_lbl} owes"
        abs_prev = abs(prev_debt)
        abs_new = abs(new_debt)
        if prev_debt <= 0:
            op = "+" if delta < 0 else "-"
            return f"Debt ({who}): {abs_prev:,} {op} {abs(delta):,} = <b>{abs_new:,} Ks</b>"
        return f"Debt ({who}): {abs(delta):,} - {prev_debt:,} = <b>{abs_new:,} Ks</b>"


async def parse_order_args_async(args: list, method: str, allow_no_customer: bool = False, default_customer: str = "TikTok"):
    if not args:
        return None

    working = list(args)
    default_collector = await get_config('default_payment_collector', 'FRIEND')
    paid_to = default_collector

    if len(working) >= 2 and working[-1].lower() in ("me", "fr", "friend"):
        tok = working.pop(-1).lower()
        paid_to = "ME" if tok == "me" else "FRIEND"

    if allow_no_customer:
        # Optional @customer first token; otherwise default_customer (e.g. "TikTok")
        if working and working[0].startswith("@"):
            customer = working.pop(0).lstrip("@").strip() or default_customer
        else:
            customer = default_customer
        if not working:
            return None

        multi_res = parse_multi_account_tokens(working)
        if multi_res:
            pairs, robux_amount = multi_res
            roblox_user = ", ".join(f"{u}:{a}" for u, a in pairs)
            sell_rate, buy_rate = await get_method_rates(method, robux_amount)
            sale_price = int(round(robux_amount * sell_rate))
            cost_price = int(round(robux_amount * buy_rate))
            return customer, roblox_user, robux_amount, sale_price, cost_price, paid_to

        if len(working) >= 4:
            try:
                roblox_user = working[0].strip()
                robux_amount = int(working[1].replace(",", "").replace("R$", ""))
                sale_price = int(working[2].replace(",", ""))
                cost_price = int(working[3].replace(",", ""))
                return customer, roblox_user, robux_amount, sale_price, cost_price, paid_to
            except ValueError:
                pass

        raw_first = working[0].replace(",", "").replace("R$", "").strip()
        if raw_first.isdigit():
            robux_amount = int(raw_first)
            roblox_user = working[1].strip() if len(working) >= 2 else "N/A"
            trailing = working[2:]
        elif len(working) >= 2 and working[1].replace(",", "").replace("R$", "").strip().isdigit():
            roblox_user = working[0].strip()
            robux_amount = int(working[1].replace(",", "").replace("R$", "").strip())
            trailing = working[2:]
        else:
            return None

        sell_rate, buy_rate = await get_method_rates(method, robux_amount)
        sale_price = int(round(robux_amount * sell_rate))
        cost_price = int(round(robux_amount * buy_rate))

        def _parse_opt_mmk(tok: str) -> int | None:
            t = tok.lower().replace(",", "").replace("ks", "").replace("mmk", "").strip()
            if t.endswith("k") and t[:-1].replace(".", "", 1).isdigit():
                return int(round(float(t[:-1]) * 1000))
            return int(t) if t.isdigit() else None

        if len(trailing) >= 1:
            cs = _parse_opt_mmk(trailing[0])
            if cs is not None:
                sale_price = cs
        if len(trailing) >= 2:
            cc = _parse_opt_mmk(trailing[1])
            if cc is not None:
                cost_price = cc

        return customer, roblox_user, robux_amount, sale_price, cost_price, paid_to

    if len(working) < 2:
        return None

    customer = working[0].replace("@", "").strip()

    multi_res = parse_multi_account_tokens(working[1:])
    if multi_res:
        pairs, robux_amount = multi_res
        roblox_user = ", ".join(f"{u}:{a}" for u, a in pairs)
        sell_rate, buy_rate = await get_method_rates(method, robux_amount)
        sale_price = int(round(robux_amount * sell_rate))
        cost_price = int(round(robux_amount * buy_rate))
        return customer, roblox_user, robux_amount, sale_price, cost_price, paid_to

    if len(working) >= 5:
        try:
            roblox_user = working[1].strip()
            robux_amount = int(working[2].replace(",", "").replace("R$", ""))
            sale_price = int(working[3].replace(",", ""))
            cost_price = int(working[4].replace(",", ""))
            return customer, roblox_user, robux_amount, sale_price, cost_price, paid_to
        except ValueError:
            return None

    raw_second = working[1].replace(",", "").replace("R$", "").strip()
    if raw_second.isdigit():
        robux_amount = int(raw_second)
        roblox_user = working[2].strip() if len(working) >= 3 else "N/A"
    elif len(working) >= 3 and working[2].replace(",", "").replace("R$", "").strip().isdigit():
        roblox_user = working[1].strip()
        robux_amount = int(working[2].replace(",", "").replace("R$", "").strip())
    else:
        return None

    sell_rate, buy_rate = await get_method_rates(method, robux_amount)
    sale_price = int(round(robux_amount * sell_rate))
    cost_price = int(round(robux_amount * buy_rate))
    return customer, roblox_user, robux_amount, sale_price, cost_price, paid_to


async def refund_checkout_wallet_if_any(db: aiosqlite.Connection, checkout_id: str, reason: str = "CHECKOUT_CANCEL_REFUND") -> int:
    """Atomically refunds reserved AShop Wallet funds (or legacy a_coins) on a checkout exactly once."""
    row = await (
        await db.execute(
            "SELECT tg_user_id, COALESCE(wallet_used_mmk, 0), COALESCE(a_coins_used, 0) FROM miniapp_checkouts WHERE checkout_id = ?",
            (checkout_id,),
        )
    ).fetchone()
    if not row:
        return 0
    uid = int(row[0] or 0)
    used = max(int(row[1] or 0), int(row[2] or 0))
    if uid > 0 and used > 0:
        upd = await db.execute(
            """
            UPDATE miniapp_checkouts
            SET wallet_used_mmk = 0, a_coins_used = 0
            WHERE checkout_id = ? AND (COALESCE(wallet_used_mmk, 0) > 0 OR COALESCE(a_coins_used, 0) > 0)
            """,
            (checkout_id,),
        )
        if upd.rowcount == 1:
            await credit_wallet_mmk(
                db, uid, used, reason, ref_id=checkout_id,
                note=f"Wallet refund for {checkout_id}", reverse_spent=True,
            )
            return used
    return 0


async def refund_checkout_acoins_if_any(db: aiosqlite.Connection, checkout_id: str, reason: str = "CHECKOUT_CANCEL_REFUND") -> int:
    """Legacy alias forwarding to refund_checkout_wallet_if_any."""
    return await refund_checkout_wallet_if_any(db, checkout_id, reason=reason)


async def expire_stale_miniapp_checkouts() -> int:
    """Marks stale AWAITING_PAYMENT & 24h-idle REUPLOAD_REQUESTED checkouts/top-ups as EXPIRED."""
    now_dt = now_mmt()
    now_iso = now_dt.isoformat()
    reupload_cutoff_iso = (now_dt - datetime.timedelta(hours=24)).isoformat()
    hold_ids_to_release: list[int] = []
    async with open_db() as db:
        await db.execute("BEGIN IMMEDIATE")
        try:
            cur_rows = await db.execute(
                """
                SELECT checkout_id, COALESCE(bf_hold_account_ids_json, '[]')
                FROM miniapp_checkouts
                WHERE (status = 'AWAITING_PAYMENT' AND expires_at < ?)
                   OR (status = 'REUPLOAD_REQUESTED' AND updated_at < ?)
                """,
                (now_iso, reupload_cutoff_iso),
            )
            expired_rows = await cur_rows.fetchall()
            for cid, holds_raw in expired_rows:
                await refund_checkout_wallet_if_any(db, cid, "CHECKOUT_EXPIRED_REFUND")
                try:
                    parsed = json.loads(holds_raw or "[]")
                    if isinstance(parsed, list):
                        for aid in parsed:
                            if str(aid).isdigit() and int(aid) > 0:
                                hold_ids_to_release.append(int(aid))
                except Exception:
                    pass
            cur = await db.execute(
                """
                UPDATE miniapp_checkouts
                SET status = 'EXPIRED', bf_hold_account_ids_json = '[]', updated_at = ?
                WHERE (status = 'AWAITING_PAYMENT' AND expires_at < ?)
                   OR (status = 'REUPLOAD_REQUESTED' AND updated_at < ?)
                """,
                (now_iso, now_iso, reupload_cutoff_iso),
            )
            cur_top = await db.execute(
                """
                UPDATE wallet_topups
                SET status = 'EXPIRED', updated_at = ?
                WHERE status = 'AWAITING_PAYMENT' AND expires_at < ?
                """,
                (now_iso, now_iso),
            )
            await db.commit()
            expired_count = cur.rowcount + cur_top.rowcount
        except Exception:
            await db.rollback()
            raise

    if hold_ids_to_release:
        try:
            from bshop_client import bshop_bf_release_hold, is_bshop_configured
            if is_bshop_configured(require_secret=True):
                bot = get_telegram_bot()
                for aid in dict.fromkeys(hold_ids_to_release):
                    try:
                        await bshop_bf_release_hold(aid)
                    except Exception as exc_rel:
                        print(f"[BF HOLD RELEASE ERR] account_id={aid}: {exc_rel}")
                        if bot is not None:
                            await notify_ops_error(bot, "BF_HOLD_RELEASE", f"Failed to release BF hold #{aid}", str(exc_rel))
        except Exception as exc_imp:
            print(f"[BF HOLD RELEASE IMPORT ERR] {exc_imp}")
    return expired_count


def _create_online_db_backup_sync(src_path: str, dest_path: str) -> tuple[str, int]:
    """Creates a consistent WAL-safe SQLite snapshot using the online backup API."""
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    src = sqlite3.connect(src_path, timeout=15.0)
    dst = sqlite3.connect(dest_path)
    try:
        try:
            src.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except Exception:
            pass
        src.backup(dst)
        dst.execute("PRAGMA integrity_check")
    finally:
        dst.close()
        src.close()
    return dest_path, os.path.getsize(dest_path)


async def create_online_db_backup(dest_path: str | None = None, backup_dir: str | None = None) -> tuple[str, int]:
    """Async wrapper for creating a WAL-safe SQLite online backup."""
    if not dest_path:
        bdir = backup_dir or os.path.join(os.path.dirname(os.path.abspath(DB_PATH)), "backups")
        ts = now_mmt().strftime("%Y-%m-%d_%H-%M-%S")
        dest_path = os.path.join(bdir, f"ashop_backup_{ts}.db")
    return await asyncio.to_thread(_create_online_db_backup_sync, DB_PATH, dest_path)


def prune_old_backups(backup_dir: str, keep_count: int = 14) -> list[str]:
    """Deletes oldest ashop_backup_*.db files beyond keep_count; returns deleted paths."""
    if not backup_dir or not os.path.isdir(backup_dir):
        return []
    keep = max(1, int(keep_count or 14))
    files = []
    for name in os.listdir(backup_dir):
        if name.startswith("ashop_backup_") and name.endswith(".db"):
            full = os.path.join(backup_dir, name)
            if os.path.isfile(full):
                files.append((os.path.getmtime(full), name, full))
    files.sort(key=lambda x: (x[0], x[1]), reverse=True)
    deleted: list[str] = []
    for _, _, full in files[keep:]:
        try:
            os.remove(full)
            deleted.append(full)
        except OSError:
            pass
    return deleted


async def get_roblox_group_ids() -> list[int]:
    """Parses comma/whitespace-separated Roblox group IDs from bot_config."""
    raw = await get_config("roblox_group_ids", "")
    out: list[int] = []
    for tok in re.split(r"[\s,;]+", raw or ""):
        t = tok.strip()
        if t.isdigit() and int(t) > 0:
            gid = int(t)
            if gid not in out:
                out.append(gid)
    return out


async def get_support_group_id() -> int:
    raw = await get_config("support_group_id", "0")
    try:
        return int(str(raw).strip() or 0)
    except ValueError:
        return 0


async def get_review_channel_id() -> int:
    raw = await get_config("review_channel_id", "0")
    try:
        return int(str(raw).strip() or 0)
    except ValueError:
        return 0
