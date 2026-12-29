# HANDOFF.md — Live Snapshot (2026-12-29)

## Live Environments
| Component | Production (**v4 + v5 + Wave 1 Ops LIVE**) | Staging |
|---|---|---|
| Bot service | `ashop-bot` (`@ashopautobot`, `:8000`) — **ACTIVE** | `ashop-bot-staging` (`@ashoptestbot`, `:8002`) — **STOPPED & DISABLED** (by request to save RAM) |
| Path / DB | `/home/ashop/ashopbot` · `ashop_orders.db` | `/home/ashop/ashopbot-staging` · `staging_orders.db` |
| API / App | `api.ashopmyanmar.com` · `app.ashopmyanmar.com` | `staging-api.ashopmyanmar.com` · `staging-app.ashopmyanmar.com` (backend paused) |
| Website | `ashopmyanmar.com` (`/home/ashop/ashop-website`) | — |
| Pre-deploy backup | `/home/ashop/ashopbot/backups/pre_deploy_20261229_083910.db` (`2.3 MB`) | — |
| VPS headroom (after stopping staging) | RAM: `684 Mi / 961 Mi` used (`276 Mi` avail) · Swap: `1.0 Gi / 1.0 Gi` · Disk: `16G / 23G` (`5.8G` free, `74%`) | Prod bot RSS `49.0 MB` (swap `423 MB`) |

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

## 3. Pending Wave 2 (Planned — Awaiting Acey's Go-Ahead)
- Redo Onboarding (add Light/Dark toggle + 4 new Google Flow mascot poses).
- Interactive Plus 16+ & Transfer Limits pre-checkout flow (using Acey's 6 reference screenshots) + Group 15-day confirmation step.
- Mini App UI polish: remove tiny wordmark above `Hi Acey`, move Inbox below Wallet, Profile Picture upload + Leaderboard avatars, Cart Clear button + confirmation dialog + sticky checkout bar + Wallet visible at 0 Ks, direct Cancel on unpaid `CHK-` cards + bold Cancel button, confirmation dialogs on destructive actions, KPay-OFF fallback UI in Mini App.
- Bot `/start` EN/MM mini-onboarding + "Where did you hear about AShop?" survey + app↔bot language sync.
- Optional security follow-up: rotate Resend API key & Google Client Secret pasted in earlier chat; confirm nginx passes `X-Real-IP` / `X-Forwarded-For` to `:8000`.
