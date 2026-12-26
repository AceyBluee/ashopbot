# HANDOFF.md — Live Snapshot (2026-12-26)

## Live Environments
| Component | Production | Staging |
|---|---|---|
| Bot service | `ashop-bot` (`@ashopautobot`, `:8000`) — **ACTIVE** | `ashop-bot-staging` (`@ashoptestbot`, `:8002`) — **ACTIVE** |
| Path / DB | `/home/ashop/ashopbot` · `ashop_orders.db` | `/home/ashop/ashopbot-staging` · `staging_orders.db` |
| API / App | `api.ashopmyanmar.com` · `app.ashopmyanmar.com` (**old UI; untouched**) | `staging-api.ashopmyanmar.com` · `staging-app.ashopmyanmar.com` (**v4 + v5 live**) |
| Health check | `ashop-bot` active | `HEALTH=200`, `/api/auth/config` 200, guest `/bootstrap` 200, `staging-app` 200 |
| Website | `C:\ashopmyanmar\ashopmyanmar.github.io` — **rebuilt locally only** (`Open App` → `app.ashopmyanmar.com`, not pushed/deployed) | — |
| Git state | **Uncommitted local changes** in `ashopbot`, `ashop-miniapp`, and `ashopmyanmar.github.io` | — |

## 1. What We Finished & Verified
- **Partner Debt Audit & Isolation (Prod + Staging):** Pre-audit DB backups (`/home/ashop/backups/pre_audit_20261222/` + local), `[ENV=PRODUCTION|STAGING]` startup guard, `idx_orders_kpay_txn_unique`, KPay double-count display fix, `/giftlog` FRIEND default, partial-refund profit invariant. Sitt Nyein Aung debt reconciled (`898,827 Ks` / `898,859 Ks`).
- **Mini App P0 + P1 Upgrade (Staging only):**
  - Local receipt staging (`receipt_staging/`): KPay group only receives slips/QRs **after** admin approval; multi-receipt QRs forwarded. Reupload clears old slip and blocks duplicate SHA-256 (`409`).
  - GROUP payout debt tracking aligned; Fulfillment Cards sent for all orders (incl. Wallet + Gift Card `Enter PIN(s)`).
  - Pending checkout cap (`2`), real stock deduction/restock (`/stock`), chunked receipt upload (bypasses nginx 9KB buffer issue).
  - OLED Dark Mode toggle, stale Roblox avatar fix, WebView PIN copy fix, `AShop [ ADMIN ]` chat + buyer anti-spam, max 3 review tags + 1× review cashback (`/setreviewcashback`), Creator Codes (`/creators`, `/addcreator`, `/delcreator`, `/creatorstats`), Unified Notification Inbox, 6-char Referral Code + Redeem box, `/walletadd`, `/setbal`, `/app`, `/approvals`, `/ttgroup`, purchase stats (`MyStatsSheet`).
  - Dedicated staging groups configured (`5511873274` KPay, `5479706690` Noti, `5328388706` Support, `5312919760` Action).
- **Standalone Browser Auth & Anti-Abuse (Staging only):**
  - Email + Password (`scrypt`), Continue with Google, Telegram Login Widget, Link Telegram, Change/Reset Password, Logout / Logout All.
  - `email_service.py` (Resend API) strictly for **Verification** + **Password Reset** only (`[EMAIL DRY-RUN]` fallback active).
  - Disjoint web UIDs (`>= 900,000,000,000`): existing Telegram users keep IDs/wallets/orders; web-only buyers safely skip bot DMs and get in-app notifications.
  - Guest browsing on catalog, Blox Fruits, groups, and Roblox lookup; `DesktopMobileGate.tsx` (QR screen + **Continue on PC** `430px` phone frame).
  - Percentage referral rewards (OFF by default, `/setreferralreward`) with 3 anti-abuse blocks (shared device/fingerprint, shared Roblox username, shared IP within 24h) + Gmail dot/`+tag` canonicalization, disposable domain block, IP (`3/24h`) and device (`2/7d`) signup caps.
- **Website Rebuild (Local only):** `content.ts`, `App.tsx`, `HomePage.tsx`, `RobuxMethodModal.tsx`, `PolicyModal.tsx`, and `GuideDetailPage.tsx` updated to **Open App** (`https://app.ashopmyanmar.com`); vouches/community/support Telegram links kept.

### Checks Passed (0 Failures)
- Backend `python -m py_compile` across all modules: exit `0`.
- Backend unittests (`test_miniapp_v3`, `test_bloxfruits_v1`, `test_security_and_timing`, `test_bf_gamepasses`, `test_kpay_debt_audit`, `test_staging_upgrade_v4`, `test_web_auth_v5`): **57/57 passed**.
- Mini App (`C:\ashopmyanmar\ashop-miniapp`): `npx tsc --noEmit` (`0` errors) + staging Vite build OK.
- Website (`C:\ashopmyanmar\ashopmyanmar.github.io`): `npm run lint` + `npm run build` (client + SSR + 23 prerendered routes) OK locally.
- Live staging smoke test: `ashop-bot-staging` & `ashop-bot` active, `HEALTH=200`, `AUTH_CFG` 200, unauth `/bootstrap` 200 (`authenticated: false`), `staging-app` 200, clean `journalctl` with zero tracebacks.

## 2. Still Broken, Half-Done, or Waiting on Testing
- **External provider keys not added on staging yet (safe fallbacks active):**
  1. **Resend + Cloudflare DNS** (`RESEND_API_KEY`, `EMAIL_FROM`) — OTP/reset links currently print in `[EMAIL DRY-RUN]` logs instead of emailing.
  2. **Google OAuth Client ID** (`GOOGLE_CLIENT_ID`) — Google button stays hidden until set.
  3. **BotFather `/setdomain`** — set `staging-app.ashopmyanmar.com` on `@ashoptestbot` for Telegram Login Widget.
  4. **VPS owner nginx check** — confirm `X-Real-IP` / `X-Forwarded-For` headers reach `:8002` / `:8000` (and fix `/var/lib/nginx` / `client_body_buffer_size` when convenient; chunked upload already works around receipt uploads).
- **Waiting for Acey's staging test** at `https://staging-app.ashopmyanmar.com` (browser auth, desktop QR gate + Continue on PC, KPay/Wallet checkouts, BF Vault + Gamepasses/Perm Fruits, Creator Codes, Inbox, Referrals).
- **Deferred (by design):** First-time Mascot Onboarding (waiting for mascot pose library), 15-day Group eligibility auto-check (kept as-is), BShop staging sandbox key (staging uses read-only key; `BSHOP_DRY_RUN_PURCHASES=1` available for safe dry-runs).

## 3. Important Decisions & Things to Know (Plain English)
- **Production is untouched** for all new Mini App/web-auth features, and website edits are local-only until launch.
- **Both cashback toggles stay OFF by default** (`toggle_review_cashback = 0`, `toggle_referral_reward = 0`) so no wallet money is given out until you explicitly turn them on.
- **Only 2 emails ever get sent** (Verify Email & Reset Password) — receipts, Gift Card PINs, Blox Fruits passwords, and order updates stay strictly in-app and in Telegram.
- **Telegram users keep everything:** signing in on the web with Telegram uses their existing ID, wallet balance, and orders. Web-only users get a safe `900000xxxxxx` ID and can link Telegram anytime in Settings.
- **Backup your code:** local changes across all 3 repos (`ashopbot`, `ashop-miniapp`, `ashopmyanmar.github.io`) are not committed/pushed to GitHub yet.

## 4. What We Should Do Next
1. Add **Resend + Cloudflare DNS**, **Google `GOOGLE_CLIENT_ID`**, and **BotFather `/setdomain`** on staging (and confirm nginx IP forwarding headers).
2. Test the full browser + Telegram Mini App flows end-to-end on `https://staging-app.ashopmyanmar.com`.
3. Pick launch numbers: `bf_markup_mmk`, `/setbfgprate`, whether/when to turn on `/setreferralreward` or `/setreviewcashback`, and any `/addcreator` codes.
4. Optional: add Mascot Onboarding poses before launch.
5. Commit & push all repos, promote backend + Mini App (`VITE_API_BASE=https://api.ashopmyanmar.com`) to **production**, add prod keys + BotFather domain on `@ashopautobot`, then push/deploy `ashopmyanmar.github.io`.
