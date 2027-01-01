import asyncio
import datetime
import html
import io
import os
import random
import re
import time
import traceback
import aiosqlite
import telegram.error
from telegram.request import HTTPXRequest
from telegram import (
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQueryResultArticle,
    InputMediaPhoto,
    InputTextMessageContent,
    Update,
    WebAppInfo,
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
    ADMIN_USER_ID,
    APP_ENV,
    BOT_LINK,
    DB_PATH,
    DEFAULT_MAINTENANCE_MSG,
    DEFAULT_PLUS_GUIDE,
    DEFAULT_PUBLIC_GREETING,
    DISCORD_URL,
    FACEBOOK_URL,
    FAQ_URL,
    MMT_TZ,
    POST_CHANNEL_ID,
    PUBLIC_RECEIPT_CHANNEL_ID,
    TEST_CHANNEL_ID,
    TIKTOK_URL,
    BOT_TOKEN,
    WEB_API_PORT,
    adjust_method_stock_qty,
    adjust_partner_debt,
    admin_forward_cache,
    admin_post_drafts,
    assert_env_isolation,
    calculate_robux_price,
    can_fulfill_orders,
    censor_roblox_name,
    check_anti_spam,
    create_online_db_backup,
    expire_stale_miniapp_checkouts,
    ensure_customer_referral_code,
    log_app_event,
    get_action_chat_id,
    get_admin_dm_url,
    get_admin_handle,
    get_admin_name,
    get_backup_chat_id,
    get_config,
    get_current_partner_debt,
    get_customer_completed_order_count,
    get_friend_id,
    get_kpay_label,
    get_method_rates,
    get_noti_group_id,
    get_ops_chat_id,
    get_partner_name,
    get_shop_name,
    get_user_lang,
    init_db,
    is_admin,
    is_feature_enabled,
    is_friend_or_admin,
    is_partner_fulfill_enabled,
    is_valid_http_url,
    log_order_debt_add,
    normalize_channel_id,
    normalize_stock_units,
    notify_heard_about,
    notify_ops_error,
    now_mmt,
    now_mmt_iso,
    open_db,
    parse_debt_amount,
    parse_mmt,
    prune_old_backups,
    prune_runtime_caches,
    remove_db_admin,
    render_custom_emojis,
    restore_env_admin,
    revoke_env_admin,
    set_config,
    set_exact_partner_debt,
    set_telegram_bot,
    set_user_lang,
    toggle_db_admin,
    user_states,
)
from bshop_client import close_bshop_http_client, is_bshop_configured
from kpay_ocr import ensure_kpay_column, get_cached_qr_payload, render_clean_qr_png
from orders_crm import (
    approve_miniapp_checkout,
    approve_wallet_topup,
    close_partial_order_with_refund,
    enable_buyer_partial_refund_by_ref,
    build_command_directory_text,
    build_dm_self_service_menu,
    build_friend_dispatch_text,
    build_order_card_keyboard,
    build_order_mistake_warnings,
    build_stats_keyboard,
    cancel_bshop_order_by_ref,
    check_bshop_balance_and_ledger,
    cmd_addadmin,
    cmd_adddebt,
    cmd_admins,
    cmd_addcreator,
    cmd_backup,
    cmd_batchsale,
    cmd_bf,
    cmd_bfs,
    cmd_bshop,
    cmd_bshop_cancel,
    cmd_bshop_check,
    cmd_bshop_limit,
    cmd_bshop_send,
    cmd_check,
    cmd_checkgroup,
    cmd_checkouts,
    cmd_creators,
    cmd_creatorstats,
    cmd_customer_lookup,
    cmd_debtlog,
    cmd_delcreator,
    cmd_delete,
    cmd_done,
    cmd_doneall,
    cmd_edit_order,
    cmd_enhance,
    cmd_export,
    cmd_gcorder,
    cmd_gcsale,
    cmd_giftcard,
    cmd_giftdone,
    cmd_giftlog,
    cmd_gporder,
    cmd_gpsale,
    cmd_hold,
    cmd_holds,
    cmd_monthly,
    cmd_notime,
    cmd_order,
    cmd_orders,
    cmd_ownstock,
    cmd_addkpay,
    cmd_autobackup,
    cmd_partner,
    cmd_pause,
    cmd_pending,
    cmd_ping,
    cmd_preorder,
    cmd_preorders,
    cmd_promo,
    cmd_rates,
    cmd_setversion,
    cmd_receipt,
    cmd_refund,
    cmd_removeadmin,
    cmd_resume,
    cmd_sale,
    cmd_scan,
    cmd_search,
    cmd_setbfgprate,
    cmd_setbfmarkup,
    cmd_setdebt,
    cmd_setdonetext,
    cmd_setfriend,
    cmd_setgp,
    cmd_setgc,
    cmd_setkpaygp,
    cmd_setkpayphone,
    cmd_setkpayqr,
    cmd_setminiapp,
    cmd_setnotigroup,
    cmd_setordergroup,
    cmd_setplus,
    cmd_setplusguide,
    cmd_setrate,
    cmd_setrblxcookie,
    cmd_setrblxgroups,
    cmd_setreferralreward,
    cmd_setreviewchannel,
    cmd_setreviewcashback,
    cmd_setstock,
    cmd_setsupportgp,
    cmd_settings,
    cmd_setvouchcount,
    cmd_setvouchpost,
    cmd_stats,
    cmd_stock,
    cmd_subdebt,
    cmd_today,
    cmd_togglefwd,
    cmd_ttgporder,
    cmd_ttgpsale,
    cmd_ttorder,
    cmd_ttsale,
    cmd_undo,
    cmd_user_lookup,
    cmd_app,
    cmd_appusers,
    cmd_help,
    cmd_setactiongroup,
    cmd_setappordergroup,
    cmd_setbackupgroup,
    cmd_setbal,
    cmd_walletadd,
    render_admin_settings,
    render_app_hub,
    render_appusers_view,
    render_creators_summary,
    render_help_menu,
    render_kpay_center,
    render_stock_summary,
    complete_all_pending_orders,
    complete_giftcard_order_by_ref,
    complete_order_by_ref,
    dispatch_order_to_friend,
    ensure_order_group_allowed,
    extract_forward_metadata,
    fetch_period_stats_data,
    format_debt_change_reply,
    format_method_dot,
    format_stats_breakdown_caption,
    forward_kpay_receipt_to_friend,
    _short_btn_user,
    handle_business_message,
    handle_forwarded_customer_message,
    handle_owner_remote_dm,
    handle_support_group_reply,
    handle_vouch_callback,
    handle_vouch_comment_counter,
    parse_quick_forward_code,
    pause_order_timer_by_ref,
    refund_failed_bf_checkout_to_wallet,
    retry_failed_bf_order,
    reject_miniapp_checkout,
    reject_wallet_topup,
    render_admin_settings,
    render_admins_panel,
    render_bshop_ledger_view,
    render_bshop_order_check_view,
    render_bshop_recent_orders_view,
    render_bshop_status_view,
    render_debt_ledger_log,
    render_holds_orders_view,
    render_orders_table,
    render_partner_ledger,
    render_pending_orders_view,
    request_miniapp_reupload,
    resume_held_order_by_ref,
    resume_order_timer_by_ref,
    resolve_order_debt_fields,
    run_enhance_receipt_action,
    submit_order_to_bshop,
    sync_bshop_active_orders,
    toggle_own_stock_status,
)

from receipt_gen import close_roblox_http_client, generate_stats_card_image

async def _build_public_redirect_reply():
    shop_name = await get_shop_name()
    dm_url = await get_admin_dm_url()
    admin_handle = await get_admin_handle()
    raw_tpl = await get_config('dm_public_greeting_text', DEFAULT_PUBLIC_GREETING)
    body = raw_tpl.replace("{shop_name}", html.escape(shop_name)).replace("{admin_handle}", html.escape(admin_handle or "Admin"))
    if is_valid_http_url(dm_url):
        lbl = html.escape(admin_handle or "Admin")
        body += f"\n👉 <a href='{html.escape(dm_url)}'>{lbl}</a>"
        btn = InlineKeyboardMarkup([[InlineKeyboardButton(f"💬 Message {admin_handle or 'Admin'}", url=dm_url)]])
    else:
        btn = None
    return render_custom_emojis(body), btn

# ==========================================
# SECURE START & ACCESS CONTROL
# ==========================================
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    if update.effective_chat.type in ("group", "supergroup"):
        return

    # Capture referral deep link (/start ref_<uid_or_short_code>) once for new customers
    if context.args:
        arg0 = str(context.args[0] or "").strip()
        if arg0.startswith("ref_") and len(arg0) > 4:
            ref_tok = arg0[4:].strip()
            try:
                now_iso = datetime.datetime.now(MMT_TZ).isoformat()
                u_name = (update.effective_user.username or "").strip().lstrip("@")
                f_name = (update.effective_user.full_name or "").strip()
                async with aiosqlite.connect(DB_PATH) as db:
                    ref_uid = 0
                    if ref_tok.isdigit():
                        ref_uid = int(ref_tok)
                    else:
                        r_code_row = await (
                            await db.execute(
                                "SELECT tg_user_id FROM customers WHERE UPPER(COALESCE(referral_code, '')) = UPPER(?) LIMIT 1",
                                (ref_tok,),
                            )
                        ).fetchone()
                        if r_code_row:
                            ref_uid = int(r_code_row[0] or 0)
                    if ref_uid > 0 and ref_uid != user_id:
                        ref_completed = await get_customer_completed_order_count(db, ref_uid)
                        circ_row = await (
                            await db.execute("SELECT COALESCE(referred_by, 0) FROM customers WHERE tg_user_id = ?", (ref_uid,))
                        ).fetchone()
                        if ref_completed >= 1 and (not circ_row or int(circ_row[0] or 0) != user_id):
                            await db.execute(
                                """
                                INSERT OR IGNORE INTO customers (
                                    tg_user_id, username, full_name, roblox_usernames,
                                    total_orders, total_robux, total_spent_mmk, first_order_at, last_order_at,
                                    has_vouched, vouch_count, a_coins, wallet_balance_mmk, created_at,
                                    referred_by, referral_rewarded
                                ) VALUES (?, ?, ?, '', 0, 0, 0, ?, ?, 0, 0, 0, 0, ?, ?, 0)
                                """,
                                (user_id, u_name, f_name, now_iso, now_iso, now_iso, ref_uid),
                            )
                            await db.execute(
                                """
                                UPDATE customers SET referred_by = ?
                                WHERE tg_user_id = ?
                                  AND COALESCE(referred_by, 0) = 0
                                  AND COALESCE(total_orders, 0) = 0
                                  AND NOT EXISTS (
                                      SELECT 1 FROM orders o WHERE o.customer_chat_id = ? AND o.status = 'COMPLETED'
                                  )
                                  AND NOT EXISTS (
                                      SELECT 1 FROM customers r WHERE r.tg_user_id = ? AND COALESCE(r.referred_by, 0) = ?
                                  )
                                """,
                                (ref_uid, user_id, user_id, ref_uid, user_id),
                            )
                            await db.commit()
            except Exception as exc_ref:
                print(f"[REFERRAL START ERR] {exc_ref}")

    user_states.pop(user_id, None)
    shop_name = await get_shop_name()

    # 1. Store Admin Access
    if is_admin(user_id, chat_id):
        curr_debt = await get_current_partner_debt()
        def_col = await get_config('default_payment_collector', 'FRIEND')
        kpay_lbl = await get_kpay_label(def_col)
        t1 = await get_config('tier1_rate', '59')
        t2 = await get_config('tier2_rate', '58')
        t3 = await get_config('tier3_rate', '57')
        plus_cost = await get_config('plus_buy_rate', '46')
        gp_sell = await get_config('gp_sell_rate', '46')
        gp_cost = await get_config('gp_buy_rate', '36')

        msg = (
            f"👑 <b>{html.escape(shop_name)} Business CRM &amp; Order Dispatch</b>\n\n"
            "Bot is active and connected to <b>Telegram Business DMs</b>.\n\n"
            f"• <b>Active KPay:</b> <code>kpay - {html.escape(kpay_lbl)}</code>\n"
            f"• <b>Partner Debt:</b> <code>{curr_debt:,} MMK</code>\n"
            f"• <b>Plus Rates (100/200/500+):</b> {t1} / {t2} / {t3} Ks (Cost: {plus_cost} Ks)\n"
            f"• <b>Group Rates (Sell/Buy):</b> {gp_sell} / {gp_cost} Ks\n\n"
            "<b>Quick Commands:</b>\n"
            "• <code>/admin</code> | <code>/stats</code> — Complete command directory\n"
            "• <code>/today</code> — Interactive visual dashboard\n"
            "• <code>/ping</code> — Latency &amp; system health\n"
            "• <code>/pending</code> — View active pending orders\n"
            "• <code>/orders</code> — Interactive orders table\n"
            "• <code>/settings</code> — Admin Control Center"
        )
        miniapp_url = (await get_config('miniapp_url', '')).strip()
        miniapp_on = await get_config('toggle_miniapp_enabled', '1') == '1'
        adm_kb = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Open Mini App Store", web_app=WebAppInfo(url=miniapp_url))]])
            if miniapp_on and is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
            else None
        )
        await update.message.reply_text(msg, parse_mode="HTML", reply_markup=adm_kb)
        return

    # 2. Fulfillment Partner Access
    if await is_friend_or_admin(user_id, chat_id):
        partner_name = await get_partner_name()
        can_done = await is_partner_fulfill_enabled()
        if can_done:
            msg = (
                f"🤝 <b>{html.escape(shop_name)} Partner Fulfillment Station</b>\n\n"
                f"Welcome, <b>{html.escape(partner_name)}</b>!\n\n"
                "• Send <code>/pending</code> (or <code>.pending</code> in chat) to view and fulfill orders.\n"
                "• Send <code>/ping</code> (or <code>.ping</code>) to check bot &amp; Roblox API status.\n"
                "• When an order is completed, tap the <b>Done</b> button on the order card."
            )
        else:
            msg = (
                f"🤝 <b>{html.escape(shop_name)} Partner Station</b>\n\n"
                f"Welcome, <b>{html.escape(partner_name)}</b>!\n"
                "🔒 <i>Order completion permission is currently turned OFF by Admin.</i>\n"
                "• You can still use <code>/calc</code>, <code>/user</code>, and <code>/ping</code>."
            )
        miniapp_url = (await get_config('miniapp_url', '')).strip()
        miniapp_on = await get_config('toggle_miniapp_enabled', '1') == '1'
        adm_kb = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🛒 Open Mini App Store", web_app=WebAppInfo(url=miniapp_url))]])
            if miniapp_on and is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
            else None
        )
        await update.message.reply_text(msg, parse_mode="HTML", reply_markup=adm_kb)
        return

    # 3. Public / Customers: Language-synced greeting + optional mini-onboarding survey
    chosen_lang = ""
    heard_about = ""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            l_row = await (await db.execute("SELECT lang FROM user_settings WHERE user_id = ?", (user_id,))).fetchone()
            if l_row and str(l_row[0] or "").strip().lower() in ("en", "mm", "my"):
                raw_l = str(l_row[0]).strip().lower()
                chosen_lang = "mm" if raw_l in ("mm", "my") else "en"
            h_row = await (await db.execute("SELECT COALESCE(heard_about, '') FROM customers WHERE tg_user_id = ?", (user_id,))).fetchone()
            if h_row:
                heard_about = str(h_row[0] or "").strip()
    except Exception:
        pass

    miniapp_url = (await get_config('miniapp_url', '')).strip()
    miniapp_on = await get_config('toggle_miniapp_enabled', '1') == '1'
    has_webapp = miniapp_on and is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
    open_row = [[InlineKeyboardButton("🛒 Open AShop Store", web_app=WebAppInfo(url=miniapp_url))]] if has_webapp else []

    if not chosen_lang:
        # First-time user: ask EN / MM first (recommend English clearly)
        welcome_bi = (
            f"👋 <b>Welcome to {html.escape(shop_name)}!</b>\n"
            f"<b>{html.escape(shop_name)} မှ ကြိုဆိုပါတယ်!</b>\n\n"
            "Buy Robux, official Gift Cards &amp; Blox Fruits 24/7 inside our app — zero passwords required.\n"
            "အက်ပ်ထဲတွင် Robux၊ Gift Card နှင့် Blox Fruits များကို Password မလိုဘဲ ၂၄ နာရီ ဝယ်ယူနိုင်ပါသည်။\n\n"
            "Choose your language / ဘာသာစကား ရွေးချယ်ပါ:\n"
            "<i>💡 English is recommended — some Burmese translations can be confusing.</i>"
        )
        kb_rows = [
            [
                InlineKeyboardButton("🇬🇧 English (Recommended)", callback_data="onboard_lang:en"),
                InlineKeyboardButton("🇲🇲 မြန်မာ", callback_data="onboard_lang:mm"),
            ],
        ] + open_row
        await update.message.reply_text(welcome_bi, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows))
        return

    is_mm = chosen_lang == "mm"
    if not heard_about:
        open_btn_lbl = "🛒 AShop စတိုးဖွင့်ရန်" if is_mm else "🛒 Open AShop Store"
        survey_text = (
            f"👋 <b>{html.escape(shop_name)} မှ ကြိုဆိုပါတယ်!</b>\n\n"
            "Robux၊ တရားဝင် Gift Card နှင့် Blox Fruits များကို အက်ပ်ထဲတွင် ၂၄ နာရီ ဝယ်ယူနိုင်ပါသည်။\n\n"
            "တစ်ခုလောက်မေးပါရစေ — <b>AShop အကြောင်း ဘယ်ကနေ သိခဲ့တာလဲ?</b>"
            if is_mm
            else f"👋 <b>Welcome to {html.escape(shop_name)}!</b>\n\n"
            "Buy Robux, official Gift Cards &amp; Blox Fruits 24/7 right inside our app.\n\n"
            "Quick question — <b>where did you hear about AShop?</b>"
        )
        kb_rows = ([
            [InlineKeyboardButton(open_btn_lbl, web_app=WebAppInfo(url=miniapp_url))]
        ] if has_webapp else []) + [
            [
                InlineKeyboardButton("👥 Friends", callback_data="heard:Friends"),
                InlineKeyboardButton("📘 Facebook", callback_data="heard:Facebook"),
            ],
            [
                InlineKeyboardButton("🎵 TikTok", callback_data="heard:TikTok"),
                InlineKeyboardButton("✈️ Telegram", callback_data="heard:Telegram"),
            ],
            [
                InlineKeyboardButton("▶️ YouTube", callback_data="heard:YouTube"),
                InlineKeyboardButton("✍️ Other" if not is_mm else "✍️ အခြား (ရိုက်ထည့်)", callback_data="heard:Other"),
            ],
            [
                InlineKeyboardButton("Skip" if not is_mm else "ကျော်မည်", callback_data="heard:skip"),
                InlineKeyboardButton("🇲🇲 မြန်မာ" if not is_mm else "🇬🇧 English", callback_data=f"onboard_lang:{'mm' if not is_mm else 'en'}"),
            ],
        ]
        await update.message.reply_text(survey_text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows))
        return

    public_msg, btn = await _build_public_redirect_reply()
    if has_webapp:
        open_btn_lbl = "🛒 AShop စတိုးဖွင့်ရန်" if is_mm else "🛒 Open AShop Store"
        rows = [[InlineKeyboardButton(open_btn_lbl, web_app=WebAppInfo(url=miniapp_url))]]
        if btn and btn.inline_keyboard:
            rows.extend(list(btn.inline_keyboard))
        rows.append([InlineKeyboardButton("🇲🇲 မြန်မာ" if not is_mm else "🇬🇧 English", callback_data=f"onboard_lang:{'mm' if not is_mm else 'en'}")])
        btn = InlineKeyboardMarkup(rows)
    await update.message.reply_text(public_msg, parse_mode="HTML", reply_markup=btn)


async def cmd_referral(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Public /referral command with 1-completed-order unlock gate."""
    if not update.effective_user or not update.message:
        return
    if update.effective_chat and update.effective_chat.type in ("group", "supergroup"):
        return
    user_id = int(update.effective_user.id)
    chosen_lang = await get_user_lang(user_id)
    is_mm = str(chosen_lang or "").strip().lower() in ("mm", "my")
    miniapp_url = (await get_config("miniapp_url", "")).strip() or "https://app.ashopmyanmar.com"
    web_base = (os.getenv("WEB_APP_URL", "") or "https://app.ashopmyanmar.com").rstrip("/")
    bot_username = (context.bot.username or "ashopautobot").strip().lstrip("@")
    has_webapp = is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
    open_btn = (
        InlineKeyboardButton("🛒 Robux ဝယ်ယူရန်" if is_mm else "🛒 Open AShop / Browse Robux", web_app=WebAppInfo(url=miniapp_url))
        if has_webapp
        else InlineKeyboardButton("🛒 Browse Robux", url=web_base)
    )

    async with open_db() as db:
        completed_cnt = await get_customer_completed_order_count(db, user_id)
        if completed_cnt < 1:
            msg = (
                "🔒 <b>ဖိတ်ခေါ်မှု လင့်ခ် ပိတ်ထားဆဲဖြစ်ပါသည်</b>\n\n"
                "သင့်ဖိတ်ခေါ်မှုလင့်ခ်ကို ဖွင့်ပြီး <b>3% Wallet Credit</b> ရယူရန် ပထမဆုံး အော်ဒါ (၁) ခု ပြီးစီးအောင် ဝယ်ယူပါ။"
                if is_mm
                else "🔒 <b>Referral Link Locked</b>\n\n"
                "Complete your first order to unlock your referral link &amp; earn <b>3% Wallet Credit</b>!"
            )
            await update.message.reply_text(msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[open_btn]]))
            return

        code = await ensure_customer_referral_code(db, user_id)
        await db.commit()
        ref_cnt_row = await (
            await db.execute("SELECT COUNT(*) FROM customers WHERE referred_by = ?", (user_id,))
        ).fetchone()
        ref_count = int((ref_cnt_row[0] if ref_cnt_row else 0) or 0)
        earn_row = await (
            await db.execute(
                "SELECT COALESCE(SUM(delta_mmk), 0) FROM wallet_ledger WHERE tg_user_id = ? AND tx_type = 'REFERRAL_CASHBACK'",
                (user_id,),
            )
        ).fetchone()
        earned_mmk = int((earn_row[0] if earn_row else 0) or 0)

    tg_link = f"https://t.me/{bot_username}?start=ref_{code}"
    web_link = f"{web_base}/?ref={code}"
    pct_val = await get_config("referral_reward_pct", "3")
    min_val = await get_config("referral_min_order_mmk", "5000")
    try:
        min_fmt = f"{int(float(min_val)):,}"
    except ValueError:
        min_fmt = "5,000"
    if is_mm:
        msg = (
            f"🎁 <b>AShop ဖိတ်ခေါ်မှု အစီအစဉ် ({html.escape(str(pct_val))}% Wallet Credit)</b>\n\n"
            f"• <b>သင့်ကုဒ်:</b> <code>{html.escape(code)}</code>\n"
            f"• <b>Telegram လင့်ခ်:</b>\n<code>{html.escape(tg_link)}</code>\n"
            f"• <b>Web App လင့်ခ်:</b>\n<code>{html.escape(web_link)}</code>\n\n"
            f"• ဖိတ်ခေါ်ထားသူ: <b>{ref_count:,}</b> ဦး\n"
            f"• ရရှိပြီး Wallet Credit: <b>{earned_mmk:,} Ks</b>\n\n"
            f"<i>သူငယ်ချင်း၏ ပထမဆုံး အော်ဒါ ({min_fmt} Ks နှင့်အထက်) ပြီးစီးပါက သင့် Wallet ထဲသို့ {html.escape(str(pct_val))}% အော်တိုဝင်ပါမည်။</i>"
        )
    else:
        msg = (
            f"🎁 <b>AShop Referral Program ({html.escape(str(pct_val))}% Wallet Credit)</b>\n\n"
            f"• <b>Your Code:</b> <code>{html.escape(code)}</code>\n"
            f"• <b>Telegram Link:</b>\n<code>{html.escape(tg_link)}</code>\n"
            f"• <b>Web App Link:</b>\n<code>{html.escape(web_link)}</code>\n\n"
            f"• Friends Invited: <b>{ref_count:,}</b>\n"
            f"• Total Earned: <b>{earned_mmk:,} Ks</b>\n\n"
            f"<i>You earn {html.escape(str(pct_val))}% Wallet Credit when a referred friend completes their first order ({min_fmt} Ks+).</i>"
        )
    await update.message.reply_text(msg, parse_mode="HTML", reply_markup=InlineKeyboardMarkup([[open_btn]]))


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
    iq_user_id = update.inline_query.from_user.id
    if not await is_friend_or_admin(iq_user_id, iq_user_id):
        await update.inline_query.answer([], cache_time=60)
        return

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
    msg = update.message
    if not msg or not msg.text or not update.effective_user or not update.effective_chat:
        return
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    raw_text = msg.text.strip()

    # Interactive Gift Card PIN submission after tapping "🎁 Enter PIN(s)" on an order card
    pending_gc_map = context.bot_data.get("pending_gc_pin")
    if pending_gc_map and (chat_id, user_id) in pending_gc_map and is_admin(user_id, chat_id):
        target_ref = pending_gc_map.pop((chat_id, user_id), "")
        if target_ref:
            if raw_text.lower() in ("cancel", "/cancel"):
                await msg.reply_text(f"Cancelled PIN entry for <code>{html.escape(target_ref)}</code>.", parse_mode="HTML")
                return
            pin_lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
            admin_name = await get_admin_name()
            ok_gc, sum_gc, _ = await complete_giftcard_order_by_ref(
                context.bot,
                target_ref,
                "\n".join(pin_lines),
                triggered_by=admin_name,
                reply_chat_id=chat_id,
            )
            await msg.reply_text(sum_gc, parse_mode="HTML")
            if not ok_gc:
                pending_gc_map[(chat_id, user_id)] = target_ref
            return

    state_info = user_states.get(user_id)
    if state_info and state_info.get("state") == "WAITING_HEARD_ABOUT" and update.effective_chat.type == "private":
        user_states.pop(user_id, None)
        answer = " ".join(raw_text.split())[:120].strip()
        if not answer or answer.lower() in ("/cancel", "cancel", "skip"):
            return
        u_name = (update.effective_user.username or "").strip().lstrip("@")
        f_name = (update.effective_user.full_name or "").strip()
        try:
            async with open_db() as db:
                await db.execute("UPDATE customers SET heard_about = ? WHERE tg_user_id = ?", (answer, user_id))
                await db.commit()
        except Exception as exc_h:
            print(f"[HEARD ABOUT SAVE ERR] {exc_h}")
        asyncio.create_task(notify_heard_about(user_id, f_name, u_name, answer))
        u_lang = await get_user_lang(user_id)
        is_mm = u_lang in ("mm", "my")
        miniapp_url = (await get_config('miniapp_url', '')).strip()
        miniapp_on = await get_config('toggle_miniapp_enabled', '1') == '1'
        kb = (
            InlineKeyboardMarkup([[InlineKeyboardButton("🛒 AShop စတိုးဖွင့်ရန်" if is_mm else "🛒 Open AShop Store", web_app=WebAppInfo(url=miniapp_url))]])
            if miniapp_on and is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
            else None
        )
        thanks = "ကျေးဇူးတင်ပါတယ်ဗျ! အောက်ပါခလုတ်ကိုနှိပ်ပြီး စတင်ဝယ်ယူနိုင်ပါတယ်။" if is_mm else "Thanks for sharing! Tap below to open the AShop Store."
        await msg.reply_text(thanks, parse_mode="HTML", reply_markup=kb)
        return

    if state_info and is_admin(user_id, chat_id):
        current_state = state_info.get("state")

        if current_state == "WAITING_SET_DEBT":
            user_states.pop(user_id, None)
            toks = raw_text.split()
            int_val = parse_debt_amount(toks[0], allow_negative=True, allow_zero=True) if toks else None
            if int_val is None:
                await msg.reply_text(
                    "❌ Invalid number (e.g. <code>900k</code>, <code>-15k</code>, or <code>0</code>).",
                    parse_mode="HTML",
                )
                return
            note = " ".join(toks[1:]).strip()
            res = await set_exact_partner_debt(int_val, actor_id=user_id, note=note)
            p_name = await get_partner_name()
            m_name = await get_kpay_label("ME")
            await msg.reply_text(
                format_debt_change_reply("Exact Partner Debt Set", res, p_name, m_name, note=note),
                parse_mode="HTML",
            )
            return

        elif current_state == "WAITING_ADD_DEBT":
            user_states.pop(user_id, None)
            toks = raw_text.split()
            int_val = parse_debt_amount(toks[0], allow_negative=False, allow_zero=False) if toks else None
            if int_val is None:
                await msg.reply_text(
                    "❌ Enter a positive amount (e.g. <code>50k cash correction</code>).",
                    parse_mode="HTML",
                )
                return
            note = " ".join(toks[1:]).strip()
            res = await adjust_partner_debt(int_val, "MANUAL_ADD", actor_id=user_id, note=note)
            p_name = await get_partner_name()
            m_name = await get_kpay_label("ME")
            await msg.reply_text(
                format_debt_change_reply("Added to Partner Debt", res, p_name, m_name, note=note),
                parse_mode="HTML",
            )
            return

        elif current_state == "WAITING_SUB_DEBT":
            user_states.pop(user_id, None)
            toks = raw_text.split()
            int_val = parse_debt_amount(toks[0], allow_negative=False, allow_zero=False) if toks else None
            if int_val is None:
                await msg.reply_text(
                    "❌ Enter a positive amount (e.g. <code>200k KPay transfer</code>).",
                    parse_mode="HTML",
                )
                return
            note = " ".join(toks[1:]).strip()
            res = await adjust_partner_debt(-int_val, "MANUAL_SUB", actor_id=user_id, note=note)
            p_name = await get_partner_name()
            m_name = await get_kpay_label("ME")
            await msg.reply_text(
                format_debt_change_reply("Subtracted from Partner Debt", res, p_name, m_name, note=note),
                parse_mode="HTML",
            )
            return

        elif current_state == "WAITING_SET_PLUS_TIERS":
            user_states.pop(user_id, None)
            pts = raw_text.split()
            if len(pts) >= 3:
                try:
                    r1, r2, r3 = float(pts[0]), float(pts[1]), float(pts[2])
                    if not (0 < r1 <= 10000 and 0 < r2 <= 10000 and 0 < r3 <= 10000):
                        raise ValueError
                    bc = float(pts[3]) if len(pts) >= 4 else None
                    if bc is not None and not (0 < bc <= 10000):
                        raise ValueError
                except ValueError:
                    await msg.reply_text("❌ Rates must be valid positive numbers (e.g. <code>59 58 57 49</code>).", parse_mode="HTML")
                    return
                await set_config('tier1_rate', str(r1))
                await set_config('tier2_rate', str(r2))
                await set_config('tier3_rate', str(r3))
                cost_info = ""
                if bc is not None:
                    await set_config('plus_buy_rate', str(bc))
                    cost_info = f" | Buy Cost: <code>{bc:g} Ks</code>"
                await msg.reply_text(f"✅ Plus Tiers updated: <code>{r1:g} / {r2:g} / {r3:g} Ks</code>{cost_info}", parse_mode="HTML")
            else:
                await msg.reply_text("❌ Send 3 numbers (e.g. <code>59 58 57</code>) or 4 with buy cost (e.g. <code>59 58 57 49</code>).", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_PLUS_COST":
            user_states.pop(user_id, None)
            try:
                cv = float(raw_text)
                if not (0 < cv <= 10000):
                    raise ValueError
                await set_config('plus_buy_rate', str(cv))
                await msg.reply_text(f"✅ Plus Buy Cost updated to: <code>{cv:g} Ks</code>", parse_mode="HTML")
            except ValueError:
                await msg.reply_text("❌ Invalid number.")
            return

        elif current_state == "WAITING_SET_GP_RATES":
            user_states.pop(user_id, None)
            pts = raw_text.split()
            if len(pts) >= 2:
                try:
                    gs, gb = float(pts[0]), float(pts[1])
                    if not (0 < gs <= 10000 and 0 < gb <= 10000):
                        raise ValueError
                except ValueError:
                    await msg.reply_text("❌ Rates must be valid positive numbers (e.g. <code>46 36</code>).", parse_mode="HTML")
                    return
                await set_config('gp_sell_rate', str(gs))
                await set_config('gp_buy_rate', str(gb))
                await msg.reply_text(f"✅ Group Rates updated: Sell <code>{gs:g}</code> / Buy <code>{gb:g} Ks</code>", parse_mode="HTML")
            else:
                await msg.reply_text("❌ Send 2 numbers (e.g. <code>46 36</code>).", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_GC_RATES":
            user_states.pop(user_id, None)
            pts = raw_text.split()
            if len(pts) >= 1 and pts[0].replace(",", "").isdigit():
                sell_v = pts[0].replace(",", "")
                await set_config('gc_10_sell', sell_v)
                buy_info = ""
                if len(pts) >= 2 and pts[1].replace(",", "").isdigit():
                    buy_v = pts[1].replace(",", "")
                    await set_config('gc_10_buy', buy_v)
                    buy_info = f" / Buy <code>{int(buy_v):,} Ks</code>"
                await msg.reply_text(f"✅ <b>$10 Gift Card Rate updated:</b> Sell <code>{int(sell_v):,} Ks</code>{buy_info}", parse_mode="HTML")
            else:
                await msg.reply_text("❌ Send sell (and optional buy) MMK price (e.g. <code>58000 50000</code>).", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_KPAY_NAMES":
            user_states.pop(user_id, None)
            if "|" in raw_text:
                f_name, m_name = [p.strip() for p in raw_text.split("|", 1)]
                await set_config('friend_kpay_name', f_name)
                await set_config('my_kpay_name', m_name)
                await msg.reply_text(f"✅ KPay Names updated:\n• Partner: <code>{html.escape(f_name)}</code>\n• Admin: <code>{html.escape(m_name)}</code>", parse_mode="HTML")
            else:
                await set_config('friend_kpay_name', raw_text)
                await msg.reply_text(f"✅ Partner KPay Name updated to: <code>{html.escape(raw_text)}</code>", parse_mode="HTML")
            return

        elif current_state in ("WAITING_SET_FRIEND_KPAY_PHONE", "WAITING_SET_MY_KPAY_PHONE"):
            user_states.pop(user_id, None)
            clean_ph = "".join(ch for ch in raw_text if ch.isdigit())
            if len(clean_ph) < 7 or len(clean_ph) > 15:
                await msg.reply_text("⚠️ Please send a valid phone number (digits only, e.g. <code>09692921232</code>).", parse_mode="HTML")
                return
            is_fr = current_state == "WAITING_SET_FRIEND_KPAY_PHONE"
            await set_config('friend_kpay_phone' if is_fr else 'my_kpay_phone', clean_ph)
            await set_config('friend_kpay_last4' if is_fr else 'my_kpay_last4', clean_ph[-4:])
            lbl = "Partner" if is_fr else "Owner"
            await msg.reply_text(f"✅ Updated <b>{lbl} KPay Phone</b> to <code>{html.escape(clean_ph)}</code> (last4: <code>{clean_ph[-4:]}</code>).", parse_mode="HTML")
            return

        elif current_state == "WAITING_SET_SHOP_INFO":
            user_states.pop(user_id, None)
            pts = [p.strip() for p in raw_text.split("|")]
            if pts and pts[0]:
                await set_config('shop_name', pts[0])
            if len(pts) >= 2 and pts[1]:
                await set_config('admin_name', pts[1])
            if len(pts) >= 3 and pts[2]:
                h = pts[2] if pts[2].startswith("@") else f"@{pts[2]}"
                await set_config('admin_handle', h)
            if len(pts) >= 4 and pts[3]:
                await set_config('admin_dm_url', pts[3])
            sn = await get_shop_name()
            an = await get_admin_name()
            ah = await get_admin_handle()
            au = await get_admin_dm_url()
            await msg.reply_text(
                "✅ <b>Shop Info Updated!</b>\n"
                f"• Shop: <code>{html.escape(sn)}</code>\n"
                f"• Admin: <code>{html.escape(an)}</code>\n"
                f"• Handle: <code>{html.escape(ah or 'None')}</code>\n"
                f"• DM URL: <code>{html.escape(au or 'None')}</code>",
                parse_mode="HTML"
            )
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

        elif current_state == "WAITING_AI_TEMPLATE":
            key = state_info.get("key")
            user_states.pop(user_id, None)
            if raw_text == "/cancel":
                await msg.reply_text("❌ Cancelled template edit.")
                return
            if not key:
                return
            captured_html = msg.text_html or raw_text
            await set_config(key, captured_html)
            await msg.reply_text(f"✅ <b>Template for <code>{html.escape(key)}</code> updated!</b>", parse_mode="HTML")
            return

    if is_admin(user_id, chat_id) and raw_text.startswith("."):
        dot_parts = raw_text.split()
        dot_cmd = dot_parts[0].lower()
        dot_args = dot_parts[1:]

        if dot_cmd == ".setdebt":
            if not dot_args:
                cur_d = await get_current_partner_debt()
                await msg.reply_text(
                    f"⚠️ <b>Usage:</b> <code>.setdebt 900k [optional note]</code>\n"
                    f"• Current Live Debt: <code>{cur_d:,} MMK</code>\n"
                    f"<i>Sets exact live total debt (supports negatives like <code>-15k</code>) without touching unsettled orders.</i>",
                    parse_mode="HTML",
                )
                return
            int_val = parse_debt_amount(dot_args[0], allow_negative=True, allow_zero=True)
            if int_val is None:
                await msg.reply_text(
                    "❌ Invalid number (e.g. <code>.setdebt 900k</code>, <code>.setdebt -15k</code>, <code>.setdebt 0</code>).",
                    parse_mode="HTML",
                )
                return
            note = " ".join(dot_args[1:]).strip()
            res = await set_exact_partner_debt(int_val, actor_id=user_id, note=note)
            p_name = await get_partner_name()
            m_name = await get_kpay_label("ME")
            await msg.reply_text(
                format_debt_change_reply("Exact Partner Debt Set", res, p_name, m_name, note=note),
                parse_mode="HTML",
            )
            return

        if dot_cmd == ".adddebt":
            if not dot_args:
                await msg.reply_text(
                    "⚠️ <b>Usage:</b> <code>.adddebt &lt;amount&gt; [optional note]</code>\n<i>Example:</i> <code>.adddebt 50k cash correction</code>",
                    parse_mode="HTML",
                )
                return
            int_val = parse_debt_amount(dot_args[0], allow_negative=False, allow_zero=False)
            if int_val is None:
                await msg.reply_text("❌ Enter a positive amount (e.g. <code>.adddebt 50k [note]</code>).", parse_mode="HTML")
                return
            note = " ".join(dot_args[1:]).strip()
            res = await adjust_partner_debt(int_val, "MANUAL_ADD", actor_id=user_id, note=note)
            p_name = await get_partner_name()
            m_name = await get_kpay_label("ME")
            await msg.reply_text(
                format_debt_change_reply("Added to Partner Debt", res, p_name, m_name, note=note),
                parse_mode="HTML",
            )
            return

        if dot_cmd == ".subdebt":
            if not dot_args:
                await msg.reply_text(
                    "⚠️ <b>Usage:</b> <code>.subdebt &lt;amount&gt; [optional note]</code>\n<i>Example:</i> <code>.subdebt 200k KPay transfer</code>",
                    parse_mode="HTML",
                )
                return
            int_val = parse_debt_amount(dot_args[0], allow_negative=False, allow_zero=False)
            if int_val is None:
                await msg.reply_text("❌ Enter a positive amount (e.g. <code>.subdebt 200k [note]</code>).", parse_mode="HTML")
                return
            note = " ".join(dot_args[1:]).strip()
            res = await adjust_partner_debt(-int_val, "MANUAL_SUB", actor_id=user_id, note=note)
            p_name = await get_partner_name()
            m_name = await get_kpay_label("ME")
            await msg.reply_text(
                format_debt_change_reply("Subtracted from Partner Debt", res, p_name, m_name, note=note),
                parse_mode="HTML",
            )
            return

        if dot_cmd == ".debtlog":
            limit = 15
            if dot_args:
                try:
                    limit = max(1, min(50, int(dot_args[0])))
                except ValueError:
                    await msg.reply_text("⚠️ <b>Usage:</b> <code>.debtlog [limit 1-50]</code>", parse_mode="HTML")
                    return
            await msg.reply_text(await render_debt_ledger_log(limit), parse_mode="HTML")
            return

    if raw_text.strip().lower() == ".enhance" and await is_friend_or_admin(user_id, chat_id):
        await run_enhance_receipt_action(context.bot, msg, chat_id)
        return

    if is_admin(user_id, chat_id) and update.effective_chat.type == "private":
        if await is_feature_enabled('toggle_forward_to_log', default='1'):
            if extract_forward_metadata(msg):
                await handle_forwarded_customer_message(update, context)
                return

            quick_parsed = parse_quick_forward_code(raw_text)
        else:
            quick_parsed = None
        if quick_parsed:
            if not await ensure_order_group_allowed(update):
                return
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
            base_cost_price = int(round(robux_amount * buy_rate))
            cost_price, profit, settled_val, own_stock_val = await resolve_order_debt_fields(method, sale_price, base_cost_price, paid_to)
            own_stock_on = bool(own_stock_val)
            mistake_warn = await build_order_mistake_warnings(
                robux_amount, sale_price, cost_price, method, ocr_mmk=target_meta.get("kpay_mmk")
            )
            await ensure_kpay_column()

            date_compact = ts_dt.strftime("%Y%m%d")
            ts_iso = ts_dt.isoformat()
            admin_forward_cache.pop(user_id, None)

            if is_pending_order:
                ref_id = f"#ORD-{date_compact}-{random.randint(1000, 9999)}"
                now_iso = now_mmt_iso()
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute('''
                        INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, start_time, status, method, paid_to, settled, receipt_file_id, customer_chat_id, kpay_txn_id, own_stock, source)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, 'TELEGRAM')
                    ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, now_iso, method, paid_to, settled_val, photo_id, customer_chat_id, kpay_txn_id, own_stock_val))
                    await adjust_method_stock_qty(db, method, -normalize_stock_units(method, robux_amount))
                    await db.commit()
                await log_order_debt_add(
                    ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
                    actor_id=user_id, note=f"{method} {roblox_user}",
                )

                await dispatch_order_to_friend(
                    context.bot, ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, method, paid_to, photo_id, kpay_txn_id,
                    settled=settled_val, source="TELEGRAM",
                )
                card_text = await build_friend_dispatch_text(
                    ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id,
                    own_stock=own_stock_on, method=method,
                )
                btn = build_order_card_keyboard(ref_id, method, roblox_user, f"{robux_amount:,} R$")
                await msg.reply_text(f"{card_text}{mistake_warn}", parse_mode="HTML", reply_markup=btn)
                return

            ref_id = f"#SAL-{date_compact}-{random.randint(1000, 9999)}"
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute('''
                    INSERT INTO orders (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, start_time, end_time, duration_seconds, status, method, paid_to, settled, receipt_file_id, customer_chat_id, kpay_txn_id, own_stock, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 'COMPLETED', ?, ?, ?, ?, ?, ?, ?, 'TELEGRAM')
                ''', (ref_id, customer, roblox_user, robux_amount, sale_price, cost_price, profit, ts_iso, ts_iso, method, paid_to, settled_val, photo_id, customer_chat_id, kpay_txn_id, own_stock_val))
                await adjust_method_stock_qty(db, method, -normalize_stock_units(method, robux_amount))
                await db.commit()
            await log_order_debt_add(
                ref_id, sale_price, cost_price, paid_to, own_stock_val, settled_val,
                actor_id=user_id, note=f"{method} {roblox_user}",
            )

            if paid_to == "FRIEND" and settled_val == 0:
                await forward_kpay_receipt_to_friend(
                    context.bot, ref_id, sale_price, paid_to, photo_id, kpay_txn_id,
                    cost_price=cost_price, profit=profit, own_stock=own_stock_on,
                    method=method, roblox_user=roblox_user, robux_amount=robux_amount,
                    settled=settled_val,
                )

            card_text = await build_friend_dispatch_text(
                ref_id, roblox_user, robux_amount, sale_price, cost_price, profit, paid_to, kpay_txn_id,
                own_stock=own_stock_on, method=method,
            )
            await msg.reply_text(f"✅ <b>Silent Sale Logged</b>\n{card_text}{mistake_warn}", parse_mode="HTML")
            return

    if update.effective_chat.type in ("group", "supergroup"):
        return

    if await get_config('toggle_maintenance') == '1' and not is_admin(user_id):
        shop_name = await get_shop_name()
        m_tpl = await get_config('dm_maintenance_text', DEFAULT_MAINTENANCE_MSG)
        await update.message.reply_text(render_custom_emojis(m_tpl.replace("{shop_name}", html.escape(shop_name))), parse_mode="HTML")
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
        public_msg, btn = await _build_public_redirect_reply()
        await update.message.reply_text(public_msg, parse_mode="HTML", reply_markup=btn)

async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = query.from_user.id
    chat_id = query.message.chat_id if query.message else user_id
    data = query.data
    user_is_admin = is_admin(user_id, chat_id)
    user_is_partner = await is_friend_or_admin(user_id, chat_id)
    user_can_fulfill = await can_fulfill_orders(user_id, chat_id)
    deny_fulfill_msg = (
        "🔒 Partner order completion is disabled by Admin."
        if (user_is_partner and not user_can_fulfill)
        else "Authorized fulfiller/admin only."
    )

    if data.startswith("onboard_lang:"):
        chosen = data.split(":", 1)[1].strip().lower()
        chosen = "mm" if chosen in ("mm", "my") else "en"
        try:
            await query.answer("မြန်မာ 🇲🇲" if chosen == "mm" else "English 🇬🇧")
        except Exception:
            pass
        await set_user_lang(user_id, chosen)
        heard_about = ""
        try:
            async with open_db() as db:
                h_row = await (await db.execute("SELECT COALESCE(heard_about, '') FROM customers WHERE tg_user_id = ?", (user_id,))).fetchone()
                if h_row:
                    heard_about = str(h_row[0] or "").strip()
        except Exception:
            pass
        is_mm = chosen == "mm"
        shop_name = await get_shop_name()
        miniapp_url = (await get_config('miniapp_url', '')).strip()
        miniapp_on = await get_config('toggle_miniapp_enabled', '1') == '1'
        has_webapp = miniapp_on and is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
        open_btn_lbl = "🛒 AShop စတိုးဖွင့်ရန်" if is_mm else "🛒 Open AShop Store"
        if not heard_about:
            txt = (
                f"✅ ဘာသာစကား: <b>မြန်မာ</b>\n\n"
                f"တစ်ခုလောက်မေးပါရစေ — <b>{html.escape(shop_name)} အကြောင်း ဘယ်ကနေ သိခဲ့တာလဲ?</b>"
                if is_mm
                else f"✅ Language set to <b>English</b>\n\n"
                f"Quick question — <b>where did you hear about {html.escape(shop_name)}?</b>"
            )
            kb_rows = ([[InlineKeyboardButton(open_btn_lbl, web_app=WebAppInfo(url=miniapp_url))]] if has_webapp else []) + [
                [
                    InlineKeyboardButton("👥 Friends", callback_data="heard:Friends"),
                    InlineKeyboardButton("📘 Facebook", callback_data="heard:Facebook"),
                ],
                [
                    InlineKeyboardButton("🎵 TikTok", callback_data="heard:TikTok"),
                    InlineKeyboardButton("✈️ Telegram", callback_data="heard:Telegram"),
                ],
                [
                    InlineKeyboardButton("▶️ YouTube", callback_data="heard:YouTube"),
                    InlineKeyboardButton("✍️ Other" if not is_mm else "✍️ အခြား (ရိုက်ထည့်)", callback_data="heard:Other"),
                ],
                [
                    InlineKeyboardButton("Skip" if not is_mm else "ကျော်မည်", callback_data="heard:skip"),
                ],
            ]
        else:
            txt = (
                f"✅ ဘာသာစကား: <b>မြန်မာ</b>\n\nအောက်ပါခလုတ်ကိုနှိပ်ပြီး AShop စတိုးထဲတွင် ဝယ်ယူနိုင်ပါသည်။"
                if is_mm
                else f"✅ Language set to <b>English</b>\n\nTap below to browse and order in the AShop Store."
            )
            kb_rows = [[InlineKeyboardButton(open_btn_lbl, web_app=WebAppInfo(url=miniapp_url))]] if has_webapp else []
        try:
            await query.edit_message_text(txt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows) if kb_rows else None)
        except Exception:
            await query.message.reply_text(txt, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(kb_rows) if kb_rows else None)
        return

    if data.startswith("heard:"):
        choice = data.split(":", 1)[1].strip()
        u_lang = await get_user_lang(user_id)
        is_mm = u_lang in ("mm", "my")
        try:
            await query.answer("Thanks!" if not is_mm else "ကျေးဇူးတင်ပါတယ်!")
        except Exception:
            pass
        if choice == "Other":
            user_states[user_id] = {"state": "WAITING_HEARD_ABOUT"}
            prompt = (
                "✍️ AShop အကြောင်း ဘယ်ကနေ သိခဲ့တာလဲ? အောက်မှာ စာရိုက်ပြီး ပို့ပေးပါနော်။"
                if is_mm
                else "✍️ Type where you heard about AShop below (e.g. a friend, Discord, YouTube channel):"
            )
            try:
                await query.edit_message_text(prompt, parse_mode="HTML")
            except Exception:
                await query.message.reply_text(prompt, parse_mode="HTML")
            return
        save_val = "skipped" if choice == "skip" else choice[:80]
        try:
            async with open_db() as db:
                await db.execute("UPDATE customers SET heard_about = ? WHERE tg_user_id = ?", (save_val, user_id))
                await db.commit()
        except Exception as exc_h:
            print(f"[HEARD ABOUT CB ERR] {exc_h}")
        if choice != "skip":
            u_name = (query.from_user.username or "").strip().lstrip("@")
            f_name = (query.from_user.full_name or "").strip()
            asyncio.create_task(notify_heard_about(user_id, f_name, u_name, choice))
        miniapp_url = (await get_config('miniapp_url', '')).strip()
        miniapp_on = await get_config('toggle_miniapp_enabled', '1') == '1'
        has_webapp = miniapp_on and is_valid_http_url(miniapp_url) and miniapp_url.startswith("https://")
        open_btn_lbl = "🛒 AShop စတိုးဖွင့်ရန်" if is_mm else "🛒 Open AShop Store"
        done_txt = (
            "🎉 ကျေးဇူးတင်ပါတယ်! အောက်ပါခလုတ်ကိုနှိပ်ပြီး Robux နှင့် Blox Fruits များကို ဝယ်ယူနိုင်ပါသည်။"
            if is_mm
            else "🎉 Thanks! Tap below to open the AShop Store anytime."
        )
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(open_btn_lbl, web_app=WebAppInfo(url=miniapp_url))]]) if has_webapp else None
        try:
            await query.edit_message_text(done_txt, parse_mode="HTML", reply_markup=kb)
        except Exception:
            await query.message.reply_text(done_txt, parse_mode="HTML", reply_markup=kb)
        return

    if data.startswith("kpay_clean_qr:"):
        if not user_is_admin and not user_is_partner:
            try:
                await query.answer("Authorized admin/partner only.", show_alert=True)
            except Exception:
                pass
            return
        qr_key = data.split(":", 1)[1].strip()
        qr_raw = get_cached_qr_payload(qr_key)
        if not qr_raw:
            try:
                await query.answer("QR cache expired — reply /scan to the receipt photo.", show_alert=True)
            except Exception:
                pass
            return
        png_bytes = render_clean_qr_png(qr_raw)
        if not png_bytes:
            try:
                await query.answer("Could not render QR image.", show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer("Sending crisp QR...")
        except Exception:
            pass
        await query.message.reply_photo(
            photo=io.BytesIO(png_bytes),
            caption="🔍 <b>Clean KBZPay QR</b>\nScan with the KBZPay app to verify exact amount &amp; receiver.",
            parse_mode="HTML",
        )
        return

    if data.startswith("gc_enter_pin:"):
        if not user_is_admin:
            try:
                await query.answer("Admin access required.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.split(":", 1)[1].strip()
        expected_qty = 1
        try:
            async with aiosqlite.connect(DB_PATH) as db:
                r_gc = await (await db.execute("SELECT robux_amount, status FROM orders WHERE UPPER(ref_id) = UPPER(?)", (ref_id,))).fetchone()
                if not r_gc:
                    await query.answer("Order not found.", show_alert=True)
                    return
                if str(r_gc[1] or "").upper() == "COMPLETED":
                    await query.answer("Order already completed.", show_alert=True)
                    return
                raw_rbx = int(r_gc[0] or 1000)
                expected_qty = max(1, (raw_rbx // 1000) if raw_rbx > 20 else raw_rbx)
        except Exception:
            pass
        context.bot_data.setdefault("pending_gc_pin", {})[(chat_id, user_id)] = ref_id
        try:
            await query.answer()
        except Exception:
            pass
        await query.message.reply_text(
            f"🎁 <b>Enter Gift Card PIN(s) for <code>{html.escape(ref_id)}</code></b>\n"
            f"Paste <b>{expected_qty}</b> code(s) (one per line) and send:",
            parse_mode="HTML",
            reply_markup=ForceReply(selective=True),
        )
        return

    if data.startswith("gc_pin_cancel:"):
        if user_is_admin:
            context.bot_data.get("pending_gc_pin", {}).pop((chat_id, user_id), None)
        try:
            await query.answer("Cancelled.")
        except Exception:
            pass
        return

    if data.startswith("ma_clean_qr:"):
        if not user_is_admin and not user_is_partner:
            try:
                await query.answer("Authorized admin/partner only.", show_alert=True)
            except Exception:
                pass
            return
        cid = data.split(":", 1)[1].strip().upper()
        async with aiosqlite.connect(DB_PATH) as db:
            cur_qr = await db.execute(
                "SELECT qr_raw, resolved_txn_id FROM miniapp_receipts "
                "WHERE checkout_id = ? AND COALESCE(is_active, 1) = 1 AND COALESCE(qr_raw, '') != '' "
                "ORDER BY id ASC",
                (cid,),
            )
            qr_rows = await cur_qr.fetchall()
        if not qr_rows:
            try:
                await query.answer("No decoded QR stored for this checkout.", show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer(f"Sending {len(qr_rows)} clean QR(s)...")
        except Exception:
            pass
        for idx, (q_raw, q_tid) in enumerate(qr_rows, 1):
            png_bytes = render_clean_qr_png(str(q_raw))
            if not png_bytes:
                continue
            tid_part = f" | Txn <code>{html.escape(str(q_tid))}</code>" if q_tid else ""
            await query.message.reply_photo(
                photo=io.BytesIO(png_bytes),
                caption=f"🔍 <b>Clean KBZPay QR</b> ({html.escape(cid)} · #{idx}){tid_part}",
                parse_mode="HTML",
            )
        return

    if data.startswith("dmmenu:"):
        try:
            await query.answer()
        except Exception:
            pass
        mode = data.split(":", 1)[1]
        m_text, m_markup = await build_dm_self_service_menu(mode)
        try:
            await query.message.reply_text(m_text, parse_mode="HTML", reply_markup=m_markup)
        except Exception:
            pass
        return

    if await handle_vouch_callback(query, context):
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
        shop_name = await get_shop_name()
        try:
            card_buf = await generate_stats_card_image(stats_data, shop_name=shop_name)
        except Exception as e_st:
            await notify_ops_error(context.bot, "RECEIPT_GEN", f"Stats view card render failed ({period_key})", str(e_st))
            return
        markup = build_stats_keyboard(period_key)
        try:
            await query.edit_message_media(
                media=InputMediaPhoto(
                    media=card_buf,
                    caption=format_stats_breakdown_caption(stats_data),
                    parse_mode="HTML",
                ),
                reply_markup=markup,
            )
        except Exception as e:
            print(f"[STATS VIEW EDIT ERR] {e}")
        return

    if data.startswith("wt_clean_qr:"):
        if not user_is_admin and not user_is_partner:
            try:
                await query.answer("Authorized admin/partner only.", show_alert=True)
            except Exception:
                pass
            return
        tid = data.split(":", 1)[1].strip().upper()
        async with aiosqlite.connect(DB_PATH) as db:
            qr_r = await (
                await db.execute("SELECT qr_raw, resolved_txn_id FROM wallet_topups WHERE topup_id = ?", (tid,))
            ).fetchone()
        if not qr_r or not (qr_r[0] or "").strip():
            try:
                await query.answer("No decoded QR stored for this top-up.", show_alert=True)
            except Exception:
                pass
            return
        png_bytes = render_clean_qr_png(str(qr_r[0]))
        if not png_bytes:
            try:
                await query.answer("Could not render QR image.", show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer("Sending clean QR...")
        except Exception:
            pass
        tid_part = f" | Txn <code>{html.escape(str(qr_r[1]))}</code>" if qr_r[1] else ""
        await query.message.reply_photo(
            photo=io.BytesIO(png_bytes),
            caption=f"🔍 <b>Clean KBZPay QR</b> ({html.escape(tid)}){tid_part}",
            parse_mode="HTML",
        )
        return

    if data.startswith(("wt_approve:", "wt_approve_confirm:", "wt_approve_amt:", "wt_reject:", "wt_reject_reason:")):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        actor_name = query.from_user.first_name or query.from_user.username or "Admin"
        if data.startswith("wt_approve_amt:"):
            parts_wt = data.split(":", 2)
            tid = parts_wt[1]
            override_amt = int(parts_wt[2]) if len(parts_wt) > 2 and parts_wt[2].isdigit() else None
            res = await approve_wallet_topup(
                context.bot, tid, actor_id=user_id, actor_name=actor_name,
                force_confirm=True, amount_override_mmk=override_amt,
            )
            if res.get("status") == "approved":
                try:
                    await query.answer(f"✅ Approved +{int(res['amount_mmk']):,} Ks!")
                except Exception:
                    pass
                await query.edit_message_text(
                    f"✅ <b>Wallet Top-Up Approved (Adjusted Amount)</b>\n"
                    f"• <b>Ref:</b> <code>{html.escape(tid)}</code>\n"
                    f"• <b>Requested:</b> <code>{int(res.get('requested_mmk') or 0):,} MMK</code>\n"
                    f"• <b>Credited:</b> <code>+{int(res['amount_mmk']):,} MMK</code> (Balance: <code>{int(res['new_balance_mmk']):,} MMK</code>)\n"
                    f"• <b>Approved by:</b> {html.escape(actor_name)}",
                    parse_mode="HTML",
                )
            else:
                try:
                    await query.answer(f"Unable to approve ({res.get('current_status') or res.get('error') or res.get('status')}).", show_alert=True)
                except Exception:
                    pass
            return
        if data.startswith(("wt_approve:", "wt_approve_confirm:")):
            action_tag, tid = data.split(":", 1)
            force_c = action_tag.endswith("_confirm")
            res = await approve_wallet_topup(context.bot, tid, actor_id=user_id, actor_name=actor_name, force_confirm=force_c)
            st = res.get("status")
            if st == "needs_confirm":
                warns = ", ".join(res.get("warnings") or [])
                det = int(res.get("detected_mmk") or 0)
                quo = int(res.get("quoted_mmk") or 0)
                warn_kb = InlineKeyboardMarkup([
                    [InlineKeyboardButton("⚠️ Confirm Top-Up Anyway", callback_data=f"wt_approve_confirm:{tid}")],
                    [InlineKeyboardButton("❌ Reject", callback_data=f"wt_reject:{tid}")],
                ])
                try:
                    await query.answer("⚠️ Verification warnings found — tap Confirm Anyway.", show_alert=True)
                except Exception:
                    pass
                await query.edit_message_text(
                    f"⚠️ <b>2-Step Top-Up Confirmation Required</b>\n"
                    f"• <b>Ref:</b> <code>{html.escape(tid)}</code>\n"
                    f"• <b>Detected vs Requested:</b> <code>{det:,} / {quo:,} MMK</code>\n"
                    f"• <b>Flags:</b> <code>{html.escape(warns)}</code>",
                    parse_mode="HTML",
                    reply_markup=warn_kb,
                )
                return
            if st == "approved":
                try:
                    await query.answer("✅ Wallet Top-Up Approved!")
                except Exception:
                    pass
                await query.edit_message_text(
                    f"✅ <b>Wallet Top-Up Approved</b>\n"
                    f"• <b>Ref:</b> <code>{html.escape(tid)}</code>\n"
                    f"• <b>Credited:</b> <code>+{int(res['amount_mmk']):,} MMK</code> (Balance: <code>{int(res['new_balance_mmk']):,} MMK</code>)\n"
                    f"• <b>Approved by:</b> {html.escape(actor_name)}",
                    parse_mode="HTML",
                )
                return
            try:
                await query.answer(f"Already handled ({res.get('current_status', st)}).", show_alert=True)
            except Exception:
                pass
            return

        if data.startswith("wt_reject:"):
            tid = data.split(":", 1)[1]
            reasons_kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("Unreceived KPay", callback_data=f"wt_reject_reason:{tid}:Unreceived KPay"),
                    InlineKeyboardButton("Wrong Amount", callback_data=f"wt_reject_reason:{tid}:Wrong Amount"),
                ],
                [
                    InlineKeyboardButton("Fake/Duplicate Slip", callback_data=f"wt_reject_reason:{tid}:Fake/Duplicate Slip"),
                    InlineKeyboardButton("Cancelled", callback_data=f"wt_reject_reason:{tid}:Cancelled"),
                ],
            ])
            await query.edit_message_reply_markup(reply_markup=reasons_kb)
            return

        if data.startswith("wt_reject_reason:"):
            _, tid, reason = data.split(":", 2)
            res = await reject_wallet_topup(context.bot, tid, actor_id=user_id, reason=reason)
            if res.get("status") == "rejected":
                try:
                    await query.answer("❌ Rejected")
                except Exception:
                    pass
                await query.edit_message_text(
                    f"❌ <b>Wallet Top-Up Rejected</b> (<code>{html.escape(tid)}</code>)\n"
                    f"• <b>Reason:</b> {html.escape(reason)}\n"
                    f"• <b>By:</b> {html.escape(actor_name)}",
                    parse_mode="HTML",
                )
            else:
                try:
                    await query.answer("Top-up already handled.", show_alert=True)
                except Exception:
                    pass
            return

    if data.startswith(("part_allow_refund:", "part_close_wallet:", "part_keep_wait:")):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        actor_name = query.from_user.first_name or query.from_user.username or "Admin"
        if data.startswith("part_allow_refund:"):
            ref_id_p = data.split(":", 1)[1]
            ok_p, msg_p = await enable_buyer_partial_refund_by_ref(context.bot, ref_id_p, actor_id=user_id)
            try:
                await query.answer("Unlocked!" if ok_p else "Failed", show_alert=not ok_p)
            except Exception:
                pass
            await query.edit_message_text(msg_p, parse_mode="HTML")
            return
        if data.startswith("part_close_wallet:"):
            parts_p = data.split(":", 2)
            ref_id_p = parts_p[1]
            amt_p = int(parts_p[2]) if len(parts_p) > 2 and parts_p[2].isdigit() else None
            ok_p, msg_p = await close_partial_order_with_refund(
                context.bot, ref_id=ref_id_p, refund_mmk_override=amt_p,
                credit_to_wallet=True, cancel_bshop_first=True,
                actor_id=user_id, reason=f"Closed from reminder by {actor_name}",
            )
            try:
                await query.answer("Closed & refunded!" if ok_p else "Failed", show_alert=not ok_p)
            except Exception:
                pass
            await query.edit_message_text(msg_p, parse_mode="HTML")
            return
        if data.startswith("part_keep_wait:"):
            ref_id_p = data.split(":", 1)[1]
            try:
                await query.answer("Keeping order open.")
            except Exception:
                pass
            await query.edit_message_text(
                f"⏳ Keeping <code>{html.escape(ref_id_p)}</code> open waiting for Roblox limit reset.",
                parse_mode="HTML",
            )
            return

    if data.startswith((
        "ma_approve:", "ma_approve_confirm:",
        "ma_approve_change:", "ma_approve_change_confirm:",
        "ma_approve_bshop:", "ma_approve_bshop_confirm:",
        "ma_reupload:", "ma_reject:", "ma_reject_reason:",
    )):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return

        actor_name = query.from_user.first_name or query.from_user.username or "Admin"
        if data.startswith((
            "ma_approve:", "ma_approve_confirm:",
            "ma_approve_change:", "ma_approve_change_confirm:",
            "ma_approve_bshop:", "ma_approve_bshop_confirm:",
        )):
            parts_cb = data.split(":", 2)
            action_tag = parts_cb[0]
            cid = parts_cb[1]
            excess_req = int(parts_cb[2]) if (len(parts_cb) > 2 and parts_cb[2].isdigit()) else 0
            auto_bshop = "bshop" in action_tag
            force_confirm = action_tag.endswith("_confirm")
            res = await approve_miniapp_checkout(
                context.bot, cid, actor_id=user_id, actor_name=actor_name,
                auto_bshop=auto_bshop, force_confirm=force_confirm,
                overpayment_change_mmk=excess_req,
            )
            st = res.get("status")
            if st == "needs_confirm":
                warns = ", ".join(res.get("warnings") or [])
                summ = res.get("summary") or {}
                det = int(summ.get("detected_total_mmk") or 0)
                quo = int(summ.get("quoted_total_mmk") or 0)
                if "change" in action_tag:
                    confirm_cb = f"ma_approve_change_confirm:{cid}:{excess_req}"
                    confirm_lbl = f"⚠️ Confirm & Credit +{excess_req:,} Ks Change"
                elif auto_bshop:
                    confirm_cb = f"ma_approve_bshop_confirm:{cid}"
                    confirm_lbl = "⚠️ Confirm & BShop Send Anyway"
                else:
                    confirm_cb = f"ma_approve_confirm:{cid}"
                    confirm_lbl = "⚠️ Confirm Anyway"
                warn_markup = InlineKeyboardMarkup([
                    [InlineKeyboardButton(confirm_lbl, callback_data=confirm_cb)],
                    [
                        InlineKeyboardButton("📝 Request Re-upload", callback_data=f"ma_reupload:{cid}"),
                        InlineKeyboardButton("❌ Reject", callback_data=f"ma_reject:{cid}"),
                    ],
                ])
                try:
                    await query.answer("⚠️ Verification warnings found — tap Confirm Anyway to proceed.", show_alert=True)
                except Exception:
                    pass
                await query.edit_message_text(
                    f"⚠️ <b>2-Step Approval Confirmation Required</b>\n"
                    f"• <b>Checkout:</b> <code>{html.escape(cid)}</code>\n"
                    f"• <b>Detected vs Quoted:</b> <code>{det:,} / {quo:,} MMK</code>\n"
                    f"• <b>Flags:</b> <code>{html.escape(warns)}</code>\n\n"
                    f"Verify the KPay slip photo above manually before confirming.",
                    parse_mode="HTML",
                    reply_markup=warn_markup,
                )
                return
            if st == "approved":
                refs = ", ".join(co["ref_id"] for co in res.get("created_orders") or [])
                chg = int(res.get("overpayment_credited_mmk") or 0)
                chg_txt = f"\n💰 <b>Wallet Change Credited:</b> <code>+{chg:,} MMK</code>" if chg > 0 else ""
                bs_lines = []
                for r_id, ok_bs, msg_bs in (res.get("bshop_results") or []):
                    bs_lines.append(f"  • {html.escape(r_id)}: {'🤖 Sent' if ok_bs else '⚠️ Manual (' + html.escape(msg_bs[:80]) + ')'}")
                bs_txt = ("\n<b>BShop Auto-Send:</b>\n" + "\n".join(bs_lines)) if bs_lines else ""
                try:
                    await query.answer("✅ Approved!", show_alert=False)
                except Exception:
                    pass
                await query.edit_message_text(
                    f"✅ <b>Mini App Checkout Approved</b>\n"
                    f"• <b>Checkout:</b> <code>{html.escape(cid)}</code>\n"
                    f"• <b>Orders:</b> <code>{html.escape(refs)}</code>{chg_txt}\n"
                    f"• <b>Approved by:</b> {html.escape(actor_name)}{bs_txt}",
                    parse_mode="HTML",
                )
                return
            try:
                await query.answer(f"Already handled ({res.get('current_status', st)}).", show_alert=True)
            except Exception:
                pass
            return

        if data.startswith("ma_reupload:"):
            cid = data.split(":", 1)[1]
            res = await request_miniapp_reupload(context.bot, cid, actor_id=user_id)
            if res.get("status") == "reupload_requested":
                try:
                    await query.answer("📝 Requested customer re-upload.")
                except Exception:
                    pass
                await query.edit_message_text(
                    f"📝 <b>Re-upload Requested</b> (<code>{html.escape(cid)}</code>)\n"
                    f"• Customer notified by <b>{html.escape(actor_name)}</b>.",
                    parse_mode="HTML",
                )
            else:
                try:
                    await query.answer("Checkout already handled.", show_alert=True)
                except Exception:
                    pass
            return

        if data.startswith("ma_reject:"):
            cid = data.split(":", 1)[1]
            reasons_kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton("Unreceived KPay", callback_data=f"ma_reject_reason:{cid}:Unreceived KPay"),
                    InlineKeyboardButton("Wrong Amount", callback_data=f"ma_reject_reason:{cid}:Wrong Amount"),
                ],
                [
                    InlineKeyboardButton("Fake/Duplicate Slip", callback_data=f"ma_reject_reason:{cid}:Fake/Duplicate Slip"),
                    InlineKeyboardButton("Cancelled", callback_data=f"ma_reject_reason:{cid}:Cancelled"),
                ],
            ])
            await query.edit_message_reply_markup(reply_markup=reasons_kb)
            try:
                await query.answer("Pick rejection reason")
            except Exception:
                pass
            return

        if data.startswith("ma_reject_reason:"):
            _, cid, reason = data.split(":", 2)
            res = await reject_miniapp_checkout(context.bot, cid, actor_id=user_id, reason=reason)
            if res.get("status") == "rejected":
                try:
                    await query.answer("❌ Rejected")
                except Exception:
                    pass
                await query.edit_message_text(
                    f"❌ <b>Checkout Rejected</b> (<code>{html.escape(cid)}</code>)\n"
                    f"• <b>Reason:</b> {html.escape(reason)}\n"
                    f"• <b>By:</b> {html.escape(actor_name)}",
                    parse_mode="HTML",
                )
            else:
                try:
                    await query.answer("Checkout already handled.", show_alert=True)
                except Exception:
                    pass
            return

    # In-place single item done in .pending view
    if data.startswith("fulfill_pend_"):
        if not user_can_fulfill:
            try:
                await query.answer(deny_fulfill_msg, show_alert=True)
            except Exception:
                pass
            return

        if data.startswith("fulfill_pend_all_"):
            show_all = True
            ref_id = data[len("fulfill_pend_all_"):].strip()
        else:
            show_all = False
            ref_id = data[len("fulfill_pend_"):].strip()

        is_partner_clicker = (user_id == await get_friend_id() and not is_admin(user_id))
        who = (await get_partner_name()) if is_partner_clicker else (await get_admin_name())
        try:
            await query.answer(f"✅ Marking {ref_id} as done...")
        except Exception:
            pass

        ok, res_msg, order_row = await complete_order_by_ref(context.bot, ref_id, triggered_by=who)
        if not ok:
            try:
                clean_alert = re.sub(r"<[^>]+>", "", res_msg or "Failed to complete order.")[:190]
                await query.answer(clean_alert, show_alert=True)
            except Exception:
                pass
        text_view, markup_view = await render_pending_orders_view(show_all=show_all)
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass

        if ok and is_partner_clicker:
            ops_chat = await get_ops_chat_id()
            if ops_chat:
                try:
                    usr_label = order_row[2] if order_row else "Order"
                    amt_label = f"{order_row[3]:,} R$" if order_row else ""
                    m_dot = format_method_dot(order_row[11] if (order_row and len(order_row) > 11) else "PLUS")
                    await context.bot.send_message(
                        chat_id=ops_chat,
                        text=f"✅ {m_dot} <b>{html.escape(who)} completed {html.escape(ref_id)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
        return

    # In-place Today / View All / Refresh callbacks in /pending view
    if data == "pending_refresh" or data.startswith("pending_view:"):
        if not user_can_fulfill:
            try:
                await query.answer(deny_fulfill_msg, show_alert=True)
            except Exception:
                pass
            return

        show_all = data == "pending_view:ALL"
        try:
            await query.answer("📋 Showing all pending orders..." if show_all else "📅 Showing today's pending orders...")
        except Exception:
            pass
        text_view, markup_view = await render_pending_orders_view(show_all=show_all)
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        return

    # On-Hold Orders view callbacks (/holds)
    if data == "holds_refresh":
        if not user_can_fulfill:
            try:
                await query.answer(deny_fulfill_msg, show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer("🔄 Refreshed!")
        except Exception:
            pass
        text_view, markup_view = await render_holds_orders_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        return

    if data.startswith("ma_bf_refund_wallet:"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        cid = data.split(":", 1)[1].strip().upper()
        rf_res = await refund_failed_bf_checkout_to_wallet(context.bot, cid, actor_id=user_id)
        if rf_res.get("ok"):
            try:
                await query.answer(f"Refunded {rf_res.get('refunded_mmk', 0):,} Ks to wallet!")
            except Exception:
                pass
            try:
                await query.edit_message_text(
                    f"✅ <b>Refunded to AShop Wallet</b>\n• Checkout: <code>{html.escape(cid)}</code>\n• Amount: <b>+{int(rf_res.get('refunded_mmk', 0)):,} MMK</b>",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        else:
            try:
                await query.answer(str(rf_res.get("error") or "Already refunded"), show_alert=True)
            except Exception:
                pass
        return

    if data.startswith("ma_bf_retry_buy:"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.split(":", 1)[1].strip().upper()
        ok_rt, msg_rt = await retry_failed_bf_order(context.bot, ref_id, actor_id=user_id)
        try:
            await query.answer(msg_rt[:190], show_alert=not ok_rt)
        except Exception:
            pass
        if ok_rt:
            try:
                await query.edit_message_text(
                    f"✅ <b>Blox Fruits Retry Succeeded</b>\n• {html.escape(msg_rt)}",
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return

    if data.startswith("order_pause_"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("order_pause_", "", 1).strip()
        ok_p, msg_p = await pause_order_timer_by_ref(ref_id, actor_id=user_id)
        try:
            await query.answer("⏸ Timer paused" if ok_p else "Could not pause", show_alert=not ok_p)
        except Exception:
            pass
        if ok_p and query.message:
            try:
                await query.message.reply_text(msg_p, parse_mode="HTML")
            except Exception:
                pass
        return

    if data.startswith("order_resume_"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("order_resume_", "", 1).strip()
        ok_r, msg_r = await resume_order_timer_by_ref(ref_id, actor_id=user_id)
        try:
            await query.answer("▶️ Timer resumed" if ok_r else "Could not resume", show_alert=not ok_r)
        except Exception:
            pass
        if ok_r and query.message:
            try:
                await query.message.reply_text(msg_r, parse_mode="HTML")
            except Exception:
                pass
        return

    if data.startswith("hold_resume_"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("hold_resume_", "").strip()
        _, res_msg = await resume_held_order_by_ref(ref_id, actor_id=user_id)
        try:
            await query.answer(res_msg.replace("<code>", "").replace("</code>", "").replace("<b>", "").replace("</b>", ""), show_alert=False)
        except Exception:
            pass
        text_view, markup_view = await render_holds_orders_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        return

    if data.startswith("hold_done_"):
        if not user_can_fulfill:
            try:
                await query.answer(deny_fulfill_msg, show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("hold_done_", "").strip()
        is_partner_clicker = (user_id == await get_friend_id() and not is_admin(user_id))
        who = (await get_partner_name()) if is_partner_clicker else (await get_admin_name())
        try:
            await query.answer(f"✅ Marking {ref_id} as done...")
        except Exception:
            pass
        ok, res_msg, order_row = await complete_order_by_ref(context.bot, ref_id, triggered_by=who)
        text_view, markup_view = await render_holds_orders_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        if ok and is_partner_clicker:
            ops_chat = await get_ops_chat_id()
            if ops_chat:
                try:
                    usr_label = order_row[2] if order_row else "Order"
                    amt_label = f"{order_row[3]:,} R$" if order_row else ""
                    m_dot = format_method_dot(order_row[11] if (order_row and len(order_row) > 11) else "PLUS")
                    await context.bot.send_message(
                        chat_id=ops_chat,
                        text=f"✅ {m_dot} <b>{html.escape(who)} completed held {html.escape(ref_id)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
        return

    # Single order dispatch card Done button
    if data.startswith("fulfill_"):
        if not user_can_fulfill:
            try:
                await query.answer(deny_fulfill_msg, show_alert=True)
            except Exception:
                pass
            return

        ref_id = data.replace("fulfill_", "").strip()
        is_partner_clicker = (user_id == await get_friend_id() and not is_admin(user_id))
        who = (await get_partner_name()) if is_partner_clicker else (await get_admin_name())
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
        new_text = f"{caption_or_text}\n\n✅ <b>DONE ({html.escape(who)})</b>"
        try:
            if query.message.caption:
                await query.edit_message_caption(caption=new_text, parse_mode="HTML", reply_markup=None)
            else:
                await query.edit_message_text(text=new_text, parse_mode="HTML", reply_markup=None)
        except Exception:
            pass

        if is_partner_clicker:
            ops_chat = await get_ops_chat_id()
            if ops_chat:
                try:
                    usr_label = order_row[2] if order_row else "Order"
                    amt_label = f"{order_row[3]:,} R$" if order_row else ""
                    m_dot = format_method_dot(order_row[11] if (order_row and len(order_row) > 11) else "PLUS")
                    await context.bot.send_message(
                        chat_id=ops_chat,
                        text=f"✅ {m_dot} <b>{html.escape(who)} completed {html.escape(ref_id)}</b> (<code>{html.escape(usr_label)}</code> - {amt_label})",
                        parse_mode="HTML"
                    )
                except Exception:
                    pass
        return

    if data == "bshop_refresh":
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer("🔄 Refreshing BShop status...")
        except Exception:
            pass
        text_view, markup_view = await render_bshop_status_view()
        try:
            await query.edit_message_text(text=text_view, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        return

    if data == "bshop_sync_now":
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer("🔁 Checking active BShop orders...")
        except Exception:
            pass
        res = await sync_bshop_active_orders(context.bot)
        text_view, markup_view = await render_bshop_status_view()
        sync_note = (
            f"\n\n<i>Synced {res['checked']} order(s): "
            f"{res['completed']} completed, {res['failed']} failed, {res['in_progress']} in progress.</i>"
        )
        try:
            await query.edit_message_text(text=text_view + sync_note, parse_mode="HTML", reply_markup=markup_view)
        except Exception:
            pass
        return

    if data.startswith("bshop_send_"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("bshop_send_", "").strip()
        try:
            await query.answer(f"🤖 Sending {ref_id} via BShop...")
        except Exception:
            pass
        ok_bs, bs_msg = await submit_order_to_bshop(context.bot, ref_id)
        if ok_bs:
            caption_or_text = query.message.caption_html if query.message.caption else query.message.text_html
            new_text = f"{caption_or_text}\n\n🤖 <b>Queued on BShop (Auto-Polling)</b>"
            queued_markup = InlineKeyboardMarkup([[
                InlineKeyboardButton("🔄 Check BShop Status", callback_data=f"bshop_check_{ref_id}"),
                InlineKeyboardButton("✅ Done Manually", callback_data=f"fulfill_{ref_id}"),
            ]])
            try:
                if query.message.caption:
                    await query.edit_message_caption(caption=new_text, parse_mode="HTML", reply_markup=queued_markup)
                else:
                    await query.edit_message_text(text=new_text, parse_mode="HTML", reply_markup=queued_markup)
            except Exception:
                pass
            await context.bot.send_message(chat_id=chat_id, text=bs_msg, parse_mode="HTML")
        else:
            await context.bot.send_message(chat_id=chat_id, text=bs_msg, parse_mode="HTML")
        return

    if data.startswith("bshop_check_"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("bshop_check_", "").strip()
        try:
            await query.answer(f"🔍 Checking BShop {ref_id}...")
        except Exception:
            pass
        msg_chk, kb_chk = await render_bshop_order_check_view(context.bot, ref_id)
        await context.bot.send_message(chat_id=chat_id, text=msg_chk, parse_mode="HTML", reply_markup=kb_chk)
        return

    if data.startswith("bshop_cancel_"):
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        ref_id = data.replace("bshop_cancel_", "").strip()
        try:
            await query.answer(f"↩️ Cancelling BShop {ref_id}...")
        except Exception:
            pass
        _, msg_cxl = await cancel_bshop_order_by_ref(context.bot, ref_id)
        await context.bot.send_message(chat_id=chat_id, text=msg_cxl, parse_mode="HTML")
        return

    if data == "bshop_recent_orders":
        if not user_is_admin:
            return
        try:
            await query.answer("📜 Loading recent BShop orders...")
        except Exception:
            pass
        txt, kb = await render_bshop_recent_orders_view()
        try:
            await query.message.reply_text(text=txt, parse_mode="HTML", reply_markup=kb)
        except Exception:
            pass
        return

    if data == "bshop_ledger":
        if not user_is_admin:
            return
        try:
            await query.answer("💳 Loading BShop ledger...")
        except Exception:
            pass
        txt, kb = await render_bshop_ledger_view()
        try:
            await query.message.reply_text(text=txt, parse_mode="HTML", reply_markup=kb)
        except Exception:
            pass
        return

    elif data == "adm_refresh":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        await render_admins_panel(query, is_edit=True)
        return

    elif data.startswith("adm_tgl:"):
        if not user_is_admin:
            return
        uid_str = data.split(":", 1)[1].strip()
        if uid_str.isdigit():
            _, res_msg, _ = await toggle_db_admin(int(uid_str))
            try:
                await query.answer(res_msg.replace("<code>", "").replace("</code>", ""), show_alert=False)
            except Exception:
                pass
            await render_admins_panel(query, is_edit=True)
        return

    elif data.startswith("adm_del:"):
        if not user_is_admin:
            return
        uid_str = data.split(":", 1)[1].strip()
        if uid_str.isdigit():
            _, res_msg = await remove_db_admin(int(uid_str))
            try:
                await query.answer(res_msg.replace("<code>", "").replace("</code>", ""), show_alert=False)
            except Exception:
                pass
            await render_admins_panel(query, is_edit=True)
        return

    elif data == "adm_stock_view":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        await query.message.reply_text(
            await render_stock_summary(),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Admin", callback_data="adm_settings_open")]]),
        )
        return

    elif data == "adm_creators_view":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        await query.message.reply_text(
            await render_creators_summary(),
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Back to Admin", callback_data="adm_settings_open")]]),
        )
        return

    elif data == "adm_settings_open":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        await render_admin_settings(query, is_edit=True)
        return

    elif data.startswith("adm_env_rev:"):
        if not user_is_admin:
            return
        uid_str = data.split(":", 1)[1].strip()
        if uid_str.isdigit():
            _, res_msg = await revoke_env_admin(int(uid_str))
            try:
                await query.answer(res_msg.replace("<code>", "").replace("</code>", ""), show_alert=False)
            except Exception:
                pass
            await render_admins_panel(query, is_edit=True)
        return

    elif data.startswith("adm_env_res:"):
        if not user_is_admin:
            return
        uid_str = data.split(":", 1)[1].strip()
        if uid_str.isdigit():
            _, res_msg = await restore_env_admin(int(uid_str))
            try:
                await query.answer(res_msg.replace("<code>", "").replace("</code>", ""), show_alert=False)
            except Exception:
                pass
            await render_admins_panel(query, is_edit=True)
        return

    elif data.startswith("apphub:"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        sec = data.split(":", 1)[1].strip() or "main"
        await render_app_hub(query, section=sec, is_edit=True)
        return

    elif data.startswith("help_cat:"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        cat = data.split(":", 1)[1].strip() or "main"
        await render_help_menu(query, category=cat, is_edit=True)
        return

    elif data.startswith("appusers:"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        parts = data.split(":", 2)
        pg = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
        qs = parts[2] if len(parts) > 2 else ""
        await render_appusers_view(query, page=pg, query_str=qs, is_edit=True)
        return

    elif data.startswith("ordtbl:"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        _, flt, page_str = data.split(":")
        await render_orders_table(query, filter_mode=flt, page=int(page_str), is_edit=True)
        return

    elif data == "partner_debt_log":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        log_text = await render_debt_ledger_log(15)
        log_markup = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔄 Refresh Log", callback_data="partner_debt_log"),
                InlineKeyboardButton("⬅️ Back to Balance", callback_data="partner_refresh"),
            ]
        ])
        await query.message.reply_text(log_text, parse_mode="HTML", reply_markup=log_markup)
        return

    elif data == "partner_refresh":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        await render_partner_ledger(query, is_edit=True)
        return

    elif data == "partner_toggle_own_stock":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        status_text = await toggle_own_stock_status()
        await render_partner_ledger(query, is_edit=True, banner=status_text.split(chr(10))[0].replace("<b>", "").replace("</b>", ""))
        return

    elif data.startswith("kpay_center:"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        act = data.split(":", 1)[1].strip()
        if act == "swap":
            curr = await get_config('default_payment_collector', 'FRIEND')
            new_col = 'ME' if curr == 'FRIEND' else 'FRIEND'
            await set_config('default_payment_collector', new_col)
        elif act == "toggle":
            curr_on = await get_config('toggle_kpay_enabled', '1') == '1'
            await set_config('toggle_kpay_enabled', '0' if curr_on else '1')
        await render_kpay_center(query, is_edit=True)
        return

    elif data == "switch_collector_default":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        curr = await get_config('default_payment_collector', 'FRIEND')
        new_col = 'ME' if curr == 'FRIEND' else 'FRIEND'
        await set_config('default_payment_collector', new_col)
        await render_admin_settings(query, is_edit=True)
        return

    elif data.startswith("cfg_prompt:"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        action = data.split(":", 1)[1]
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_input")]])

        partner_name = await get_partner_name()
        prompts = {
            "DEBT": ("WAITING_SET_DEBT", f"✏️ Send the <b>exact running balance</b> (e.g. <code>900k</code>, <code>0</code> if {html.escape(partner_name)} holds your funds, or <code>-15k</code> if you owe them) + optional note."),
            "ADD_DEBT": ("WAITING_ADD_DEBT", "➕ Send the positive amount to <b>add</b> to balance + optional note (e.g. <code>50k cash correction</code>):"),
            "SUB_DEBT": ("WAITING_SUB_DEBT", "➖ Send the positive amount to <b>subtract</b> from balance + optional note (e.g. <code>500k buy robux</code>):"),
            "PLUS_TIERS": ("WAITING_SET_PLUS_TIERS", "✏️ Send the 3 Plus Tier rates separated by spaces for <b>100 / 200 / 500+</b> (e.g. <code>59 58 57</code> or <code>59 58 57 49</code> with buy cost):"),
            "PLUS_COST": ("WAITING_SET_PLUS_COST", "✏️ Send your Plus wholesale buy cost per 1 Robux (e.g. <code>46</code> or <code>49</code>):"),
            "GP_RATES": ("WAITING_SET_GP_RATES", "✏️ Send Group Payout <b>Sell</b> and <b>Buy</b> rates (e.g. <code>46 36</code>):"),
            "GC_RATES": ("WAITING_SET_GC_RATES", "✏️ Send <b>$10 Gift Card</b> Sell and Buy MMK prices (e.g. <code>58000 50000</code>):"),
            "KPAY_NAMES": ("WAITING_SET_KPAY_NAMES", "✏️ Send Partner KPay Name and Your KPay Name separated by <code>|</code> (e.g. <code>Partner Name | Admin Name</code>):"),
            "FRIEND_KPAY_PHONE": ("WAITING_SET_FRIEND_KPAY_PHONE", "📱 Send the new <b>Partner KPay phone number</b> (e.g. <code>09692921232</code>):"),
            "MY_KPAY_PHONE": ("WAITING_SET_MY_KPAY_PHONE", "📱 Send your new <b>Owner KPay phone number</b> (e.g. <code>09780322010</code>):"),
            "SHOP_INFO": ("WAITING_SET_SHOP_INFO", "✏️ Send Shop Info separated by <code>|</code>:\n<code>ShopName | AdminName | @adminhandle | https://t.me/adminhandle</code>"),
            "DONE_TEXT": ("WAITING_SET_DONE_TEXT", "✏️ Send the new <b>Order Completed &amp; Review</b> message below.\n<i>(You can include Telegram Premium Emojis directly or use :emoji_ID:!)</i>"),
            "PLUS_GUIDE": ("WAITING_SET_PLUS_GUIDE", "✏️ Send the new <b>Plus Transfer Guide</b> text below.\n<i>(Supports Telegram Premium Emojis &amp; HTML!)</i>"),
        }
        if action in prompts:
            st_key, pr_text = prompts[action]
            user_states[user_id] = {"state": st_key}
            await query.message.reply_text(pr_text, parse_mode="HTML", reply_markup=cancel_btn)
        return

    if data == "cancel_input":
        if not user_is_admin:
            try:
                await query.answer("Admin only.", show_alert=True)
            except Exception:
                pass
            return
        try:
            await query.answer("Cancelled")
        except Exception:
            pass
        user_states.pop(user_id, None)
        await query.edit_message_text("❌ Operation cancelled.")
        return

    elif data.startswith("tgl_"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        tgl_key = data.replace("tgl_", "").strip()
        default_val = '0' if tgl_key in ('toggle_auto_dispatch_gp_friend', 'toggle_partner_can_complete', 'toggle_own_stock', 'toggle_kpay_group', 'toggle_order_group', 'toggle_maintenance') else '1'
        curr_val = await get_config(tgl_key, default_val)
        new_val = '0' if curr_val == '1' else '1'
        await set_config(tgl_key, new_val)
        await render_admin_settings(query, is_edit=True)
        return

    elif data.startswith("toggle_btn_"):
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        btn_id = int(data.split("_")[2])
        draft = admin_post_drafts.get(user_id)
        if draft:
            if btn_id in draft["selected"]:
                draft["selected"].remove(btn_id)
            else:
                draft["selected"].append(btn_id)
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "toggle_post_layout":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        draft = admin_post_drafts.get(user_id)
        if draft:
            draft["layout"] = "2_col" if draft.get("layout", "1_col") == "1_col" else "1_col"
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "toggle_post_target":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        draft = admin_post_drafts.get(user_id)
        if draft:
            current_t = draft.get("target", "main")
            draft["target"] = "test" if current_t == "main" else "main"
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "set_custom_post_target":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        user_states[user_id] = {"state": "WAITING_POST_CUSTOM_TARGET"}
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_input")]])
        await query.message.reply_text("🎯 Send the custom Channel ID (e.g. <code>-100...</code>) or <code>@username</code>:", parse_mode="HTML", reply_markup=cancel_btn)

    elif data == "toggle_link_preview":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        draft = admin_post_drafts.get(user_id)
        if draft:
            draft["disable_preview"] = not draft.get("disable_preview", True)
            await show_or_update_post_preview(context.bot, user_id, query.message.chat_id, query_msg=query.message)

    elif data == "edit_post_text":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
        user_states[user_id] = {"state": "WAITING_POST_EDIT_TEXT"}
        cancel_btn = InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data="cancel_input")]])
        await query.message.reply_text("✏️ Send the updated text for your post caption below:", reply_markup=cancel_btn)

    elif data == "publish_channel_post":
        if not user_is_admin:
            return
        try:
            await query.answer()
        except Exception:
            pass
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
            await query.message.reply_text(f"❌ {html.escape(dest_label)} is not configured.", parse_mode="HTML")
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
            await query.message.reply_text(f"✅ Post published to <b>{html.escape(dest_label)}</b> successfully.", parse_mode="HTML")
            try:
                await query.message.delete()
            except Exception:
                pass
        except Exception as e:
            await query.message.reply_text(
                f"❌ <b>Failed to post:</b> {html.escape(str(e))}\n\n"
                f"• Target: <code>{html.escape(str(chosen_dest))}</code>\n"
                "• Ensure the bot is an <b>Administrator</b> in this channel with 'Post Messages' enabled.",
                parse_mode="HTML"
            )

    elif data == "cancel_channel_post":
        if not user_is_admin:
            return
        try:
            await query.answer("Cancelled")
        except Exception:
            pass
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
        return

    await update.message.reply_text(await build_command_directory_text(), parse_mode="HTML")

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    err = context.error
    if isinstance(err, (telegram.error.TimedOut, telegram.error.NetworkError)):
        print(f"[NETWORK BLIP] Telegram connection temporary drop: {err}")
        return
    tb_str = "".join(traceback.format_exception(type(err), err, err.__traceback__)) if err else "Unknown error"
    print(f"[UNHANDLED EXCEPTION]\n{tb_str}")
    upd_summary = f"Unhandled {type(err).__name__}: {err}"
    uid = None
    if isinstance(update, Update):
        uid = update.effective_user.id if update.effective_user else None
        cid = update.effective_chat.id if update.effective_chat else None
        upd_summary += f" (user={uid}, chat={cid})"
    await log_app_event(
        "bot_unhandled_error",
        level="error",
        tg_user_id=uid or 0,
        detail={"error_type": type(err).__name__, "error": str(err)[:260]},
    )
    await notify_ops_error(context.bot, "UNHANDLED", upd_summary, tb_str[-1100:])

def main():
    request_config = HTTPXRequest(
        connect_timeout=25.0,
        read_timeout=25.0,
        write_timeout=25.0,
        pool_timeout=25.0
    )

    _api_server = None
    _api_task = None
    _bshop_poll_task = None
    _expiry_sweep_task = None
    _auto_backup_task = None
    _stale_alert_task = None
    _stop_event = asyncio.Event()
    _alerted_stale_refs: set[str] = set()

    async def _run_miniapp_expiry_sweeper():
        while not _stop_event.is_set():
            try:
                await expire_stale_miniapp_checkouts()
                prune_runtime_caches()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[MINIAPP EXPIRY ERR] {exc}")
            try:
                await asyncio.wait_for(_stop_event.wait(), timeout=120.0)
            except asyncio.TimeoutError:
                pass

    async def _run_stale_order_alerter(bot):
        while not _stop_event.is_set():
            try:
                await asyncio.wait_for(_stop_event.wait(), timeout=600.0)
            except asyncio.TimeoutError:
                pass
            if _stop_event.is_set():
                break
            try:
                ops_chat = await get_action_chat_id() or await get_ops_chat_id() or await get_noti_group_id()
                if not ops_chat:
                    continue
                chk_mins = max(5, int(await get_config("stale_checkout_alert_mins", "20") or 20))
                ord_mins = max(15, int(await get_config("stale_order_alert_mins", "90") or 90))
                now_dt = now_mmt()
                alerts: list[str] = []
                async with open_db() as db:
                    c_rows = await (await db.execute(
                        "SELECT checkout_id, quoted_total_mmk, updated_at FROM miniapp_checkouts WHERE status = 'PENDING_REVIEW'"
                    )).fetchall()
                    for cid, q_mmk, upd_at in c_rows:
                        if cid in _alerted_stale_refs:
                            continue
                        dt = parse_mmt(upd_at)
                        if dt and (now_dt - dt).total_seconds() >= chk_mins * 60:
                            mins = int((now_dt - dt).total_seconds() // 60)
                            alerts.append(f"• Checkout <code>{html.escape(cid)}</code> waiting <b>{mins}m</b> ({int(q_mmk or 0):,} Ks)")
                            _alerted_stale_refs.add(cid)
                    o_rows = await (await db.execute(
                        "SELECT ref_id, roblox_user, start_time FROM orders WHERE status = 'PENDING' AND paused_at IS NULL"
                    )).fetchall()
                    for ref_id, rblx_u, st_at in o_rows:
                        if ref_id in _alerted_stale_refs:
                            continue
                        dt = parse_mmt(st_at)
                        if dt and (now_dt - dt).total_seconds() >= ord_mins * 60:
                            mins = int((now_dt - dt).total_seconds() // 60)
                            alerts.append(f"• Order <code>{html.escape(ref_id)}</code> (<code>{html.escape(rblx_u or '')}</code>) waiting <b>{mins}m</b>")
                            _alerted_stale_refs.add(ref_id)
                if len(_alerted_stale_refs) > 500:
                    _alerted_stale_refs.clear()
                if alerts:
                    await bot.send_message(
                        chat_id=ops_chat,
                        text="⏰ <b>Stale Orders / Reviews Reminder</b>\n\n" + "\n".join(alerts[:10]),
                        parse_mode="HTML",
                    )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[STALE ALERT ERR] {exc}")

    async def _run_auto_db_backup(bot):
        while not _stop_event.is_set():
            try:
                hrs = max(1, min(72, int(await get_config("auto_backup_interval_hours", "6") or 6)))
            except ValueError:
                hrs = 6
            try:
                await asyncio.wait_for(_stop_event.wait(), timeout=float(hrs * 3600))
            except asyncio.TimeoutError:
                pass
            if _stop_event.is_set():
                break
            try:
                if await get_config("auto_backup_enabled", "1") != "1":
                    continue
                if not os.path.exists(DB_PATH):
                    continue
                backup_path, size_bytes = await create_online_db_backup()
                bdir = os.path.dirname(backup_path)
                try:
                    keep_n = max(3, min(60, int(await get_config("auto_backup_keep_count", "14") or 14)))
                except ValueError:
                    keep_n = 14
                deleted = prune_old_backups(bdir, keep_count=keep_n)
                ts_lbl = now_mmt().strftime("%Y-%m-%d %H:%M:%S MMT")
                bkp_chat = await get_backup_chat_id() or await get_noti_group_id() or await get_ops_chat_id()
                if bkp_chat:
                    del_note = f"\n🧹 Pruned {len(deleted)} older backup(s)" if deleted else ""
                    caption = (
                        f"🗄️ <b>AShop Database Backed Up</b>\n"
                        f"🕒 Time: <code>{ts_lbl}</code>\n"
                        f"📦 Size: <code>{size_bytes / 1024:.1f} KB</code> (keeping last {keep_n}){del_note}"
                    )
                    if size_bytes <= 45 * 1024 * 1024:
                        with open(backup_path, "rb") as fh:
                            await bot.send_document(document=fh, chat_id=bkp_chat, filename=os.path.basename(backup_path), caption=caption, parse_mode="HTML")
                    else:
                        await bot.send_message(chat_id=bkp_chat, text=caption, parse_mode="HTML")
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[AUTO BACKUP ERR] {exc}")
                try:
                    await notify_ops_error(bot, "AUTO_BACKUP", "Scheduled database backup failed", str(exc))
                except Exception:
                    pass

    async def _run_bshop_poller(bot):
        last_bal_check = 0.0
        while not _stop_event.is_set():
            interval = 45.0
            try:
                if is_bshop_configured(require_secret=False):
                    res = await sync_bshop_active_orders(bot)
                    if res.get("in_progress", 0) > 0:
                        interval = 15.0
                    now_m = time.monotonic()
                    if now_m - last_bal_check >= 150.0:
                        last_bal_check = now_m
                        await check_bshop_balance_and_ledger(bot)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[BSHOP POLLER ERR] {exc}")
            try:
                await asyncio.wait_for(_stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def on_startup(application):
        nonlocal _api_server, _api_task, _bshop_poll_task, _expiry_sweep_task, _auto_backup_task, _stale_alert_task
        print(assert_env_isolation(), flush=True)
        await init_db(application)
        set_telegram_bot(application.bot)

        try:
            import uvicorn
            from web_api import app as web_api_app

            config = uvicorn.Config(
                web_api_app,
                host="127.0.0.1",
                port=WEB_API_PORT,
                log_level="warning",
                access_log=False,
            )
            _api_server = uvicorn.Server(config)
            _api_server.install_signal_handlers = lambda: None
            _api_task = asyncio.create_task(_api_server.serve())
            print(f"[WEB API] Storefront + Mini App FastAPI listening on http://127.0.0.1:{WEB_API_PORT}")
        except ImportError as exc:
            print(f"[WEB API] Skipped (optional dependency missing): {exc}")
        except Exception as exc:
            print(f"[WEB API] Failed to start: {exc}")

        if is_bshop_configured(require_secret=False):
            _bshop_poll_task = asyncio.create_task(_run_bshop_poller(application.bot))
            try:
                from miniapp_api import warm_bf_catalog_cache
                asyncio.create_task(warm_bf_catalog_cache())
            except Exception as exc_w:
                print(f"[BF WARMUP SKIP] {exc_w}")
            print("[BSHOP] Plus wholesale poller started")

        _expiry_sweep_task = asyncio.create_task(_run_miniapp_expiry_sweeper())
        _auto_backup_task = asyncio.create_task(_run_auto_db_backup(application.bot))
        _stale_alert_task = asyncio.create_task(_run_stale_order_alerter(application.bot))

    async def on_shutdown(application):
        _stop_event.set()
        for t in (_expiry_sweep_task, _bshop_poll_task, _auto_backup_task, _stale_alert_task):
            if t is not None and not t.done():
                t.cancel()
                try:
                    await t
                except BaseException:
                    pass

        if _api_server is not None:
            _api_server.should_exit = True
        if _api_task is not None and not _api_task.done():
            try:
                await asyncio.wait_for(_api_task, timeout=3.0)
            except BaseException:
                _api_task.cancel()

        await close_roblox_http_client()
        await close_bshop_http_client()

    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .request(request_config)
        .post_init(on_startup)
        .post_shutdown(on_shutdown)
        .build()
    )

    app.add_error_handler(global_error_handler)

    app.add_handler(MessageHandler(filters.UpdateType.BUSINESS_MESSAGE, handle_business_message))

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("referral", cmd_referral))
    app.add_handler(CommandHandler("ping", cmd_ping))
    app.add_handler(CommandHandler("calc", cmd_calc))
    app.add_handler(CommandHandler("emoji", cmd_emoji))
    app.add_handler(InlineQueryHandler(handle_inline_query))
    app.add_handler(CallbackQueryHandler(handle_callback_query))

    app.add_handler(CommandHandler(["admin", "settings", "rates"], cmd_settings))
    app.add_handler(CommandHandler("app", cmd_app))
    app.add_handler(CommandHandler("setversion", cmd_setversion))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("setactiongroup", cmd_setactiongroup))
    app.add_handler(CommandHandler("setappordergroup", cmd_setappordergroup))
    app.add_handler(CommandHandler("setbackupgroup", cmd_setbackupgroup))
    app.add_handler(CommandHandler("admins", cmd_admins))
    app.add_handler(CommandHandler("addadmin", cmd_addadmin))
    app.add_handler(CommandHandler("removeadmin", cmd_removeadmin))
    app.add_handler(CommandHandler("scan", cmd_scan))
    app.add_handler(CommandHandler("enhance", cmd_enhance))
    app.add_handler(CommandHandler("bshop", cmd_bshop))
    app.add_handler(CommandHandler("bshopsend", cmd_bshop_send))
    app.add_handler(CommandHandler("bshopcheck", cmd_bshop_check))
    app.add_handler(CommandHandler("bshopcancel", cmd_bshop_cancel))
    app.add_handler(CommandHandler("bshoplimit", cmd_bshop_limit))
    app.add_handler(CommandHandler("togglefwd", cmd_togglefwd))
    app.add_handler(CommandHandler("backup", cmd_backup))
    app.add_handler(CommandHandler("setplus", cmd_setplus))
    app.add_handler(CommandHandler("promo", cmd_promo))
    app.add_handler(CommandHandler("setgp", cmd_setgp))
    app.add_handler(CommandHandler("setgc", cmd_setgc))
    app.add_handler(CommandHandler("setrate", cmd_setrate))
    app.add_handler(CommandHandler("setfriend", cmd_setfriend))
    app.add_handler(CommandHandler("setnotigroup", cmd_setnotigroup))
    app.add_handler(CommandHandler("setkpaygp", cmd_setkpaygp))
    app.add_handler(CommandHandler("setsupportgp", cmd_setsupportgp))
    app.add_handler(CommandHandler("setreviewchannel", cmd_setreviewchannel))
    app.add_handler(CommandHandler("setordergroup", cmd_setordergroup))
    app.add_handler(CommandHandler("setplusguide", cmd_setplusguide))
    app.add_handler(CommandHandler("setdonetext", cmd_setdonetext))
    app.add_handler(CommandHandler("setvouchpost", cmd_setvouchpost))
    app.add_handler(CommandHandler("setvouchcount", cmd_setvouchcount))
    app.add_handler(CommandHandler("setkpayphone", cmd_setkpayphone))
    app.add_handler(CommandHandler("setkpayqr", cmd_setkpayqr))
    app.add_handler(CommandHandler("setstock", cmd_setstock))
    app.add_handler(CommandHandler("setbfmarkup", cmd_setbfmarkup))
    app.add_handler(CommandHandler("setbfgprate", cmd_setbfgprate))
    app.add_handler(CommandHandler("bf", cmd_bf))
    app.add_handler(CommandHandler("bfs", cmd_bfs))
    app.add_handler(CommandHandler("setminiapp", cmd_setminiapp))
    app.add_handler(CommandHandler("setrblxgroups", cmd_setrblxgroups))
    app.add_handler(CommandHandler("setrblxcookie", cmd_setrblxcookie))
    app.add_handler(CommandHandler("checkgroup", cmd_checkgroup))
    app.add_handler(CommandHandler(["walletadd", "addbal"], cmd_walletadd))
    app.add_handler(CommandHandler(["setbal", "setwallet"], cmd_setbal))
    app.add_handler(CommandHandler(["appusers", "users"], cmd_appusers))
    app.add_handler(CommandHandler("autobackup", cmd_autobackup))

    app.add_handler(CommandHandler(["orders", "table"], cmd_orders))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("pause", cmd_pause))
    app.add_handler(CommandHandler("resume", cmd_resume))
    app.add_handler(CommandHandler("addkpay", cmd_addkpay))
    app.add_handler(CommandHandler(["partner", "debt"], cmd_partner))
    app.add_handler(CommandHandler("setdebt", cmd_setdebt))
    app.add_handler(CommandHandler("adddebt", cmd_adddebt))
    app.add_handler(CommandHandler("subdebt", cmd_subdebt))
    app.add_handler(CommandHandler("debtlog", cmd_debtlog))
    app.add_handler(CommandHandler("ownstock", cmd_ownstock))

    app.add_handler(CommandHandler("buttons", cmd_buttons))
    app.add_handler(CommandHandler("addbtn", cmd_addbtn))
    app.add_handler(CommandHandler("delbtn", cmd_delbtn))
    app.add_handler(CommandHandler("setpostchannel", cmd_setpostchannel))
    app.add_handler(CommandHandler("settestchannel", cmd_settestchannel))

    app.add_handler(CommandHandler("order", cmd_order))
    app.add_handler(CommandHandler("sale", cmd_sale))
    app.add_handler(CommandHandler("gporder", cmd_gporder))
    app.add_handler(CommandHandler("gpsale", cmd_gpsale))
    app.add_handler(CommandHandler("gcorder", cmd_gcorder))
    app.add_handler(CommandHandler("gcsale", cmd_gcsale))
    app.add_handler(CommandHandler("giftcard", cmd_giftcard))
    app.add_handler(CommandHandler("giftlog", cmd_giftlog))
    app.add_handler(CommandHandler("giftdone", cmd_giftdone))
    app.add_handler(CommandHandler("notime", cmd_notime))
    app.add_handler(CommandHandler("ttorder", cmd_ttorder))
    app.add_handler(CommandHandler("ttsale", cmd_ttsale))
    app.add_handler(CommandHandler("ttgporder", cmd_ttgporder))
    app.add_handler(CommandHandler("ttgpsale", cmd_ttgpsale))
    app.add_handler(CommandHandler(["batchsale", "bsale"], cmd_batchsale))
    app.add_handler(CommandHandler("preorder", cmd_preorder))
    app.add_handler(CommandHandler(["receipt", "sendreceipt"], cmd_receipt))
    app.add_handler(CommandHandler("done", cmd_done))
    app.add_handler(CommandHandler(["doneall", "completeall"], cmd_doneall))
    app.add_handler(CommandHandler("refund", cmd_refund))
    app.add_handler(CommandHandler(["edit", "editorder"], cmd_edit_order))
    app.add_handler(CommandHandler("hold", cmd_hold))
    app.add_handler(CommandHandler(["user", "roblox", "lookup"], cmd_user_lookup))
    app.add_handler(CommandHandler(["cust", "customer", "profile"], cmd_customer_lookup))
    app.add_handler(CommandHandler("undo", cmd_undo))
    app.add_handler(CommandHandler("check", cmd_check))
    app.add_handler(CommandHandler(["checkouts", "approvals", "reviews"], cmd_checkouts))
    app.add_handler(CommandHandler("stock", cmd_stock))
    app.add_handler(CommandHandler("creators", cmd_creators))
    app.add_handler(CommandHandler("addcreator", cmd_addcreator))
    app.add_handler(CommandHandler("delcreator", cmd_delcreator))
    app.add_handler(CommandHandler("creatorstats", cmd_creatorstats))
    app.add_handler(CommandHandler("setreviewcashback", cmd_setreviewcashback))
    app.add_handler(CommandHandler("setreferralreward", cmd_setreferralreward))
    app.add_handler(CommandHandler("delete", cmd_delete))
    app.add_handler(CommandHandler("pending", cmd_pending))
    app.add_handler(CommandHandler(["holds", "onhold"], cmd_holds))
    app.add_handler(CommandHandler("preorders", cmd_preorders))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("today", cmd_today))
    app.add_handler(CommandHandler(["monthly", "summary"], cmd_monthly))
    app.add_handler(CommandHandler("export", cmd_export))

    app.add_handler(MessageHandler(filters.PHOTO & filters.CaptionRegex(r"^/post"), handle_admin_post_message))
    app.add_handler(CommandHandler("post", handle_admin_post_message))

    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.FORWARDED & ~filters.TEXT & ~filters.COMMAND, handle_forwarded_customer_message))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_user_text))
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.REPLY, handle_vouch_comment_counter), group=1)
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.REPLY & filters.TEXT & ~filters.COMMAND, handle_support_group_reply), group=2)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, handle_owner_remote_dm), group=3)

    print("Shop CRM Bot (Lightweight Pillow Engine) is running...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()