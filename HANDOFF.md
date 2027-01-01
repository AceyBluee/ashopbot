# HANDOFF.md — Live Snapshot (2027-01-01 · Launch v1.0)

## Live Environments
| Component | Production (**Launch v1.0 LIVE**) | Staging |
|---|---|---|
| Bot service | `ashop-bot` (`@ashopautobot`, `:8000`) — **ACTIVE** | `ashop-bot-staging` (`@ashoptestbot`, `:8002`) — **STOPPED & DISABLED** (saves RAM) |
| Path / DB | `/home/ashop/ashopbot` · `ashop_orders.db` | `/home/ashop/ashopbot-staging` · `staging_orders.db` |
| API / App | `api.ashopmyanmar.com` · `app.ashopmyanmar.com` | `staging-api.ashopmyanmar.com` · `staging-app.ashopmyanmar.com` (backend paused) |
| Mini App webroot | **`/home/ashop/ashop-miniapp/`** (⚠️ nginx serves root directly — sync `dist/*` into it, NOT into `dist/` subfolder!) | — |
| Website | `ashopmyanmar.com` (`/home/ashop/ashop-website`) | — |
| VPS headroom (after cleanup) | RAM: **`400 MiB` avail / `961 MiB`** · Swap: `413 MiB / 1,023 MiB` (`610 MiB` free) · Disk: `15G / 23G` (`7.4G` free, `66%`) | `ashop-bot` ~110–136 MB RSS |
| App Version | **`v1.0`** (`bot_config.app_version`, bump manually via `/setversion`) | Launch cutoff: `app_launch_at = 2027-01-01T00:00:00+06:30` |

## 00. Launch v1.0 Polish & Upgrades (2027-01-01)
- **Apple-Grade Bot Copy Overhaul (`bot_copy.py`):**
  - Rewrote all customer-facing bot DMs in Apple-minimalist English + Clean Modern Standard Burmese (KBZPay/Grab MM tone), synced to `user_settings.lang`.
  - **Zero emojis in message body text** (icons only on inline buttons); **zero `@aceyredd` handles** in app or bot (100% of Support buttons route to in-app Live Support Chat `/inbox`).
  - `/start` & unrecognized private DMs (text + media) return crisp 2-line greeting + `[🛒 Open AShop]` + `[🌐 မြန်မာ / English]` toggle (removed old `"Where did you hear?"` chat survey).
  - **New "Order Received" & "Top-Up Received" notifications** (both Telegram DM + in-app notification bell / push) sent immediately on receipt submission.
- **Real App User Count in `/app`:** Tracks `customers.app_first_seen_at` separately from legacy Telegram-imported buyers (shows `Joined Since Launch` vs `total app` vs `legacy TG`).
- **Wrong-Amount Top-Up Approval:** Added `amount_override_mmk` to `approve_wallet_topup`, 1-tap `Approve Detected (+X Ks)` in Telegram & Admin Panel, and custom MMK input inside Admin Panel.
- **Overpayment Change in Admin Panel:** Added 1-tap `Approve + Credit +X Ks Change` inside Admin Panel (matching Telegram button).
- **Partial Order Handling & Monthly-Limit Self-Refund:**
  - `close_partial_order_with_refund` now supports `credit_to_wallet=True`, cancels active BShop order BEFORE `BEGIN IMMEDIATE`, scales `cost_price` proportionally, credits wallet atomically with idempotent `wallet_ledger` ref.
  - Auto-unlocks buyer self-refund for `PARTIAL` Plus orders cancelled by BShop / monthly limit (e.g. `#ORD-20261230-5787` eligible at `1,600 Ks`), plus **manual partial reminder buttons** (`Enable Buyer Self-Refund`, `Close & Credit Now`, `Keep Waiting`).
  - Smart `+5%` bonus-limit advisory in `ProductConfigSheet.tsx` (1-tap switch to `477 R$` / `953 R$`).
  - Upgraded **Admin Panel → Order Fulfillment**: App Orders default + collapsible `View Telegram Orders (N)`, full tappable Order Detail view with timeline/diagnostics + `Unlock Buyer Self-Refund` + `Close Partial & Credit Wallet`.
- **`AShop Wallet` Label Fix:** Pure-wallet checkouts now save `paid_to = 'WALLET'` (`settled = 1`, 0 debt) and show `AShop Wallet` instead of admin's KPay name.
- **500 R$ vs 1,000 R$ Gift Card Separation + Artwork:** Separate stock buckets (`stock_qty_gc_500`, `stock_qty_gc`), fixed `expected_qty` code count check, and generated crisp native `prod-giftcard-500.webp` & `prod-giftcard-1000.webp` artwork (replaced `$10`).
- **Blox Fruits `1 Robux` Display Fix:** New BF orders store `robux_amount = 0` and `item_label = bf_title`; Admin Panel no longer prints `· 1`; Order Detail shows `BF-303`; hid Buy Again on 1-of-1 accounts.
- **RAM Cut (~32%), Web Push + Live Toasts, `app_events` Telemetry:** Zero-dep RFC 8291 Web Push + PWA (`web_push.py`, `sw.js`), removed email notifications (Resend strictly for OTPs), added SQLite `app_events` table.
- **Receipt Fix:** `PARTIAL` PNG voucher bonus caption now displays `SENT SO FAR · ORDER +25 R$` in blue (not confusing `INCL. +25 R$ BONUS`).

---

# Previous Snapshot (2026-12-30)

## Production Telegram Groups Wired (2026-12-29)
| Purpose | Config Key | Chat ID | Notes |
|---|---|---|---|
| Public Vouches (`AShop Reviews`) | `PUBLIC_RECEIPT_CHANNEL_ID` (`.env`) | `-1002777804379` | Censored Roblox usernames |
| Manual Bot Orders | `order_group_id` | `-5155962845` | `toggle_order_group = 1` |
| KPay Verify Ledger | `kpay_group_id` | `-5387002195` | `toggle_kpay_group = 1` |
| General Notifications | `noti_group_id` | `-5515607302` | Reviews, cashback, referrals, **new user signups** |
| **App Orders (NEW)** | `app_orders_group_id` | `-5383235255` | Mini App checkout/topup approvals & approved cards (`/setappordergroup`) |
| **App Support (NEW)** | `support_group_id` | `-5409360368` | Buyer chats from Mini App (`/setsupportgp`) |
| **Actions Needed (NEW)** | `action_group_id` | `-5537701992` | Failures, BShop errors, stale orders, `notify_ops_error` (`/setactiongroup`) |
| **Data Backup (NEW)** | `backup_group_id` | `-5431019858` | Automated 6h SQLite backups (`/setbackupgroup`) |

## 0. Wave 5.5 — Global Gift Cards, Live Group Stock Sync, Resell Rates, Multi-Account & Copy Fixes (2026-12-30)
- **500 R$ & 1,000 R$ Global Gift Cards (configurable, zero hardcoding):**
  - Added `robux-giftcard-500` (`500 Robux Gift Card [Global]`, `gc_500_sell = 35,000`, `gc_500_buy = 29,500`) and migrated `robux-giftcard` → `1,000 Robux Gift Card [Global]`.
  - Updated `build_giftcard_redemption_reminder()`, `format_giftcard_item_label()`, `ProductConfigSheet.tsx`, and `OrderDetailSheet.tsx` — removed old "Convert to Robux" credit instructions; Global codes credit Robux directly in any region.
- **Live `AShop Group` Robux Stock Sync (`ashop_sync_gp_stock = 1`):**
  - `_get_live_ashop_gp_stock()` reads `economy.roblox.com/v1/groups/574707928/currency` (60s TTL cache) via alt cookie — verified live **`2,448 R$`**! Wired into `/bootstrap`, `POST /api/miniapp/checkouts` (bypassed in `preorder` mode), and Admin Panel.
- **Resell (Cost) Rates in In-App Admin Panel (`AdminPanelSheet.tsx`):**
  - Upgraded to **Sell & Resell (Cost) Rates** covering Plus, Group, 500 R$ GC, 1,000 R$ GC, and BF Gifting (`plus_buy_rate`, `gp_buy_rate`, `gc_500_sell`, `gc_500_buy`, `gc_10_buy`, `bf_gp_buy_rate`) + `Auto-Sync AShop Group Stock` toggle.
- **Group Copy, Pre-Pay Check, Multi-Account Bug & Switch CTA Fixes:**
  - Removed customer-facing `Required` / `Backup` badges and restored **"Join ALL listed groups and wait 15 days"** copy in `GroupRequirementsSheet.tsx` (added **`Check Eligibility`** CTA button), `ReceiveCheckSheet.tsx`, and `PreCheckoutCheckModal.tsx`.
  - Added live inline **Group Eligibility badge** + `Check` refresh button BEFORE tapping Pay in both `ProductConfigSheet.tsx` (single + multi) and `CheckoutSetupPage.tsx`.
  - Fixed multi-account modal bug: now renders **EVERY account's status** instead of only the first ineligible user.
  - Group blocked modal now offers **`Switch to Plus Transfer`** (while Plus blocked keeps **`Switch to Gift Card`**).
- **Public Review Channel CTA (`orders_crm.py`):** Switched `Buy Robux` button on both completed order + gift card review posts from personal DM username to `https://t.me/<bot>?start=reviews`; fixed lingering `🎄 Bonus` → `🎁 Bonus`.
- **Next Chat Milestone (Requested by Acey):**
  - Customize AShop bot messages (clean human copy, no awkward AI phrasing).
  - Rewrite all guides & help copy across the Mini App and website (`ashopmyanmar.com`) to be genuinely useful + polish natural Burmese translations.
- **Verified live:** `tests.test_group_eligibility` + `tests.test_wave5_features` → **14/14 PASS**; `tsc --noEmit` 0 errors; Vite build `781ms`; Playwright `v55_*.png` inspected.

## 0a. Wave 5.4 — Primary Group Rule, Separated Profile Tools & History API SPA Routing (2026-12-30)
- **Alt Eligibility Cookie Active Live:** Dedicated alt cookie configured via Admin Panel/env — live `GET /api/miniapp/tools/group-eligibility?username=AceyDaCool` returns `primary_group_status: "eligible"`, `overall_status: "eligible"`, `can_buy_now: true`, **`9/9` eligible**, `is_primary: true` on `AShop Group` (`574707928`).
- **Primary Group Hard Requirement (`miniapp_api.py`, `ReceiveCheckSheet.tsx`, `PreCheckoutCheckModal.tsx`, `GroupRequirementsSheet.tsx`):**
  - `is_primary` flag added per group (`True` for `AShop Group` `574707928`, `False` for backup partner groups GP 2–9).
  - Buying verdict (`primary_group_status`, `overall_status`, `can_buy_now`) now depends strictly on `AShop Group` (`574707928`); backup groups GP 2–9 remain visible with live statuses & `Join` buttons.
- **Separated Profile Tools (`ProfileTab.tsx`, `ReceiveCheckSheet.tsx`):**
  - `Check Group Eligibility` (`/tools/group-check`) is now a dedicated Group-only tool (removed mixed Plus Readiness card) showing `REQUIRED` badge on `AShop Group` and `BACKUP` on GP 2–9.
  - `Check Plus Limit` (`/tools/plus-limit`) stays separate right underneath.
- **Clean History API SPA Routing (`src/lib/router.ts`, `src/App.tsx`, `vite.config.ts`, `public/_redirects`, `deploy/nginx-app-spa.conf`):**
  - 23 clean lowercase slash routes (`/`, `/shop`, `/shop/robux`, `/shop/blox-fruits`, `/cart`, `/orders`, `/profile`, `/blox-fruits/vault`, `/blox-fruits/gamepasses`, `/wallet`, `/stats`, `/profile/edit`, `/inbox`, `/settings`, `/referral`, `/leaderboard`, `/tools/group-check`, `/tools/plus-limit`, `/tools/groups`, `/guides/plus`, `/guides/group`, `/admin`, `/admin/inbox`).
  - Zero duplicate history pushes, `popstate` Back/Forward sync, unknown paths redirect to `/` via `replaceState`, Telegram query/hash (`#tgWebAppData=...`) preserved, `base: '/'` root-relative assets, `public/_redirects` + `deploy/nginx-app-spa.conf` added.
- **Verified live:** `tests.test_group_eligibility` + `tests.test_wave5_features` → **13/13 PASS**; `tsc --noEmit` 0 errors; Vite build `2.03s`; Playwright routing/Back-Forward/hash-preservation **ALL PASS**; `v54_*.png` inspected; live `app.ashopmyanmar.com` (`/`, `/cart`, `/orders`, `/profile`, `/tools/group-check` → `200`, `/assets/nope.js` → `404`).

## 0a. Wave 5.3 — Group Payout Eligibility (Phase A + Phase B Check) & BShop Group Payout Send (2026-12-30)
- **Unified Per-Group Eligibility Engine (`GET /api/miniapp/tools/group-eligibility?username=...`):**
  - Checks public Roblox membership across all 9 groups (`groups.roblox.com/v2/users/{uid}/groups/roles`), live partner eligibility via BShop `check_eligibility_batch()` (GP 2–9, zero cookies), and optional direct Roblox eligibility for `AShop Group` (`574707928`) via `economy.roblox.com/v1/groups/{gid}/users-payout-eligibility` when `ASHOP_ROBLOX_COOKIE` is set in VPS `.env`.
  - Secure cookie handling in `receipt_gen.py` (`curl -4 -K -` stdin so `.ROBLOSECURITY` never appears in process argv); debounced 6h alert to `Actions Needed` on `401/403` with graceful fallback. Customer responses never expose `"BShop"` or `"cookie"`.
- **Phase A BShop Group Payout Dispatch + `/checkgroup`:**
  - Extended `submit_order_to_bshop()` (`orders_crm.py`) to support `GROUP` orders `>= 1,000 R$` with pre-flight `check_eligibility_batch()`, quote check, and `delivery_channel="group_payout"`; orders `< 1,000 R$` or ineligible abort cleanly with `0 MMK` spent.
  - Wired `Send via BShop` button on Telegram order cards + `BShop GP` button on `AdminPanelSheet.tsx` for `GROUP >= 1,000 R$`, plus `Group Payout` status inside `/bshop`.
  - Added admin bot command `/checkgroup <username>` (`cmd_checkgroup`) showing per-group verdicts + BShop & cookie diagnostics.
- **Mini App UI (`ReceiveCheckSheet.tsx`, `PreCheckoutCheckModal.tsx`, `CheckoutSetupPage.tsx`):**
  - `ReceiveCheckSheet` auto-runs live check showing overall verdict banner + all 9 groups with status pills (`Eligible` / `Waiting 14d` / `Joined` / `Not Joined`) and direct `Join` links on missing groups.
  - `PreCheckoutCheckModal` `group` stage auto-checks buyers before payment: green `Continue to Pay` if eligible, amber/red blocker with `Join` links + `Switch to $10 Gift Card` if waiting/not joined, graceful manual fallback on unverified/API blip.
- **Verified live (2026-12-30):**
  - **Phase B Eligibility Cookie Verified LIVE on VPS:** `ASHOP_ROBLOX_COOKIE` tested in `/home/ashop/ashopbot/.env` (`chmod 600`) → `users/authenticated` `200`, `users-payout-eligibility` `200` (`Eligible` / `NotInGroup`). Live `GET /api/miniapp/tools/group-eligibility?username=AceyDaCool` → **`9/9` eligible**! *(Note: swap to dedicated payout-role alt cookie & rotate main session soon.)*
  - **Zero-restart Cookie Manager LIVE:** In-App **Admin Panel → Group Requirements → AShop Group Eligibility Cookie** (`POST /api/miniapp/admin/roblox-cookie` — `Verify & Save`, `Test`, `Clear`, never echoed or saved to SQLite backups) + private-DM-only bot command `/setrblxcookie` (auto-deletes message, refuses groups).
  - `tests.test_group_eligibility` + `tests.test_wave5_features` → **12/12 PASS**; `tsc --noEmit` 0 errors; Vite build `2.32s`; Playwright `390x844` visual checks (`ge_receive_check_ok.png`, `ge_receive_check_wait.png`, `ge_receive_check_new.png`).
  - Live `GET /api/miniapp/tools/group-eligibility?username=Roblox` → `overall_status: "not_joined"`, `can_buy_now: false`.
  - **Decision:** Keeping **Eligibility Check ONLY** on `AShop Group` (no automated cookie payout yet, to avoid VPS breach/CAPTCHA/double-spend risks since Plus is the main channel and BShop already handles `GROUP >= 1,000 R$`).

## 0a. Wave 5.2 — 9 Roblox Groups Live + Group Parser/Cache Fixes (2026-12-30)
- **9 Roblox Payout Groups configured in production (`bot_config.roblox_group_ids`):**
  - GP 1 `574707928` (`AShop Group` — owner `AceyDaCool`)
  - GP 2–9 `33181437, 1037533108, 453327573, 1071657057, 823506371, 644359988, 475270257, 374195991` (BShop partner groups)
- **Root causes fixed:**
  - Added `parse_roblox_group_ids()` in `config_db.py` (accepts comma/whitespace/newline IDs AND `roblox.com/share/g|communities|groups/<id>` URLs, ignores stray small numbers like `GP 1`).
  - Wired into `PATCH/POST /api/miniapp/admin/controls` (limit raised `200 → 1000`, clears `_rblx_group_cache` immediately on save) and bot `/setrblxgroups`.
  - Upgraded `GET /api/miniapp/tools/roblox-groups` to batch fetch names (`groups.roblox.com/v2/groups?groupIds=...`) and icons (`thumbnails.roblox.com/v1/groups/icons`) in 1 call each, semaphore-throttle `v1` `memberCount` (`Semaphore(2)` + `0.15s` pause), and cache failures for only `60s` instead of `30m`.
  - Upgraded `AdminPanelSheet.tsx` Group IDs input to a multi-line `<textarea>` with live `X groups active` counter.
- **Verified live:** `ashop-bot` `active`, `/api/health` `ok`, `/api/miniapp/tools/roblox-groups` returns all 9 real names + icons, `https://app.ashopmyanmar.com/` `200 OK`, `tests.test_wave5_features` `6/6 PASS`.
- **Group Payout Research (awaiting approval before coding):**
  - GP 2–9 belong to BShop → **BShop's live `check_eligibility_batch()` already works** with zero Roblox cookies (`group_payout` online, `55 Ks/R$`, min `1,000 R$`).
  - GP 1 (`574707928`) belongs to Acey → real eligibility requires `economy.roblox.com/v1/groups/{gid}/users-payout-eligibility` with `.ROBLOSECURITY` (Open Cloud does NOT support group payouts); auto payout requires `groups.roblox.com/v1/groups/{gid}/payouts` + `X-CSRF-TOKEN` + 2FA `rblx-challenge-*` TOTP flow.

## 0a. Wave 5.1 Polish & Fixes Shipped to Production (2026-12-30)
- **Unified Blox-Fruits-style hero layout on Plus, Group & Gift Card (`ProductConfigSheet.tsx`):**
  - Top-right compact icon tile, `ROBUX` eyebrow, pill badge (`MOST POPULAR` on Plus, `LOWEST RATE` on Group, `DIGITAL PIN` on Gift Card), top header stock pill (`IN STOCK` / `PRE-ORDER` / `OUT OF STOCK`), EN + Burmese explanation texts, and consistent 2-column `STOCK` + `DELIVERY` cards.
  - Added **`Check Plus Guide`** button on Plus (opens upgraded `DeliveryGuidesSheet` embedding the 3 real Roblox guide screenshots for Age 16+ and 500/1,000 vs 5,000/10,000 transfer limits in EN + Burmese).
  - Added **`View Roblox Groups & How to Join`** button on Group (opens updated `GroupRequirementsSheet` explaining the **one-time 15-day wait across ALL listed groups**).
- **Fixed `notify_heard_about()` live `TypeError`:** Added missing `username` argument in `miniapp_api.py` `update_miniapp_profile`.
- **Quick Admin Order Chat shortcut:** Added `Chat` buttons directly on pending checkouts, pending orders, and customer recent orders inside `AdminPanelSheet.tsx` (opens `OrderChatSheet` in admin mode without leaving the Admin Panel).
- **`ashopweb` PR #2 merged & deployed (`52c5e47`):** Merged `f0e31ba` (`Apply site review fixes on latest main (#2)`) cleanly with the `Open in Telegram` hero button; live at `ashopmyanmar.com` (`200 OK`, `404.html` `200 OK`). **Note for VPS root owner:** `deploy/nginx-ashopmyanmar-site.conf` (custom 404 + security headers + clean trailing-slash rules) needs a one-time root nginx apply if not already live.
- **Final synced `origin/main` commits (2026-12-30):** `ashopbot` (see latest `HANDOFF.md` commit), `ashop-miniapp` `28c9591`, `ashopweb` `52c5e47`.

## 0b. Wave 5 Shipped to Production (2026-12-30)
- **3-State Stock Switch (`in_stock` / `preorder` / `out_of_stock`):**
  - Per-method `bot_config` keys: `stock_mode_plus`, `stock_mode_gp`, `stock_mode_gc`, `stock_mode_bf_gp` (syncs legacy `toggle_*` keys automatically for bot parity).
  - Defaults to blocking (`out_of_stock`) when empty; admin can flip `preorder` ON per product in 1 tap. Pre-order checkouts bypass finite stock exhaustion and tag approved orders with `[PRE-ORDER]` in `item_label`/`promo_tag` + Telegram review header.
  - Enforces live BShop Plus stock on `POST /api/miniapp/checkouts` when `bshop_sync_plus_stock = 1` and `stock_mode_plus = in_stock` (verified live BShop Plus stock reading `62,548 R$`; BShop has no Gift Card stock endpoint).
- **All Out-of-Stock UI Bugs Fixed:**
  - Fixed `50-0 R$` range bug, faded `Add to Cart` button, hardcoded `1–5 MIN` eyebrow on OOS products, dimmed/unclickable Home cards, and missing stock badges on Blox Fruits menu (`Accounts` + `Gamepasses & Perms`).
  - OOS cards now show clear red `Out of Stock` badge, remain tappable, and show `Out of Stock — Ask Support` opening live chat (`SUPPORT-{uid}`).
- **Blox Fruits Gamepass / Perm Intro + Limited Bundles + Fixed Pricing Bug:**
  - **CRITICAL MONEY FIX:** `POST /api/miniapp/checkouts` now calls `calc_bf_item_prices()` instead of `robux * bf_gp_rate_mmk` for `BF_GAMEPASS` / `limited` items so bundles bill exact fixed prices (`300,000 Ks` Ultimate, `150,000 Ks` Toxic, `90,000 Ks` Elemental, `6,000 / 17,250 / 51,000 Ks` Chromatic Gacha Boxes).
  - Added Intro Landing Screen (in-game gifting notice, 2-col Stock + Delivery ETA box, expandable `"How in-game gifting works"`, Featured Limited Bundles with banner art + countdown pill) + 3rd `Limited` segment tab in picker.
  - Added toggleable/editable **Delivery ETAs** (`show_delivery_etas`, `eta_plus/group/giftcard` default `5–15 min`, `eta_bf_gp` `15 min–2 h`, `eta_preorder` `1–6 h`) + `bf_limited_enabled` / `bf_limited_ends_at`.
- **"Trouble paying? Contact support" in Payment Areas:**
  - Added inside both `CheckoutModal.tsx` (`CHK-...`) and `WalletSheet.tsx` (`TOP-...`), backed by extended `_load_order_access()` supporting `TOP-` and `SUPPORT` refs with ownership enforcement.
- **Upgraded 8-Section In-App Admin Panel (`AdminPanelSheet.tsx`):**
  1. Approvals & Receipts — now with **in-app Receipt Photo Lightbox** (`GET /api/miniapp/admin/receipts/{id}/image` & `/topups/{id}/image`, admin-only, zero `BOT_TOKEN` leakage).
  2. Order Fulfillment Queue (with `[PRE-ORDER]` tag).
  3. Live Support Chat shortcut (`AdminInboxSheet` + unread badge).
  4. Ops Metrics (`GET /api/miniapp/admin/metrics`: Today + 7-day sales/profit/orders/new users, daily breakdown, top `heard_about` sources).
  5. Catalog, Stock, Pre-Order & ETAs (3-state switches, BShop sync toggle, manual finite stock, ETAs, Limited countdown, sell rates).
  6. Group Requirements (`roblox_group_ids`, `group_wait_note`).
  7. Customer Lookup (`GET /api/miniapp/admin/customers?q=...` searching TG ID, username, name, or `miniapp_saved_roblox`).
  8. Store, KPay & Promos + 1-tap **Send DB Backup Now** (`POST /api/miniapp/admin/backup`).
- **Verification:** `py_compile` clean across all modules; `tests.test_wave5_features` **5/5 PASS** (note: 2 pre-existing stale assertions in `test_staging_upgrade_v4.py` reflect pre-Wave-4 defaults for `toggle_review_cashback` and sync upload); Mini App `npx tsc --noEmit` 0 errors + clean Vite build + `390x844` Playwright visual checks (caught & fixed doubled countdown pill on bundle banners).
- **Pending Note:** All 3 repos (`ashopbot`, `ashop-miniapp`, `ashopweb`) are synced on GitHub `origin/main` and deployed live to production.

## 1. Wave 1 Shipped to Production (2026-12-29)
- **Staging bot stopped & disabled:** `sudo systemctl disable --now ashop-bot-staging` (freed ~115 MiB RAM). Re-enable anytime with `sudo systemctl enable --now ashop-bot-staging`.
- **Group routing separated:** `config_db.py` (`app_orders_group_id`, `backup_group_id`, `get_app_order_chat_id`, `get_backup_chat_id`), `miniapp_api.py` (checkout & topup approval cards → App Orders), `orders_crm.py` (Mini App approved/BF cards → App Orders; manual orders → Orders), `main.py` (backups → Data Backup; stale alerts → Actions Needed).
- **KPay Setup & Swap Center (`/settings` & `/app` → `KPay Setup`):**
  - Cropped & `zxing-cpp`-verified both QR PNGs (clean 640×640, zero blue border/text bleed), stored as Telegram `file_id`s in `bot_config` (zero hardcoded QRs or committed images).
  - Default active: **Sitt Nyein Aung** (`09692921232`, `FRIEND` — adds to partner debt).
  - Secondary swappable: **Mg Wai Yan Phyo** (`09780322010`, `ME` — adds `0` debt / subtracts cost only if using partner stock).
  - New `toggle_kpay_enabled` switch (`store.kpay_enabled` on `/bootstrap`): turning OFF blocks KPay-requiring checkouts & top-ups (`400`) while keeping 100% AShop Wallet checkouts working.
- **Email branding upgraded (`email_service.py`):** Added AShop logo (`https://ashopmyanmar.com/android-chrome-192x192.png`), `"Trusted Roblox Store · MMK"` header tagline, frosted blue OTP box with `user-select: all` tap-to-copy + bilingual hint, pure inline CSS (zero `<script>` for inbox deliverability).
- **New user signup notifications (`config_db.notify_new_user_signup`):** Fires to `noti_group_id` on brand-new Email, Google, Telegram Web, and Telegram Mini App signups.
- **Alt account `8305172218` stats mismatch fixed:** `GET /api/miniapp/bootstrap` now uses live `orders` `COMPLETED` aggregates instead of `max(customers.cached, live_orders)`, so Profile summary always matches Purchase Stats (`1 order / 26,000 Ks`).
- **Tests:** `py_compile` clean on all 14 modules; **76/76** backend tests passed (incl. new `tests/test_wave1_ops.py`).

## 2. Auto Group Payout Eligibility Check — Handoff Context for Other Chat
> Use this section directly when building the automated Roblox Group Payout 15-day eligibility checker in another chat.

### Existing Files & Helpers
- **`config_db.py`:** `bot_config.roblox_group_ids`, `get_roblox_group_ids()` (comma-separated list of Roblox group IDs configured via `/setrblxgroups`).
- **`miniapp_api.py`:**
  - `roblox_http_request(method, url, timeout=...)` — **MUST use this** (wraps `curl -4` IPv4 because VPS IPv6 hits Roblox 403/blocks).
  - `_lookup_roblox_user_live(username)` — resolves public Roblox `user_id`, `username`, `display_name`, `avatar_url`.
  - `GET /api/miniapp/tools/roblox-groups` — returns cached group names, member counts, icons, join links (`_rblx_group_cache`, 30m TTL).
- **`orders_crm.py`:** `/setrblxgroups` command to update configured payout group IDs.
- **Frontend (`C:\ashopmyanmar\ashop-miniapp\src\`):**
  - `components/GroupRequirementsSheet.tsx` — shows configured payout groups & join links.
  - `components/ReceiveCheckSheet.tsx` — eligibility guide sheet.
  - `components/CheckoutSetupPage.tsx` — checkout setup where Group Payout eligibility warning/check hooks in.
  - `lib/api.ts` — typed API helpers.

### Critical Roblox API Constraints (Verified)
- **Public endpoint `GET https://groups.roblox.com/v2/users/{userId}/groups/roles`** confirms whether a user is *currently a member* of each group (and their role), **NOT** when they joined or whether 15 continuous days have passed!
- **True 15-day payout eligibility** requires Roblox's authenticated endpoint:
  - `GET https://economy.roblox.com/v1/groups/{groupId}/users-payout-eligibility?userIds={userId}` (returns `usersGroupPayoutEligibility[str(userId)]` = `"Eligible"` | `"NotEligible"` | `"Restricted"` | `"Pending"` — note: verify exact JSON field path against live response before finalizing!).
  - Requires a server-side `.ROBLOSECURITY` cookie from a Roblox account with payout permission in each group — **store ONLY in `.env` (`ROBLOX_COOKIE` or per-group env), NEVER commit/log/echo, NEVER ask buyers for passwords or cookies!**
  - Alternative zero-cookie fallback: record `first_seen_in_group_at` in SQLite when a user checks membership (only proves eligibility if tracked for 15+ days inside our DB).
- **Guardrails:** Keep bounded TTL cache (e.g., 5–10 min per `(user_id, group_id)`), rate-limit per caller (`miniapp_auth.rate_limiter`), use `roblox_http_request` (`curl -4`), handle expired cookie gracefully (alert `action_group_id` via `notify_ops_error`, fall back to manual confirmation — never crash checkout!).

## 3. Wave 2 Shipped to Production (2026-12-29)
- **VPS Disk Cleanup:** Confirmed no `cloudflared` process running and removed `/home/ashop/cloudflared` + `/home/ashop/ashopbot/cloudflared` (**~78 MB reclaimed**; `5.9G` free).
- **Backup Failure Alerts:** `_run_auto_db_backup` now calls `notify_ops_error(..., "AUTO_BACKUP", ...)` to `action_group_id` (`-5537701992`) if a scheduled backup ever fails.
- **Backend (`ashopbot`, 78/78 tests OK):**
  - Added `customers.custom_avatar_path` & `customers.heard_about` + `notify_heard_about`.
  - Profile Picture endpoints: `POST /api/miniapp/profile/avatar` (2.5 MB limit, Pillow square crop 256×256 WebP), `DELETE|POST /api/miniapp/profile/avatar[/remove]`, `GET /api/miniapp/avatars/{filename}` (strict regex). Avatars returned on `/bootstrap` & `/leaderboard`.
  - Language sync: `PATCH|POST /api/miniapp/profile` persists `lang` into `user_settings`; `/bootstrap` returns `saved_lang`.
  - Bot `/start` mini-onboarding: EN/MM language picker → Open AShop Store + "Where did you hear about AShop?" survey (`Friends`, `Facebook`, `TikTok`, `Telegram`, `YouTube`, `Other` free-text, `Skip`), logged to DB & `noti_group_id`.
- **Mini App (`app.ashopmyanmar.com`, `tsc` 0 errors, Playwright verified):**
  - Fixed Tailwind v4 OLED dark mode selector in `src/index.css` (`@custom-variant dark (&:where([data-theme="dark"], [data-theme="dark"] *));`).
  - **Onboarding v2 (`OnboardingSheet.tsx`):** Added Light/Dark toggle next to EN/မြန်မာ and 4 distinct poses (`mascot-welcome.webp`, NEW Nano Banana 3 `mascot-onboard-2.webp` & `mascot-onboard-3.webp`, `mascot-fast-delivery.webp`). *(Slides 1 & 4 Nano Banana calls hit HTTP 503 twice — swap anytime when capacity returns.)*
  - **Pre-Checkout Flow (`PreCheckoutCheckModal.tsx`):** Plus 16+ check → cropped Age Guide (`roblox-age-checked.webp`) → Under-16 Parent Face Scan → `$10 Gift Card` fallback → Transfer Limits (`roblox-limit-500.webp` / `roblox-limit-5000.webp`) + 30-day other Plus Q2 + split-delivery notice + monthly block with Gift Card switch; plus Group 15-day check.
  - **UI Polish:** Removed tiny wordmark above `Hi Acey`, moved Notifications & Inbox to 2nd below AShop Wallet, added Profile Picture upload + Leaderboard avatars, Cart Clear button + `ConfirmDialog` + sticky Checkout bar + Wallet visible at `0 Ks`, direct Cancel on unpaid `CHK-` cards + bold Cancel button in `CheckoutModal`, `ConfirmDialog` on destructive actions, and KPay-OFF fallback UI.

## 4. Wave 3 Shipped to Production (2026-12-29)
- **Simplified 2-Step Onboarding (`OnboardingSheet.tsx`):** Step 1 shows one waving mascot (`mascot-welcome.webp`) resting seamlessly on the bottom card + EN/MM & Light/Dark toggles + `Continue`; Step 2 removes the mascot and centers key highlights + `Start Shopping` / `Back` buttons right in the middle of the screen.
- **+5% First App Order Robux Bonus (PLUS Transfer ONLY):**
  - Live `bot_config`: `toggle_app_first_bonus='1'`, `app_first_bonus_pct='5'`.
  - Applies to all users' first app `PLUS` order — **including returning Telegram DM customers** (`source='TELEGRAM'`, empty `checkout_id`). Strictly excludes `GROUP`, `GIFTCARD`, `BLOXFRUIT`, and `BF_GAMEPASS`.
  - **Anti-account-switching protection:** `app_first_bonus_claims` table + `is_roblox_eligible_for_app_first_bonus()` blocks claiming twice on the same AShop account OR the same Roblox username/user ID across multiple accounts (verified atomically inside `approve_miniapp_checkout`).
  - **UI:** Dismissible floating top header banner on Home/Shop tabs (`+5% Bonus Robux on your first App Plus order`), live `+X Bonus R$` preview in `ProductConfigSheet` (with already-claimed warning if `@username` used it before), and checkout notice in `CheckoutSetupPage`.
- **Referral 1-Order Unlock Gate + 3% Wallet Credit LIVE:**
  - Live `bot_config` in `/home/ashop/ashopbot/ashop_orders.db`: `referral_reward_mode='percent'`, `referral_reward_pct='3'`, `referral_min_order_mmk='5000'`, `referral_reward_cap_mmk='3000'`, `referral_scope='first_order'`, `referral_payout_target='referrer_only'`, `toggle_referral_reward='1'`.
  - `total_orders >= 1` (`COMPLETED`) required before unlocking/generating a referral code (`403` otherwise) or earning rewards.
  - Self-referral blocking: same `tg_user_id`, same `roblox_username` (orders + saved Roblox), matching **KBZPay sender** (`kpay_ocr.extract_kpay_sender_key()` persisted on `miniapp_receipts.sender_key` & `wallet_topups.sender_key`), `shared_device`, and `shared_ip_24h`. Stacks cleanly with `+5%` first app Plus bonus.
  - Added public bot `/referral` command, `?ref=<CODE>` / `start_param` auto-capture & redeem in `App.tsx`, locked/unlocked UI in `SettingsSheet.tsx` (`Browse Robux` CTA when locked; code + Telegram link + Web link + earnings history when unlocked).
- **Public Website (`ashopmyanmar.com`):**
  - Removed the `How it works` secondary button in the Hero section and replaced it with **Open in Telegram** (`https://t.me/ashopautobot?start=website`). Built & prerendered (23 URLs), Playwright desktop/mobile screenshots verified, deployed to `/home/ashop/ashop-website`.
- **Verification:** `py_compile` clean; **59/59** backend tests passed (incl. new `tests/test_referral_and_first_bonus.py`); verified on a temporary online copy of the live prod SQLite DB (`/tmp/ashop_ref_verify.db`, deleted after): 0-order blocked (`0 Ks`), 1-order referrer earned `384 MMK` **strictly once** on friend's `12,800 MMK` order (`1` ledger row), same `roblox_username` & matching KPay sender blocked.

## 5. Wave 4 Shipped to Production & Pushed to GitHub (2026-12-30)
- **Fast Receipt Upload & Background OCR:** Receipt uploads (checkouts + Wallet top-ups) validate JPEG + check exact duplicate SHA-256 synchronously (`409` immediately) and return `200` right away while full OCR/QR/sender/txn checks run in the background; `submit` returns immediately and dispatches the admin review card once scans complete. `approve_miniapp_checkout` / `approve_wallet_topup` await pending scans before checking warnings or overpayment caps.
- **No More Christmas Icons/Red Pill on App Bonuses:** `orders_crm.py` uses `🎁 First App +5% Bonus` (not `🎄`); `receipt_gen.py` renders pastel sky-blue `FIRST APP +5%` pill matching `ORDER COMPLETED` (not holiday red).
- **Completed Mini App Orders → App Orders Group:** `complete_order_by_ref` (partial + full) and `complete_giftcard_order_by_ref` now send completed banners/logs for `source='MINIAPP'` orders to `app_orders_group_id` (`-5383235255`).
- **Live Stock Sync & Review Cashback `200 Ks`:**
  - `bot_config`: `toggle_review_cashback='1'`, `review_reward_coins='200'`, `bshop_sync_plus_stock='1'`.
  - Plus stock syncs live from BShop (`get_balance()`, 60s TTL cache). Gift Card stock stays admin-managed via `/setstock gc <N>` (or In-App Admin Panel) because BShop's API does not expose Gift Card inventory.
- **In-App Admin Panel (`AdminPanelSheet.tsx`):** Admin-only button on Profile opening Approvals (Checkouts + Top-Ups), Pending/Hold Orders (Done, BShop Send, Gift Card PIN, Hold/Resume), and Controls (Today KPIs, BShop status, Maintenance, KPay On/Off & Swap, Finite Stock + BShop Sync, Promo Toggles, Rates).
- **Mini App UX Polish:**
  - `AuthSheet.tsx`: Telegram placed first (`Recommended`), visible loading state (`Loading Telegram login...`) + 5.5s graceful bot-link fallback, subtle reminder under Google/Email.
  - `PreCheckoutCheckModal.tsx`: Automatically fetches AShop 30-day & 24h Plus history (`checkPlusLimit`) covering Telegram + App orders and factors it into the remaining daily/monthly limit verdict!
  - `OnboardingSheet.tsx` & Bot `/start`: English marked `Recommended` (`EN ★`) with Burmese note; polished Burmese pill padding; optional `"Where did you hear about AShop?"` survey in Step 2 synced once across App & Bot (`customers.heard_about`).
  - `ProfileTab.tsx` & `ReferralSheet.tsx`: Moved **Referral Program** and both **Buy Guides** out of Settings into a dedicated **Rewards & Guides** section right between Account and Tools; added subtle **Connect Telegram** card for unlinked web users.
  - Floating `+5%` top banner now has a crisp **`Buy Now`** pill button.
  - `WalletSheet.tsx`: Added `500,000 Ks` preset for a symmetrical 3×2 grid.
- **Verification & GitHub:** **63/63** backend tests passed; `npx tsc --noEmit` 0 errors; Playwright mobile screenshots verified; all 3 repos pushed to `origin main`.
- **Open Optional Follow-Ups:** Rotate Resend API key & Google Client Secret when convenient.
