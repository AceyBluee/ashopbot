import datetime
import html
import random
import aiosqlite
import telegram.error
from telegram.request import HTTPXRequest
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputMediaPhoto,
    InputTextMessageContent,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    InlineQueryHandler,
    MessageHandler,
    filters,
)

from config_db import (
    ADMIN_DM_URL,
    ADMIN_USER_ID,
    BOT_LINK,
    BOT_TOKEN,
    DB_PATH,
    DEFAULT_PLUS_GUIDE,
    DISCORD_URL,
    FACEBOOK_URL,
    FAQ_URL,
    POST_CHANNEL_ID,
    PUBLIC_RECEIPT_CHANNEL_ID,
    TEST_CHANNEL_ID,
    TIKTOK_URL,
    admin_forward_cache,
    admin_post_drafts,
    calculate_robux_price,
    censor_roblox_name,
    check_anti_spam,
    get_config,
    get_current_partner_debt,
    get_friend_id,
    get_kpay_label,
    get_method_rates,
    get_user_lang,
    init_db,
    is_admin,
    is_feature_enabled,
    is_friend_or_admin,
    normalize_channel_id,
    render_custom_emojis,
    set_config,
    set_user_lang,
    user_states,
)
from kpay_ocr import ensure_kpay_column
from orders_crm import (
    build_command_directory_text,
    build_dm_self_service_menu,
    build_friend_dispatch_text,
    build_stats_keyboard,
    cmd_backup,
    cmd_batchsale,
    cmd_check,
    cmd_delete,
    cmd_done,
    cmd_doneall,
    cmd_export,
    cmd_gporder,
    cmd_gpsale,
    cmd_hold,
    cmd_order,
    cmd_orders,
    cmd_ownstock,
    cmd_partner,
    cmd_pending,
    cmd_preorder,
    cmd_preorders,
    cmd_rates,
    cmd_receipt,
    cmd_sale,
    cmd_setdebt,
    cmd_setdonetext,
    cmd_setfriend,
    cmd_setgp,
    cmd_setplus,
    cmd_setplusguide,
    cmd_setrate,
    cmd_settings,
    cmd_settle,
    cmd_stats,
    cmd_today,
    cmd_undo,
    cmd_user_lookup,
    complete_all_pending_orders,
    complete_order_by_ref,
    dispatch_order_to_friend,
    extract_forward_metadata,
    fetch_period_stats_data,
    handle_business_message,
    handle_forwarded_customer_message,
    parse_quick_forward_code,
    render_admin_settings,
    render_orders_table,
    render_partner_ledger,
    render_pending_orders_view,
    toggle_own_stock_status,
)
from receipt_gen import cleanup_receipt_engine, generate_stats_card_image

# ==========================================
# SECURE START & ACCESS CONTROL
# ==========================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if update.effective_chat.type in ("group", "supergroup"):
        return

    user_states.pop(user_id, None)

    # 1. Store Admin Access
    if is_admin(user_id, chat_id):
        curr_debt = await get_current_partner_debt()
        def_col = await get_config('default_payment_collector', 'FRIEND')
        kpay_lbl = await get_kpay_label(def_col)
        t1 = await get_config('tier1_rate', '57')
        t2 = await get_config('tier2_rate', '55')
        t3 = await get_config('tier3_rate', '53')
        plus_cost = await get_config('plus_buy_rate', '46')
        gp_sell = await get_config('gp_sell_rate', '44')
        gp_cost = await get_config('gp_buy_rate', '35')

        msg = (
            "👑 <b>AShop Business CRM & Order Dispatch</b>\n\n"
            "Bot is operational and listening to <b>Telegram Business DMs</b>.\n\n"
            f"• <b>Active KPay:</b> <code>kpay - {html.escape(kpay_lbl)}</code>\n"
            f"• <b>Partner Debt:</b> <code>{curr_debt:,} MMK</code>\n"
            f"• <b>Plus Rates (100/300/500+):</b> {t1} / {t2} / {t3} Ks (Cost: {plus_cost} Ks)\n"
            f"• <b>Group Rates (Sell/Buy):</b> {gp_sell} / {gp_cost} Ks\n\n"
            "<b>Quick Commands:</b>\n"
            "• <code>/admin</code> — Complete command directory\n"
            "• <code>/pending</code> — View active pending orders\n"
            "• <code>/orders</code> — Interactive orders table\n"
            "• <code>/settings</code> — Admin Control Center\n"
            "• <code>/today</code> — Interactive visual dashboard | <code>/stats</code> — Command directory"
        )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    # 2. Fulfillment Partner Access (Sitt Nyein Aung)
    if await is_friend_or_admin(user_id, chat_id):
        partner_name = await get_config('friend_kpay_name', 'Sitt Nyein Aung')
        msg = (
            f"🤝 <b>AShop Partner Fulfillment Station</b>\n\n"
            f"Welcome, <b>{html.escape(partner_name)}</b>!\n\n"
            "• Send <code>/pending</code> (or <code>.pending</code> in chat) to view and fulfill orders.\n"
            "• When an order is completed, tap the <b>Done</b> button on the order card."
        )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    # 3. Public / Unauthorized Users: Secure Private Card (Redirect to Official DM)
    public_msg = (
        "👋 <b>Welcome to AShop Official</b>\n\n"
        "This bot operates exclusively through <b>Telegram Business Integration</b> inside customer direct messages.\n\n"
        "🛒 <b>To buy Robux or inquire about rates:</b>\n"
        f"Please message our official account directly:\n"
        f"👉 <a href='{ADMIN_DM_URL}'>@aceyredd</a>"
    )
    btn = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Chat with Admin (@aceyredd)", url=ADMIN_DM_URL)]])
    await update.message.reply_text(public_msg, parse_mode="HTML", reply_markup=btn)

# ==========================================
# /CALC & /EMOJI
# ==========================================
async def cmd_calc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not await is_friend_or_admin(user_id, chat_id):
        return

    if not context.args:
        help_msg = "⚠️ <b>Usage:</b> <code>/calc &lt;amount&gt;</code> (Example: /calc 500)"
        await update.message.reply_text(help_msg, parse_mode="HTML")
        return

    raw_val = context.args[0].replace(",", "").replace("R$", "").strip()
    if not raw_val.isdigit():
        await update.message.reply_text("❌ Please enter numbers only.")
        return

    amount = int(raw_val)
    if amount < 100:
        await update.message.reply_text("⚠️ Minimum amount is 100 Robux.")
        return

    plus_mmk, plus_rate = await calculate_robux_price(amount, "PLUS")
    gp_mmk, gp_rate = await calculate_robux_price(amount, "GROUP")

    msg = (
        f"Roblox Plus Transfer <tg-emoji emoji-id='5456140674028019486'>⚡️</tg-emoji>\n\n"
        f"- Amount: \n{amount:,} Robux ( {plus_rate:g}Ks / Unit)\n"
        f"- Total: {plus_mmk:,}\n MMK\n\n"
        f"Group Payout Method <tg-emoji emoji-id='5282843764451195532'>🖥</tg-emoji>\n\n"
        f"- Amount: \n{amount:,} Robux ( {gp_rate:g}Ks / Unit)\n"
        f"- Total: \n{gp_mmk:,} MMK"
    )
    await update.message.reply_text(msg, parse_mode="HTML")

async def cmd_emoji(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    target_msg = update.message.reply_to_message or update.message
    entities = target_msg.entities or target_msg.caption_entities or []
    custom_emojis = [e for e in entities if e.type == "custom_emoji"]

    if not custom_emojis:
        await update.message.reply_text(
            "✨ <b>Premium Emoji Extractor</b>\n\n"
            "Send <code>/emoji</code> followed by any Telegram Premium emojis (or reply <code>/emoji</code> to a message with Premium emojis) to get their single-quoted HTML tags.",
            parse_mode="HTML"
        )
        return

    raw_text = target_msg.text or target_msg.caption or ""
    lines = ["✨ <b>Extracted Premium Emoji Codes:</b>\n"]
    for idx, ent in enumerate(custom_emojis, 1):
        em_char = raw_text[ent.offset : ent.offset + ent.length]
        em_id = ent.custom_emoji_id
        lines.append(
            f"{idx}. {em_char}\n"
            f"• Shorthand: <code>:emoji_{em_id}:</code>\n"
            f"• HTML: <code>&lt;tg-emoji emoji-id='{em_id}'&gt;{html.escape(em_char)}&lt;/tg-emoji&gt;</code>\n"
        )

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")

async def handle_inline_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.inline_query.query.strip().replace(",", "").replace("R$", "")
    results = []

    if query.isdigit():
        amount = int(query)
        if amount >= 100:
            plus_mmk, plus_rate = await calculate_robux_price(amount, "PLUS")
            gp_mmk, gp_rate = await calculate_robux_price(amount, "GROUP")

            plus_text = (
                "Roblox Plus Transfer <tg-emoji emoji-id='5456140674028019486'>⚡️</tg-emoji>\n\n"
                f"- Amount: \n{amount:,} Robux ( {plus_rate:g}Ks / Unit)\n"
                f"- Total: {plus_mmk:,}\n MMK"
            )
            gp_text = (
                "Group Payout Method <tg-emoji emoji-id='5282843764451195532'>🖥</tg-emoji>\n\n"
                f"- Amount: \n{amount:,} Robux ( {gp_rate:g}Ks / Unit)\n"
                f"- Total: \n{gp_mmk:,} MMK"
            )

            results.append(
                InlineQueryResultArticle(
                    id=f"plus_{amount}",
                    title=f"⚡️ Plus: {amount:,} R$ = {plus_mmk:,} MMK",
                    description=f"Instant Transfer ({plus_rate:g} Ks/Unit)",
                    input_message_content=InputTextMessageContent(plus_text, parse_mode="HTML")
                )
            )
            results.append(
                InlineQueryResultArticle(
                    id=f"gp_{amount}",
                    title=f"🖥 Group: {amount:,} R$ = {gp_mmk:,} MMK",
                    description=f"Group Payout ({gp_rate:g} Ks/Unit)",
                    input_message_content=InputTextMessageContent(gp_text, parse_mode="HTML")
                )
            )

    if not results:
        raw_guide = await get_config('plus_guide_text', DEFAULT_PLUS_GUIDE)
        results.append(
            InlineQueryResultArticle(
                id="plus_guide_card",
                title="📖 Send Roblox Plus Transfer Guide",
                description="Send step-by-step Plus guide in chat",
                input_message_content=InputTextMessageContent(render_custom_emojis(raw_guide), parse_mode="HTML")
            )
        )
        for p in [100, 200, 500, 1000]:
            tot, r = await calculate_robux_price(p, "PLUS")
            card_text = (
                "Roblox Plus Transfer <tg-emoji emoji-id='5456140674028019486'>⚡️</tg-emoji>\n\n"
                f"- Amount: \n{p:,} Robux ( {r:g}Ks / Unit)\n"
                f"- Total: {tot:,}\n MMK"
            )
            results.append(
                InlineQueryResultArticle(
                    id=f"quick_{p}",
                    title=f"⚡️ {p:,} Robux = {tot:,} MMK",
                    description=f"Plus Rate: {r:g} Ks/Unit",
                    input_message_content=InputTextMessageContent(card_text, parse_mode="HTML")
                )
            )

    await update.inline_query.answer(results, cache_time=5)

# ==========================================
# POST BUILDER CORE FUNCTIONS
# ==========================================
async def get_all_custom_buttons():
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT id, name, url FROM custom_buttons ORDER BY id ASC")
        return await cursor.fetchall()

async def build_channel_post_markup(selected_ids, layout_mode="1_col"):
    if not selected_ids:
        return None
    async with aiosqlite.connect(DB_PATH) as db:
        query_str = f"SELECT id, name, url FROM custom_buttons WHERE id IN ({','.join('?'*len(selected_ids))})"
        cursor = await db.execute(query_str, selected_ids)
        rows = await cursor.fetchall()

    id_map = {r[0]: (r[1], r[2]) for r in rows}
    keyboard = []

    if layout_mode == "1_col":
        for bid in selected_ids:
            if bid in id_map:
                name, url = id_map[bid]
                keyboard.append([InlineKeyboardButton(name, url=url)])
    else:
        current_row = []
        for bid in selected_ids:
            if bid in id_map:
                name, url = id_map[bid]
                current_row.append(InlineKeyboardButton(name, url=url))
                if len(current_row) == 2:
                    keyboard.append(current_row)
                    current_row = []
        if current_row:
            keyboard.append(current_row)

    return InlineKeyboardMarkup(keyboard) if keyboard else None

async def build_admin_preview_markup(selected_ids, layout_mode="1_col", target="main", disable_preview=True, custom_id=None):
    buttons = await get_all_custom_buttons()
    keyboard = []

    for bid, name, url in buttons:
        state_icon = "✅" if bid in selected_ids else "⬜"
        keyboard.append([InlineKeyboardButton(f"{state_icon} {name}", callback_data=f"toggle_btn_{bid}")])

    layout_label = "📱 Layout: 1 Per Row" if layout_mode == "1_col" else "💻 Layout: 2 Per Row"

    if target == "main":
        target_label = "📢 Target: Main"
    elif target == "test":
        target_label = "🧪 Target: Test"
    else:
        cid_str = str(custom_id)
        target_label = f"🎯 Target: {cid_str[:10]}..." if len(cid_str) > 10 else f"🎯 Target: {cid_str}"

    preview_label = "🔗 Preview: OFF" if disable_preview else "🔗 Preview: ON"

    keyboard.append([
        InlineKeyboardButton(layout_label, callback_data="toggle_post_layout"),
        InlineKeyboardButton(target_label, callback_data="toggle_post_target")
    ])
    keyboard.append([
        InlineKeyboardButton(preview_label, callback_data="toggle_link_preview"),
        InlineKeyboardButton("🎯 Custom ID", callback_data="set_custom_post_target")
    ])
    keyboard.append([InlineKeyboardButton("✏️ Edit Text", callback_data="edit_post_text")])
    keyboard.append([
        InlineKeyboardButton("📢 Publish", callback_data="publish_channel_post"),
        InlineKeyboardButton("❌ Cancel", callback_data="cancel_channel_post")
    ])
    return InlineKeyboardMarkup(keyboard)

async def show_or_update_post_preview(bot, user_id: int, chat_id: int, query_msg=None, is_new: bool = False):
    draft = admin_post_drafts.get(user_id)
    if not draft:
        return

    markup = await build_admin_preview_markup(
        draft["selected"],
        draft.get("layout", "1_col"),
        draft.get("target", "main"),
        draft.get("disable_preview", True),
        draft.get("custom_channel_id")
    )
    preview_content = f"{render_custom_emojis(draft['text'])}\n\n<i>[Preview Mode - Adjust buttons, layout, or target below]</i>"

    if draft.get("photo_id"):
        if is_new or not query_msg:
            msg = await bot.send_photo(
                chat_id=chat_id,
                photo=draft["photo_id"],
                caption=preview_content,
                parse_mode="HTML",
                reply_markup=markup
            )
            draft["preview_msg_id"] = msg.message_id
        else:
            await query_msg.edit_caption(caption=preview_content, parse_mode="HTML", reply_markup=markup)
    else:
        if is_new or not query_msg:
            msg = await bot.send_message(
                chat_id=chat_id,
                text=preview_content,
                parse_mode="HTML",
                reply_markup=markup,
                disable_web_page_preview=draft.get("disable_preview", True)
            )
            draft["preview_msg_id"] = msg.message_id
        else:
            await query_msg.edit_text(
                preview_content,
                parse_mode="HTML",
                reply_markup=markup,
                disable_web_page_preview=draft.get("disable_preview", True)
            )

async def handle_admin_post_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    msg = update.message
    caption_or_text = msg.caption_html if msg.caption else (msg.text_html or msg.text)
    raw_plain = msg.caption if msg.caption else msg.text
    if not raw_plain or not raw_plain.startswith("/post"):
        return

    post_body = caption_or_text.partition(' ')[2].strip()
    if not post_body and not msg.photo:
        await msg.reply_text("⚠️ <b>Usage:</b> <code>/post Your text here...</code>", parse_mode="HTML")
        return

    photo_id = msg.photo[-1].file_id if msg.photo else None
    admin_post_drafts[update.effective_user.id] = {
        "text": post_body,
        "photo_id": photo_id,
        "selected": [],
        "layout": "1_col",
        "target": "main",
        "disable_preview": True,
        "custom_channel_id": None
    }
    await show_or_update_post_preview(context.bot, update.effective_user.id, update.effective_chat.id, is_new=True)

async def cmd_addbtn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if len(context.args) < 2:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/addbtn Button_Name URL</code>", parse_mode="HTML")
        return

    url = context.args[-1]
    name = " ".join(context.args[:-1])

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO custom_buttons (name, url) VALUES (?, ?)", (name, url))
        await db.commit()

    await update.message.reply_text(f"✅ Added button: <b>{html.escape(name)}</b> -> {html.escape(url)}", parse_mode="HTML")

async def cmd_delbtn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/delbtn Button_ID</code>", parse_mode="HTML")
        return

    btn_id = int(context.args[0])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM custom_buttons WHERE id = ?", (btn_id,))
        await db.commit()

    await update.message.reply_text(f"🗑️ Deleted button ID: <code>{btn_id}</code>", parse_mode="HTML")

async def cmd_buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return

    buttons = await get_all_custom_buttons()
    if not buttons:
        await update.message.reply_text("✨ No custom buttons found. Add one with <code>/addbtn Name URL</code>", parse_mode="HTML")
        return

    msg = "🔘 <b>Available Post Buttons:</b>\n\n"
    for bid, name, url in buttons:
        msg += f"• <code>[{bid}]</code> <b>{html.escape(name)}</b>\n  🔗 <code>{html.escape(url)}</code>\n\n"
    msg += "<i>Delete with:</i> <code>/delbtn ID</code>"
    await update.message.reply_text(msg, parse_mode="HTML")

async def cmd_setpostchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/setpostchannel -100xxxxxxxxxx</code>", parse_mode="HTML")
        return

    channel_id = str(normalize_channel_id(context.args[0]))
    await set_config("post_channel_id", channel_id)
    await update.message.reply_text(f"✅ Main Channel ID updated to: <code>{channel_id}</code>", parse_mode="HTML")

async def cmd_settestchannel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id, update.effective_chat.id):
        return
    if not context.args:
        await update.message.reply_text("⚠️ <b>Usage:</b> <code>/settestchannel -100xxxxxxxxxx</code>", parse_mode="HTML")
        return

    channel_id = str(normalize_channel_id(context.args[0]))
    await set_config("test_channel_id", channel_id)
    await update.message.reply_text(f"✅ Test Channel ID updated to: <code>{channel_id}</code>", parse_mode="HTML")

# ==========================================
# USER TEXT ROUTER & CALLBACK QUERY ROUTER
# ==========================================
async def handle_user_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    msg = update.message
    raw_text = msg.text.strip()

    state_info = user_states.get(user_id)
    if state_info and is_admin(user_id, chat_id):
        current_state = state_info.get("state")

        if current_state == "WAITING_SET_DEBT":
            user_states.pop(user_id, None)
            raw = raw_text.lower().replace(",", "").strip()
            mult = 1000 if raw.endswith("k") else 1
            if raw.endswith("k"):
                raw = raw[:-1]
            try:
                int_val = int(round(float(raw) * mult))
                await set_config('partner_balance_offset', str(int_val))
                await msg.reply_text(f"✅ Debt base updated to: <code>{int_val:,} MMK</code>", parse_mode="HTML")
            except ValueError:
                await msg.reply_text("❌ Invalid number.")
            return

        elif current_state == "WAITING_SET_PLUS_TIERS":
            user_states.pop(user_id, None)
            pts = raw_text.split()
            if len(pts) >= 3:
                await set_config('tier1_rate', pts[0])
                await set_config('tier2_rate', pts[1])
                await set_config('tier3_rate', pts[2])
                await set_config('plus_sell_rate', pts[2])
                await msg.reply_text(f"✅ Plus Tiers updated: <code>{pts[0]} / {pts[1]} / {pts[2]} Ks</code>", parse_mode="HTML")
            else:
                await msg.reply_text("❌ Send 3 numbers (e.g. <code>57 55 53</code>).", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_PLUS_COST":
            user_states.pop(user_id, None)
            if raw_text.replace(".", "").isdigit():
                await set_config('plus_buy_rate', raw_text)
                await msg.reply_text(f"✅ Plus Buy Cost updated to: <code>{raw_text} Ks</code>", parse_mode="HTML")
            else:
                await msg.reply_text("❌ Invalid number.")
            return

        elif current_state == "WAITING_SET_GP_RATES":
            user_states.pop(user_id, None)
            pts = raw_text.split()
            if len(pts) >= 2:
                await set_config('gp_sell_rate', pts[0])
                await set_config('gp_buy_rate', pts[1])
                await msg.reply_text(f"✅ Group Rates updated: Sell <code>{pts[0]}</code> / Buy <code>{pts[1]} Ks</code>", parse_mode="HTML")
            else:
                await msg.reply_text("❌ Send 2 numbers (e.g. <code>44 35</code>).", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_KPAY_NAMES":
            user_states.pop(user_id, None)
            if "|" in raw_text:
                f_name, m_name = [p.strip() for p in raw_text.split("|", 1)]
                await set_config('friend_kpay_name', f_name)
                await set_config('my_kpay_name', m_name)
                await msg.reply_text(f"✅ KPay Names updated:\n• Friend: <code>{html.escape(f_name)}</code>\n• Yours: <code>{html.escape(m_name)}</code>", parse_mode="HTML")
            else:
                await set_config('friend_kpay_name', raw_text)
                await msg.reply_text(f"✅ Friend KPay Name updated to: <code>{html.escape(raw_text)}</code>", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_DONE_TEXT":
            user_states.pop(user_id, None)
            captured_html = msg.text_html or raw_text
            await set_config('order_done_text', captured_html)
            await msg.reply_text("✅ <b>Completed Order Review Message Updated!</b>", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_PLUS_GUIDE":
            user_states.pop(user_id, None)
            captured_html = msg.text_html or raw_text
            await set_config('plus_guide_text', captured_html)
            await msg.reply_text("✅ <b>Plus Transfer Guide Updated!</b>", parse_mode="HTML")
            return

    if is_admin(user_id, chat_id):
        if extract_forward_metadata(msg):
            await handle_forwarded_customer_message(update, context)
            return

        quick_parsed = parse_quick_forward_code(raw_text)
        if quick_parsed:
            method, is_pending_order, robux_amount, extra_1, extra_2, collector_override = quick_parsed
            target_meta = None

            if msg.reply_to_message:
                reply_id = msg.reply_to_message.message_id
                target_meta = admin_forward_cache.get(f"msg_{reply_id}") or extract_forward_metadata(msg.reply_to_message)

            if not target_meta:
                target_meta = admin_forward_cache.get(user_id)

            if not target_meta:
                await msg.reply_text(
                    "⚠️ <b>No forwarded message found.</b>\nForward a customer message first, then send <code>po100 username</code> or <code>p100</code>.",
                    parse_mode="HTML"
                )
                return

            customer = target_meta["customer"]
            customer_chat_id = target_meta.get("customer_chat_id")
            roblox_user = target_meta["roblox_user"]
            ts_dt = target_meta["timestamp_dt"]
            photo_id = target_meta.get("photo_id")
            kpay_txn_id = target_meta.get("kpay_txn_id")

            if extra_1:
                if extra_1.startswith("@") and not extra_2:
                    customer = extra_1[1:]
                else:
                    roblox_user = extra_1
            if extra_2:
                if extra_2.startswith("@"):
                    customer = extra_2[1:]
                else:
                    roblox_user = extra_2

            if is_pending_order and (not roblox_user or roblox_user == "N/A"):
                await msg.reply_text(
                    "⚠️ <b>Username Required for Pending Orders!</b>\n"
                    "The forwarded message didn't contain a Roblox username. Please include it:\n"
                    "👉 <code>po100 coolguy123</code> (or <code>po u1:200 u2:300</code>)",
                    parse_mode="HTML"
                )
                return

            paid_to = collector_override or await get_config('default_payment_collector', 'FRIEND')
            sell_rate, buy_rate = await get_method_rates(method, robux_amount)
            sale_price = int(round(robux_amount * sell_rate))
            cost_price = int(round(robux_amount * buy_rate))
            profit = sale_price - cost_price

            dispatches_to_friend = await is_feature_enabled('toggle_auto_dispatch_gp_friend', '0') if method == "GROUP" else await is_feature_enabled('toggle_auto_dispatch_friend', '1')
            settled_val = 0 if (await is_feature_enabled('toggle_partner_ledger') and dispatches_to_friend) else 1
            await ensure_kpay_column()

            date_compact = ts_dt.strftime("%Y%m%d")
            ts_iso = ts_dt.isoformat()
            admin_forward_cache.pop(user_id, None)

            if is_pending_order:
                ref_id = f"#ORD-{date_compact}-{random.randint(1000, 9999)}"
                now_iso = datetime.datetime.now().isoformat()
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute('''
                        INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, receipt_file_id, customer_chat_id, kpay_txn_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?)
                    ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, now_iso, method, paid_to, settled_val, photo_id, customer_chat_id, kpay_txn_id))
                    await db.commit()

                await dispatch_order_to_friend(
                    context.bot, ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, method, paid_to, photo_id, kpay_txn_id
                )
                card_text = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id)
                btn = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Done ({robux_amount:,} R$)", callback_data=f"fulfill_{ref_id}")]])
                await msg.reply_text(card_text, parse_mode="HTML", reply_markup=btn)
                return

            ref_id = f"#SAL-{date_compact}-{random.randint(1000, 9999)}"
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute('''
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, customer_chat_id, kpay_txn_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', ?, ?, ?, ?, ?, ?)
                ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, ts_iso, ts_iso, method, paid_to, settled_val, photo_id, customer_chat_id, kpay_txn_id))
                await db.commit()

            card_text = await build_friend_dispatch_text(ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id)
            await msg.reply_text(f"✅ <b>Silent Sale Logged</b>\n\n{card_text}", parse_mode="HTML")
            return

    if update.effective_chat.type in ("group", "supergroup"):
        return

    if await get_config('toggle_maintenance') == '1' and not is_admin(user_id):
        await update.message.reply_text("🛠️ <b>Notice:</b> AShop Bot is currently under maintenance.", parse_mode="HTML")
        return

    lang = await get_user_lang(user_id)
    if await check_anti_spam(user_id, chat_id, lang, update):
        return

    if state_info and is_admin(user_id):
        current_state = state_info.get("state")
        if current_state == "WAITING_POST_EDIT_TEXT":
            user_states.pop(user_id, None)
            draft = admin_post_drafts.get(user_id)
            if draft:
                draft["text"] = msg.text_html or raw_text
                await update.message.reply_text("✅ Post text updated! Preview refreshed below:")
                await show_or_update_post_preview(context.bot, user_id, chat_id, is_new=True)
            return

        if current_state == "WAITING_POST_CUSTOM_TARGET":
            user_states.pop(user_id, None)
            draft = admin_post_drafts.get(user_id)
            if draft:
                normalized = normalize_channel_id(raw_text)
                draft["target"] = "custom"
                draft["custom_channel_id"] = normalized
                await update.message.reply_text(f"✅ Target channel set to: <code>{html.escape(str(normalized))}</code>", parse_mode="HTML")
                await show_or_update_post_preview(context.bot, user_id, chat_id, is_new=True)
            return

    # Unauthorized / Random chat text -> redirect to official shop contact
    if not is_admin(user_id, chat_id) and not await is_friend_or_admin(user_id, chat_id):
        btn = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Chat with Admin (@aceyredd)", url=ADMIN_DM_URL)]])
        await update.message.reply_text(
            "👋 <b>AShop Official Bot</b> operates via <b>Telegram Business DMs</b>.\n\n"
            f"🛒 To purchase Robux or make an inquiry, please contact our official account:\n"
            f"👉 <a href='{ADMIN_DM_URL}'>@aceyredd</a>",
            parse_mode="HTML",
            reply_markup=btn
        )

async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    chat_id = query.message.chat_id if query.message else user_id
    data = query.data
    lang = await get_user_lang(user_id)
    user_is_admin = is_admin(user_id, chat_id)
    user_is_partner = await is_friend_or_admin(user_id, chat_id)

    if data.startswith("dmmenu:"):
        try:
            await query.answer()
        except Exception:
            pass
        mode = data.split(":", 1)[1]
        m_text, m_markup = await build_dm_self_service_menu(mode)
        try:
            await query.edit_message_text(m_text, parse_mode="HTML", reply_markup=m_markup)
        except Exception:
            pass
        return

    if data.startswith("stats_view:"):
        if not user_is_admin:
            try:
                await query.answer("Admin access required.", show_alert=True)
            except Exception:
                pass
            return

        period_key = data.split(":", 1)[1].upper().strip()
        try:
            await query.answer(f"Loading {period_key.title()}...")
        except Exception:
            pass

        stats_data = await fetch_period_stats_data(period_key)
        card_buf = await generate_stats_card_image(stats_data)
        markup = build_stats_keyboard(period_key)
        try:
            await query.edit_message_media(
                media=InputMediaPhoto(media=card_buf),
                reply_markup=markup,
            )
        except Exception as e:
            print(f"[STATS VIEW EDIT ERR] {e}")
        return

    # In-place single item done in .pending view
    if data.startswith("fulfill_pend_"):
        if not user_is_partner:
            try:
                await query.answer("Authorized fulfiller/admin only.", show_alert=True)
            except Exception:
                pass
            return

        ref_id = data.replace("fulfill_pend_", "").strip()
        who = "Sitt Nyein Aung" if user_id == await get_friend_id() else "Acey"
        try:
            await query.answer(f"✅ Marking {ref_id} as done...")
        except Exception:
            pass

        ok, res_msg, order_row = await complete_order_by_ref(context.bot, ref_id, triggered_by=who)
        text_view, markup_view = await render_pending_orders_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass

        if user_id == await get_friend_id() and ADMIN_USER_ID:
            try:
                usr_label = order_row[2] if order_row else "Order"
                amt_label = f"{order_row[3]:,} R$" if order_row else ""
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"✅ <b>{who} completed {html.escape(ref_id)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                    parse_mode="HTML"
                )
            except Exception:
                pass
        return

    # In-place Complete All button in .pending view
    if data == "fulfill_all_pending":
        if not user_is_partner:
            try:
                await query.answer("Authorized fulfiller/admin only.", show_alert=True)
            except Exception:
                pass
            return

        who = "Sitt Nyein Aung" if user_id == await get_friend_id() else "Acey"
        try:
            await query.answer("⚡ Completing all pending orders...")
        except Exception:
            pass

        count, completed_refs = await complete_all_pending_orders(context.bot, triggered_by=who)
        text_view, markup_view = await render_pending_orders_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass

        if user_id == await get_friend_id() and ADMIN_USER_ID:
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"⚡ <b>{who} completed all {count} pending order(s)!</b>",
                    parse_mode="HTML"
                )
            except Exception:
                pass
        return

    # In-place Refresh button in .pending view
    if data == "pending_refresh":
        if not user_is_partner:
            try:
                await query.answer("Authorized fulfiller/admin only.", show_alert=True)
            except Exception:
                pass
            return

        try:
            await query.answer("🔄 Refreshed!")
        except Exception:
            pass
        text_view, markup_view = await render_pending_orders_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        return

    # Single order dispatch card Done button
    if data.startswith("fulfill_"):
        if not user_is_partner:
            try:
                await query.answer("Authorized fulfiller/admin only.", show_alert=True)
            except Exception:
                pass
            return

        ref_id = data.replace("fulfill_", "").strip()
        who = "Sitt Nyein Aung" if user_id == await get_friend_id() else "Acey"
        try:
            await query.answer(f"✅ Marking {ref_id} as done...")
        except Exception:
            pass

        ok, res_msg, order_row = await complete_order_by_ref(context.bot, ref_id, triggered_by=who)
        if not ok:
            try:
                await query.answer(res_msg, show_alert=True)
            except Exception:
                pass
            return

        caption_or_text = query.message.caption_html if query.message.caption else query.message.text_html
        new_text = f"{caption_or_text}\n\n✅ <b>DONE ({who})</b>"
        try:
            if query.message.caption:
                await query.edit_message_caption(caption=new_text, parse_mode="HTML", reply_markup=None)
            else:
                await query.edit_message_text(text=new_text, parse_mode="HTML", reply_markup=None)
        except Exception:
            pass

        if user_id == await get_friend_id() and ADMIN_USER_ID:
            try:
                usr_label = order_row[2] if order_row else "Order"
                amt_label = f"{order_row[3]:,} R$" if order_row else ""
                await context.bot.send_message(
                    chat_id=ADMIN_USER_ID,
                    text=f"✅ <b>{who} completed {html.escape(ref_id)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                    parse_mode="HTML"
                )
            except Exception:
                pass
        return

    elif data.startswith("ordtbl:"):
        if not user_is_admin:
            return
        _, flt, page_str = data.split(":")
        await render_orders_table(query, filter_mode=flt, page=int(page_str), is_edit=True)
        return

    elif data == "partner_settle_confirm":
        if not user_is_admin:
            return
        async with aiosqlite.connect(DB_PATH) as db:
            cursor = await db.execute("UPDATE orders SET settled = 1 WHERE status IN ('PENDING', 'COMPLETED', 'PARTIAL') AND COALESCE(settled, 1) = 0")
            count = cursor.rowcount
            await db.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES ('partner_balance_offset', '0')")
            await db.commit()
        await render_partner_ledger(query, is_edit=True, banner=f"✅ Settled {count} orders & reset debt to 0!")
        return

    elif data == "partner_refresh":
        if not user_is_admin:
            return
        await render_partner_ledger(query, is_edit=True)
        return

    elif data == "partner_toggle_own_stock":
        if not user_is_admin:
            return
        status_text = await toggle_own_stock_status()
        await render_partner_ledger(query, is_edit=True, banner=status_text.split(chr(10))[0].replace("<b>", "").replace("</b>", ""))
        return

    elif data == "switch_collector_default":
        if not user_is_admin:
            return
        curr = await get_config('default_payment_collector', 'FRIEND')
        new_col = 'ME' if curr == 'FRIEND' else 'FRIEND'
        await set_config('default_payment_collector', new_col)
        await render_admin_settings(query, is_edit=True)
        return

    elif data.startswith("cfg_prompt:"):
        if not user_is_admin:
            return
        action = data.split(":", 1)[1]
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_input")]])

        prompts = {
            "DEBT": ("WAITING_SET_DEBT", "✏️ Send the current debt balance (e.g. <code>63.4k</code> or <code>63400</code> if Sitt Nyein Aung owes you, or <code>-15k</code> if you owe him):"),
            "PLUS_TIERS": ("WAITING_SET_PLUS_TIERS", "✏️ Send the 3 Plus Tier rates separated by spaces for <b>100+ / 300+ / 500+</b> (e.g. <code>57 55 53</code>):"),
            "PLUS_COST": ("WAITING_SET_PLUS_COST", "✏️ Send your Plus wholesale buy cost per 1 Robux (e.g. <code>46</code>):"),
            "GP_RATES": ("WAITING_SET_GP_RATES", "✏️ Send Group Payout <b>Sell</b> and <b>Buy</b> rates (e.g. <code>44 35</code>):"),
            "KPAY_NAMES": ("WAITING_SET_KPAY_NAMES", "✏️ Send Friend KPay Name and Your KPay Name separated by <code>|</code> (e.g. <code>Sitt Nyein Aung | Me</code>):"),
            "DONE_TEXT": ("WAITING_SET_DONE_TEXT", "✏️ Send the new <b>Order Completed & Review</b> message below.\n<i>(You can include Telegram Premium Emojis directly or use :emoji_ID:!)</i>"),
            "PLUS_GUIDE": ("WAITING_SET_PLUS_GUIDE", "✏️ Send the new <b>Plus Transfer Guide</b> text below.\n<i>(Supports Telegram Premium Emojis & HTML!)</i>"),
        }
        if action in prompts:
            st_key, pr_text = prompts[action]
            user_states[user_id] = {"state": st_key}
            await query.message.reply_text(pr_text, parse_mode="HTML", reply_markup=cancel_btn)
        return

    if data == "cancel_input":
        user_states.pop(user_id, None)
        await query.edit_message_text("❌ Operation cancelled.")
        return

    elif data.startswith("tgl_"):
        if not user_is_admin:
            return
        tgl_key = data.replace("tgl_", "").strip()
        default_val = '0' if tgl_key in ('toggle_auto_dispatch_gp_friend', 'toggle_own_stock') else '1'
        curr_val = await get_config(tgl_key, default_val)
        new_val = '0' if curr_val == '1' else '1'
        await set_config(tgl_key, new_val)
        await render_admin_settings(query, is_edit=True)
        return

    elif data.startswith("toggle_btn_"):
        btn_id = int(data.split("_")[2])
        draft = admin_post_drafts.get(user_id)
        if draft:
            if btn_id in draft["selected"]:
                draft["selected"].remove(btn_id)
            else:
                draft["selected"].append(btn_id)
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "toggle_post_layout":
        draft = admin_post_drafts.get(user_id)
        if draft:
            draft["layout"] = "2_col" if draft.get("layout", "1_col") == "1_col" else "1_col"
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "toggle_post_target":
        draft = admin_post_drafts.get(user_id)
        if draft:
            current_t = draft.get("target", "main")
            draft["target"] = "test" if current_t == "main" else "main"
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "set_custom_post_target":
        user_states[user_id] = {"state": "WAITING_POST_CUSTOM_TARGET"}
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_input")]])
        await query.message.reply_text("🎯 Send the custom Channel ID (e.g. <code>-100...</code>) or <code>@username</code>:", parse_mode="HTML", reply_markup=cancel_btn)

    elif data == "toggle_link_preview":
        draft = admin_post_drafts.get(user_id)
        if draft:
            draft["disable_preview"] = not draft.get("disable_preview", True)
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "edit_post_text":
        user_states[user_id] = {"state": "WAITING_POST_EDIT_TEXT"}
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_input")]])
        await query.message.reply_text("✏️ Send the updated text for your post caption below:", reply_markup=cancel_btn)

    elif data == "publish_channel_post":
        draft = admin_post_drafts.get(user_id)
        if not draft:
            await query.message.reply_text("❌ No active draft found.")
            return

        target_mode = draft.get("target", "main")
        main_dest = normalize_channel_id(await get_config("post_channel_id", str(POST_CHANNEL_ID)))
        test_dest = normalize_channel_id(await get_config("test_channel_id", str(TEST_CHANNEL_ID)))

        if target_mode == "custom":
            chosen_dest = normalize_channel_id(draft.get("custom_channel_id", ""))
            dest_label = f"Custom Channel ({chosen_dest})"
        elif target_mode == "test":
            chosen_dest = test_dest
            dest_label = "Test Channel"
        else:
            chosen_dest = main_dest
            dest_label = "Main Channel"

        if not chosen_dest:
            await query.message.reply_text(f"❌ {dest_label} is not configured.", parse_mode="HTML")
            return

        post_markup = await build_channel_post_markup(draft["selected"], draft.get("layout", "1_col"))
        final_post_text = render_custom_emojis(draft["text"])
        try:
            if draft.get("photo_id"):
                await context.bot.send_photo(
                    chat_id=chosen_dest,
                    photo=draft["photo_id"],
                    caption=final_post_text,
                    parse_mode="HTML",
                    reply_markup=post_markup
                )
            else:
                await context.bot.send_message(
                    chat_id=chosen_dest,
                    text=final_post_text,
                    parse_mode="HTML",
                    reply_markup=post_markup,
                    disable_web_page_preview=draft.get("disable_preview", True)
                )
            admin_post_drafts.pop(user_id, None)
            await query.message.reply_text(f"✅ Post published to <b>{dest_label}</b> successfully.", parse_mode="HTML")
            try:
                await query.message.delete()
            except Exception:
                pass
        except Exception as e:
            await query.message.reply_text(
                f"❌ <b>Failed to post:</b> {e}\n\n"
                f"• Target: <code>{chosen_dest}</code>\n"
                "• Ensure the bot is an <b>Administrator</b> in this channel with 'Post Messages' enabled.",
                parse_mode="HTML"
            )

    elif data == "cancel_channel_post":
        admin_post_drafts.pop(user_id, None)
        try:
            await query.message.delete()
        except Exception:
            pass
        await query.message.reply_text("❌ Post cancelled.")

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if not is_admin(user_id, chat_id):
        btn = InlineKeyboardMarkup([[InlineKeyboardButton("💬 Chat with Admin (@aceyredd)", url=ADMIN_DM_URL)]])
        await update.message.reply_text(
            "🔒 <b>Admin Access Required</b>\n\n"
            "This command is restricted to store administrators.\n"
            f"For inquiries or purchases, please contact: <a href='{ADMIN_DM_URL}'>@aceyredd</a>",
            parse_mode="HTML",
            reply_markup=btn
        )
        return

    admin_text = (
        "⚙️ <b>AShop Admin Command Directory</b>\n\n"
        "<b>1. In Any DM (Use <code>.cmd</code> or <code>/cmd</code>):</b>\n"
        "• <code>.p200</code> / <code>.g500</code> — Instant price quote in chat\n"
        "• <code>.p 100 user [paid] [cost]</code> — Pending Plus order\n"
        "• <code>.g 100 user [paid] [cost]</code> — Pending Group order (handled by you by default)\n"
        "• <code>.p u1:200 u2:300</code> — Multi-account Plus order\n"
        "• <code>.ps 100 user [paid] [cost]</code> — Silent Plus sale\n"
        "• <code>.receipt [#REF]</code> — Send/resend avatar receipt banner in customer DM\n"
        "• <code>.done [#REF]</code> — Complete order & send green banner + Review link\n"
        "• <code>.pending</code> | <code>.orders</code> | <code>.partner</code> | <code>.today</code> | <code>.stats</code>\n"
        "• <code>.settings</code> | <code>.settle</code> | <code>.setdebt 63.4k</code> | <code>.kpay</code> | <code>.scan</code>\n"
        "• <code>.undo</code> | <code>.check #REF</code> | <code>.delete #REF</code> | <code>.menu</code> | <code>.guide</code>\n\n"
        "<b>2. Partner DM Command (Sitt Nyein Aung):</b>\n"
        "• <code>.pending</code> (or <code>/pending</code>) — View pending orders & tap Done\n\n"
        "<b>3. Forward-to-Log (In Bot Chat):</b>\n"
        "• Forward msg + <code>po100 username</code> (or <code>go100 username</code>) — Pending order\n"
        "• Forward msg + <code>p100</code> / <code>g100</code> — Silent completed sale\n\n"
        "<b>4. Bot Chat Utilities:</b>\n"
        "• <code>/batchsale</code> | <code>/export</code> | <code>/backup</code> | <code>/emoji</code> | <code>/post</code>"
    )
    await update.message.reply_text(admin_text, parse_mode="HTML")

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    err = context.error
    if isinstance(err, (telegram.error.TimedOut, telegram.error.NetworkError)):
        print(f"[NETWORK BLIP] Telegram connection temporary drop: {err}")
        return
    print(f"[UNHANDLED EXCEPTION] {err}")

def main():
    request_config = HTTPXRequest(
        connect_timeout=25.0,
        read_timeout=25.0,
        write_timeout=25.0,
        pool_timeout=25.0
    )

    async def on_shutdown(application):
        await cleanup_receipt_engine()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .request(request_config)
        .post_init(init_db)
        .post_shutdown(on_shutdown)
        .build()
    )

    app.add_error_handler(global_error_handler)

    app.add_handler(MessageHandler(filters.UpdateType.BUSINESS_MESSAGE, handle_business_message))

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("calc", cmd_calc))
    app.add_handler(CommandHandler("emoji", cmd_emoji))
    app.add_handler(InlineQueryHandler(handle_inline_query))
    app.add_handler(CallbackQueryHandler(handle_callback_query))

    app.add_handler(CommandHandler(["admin", "help"], cmd_admin))
    app.add_handler(CommandHandler(["settings", "rates"], cmd_settings))
    app.add_handler(CommandHandler("backup", cmd_backup))
    app.add_handler(CommandHandler("setplus", cmd_setplus))
    app.add_handler(CommandHandler("setgp", cmd_setgp))
    app.add_handler(CommandHandler("setrate", cmd_setrate))
    app.add_handler(CommandHandler("setfriend", cmd_setfriend))
    app.add_handler(CommandHandler("setplusguide", cmd_setplusguide))
    app.add_handler(CommandHandler("setdonetext", cmd_setdonetext))

    app.add_handler(CommandHandler(["orders", "table"], cmd_orders))
    app.add_handler(CommandHandler(["partner", "debt"], cmd_partner))
    app.add_handler(CommandHandler("setdebt", cmd_setdebt))
    app.add_handler(CommandHandler("ownstock", cmd_ownstock))
    app.add_handler(CommandHandler("settle", cmd_settle))

    app.add_handler(CommandHandler("buttons", cmd_buttons))
    app.add_handler(CommandHandler("addbtn", cmd_addbtn))
    app.add_handler(CommandHandler("delbtn", cmd_delbtn))
    app.add_handler(CommandHandler("setpostchannel", cmd_setpostchannel))
    app.add_handler(CommandHandler("settestchannel", cmd_settestchannel))

    app.add_handler(CommandHandler("order", cmd_order))
    app.add_handler(CommandHandler("sale", cmd_sale))
    app.add_handler(CommandHandler("gporder", cmd_gporder))
    app.add_handler(CommandHandler("gpsale", cmd_gpsale))
    app.add_handler(CommandHandler(["batchsale", "bsale"], cmd_batchsale))
    app.add_handler(CommandHandler("preorder", cmd_preorder))
    app.add_handler(CommandHandler(["receipt", "sendreceipt"], cmd_receipt))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler(["doneall", "completeall"], cmd_doneall))
    app.add_handler(CommandHandler("hold", cmd_hold))
    app.add_handler(CommandHandler(["user", "roblox", "lookup"], cmd_user_lookup))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler("delete", cmd_delete))
    app.add_handler(CommandHandler("pending", cmd_pending))
    app.add_handler(CommandHandler("preorders", cmd_preorders))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler("export", cmd_export))

    app.add_handler(MessageHandler(filters.PHOTO & filters.CaptionRegex(r"^/post"), handle_admin_post_message))
    app.add_handler(CommandHandler("post", handle_admin_post_message))

    app.add_handler(MessageHandler(filters.FORWARDED & ~filters.TEXT & ~filters.COMMAND, handle_forwarded_customer_message))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_user_text))

    print("AShop Utility Bot (Modular) is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()