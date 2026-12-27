# HANDOFF.md — Live Snapshot (2026-12-27)

## Live Environments
| Component | Production (**v4 + v5 LIVE**) | Staging |
|---|---|---|
| Bot service | `ashop-bot` (`@ashopautobot`, `:8000`) — **ACTIVE** | `ashop-bot-staging` (`@ashoptestbot`, `:8002`) — **ACTIVE** |
| Path / DB | `/home/ashop/ashopbot` · `ashop_orders.db` | `/home/ashop/ashopbot-staging` · `staging_orders.db` |
| API / App | `api.ashopmyanmar.com` · `app.ashopmyanmar.com` (**v4 + v5 live**) | `staging-api.ashopmyanmar.com` · `staging-app.ashopmyanmar.com` |
| Website | `ashopmyanmar.com` (`/home/ashop/ashop-website`) — **NEW Web App + Blox Fruits + KPay-only SEO live** | — |
| Pre-deploy backup | `/home/ashop/ashopbot/backups/pre_legacy_lock_20261227_171702.db` (`2.2 MB`) | — |
| Git state | `ashopbot` (`10a950c+`), `ashop-miniapp` (`75b41bb`), `ashopweb` (`0a1b506`) on `origin/main` | `origin/staging-v5` / `origin/staging-web-preview` also preserved |

## 1. What Shipped to Production (2026-12-27)
- **Backend (`ashopbot`, `:8000`):** Full v4 + v5 release deployed (partner debt audit, receipt staging, chunked receipt uploads, OLED Dark Mode backend, Creator Codes, Notification Inbox, 6-char Referral Codes + anti-abuse, Standalone Browser Auth via Email/Google/Telegram, Blox Fruits 1-of-1 Vault + immediate cache invalidation, Perm Fruits & Gamepasses, limited items / Chromatic Gacha Box).
  - Production `.env` wired: `MINIAPP_URL`, `RESEND_API_KEY`, `EMAIL_FROM` (`noreply@mail.ashopmyanmar.com`, verified), `GOOGLE_CLIENT_ID`, `BSHOP_DRY_RUN_PURCHASES=0` (real BShop wholesale active).
  - `bot_config.miniapp_url` set to `https://app.ashopmyanmar.com`.
  - **Latest fixes (`10a950c` + earlier):**
    - Legacy/archived order lock (`_evaluate_order_permissions` + `bot_config.miniapp_legacy_cutoff_iso = 2026-12-27T17:17:02.519376+06:30`): blocks `403` reviews, buyer order chat, and DM receipt sends on `#SAL-`/`#PRE-`, pre-cutoff completed/stale orders, and post-launch orders past 7d (review) / 14d (chat/DM), while keeping recent ≤14d active `PARTIAL` support chat open.
    - Reassigned Acey's 2 misattributed `#SAL-` orders (`#SAL-20261031-2646`, `#SAL-20261106-1379`) to `'Walk-in (Untracked)'` (`ACEY_MATCHING_ORDERS=0`).
    - Fixed live `bf_available_count` on `/bootstrap`, `curl -4` Roblox avatars (`web_api.py`) + Roblox Group icons/names (`miniapp_api.py`), and bot menu callbacks (`reply_text` instead of editing).
- **Mini App (`app.ashopmyanmar.com`, `75b41bb`):** Built with `VITE_API_BASE=https://api.ashopmyanmar.com` (`0` staging URLs) and deployed to `/home/ashop/ashop-miniapp`.
  - Includes PC fixed `BottomNav`, clean BF checkout copy, collapsible tap-to-generate Referral UI (hidden when disabled), Group 1–4 badges, 3-slide Mascot Onboarding (`OnboardingSheet.tsx`), and archived-order UI gating (hides Rate/Review form, Send to DM, and Message Us on archived orders).
- **Website (`ashopmyanmar.com`, `0a1b506`):** Rebuilt against live production API (`1,235+` orders), KPay + AShop Wallet copy only (zero WavePay/MMQR), Apple-clean Mini App styling, Blox Fruits Vault & Gamepass WebP showcase cards, Gift Card artwork, legal Gift Card + Blox Fruits SEO/copy, `WebApplication` + Blox Fruits JSON-LD schema, and refreshed `llms.txt`. Deployed to `/home/ashop/ashop-website`.
- **Pre-flight checks passed:** **59/59** backend unit tests OK, Mini App `npx tsc --noEmit` (`0` errors), Website `npm run lint` + full 23-route prerender OK, live health `200` on prod API, staging API, and Mini App.

## 2. Production Wiring Checklist (Follow-Ups for Acey)
1. **Telegram `@BotFather` on `@ashopautobot`:** run `/setdomain` → `app.ashopmyanmar.com` (for web Telegram Login Widget) and confirm Menu Button / Web App URL points to `https://app.ashopmyanmar.com`.
2. **Check Live Prices & Toggles in `@ashopautobot`:**
   - `bf_markup_mmk` = `0` (already sells at BShop retail with 15% wholesale margin).
   - `bf_gp_rate_mmk` = `35` Ks/R$ — confirm or adjust via `/setbfgprate <ks>`.
   - `toggle_review_cashback` and `toggle_referral_reward` default to **OFF** — enable with `/setreviewcashback` / `/setreferralreward` when ready; add creator codes with `/addcreator`.
3. **Rotate secrets pasted in chat (recommended soon):** regenerate Resend API key and Google Client Secret, update `RESEND_API_KEY` in `/home/ashop/ashopbot/.env` (and staging), and restart `ashop-bot`.
4. **Optional VPS owner nginx check:** confirm `X-Real-IP` / `X-Forwarded-For` reach `:8000` (and `:8002`) so per-IP anti-abuse limits see real buyer IPs.
5. **Quick live smoke test:** test Google Sign-In, Email signup (Resend OTP), Telegram Login, Robux checkout, and Blox Fruits Vault on `https://app.ashopmyanmar.com` + browse `https://ashopmyanmar.com/en` and `/mm`.
