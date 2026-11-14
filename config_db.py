import asyncio
import datetime
import html
import os
import re
import time
from dotenv import load_dotenv
import aiosqlite
from telegram import Update
from telegram.ext import Application

# ==========================================
# CONFIGURATION & SECRETS (.ENV)
# ==========================================
load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_USER_ID = int(os.getenv("ADMIN_USER_ID", "0"))
FRIEND_USER_ID = int(os.getenv("FRIEND_USER_ID", "839091047"))
PRIVATE_GROUP_ID = int(os.getenv("PRIVATE_GROUP_ID", "0"))
FALLBACK_PRIVATE_GROUP_ID = int(os.getenv("FALLBACK_PRIVATE_GROUP_ID", "0"))

MMT_TZ = datetime.timezone(datetime.timedelta(hours=6, minutes=30))

def normalize_channel_id(raw_val) -> int | str:
    s = str(raw_val).strip()
    if not s:
        return 0
    if s.startswith("@"):
        return s
    clean_digits = s.replace("-", "")
    if clean_digits.isdigit():
        if s.startswith("-100"):
            return int(s)
        return int(f"-100{clean_digits}")
    return s

POST_CHANNEL_ID = normalize_channel_id(os.getenv("POST_CHANNEL_ID", "-1002585608064"))
TEST_CHANNEL_ID = normalize_channel_id(os.getenv("TEST_CHANNEL_ID", "-1002793521717"))
PUBLIC_RECEIPT_CHANNEL_ID = normalize_channel_id(os.getenv("PUBLIC_RECEIPT_CHANNEL_ID", "0"))
COMMUNITY_GROUP_ID = normalize_channel_id(os.getenv("COMMUNITY_GROUP_ID", "0"))

ADMIN_DM_URL = os.getenv("ADMIN_DM_URL", "https://t.me/aceyredd")
PRICELIST_URL = os.getenv("PRICELIST_URL", "https://t.me/AShopAcey/283")
REVIEW_POST_URL = "https://t.me/AShopAcey/17"
FAQ_URL = "https://t.me/AShopAcey/286"
BOT_LINK = os.getenv("BOT_LINK", "https://t.me/ashopautobot")

TIKTOK_URL = "https://www.tiktok.com/@ashopacey"
DISCORD_URL = "https://discord.gg/69dMVE8qj5"
FACEBOOK_URL = "https://www.facebook.com/share/1RrZdwAgap/"

DB_PATH = "ashop_orders.db"

DEFAULT_DONE_MESSAGE = (
    "Order လုပ်ဆောင်ပြီးပါပြီ ✔️ ဝယ်ယူအားပေးမှုအတွက်ကျေးဇူးတင်ပါတယ်ဗျ\n\n"
    "အဆင်ပြေရင်အောက်က Link ကိုနှိပ်ပြီး Review လေးရေးသွားပေးပါဗျ 👍\n\n"
    "❤️❤️❤️\n\n"
    "https://t.me/AShopAcey/17"
)

DEFAULT_PLUS_GUIDE = (
    "⚡ <b>Roblox Plus Transfer Guide</b>\n\n"
    "1️⃣ Group ဝင်စရာမလိုဘဲ ချက်ချင်းလက်ခံရရှိနိုင်သော နည်းလမ်းဖြစ်ပါသည်။\n"
    "2️⃣ မိမိ၏ Roblox Username နှင့် ဝယ်ယူလိုသော Robux ပမာဏကို ပို့ပေးပါ။\n"
    "3️⃣ ငွေလွှဲပြီးပါက Screenshot ပို့ပေးရုံဖြင့် မိနစ်ပိုင်းအတွင်း Robux ရရှိပါမည်။"
)

user_states = {}
admin_post_drafts = {}
admin_forward_cache = {}
user_spam_records = {}
spam_lock = asyncio.Lock()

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
                kpay_txn_id TEXT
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

        cursor = await db.execute("SELECT COUNT(*) FROM custom_buttons")
        row = await cursor.fetchone()
        if row and row[0] == 0:
            default_btns = [
                ("💰 Robux ဈေးနှုန်း", PRICELIST_URL),
                ("💬 Reviews", REVIEW_POST_URL),
                ("🛒 Buy Now", ADMIN_DM_URL)
            ]
            await db.executemany("INSERT INTO custom_buttons (name, url) VALUES (?, ?)", default_btns)

        default_configs = [
            ('tier1_rate', '57'),
            ('tier2_rate', '55'),
            ('tier3_rate', '53'),
            ('plus_sell_rate', '53'),
            ('plus_buy_rate', '46'),
            ('gp_sell_rate', '44'),
            ('gp_buy_rate', '35'),
            ('friend_tg_id', str(FRIEND_USER_ID)),
            ('friend_business_conn_id', ''),
            ('partner_balance_offset', '63400'),
            ('friend_kpay_name', 'Sitt Nyein Aung'),
            ('my_kpay_name', 'Me'),
            ('order_done_text', DEFAULT_DONE_MESSAGE),
            ('plus_guide_text', DEFAULT_PLUS_GUIDE),
            ('toggle_plus_tiered', '1'),
            ('toggle_partner_ledger', '1'),
            ('toggle_own_stock', '0'),
            ('toggle_auto_dispatch_friend', '1'),
            ('toggle_auto_dispatch_gp_friend', '0'),
            ('toggle_dm_order_receipt', '1'),
            ('toggle_dm_done_message', '1'),
            ('default_payment_collector', 'FRIEND'),
            ('post_channel_id', str(POST_CHANNEL_ID)),
            ('test_channel_id', str(TEST_CHANNEL_ID)),
            ('toggle_maintenance', '0'),
            ('toggle_public_receipts', '1')
        ]
        for k, v in default_configs:
            await db.execute("INSERT OR IGNORE INTO bot_config (key, value) VALUES (?, ?)", (k, v))

        await db.commit()

async def get_config(key: str, default: str = "") -> str:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT value FROM bot_config WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return row[0] if row else default

async def set_config(key: str, value: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES (?, ?)", (key, value))
        await db.commit()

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

async def get_kpay_label(paid_to: str) -> str:
    if paid_to == "FRIEND":
        return await get_config('friend_kpay_name', 'Sitt Nyein Aung')
    return await get_config('my_kpay_name', 'Me')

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

def is_admin(user_id: int, chat_id: int = 0) -> bool:
    return user_id == ADMIN_USER_ID or chat_id in [PRIVATE_GROUP_ID, FALLBACK_PRIVATE_GROUP_ID]

async def get_friend_id() -> int:
    raw = await get_config('friend_tg_id', str(FRIEND_USER_ID))
    return int(raw) if raw.isdigit() else FRIEND_USER_ID

async def is_friend_or_admin(user_id: int, chat_id: int = 0) -> bool:
    f_id = await get_friend_id()
    return is_admin(user_id, chat_id) or user_id == f_id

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
        gp_sell = float(await get_config('gp_sell_rate', '44'))
        return int(round(amount * gp_sell)), gp_sell

    if await is_feature_enabled('toggle_plus_tiered'):
        t1_rate = float(await get_config('tier1_rate', '57'))
        t2_rate = float(await get_config('tier2_rate', '55'))
        t3_rate = float(await get_config('tier3_rate', '53'))

        if amount < 300:
            rate = t1_rate
        elif amount < 500:
            rate = t2_rate
        else:
            rate = t3_rate
    else:
        rate = float(await get_config('plus_sell_rate', '53'))

    total_mmk = int(round(amount * rate))
    return total_mmk, rate

async def get_method_rates(method: str, amount: int = 500) -> tuple[float, float]:
    if method == "PLUS":
        _, sell_r = await calculate_robux_price(amount, "PLUS")
        buy_r = float(await get_config('plus_buy_rate', '46'))
    else:
        sell_r = float(await get_config('gp_sell_rate', '44'))
        buy_r = float(await get_config('gp_buy_rate', '35'))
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

def format_user_amount_lines(roblox_user_str: str, total_robux: int) -> str:
    if ":" in roblox_user_str and "," in roblox_user_str:
        lines = []
        for part in roblox_user_str.split(","):
            part = part.strip()
            if ":" in part:
                u, a = part.split(":", 1)
                lines.append(f"<code>{html.escape(u.strip())}</code> - {int(a):,} robux")
        if lines:
            return "\n".join(lines)
    return f"<code>{html.escape(roblox_user_str)}</code> - {total_robux:,} robux"

async def get_current_partner_debt(exclude_ref: str = "") -> int:
    offset_raw = await get_config('partner_balance_offset', '0')
    try:
        offset_val = int(round(float(offset_raw)))
    except ValueError:
        offset_val = 0

    async with aiosqlite.connect(DB_PATH) as db:
        cur_f = await db.execute('''
            SELECT COALESCE(SUM(
                CASE WHEN COALESCE(own_stock, 0) = 1 THEN sale_price
                     ELSE (sale_price - cost_price)
                END
            ), 0)
            FROM orders
            WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0
              AND COALESCE(paid_to, 'ME') = 'FRIEND' AND ref_id != ?
        ''', (exclude_ref,))
        f_profit = (await cur_f.fetchone())[0]

        cur_m = await db.execute('''
            SELECT COALESCE(SUM(
                CASE WHEN COALESCE(own_stock, 0) = 1 THEN 0
                     ELSE cost_price
                END
            ), 0)
            FROM orders
            WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0
              AND COALESCE(paid_to, 'ME') = 'ME' AND ref_id != ?
        ''', (exclude_ref,))
        m_cost = (await cur_m.fetchone())[0]

    return offset_val + f_profit - m_cost

def format_debt_equation_line(prev_debt: int, sale_price: int, cost_price: int, profit: int, paid_to: str, own_stock: bool = False) -> str:
    if own_stock:
        delta = sale_price if paid_to == "FRIEND" else 0
    else:
        delta = profit if paid_to == "FRIEND" else -cost_price
    new_debt = prev_debt + delta

    if new_debt >= 0:
        who_label = "You owe"
        if prev_debt >= 0:
            op = "+" if delta >= 0 else "-"
            return f"debt: {who_label} = {prev_debt:,} {op} {abs(delta):,} = {new_debt:,}"
        else:
            return f"debt: {who_label} = -{abs(prev_debt):,} + {abs(delta):,} = {new_debt:,}"
    else:
        who_label = "I owe"
        abs_prev = abs(prev_debt)
        abs_new = abs(new_debt)
        if prev_debt <= 0:
            op = "+" if delta < 0 else "-"
            return f"debt: {who_label} = {abs_prev:,} {op} {abs(delta):,} = {abs_new:,}"
        else:
            return f"debt: {who_label} = {abs(delta):,} - {prev_debt:,} = {abs_new:,}"

async def parse_order_args_async(args: list, method: str):
    if len(args) < 2:
        return None

    working = list(args)
    default_collector = await get_config('default_payment_collector', 'FRIEND')
    paid_to = default_collector

    if len(working) >= 3 and working[-1].lower() in ("me", "fr", "friend"):
        tok = working.pop(-1).lower()
        paid_to = "ME" if tok == "me" else "FRIEND"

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