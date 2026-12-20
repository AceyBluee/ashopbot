# AShop Myanmar — AI Studio / Gemini Context Pack
> Auto-generated on `2026-12-20 17:17 MMT` by `scripts/build_ai_context.py`. Zero secrets, zero customer data.

## How to Use This File (Copy-Paste Prompt for AI Studio / Gemini)
```text
You are my technical architect & planner for AShop Myanmar (Telegram CRM bot + FastAPI + React Telegram Mini App).
Read the context below carefully. Do NOT ask me for API keys, tokens, or database dumps.
Respect every constraint (staging-first for Mini App, zero-trust money paths, 1 GB VPS RAM limit, light-only UI, EN + Burmese).
When we finish discussing, output a crisp, file-by-file EXECUTION PLAN for my coding agent (Antigravity) specifying exact files, functions, edge cases, and verification tests.
```

---
## 1. Current Live State & Recent Work (HANDOFF.md)
# HANDOFF.md — Live Snapshot (2026-12-20)

## Live Environments
| Component | Production | Staging |
|---|---|---|
| Bot service | `ashop-bot` (`@ashopautobot`, port `8000`) — **ACTIVE, latest code** | `ashop-bot-staging` (`@ashoptestbot`, port `8002`) — **ACTIVE, latest code** |
| API URL | `https://api.ashopmyanmar.com` (`/api/health` ok) | `https://staging-api.ashopmyanmar.com` (`/api/health` ok) |
| Mini App URL | `https://app.ashopmyanmar.com` (**old UI — intentionally untouched**) | `https://staging-app.ashopmyanmar.com` (**NEW UI w/ Blox Fruits Vault — 200 OK**) |
| BShop keys in `.env` | `BSHOP_API_BASE` + `KEY` + `SECRET` (full access) | `BSHOP_API_BASE=https://api.bshopmyanmar.com` + `KEY` only (**read-only safe; no SECRET**) |
| Git state | **Uncommitted locally** in both `ashopbot` and `ashop-miniapp` | — |

### Backups Taken Today (2026-12-20)
- Staging pre-deploy: `/home/ashop/ashopbot-staging/backups/pre_deploy_20261220_071853.db` (217,088 bytes)
- Prod pre-duration-fix: `/home/ashop/ashopbot/backups/pre_duration_fix_20261220_134947.db` (1,220,608 bytes, `integrity=ok`)
- Prod pre-deploy: `/home/ashop/ashopbot/backups/pre_deploy_20261220_073456.db` (1,220,608 bytes)

## Verification Summary (2026-12-20)
- `python -m py_compile` (all 8 backend modules): exit 0
- `main.py` AST undefined-name check: `[]` (fixed missing `_bshop_sending_refs` NameError on `bshop_send_` button by removing duplicate lock so `submit_order_to_bshop()` owns the single lock)
- `python -m unittest tests.test_miniapp_v3 tests.test_bloxfruits_v1 tests.test_security_and_timing`: **22/22 OK** (8 + 6 + 8)
- `python tests/test_kpay_ocr.py`: **13/13 OK**
- `C:\ashopmyanmar\ashop-miniapp`: `npx tsc --noEmit` (0 errors); staging build OK (`index.js` 116.27 kB gzip, `index.css` 9.02 kB gzip)
- Live prod DB check: `partner_balance_v2 = 1`, `partner_balance_mmk = 488259` (matches ledger `#422`), `auto_backup_enabled = 1` (6h, keep 14), `bf_markup_mmk = 0`, `stock_qty_* = -1`, `integrity = ok`, `orders_gt_24h = 0` (8 outlier rows >24h updated to 7.4–8.9m).

## Completed in This Overhaul
1. **Cleanup & Ops:** Deleted `dm_selfhelp.py`, `ai_assistant.py`, `tests/simulate_bot.py`, loose root PNGs, `wrangler.jsonc`, Cloudflare Workers workflow; updated `README.md`, `CLAUDE.md`, `.env.example`, `.gitignore`, `deploy/ashop-api.service`, `deploy.ps1` (defaults `-Env staging`, requires `-ConfirmProd` for prod).
2. **Blox Fruits 1-of-1 Vault (Phases 1–4):** BShop client fixes (nested `{"account": ...}` unwrap, `params=params` fix), DB migrations, normalizer (strips wholesale `price_mmk`/`discount_percent`/`price_range`/credentials), 3-tier warranties (`none` 0%, `basic_24h` +10%, `full_7d` +30%), Path A instant wallet + auto-refund (`CHECKOUT_BF_FAILED_REFUND`), Path B 15-min holds with rollback, owner-only credential vault on `GET /orders/{id}`, `/setbfmarkup`, `ma_bf_refund_wallet:`, **110 synced WebP icons** (`bfAssets.ts` + `BfItemIcon`), `BloxFruitsVaultPage`, `BloxFruitDetailSheet`.
3. **Security Hardening:** Stripped `cost_price` from public payloads; blocked username-reuse order IDOR; `/tools/plus-limit` scoped to caller's orders; KPay OCR dual-amount merge & hardened single-token name match; global OCR semaphore + Pillow pixel cap; `DOWNLOAD_TOKEN_SECRET` precedence with no dev fallback; gated `ashop_dev_initdata` behind `import.meta.env.DEV`; validated `https://` in `openTelegramUrl`; tightened CORS & signed download rate limit; stopped Business DM Ops leaks; `is_admin` checks on callbacks; `BEGIN IMMEDIATE` + guarded status transitions.
4. **Order Tracking, Timing & Backups:** Unified `MMT_TZ` (+06:30) timestamps; timer pauses automatically on partial delivery & `HOLD`, plus manual `/pause` / `/resume` (`.pause`/`.resume`); fixed aware-timestamp `TypeError` in `close_partial_order_with_refund`; null-safe `o_cust` guards; periodic online DB backup (`auto_backup_*`, retention pruning, Telegram notification) + `/autobackup`; stale order alerter job; `/search` command.
5. **Partner Balance, Multi-GC, 2nd KPay Slip, Reviews & Cart:** Removed `/settle` / `.settle` in favor of single running balance `partner_balance_mmk` (`/subdebt` deducts stock buys, order deletion reverses balance); multi-giftcard orders (`2x $10 Roblox Digital Gift Card`, code count check, single `\n\n` codes message, multi-code PIN vault); `.addkpay` / `/addkpay` 2nd receipt attach; Telegram `<blockquote>` reviews; 20-min cart auto-remove timer + soft stock reservation (`stock_qty_*` minus active checkouts).
6. **Mini App Bug Fixes & UX (Staging):** Fixed infinite `/api/miniapp/wallet` fetch loop, double `ref_ref_` referral link, upgraded `AdminInboxSheet` (3 actionable tabs: Checkouts / Top-Ups / Support with confirmation step), maintenance banner & checkout disable, 15s polling with overlap guard, nested `BackButton` stack, `localStorage` language persistence, `toLocaleString()` numbers, `React.lazy` + `Suspense` code splitting.
7. **Hotfix (2026-12-20 16:12 MMT):** Fixed `bshop_send_` inline button `NameError: _bshop_sending_refs` in `main.py` (removed duplicate lock so `submit_order_to_bshop()` owns the single lock) and deployed to both prod & staging.

## Open Decisions / Next Steps
- **Staging BShop sandbox key:** `staging-api.bshopmyanmar.com` returns `401 INVALID_WHOLESALE_API_KEY` with prod key. Staging currently uses prod key **read-only** (no secret) to browse the 164 live accounts. Ask BShop owner for a staging key/secret if testing holds/purchases on staging.
- **No BShop Gift Card Wholesale API:** Confirmed none exists (all candidate endpoints returned 404).
- **Mini App Production Promotion:** Ready whenever Acey tests `staging-app.ashopmyanmar.com` and says promote.
- **Minor polish noticed:** On `/bootstrap`, `bf_available_count` is `0` until `/blox-fruits/facets` cache warms once (UI can hide the `0` count and say `"Browse 1-of-1 accounts"` until loaded).
- **Final `bf_markup_mmk`** decision (currently `0`, adjustable anytime with `/setbfmarkup <mmk>`).
- **Group 15-day eligibility check:** Kept untouched per request.
- **Git commit & push:** Local changes in both `ashopbot` and `ashop-miniapp` are deployed/tested but not yet committed/pushed to GitHub.

---
## 2. Backend Rules & Architecture (AGENTS.md)
# AGENTS.md — AShop Bot + Mini App Backend

## Overview
AShop Myanmar (`@ashopautobot`, ashopmyanmar.com) sells Roblox Robux (Plus transfer, Group payout), $10 Roblox gift cards, and (in progress) Blox Fruits 1‑of‑1 accounts to mostly kids/teens in Myanmar, priced in MMK and paid by **KBZPay (KPay) receipt screenshots** reviewed by admins, or by the prepaid **AShop Wallet**. This repo (`AceyBluee/ashopbot`) is the backend: a Telegram CRM bot (orders, partner debt ledger, receipts, KPay OCR, BShop supplier auto‑send) plus the FastAPI backend for the Telegram Mini App. **Current goal:** finish the Blox Fruits Vault (see `plan.md`, `CHECKPOINT_BLOXFRUITS.md`, `HANDOFF.md`) and ship it to staging.

## Related repos
| Repo | Local path | Purpose |
|---|---|---|
| `AceyBluee/ashopbot` (this) | `c:\Users\HP\OneDrive\Desktop\Ashopbottest` | Bot + FastAPI (`/api/*`, `/api/miniapp/*`) |
| `AceyBluee/ashop-miniapp` | `C:\ashopmyanmar\ashop-miniapp` | React Mini App frontend (has its own `CLAUDE.md` + `docs/`) |
| `AceyBluee/ashopweb` | `C:\ashopmyanmar\ashopmyanmar.github.io` | Public storefront website (Vite) |

## Tech stack
- **Python 3.12** on VPS (local dev machine has 3.14). `python-telegram-bot[job-queue]>=21`, `aiosqlite` (SQLite), `httpx`, `fastapi` + `uvicorn`, `pillow` (all receipts/cards are rendered with Pillow — **no Playwright**, README is stale), `rapidocr-onnxruntime` + `numpy` (KPay OCR), `zxing-cpp` (KPay QR decode), `python-dotenv`, `python-multipart`.
- **External APIs:** Telegram Bot API (incl. Business DMs + WebApp initData HMAC), Roblox public APIs (user lookup, avatars, groups), BShop Wholesale API v1 (`api.bshopmyanmar.com` / `staging-api.bshopmyanmar.com`) for Plus auto‑send + Blox Fruits, optional Gemini API (`ai_assistant.py`).
- **Frontend (other repo):** React 19, TypeScript, Vite 8, Tailwind v4, lucide-react, Node 20+ (CI) / 24 (local).
- **Hosting:** single RackNerd VPS (~1 GB RAM, 1 vCPU), nginx + Let's Encrypt, systemd. Cloudflare is DNS only (Cloudflare proxy/Workers are unreliable in Myanmar without VPN).

## Folder map
```
main.py            Bot entry: handlers, callback router, starts uvicorn(web_api.app) in-process on WEB_API_PORT
orders_crm.py      ~460 KB core: order commands, approvals (approve/reject_miniapp_checkout), stats, export, BShop sync
miniapp_api.py     FastAPI router /api/miniapp/* (bootstrap, checkouts, receipts, orders, wallet, support, tools, leaderboard)
miniapp_auth.py    Telegram initData HMAC auth + in-memory rate_limiter
web_api.py         FastAPI app (public storefront API) + includes miniapp router
config_db.py       Env loading, DB schema/migrations, bot_config, wallet ledger helpers, pricing
bshop_client.py    Typed BShop Wholesale client (Robux + Blox Fruits endpoints, retries, idempotency)
kpay_ocr.py        KPay receipt OCR + QR decode + fraud/duplicate checks
receipt_gen.py     Pillow receipts, vouchers (gift card, Blox Fruits), stats/user cards
dm_selfhelp.py     Business-DM self-help checkout flow
ai_assistant.py    Optional Gemini assistant
deploy.ps1         Windows → VPS deploy (production path by default!)
deploy/            systemd unit for read-only storefront API
assets/            fonts + receipt templates (tracked)
tests/             test_miniapp_v3.py, test_kpay_ocr.py, simulate_bot.py (kpay_samples/ is gitignored: real receipts)
plan.md            Blox Fruits engineering spec (AI-oriented)
CHECKPOINT_BLOXFRUITS.md  Phase-by-phase progress tracker
```
Ignored/local only: `.env`, `*.db`, `scratch/`, `.agent/`, `scripts/collab_bridge.py`, `scripts/owner_dm_bridge.py`, `tests/kpay_samples/`, `*.tsv`.

## Commands
Backend (PowerShell 5.1 — use `;` not `&&`):
```powershell
python -m venv venv; .\venv\Scripts\Activate.ps1; pip install -r requirements.txt
Copy-Item .env.example .env        # fill values; never commit
python main.py                     # bot polling + FastAPI on 127.0.0.1:$WEB_API_PORT
python -m py_compile main.py orders_crm.py miniapp_api.py config_db.py bshop_client.py receipt_gen.py kpay_ocr.py web_api.py dm_selfhelp.py   # "lint"
python -m unittest tests.test_miniapp_v3
python tests/test_kpay_ocr.py      # needs local tests/kpay_samples/ (not in git)
```
Frontend (`C:\ashopmyanmar\ashop-miniapp`):
```powershell
npm install; npm run dev            # http://localhost:5173/?mock=1
npx tsc --noEmit                    # must be 0 errors (npm run lint)
$env:VITE_API_BASE="https://staging-api.ashopmyanmar.com"; npm run build
```

## Environments & deploy
| | Staging | Production |
|---|---|---|
| Bot | `@ashoptestbot`, systemd `ashop-bot-staging` | `@ashopautobot`, systemd `ashop-bot` |
| API | `staging-api.ashopmyanmar.com` → 127.0.0.1:8002 | `api.ashopmyanmar.com` → 127.0.0.1:8000 |
| Backend dir | `/home/ashop/ashopbot-staging` | `/home/ashop/ashopbot` |
| Mini App dir | `/home/ashop/ashop-miniapp-staging` (`staging-app.…`) | `/home/ashop/ashop-miniapp` (`app.…`) |
- SSH alias `ashop-vps` (user `ashop`, key auth). `ashop` has **no general sudo**; only `systemctl * ashop-bot*` and `journalctl *ashop-bot*`. nginx/certbot changes need the VPS owner (root).
- Deploy = pack a single `.tar.gz` → `scp ashop-vps:/tmp/` → `tar -xzf` into the target dir → remote `py_compile` → `sudo systemctl restart <service>` → curl `/api/health`.
- `deploy.ps1` defaults to **production** (`/home/ashop/ashopbot`, `ashop-bot`). For staging pass `-RemoteDir /home/ashop/ashopbot-staging` and restart `ashop-bot-staging` manually.

## Rules & constraints
**Do not break**
- New features go to **staging only** until Acey tests and explicitly says promote. Never touch `/home/ashop/ashopbot` or `/home/ashop/ashop-miniapp` without that.
- The VPS also runs BShop-related services/vhosts (`bshop.duckdns.org`, `staging-app.bshopmyanmar.com`) — never edit or restart them.
- Money paths are zero‑trust: server recomputes every price/fee; wallet debits/credits go through `debit_wallet_mmk` / `credit_wallet_mmk` with idempotent ledger refs inside `BEGIN IMMEDIATE`; status transitions use guarded `UPDATE … WHERE status = …` + `rowcount` checks. Preserve this (prevents double‑spend / double‑refund).
- Customers must never see OCR internals, match/confidence results, wholesale cost (`price_mmk`, `discount_percent`), or other buyers' data. Customer copy: upload → submit → "processing".
- Never print Blox Fruits credentials in PNGs, TSV exports, group messages, or list endpoints; only owner‑only `GET /api/miniapp/orders/{id}`.
- Never ask buyers for Roblox passwords/2FA/tokens.
- Keep RAM low (1 GB VPS shared by bots + BShop): bounded `OrderedDict` TTL caches, `_OCR_SEMAPHORE = 1`, pooled `httpx` client, no new heavy deps.
- KPay red flags are warnings for admins, never automatic hard rejects.

**Conventions**
- Async everywhere (`aiosqlite`, `httpx.AsyncClient`); Telegram text uses `parse_mode="HTML"` with `html.escape`.
- Order methods: `PLUS`, `GROUP`, `GIFTCARD`, (`BLOXFRUIT` in progress). Ref IDs `#ORD-YYYYMMDD-NNNN`; checkouts `CHK-YYYYMMDD-NNNN`; top-ups `TOP-…`. Times in `MMT_TZ` (UTC+6:30).
- Runtime settings live in SQLite `bot_config` (`get_config`/`set_config`), not env, once set via admin commands.
- Order completion notifications go to the **orders group**, not the noti group.

**UI rules (Mini App)**
- Light only: white `#FFFFFF` / `#F4F5F7` surfaces, `#111111` ink, `#0284C7` blue accents. No large black cards (wallet/leaderboard are blue/grey), no gradients/glow "AI slop", no clone of BShop's dark green.
- 5 tabs (Home, Shop, Cart, Orders, Profile), Apple‑style bottom bar. Every string in EN + Burmese; must fit 360–430 px.
- Numbers as `1,000` not `1k`. Disable all inputs while a request is in flight. Robux min 100 per account on multi‑account orders.
- No buzzwords exposing internals ("checking KPay OCR", "compressing…").

## Secrets policy
- Secrets only in `.env` (local/VPS) and GitHub Actions secrets (`CLOUDFLARE_API_TOKEN`). Never commit, log, echo, or paste them into docs/chat logs.
- `BSHOP_WHOLESALE_SECRET` is server‑only and sent only on mutating BShop calls.
- Real KPay receipts, sales exports (`*.tsv`), and DBs are personal data — keep them gitignored.

---
## 3. Mini App Frontend Rules (ashop-miniapp/CLAUDE.md)
# AShop Myanmar — Telegram Mini App (frontend)

Buyer-only (+ lightweight admin support/approval desk) Telegram Mini App for AShop Myanmar: Roblox Robux (Plus Transfer, Group Payout), $10 Roblox Gift Cards (single & multi-code), and the **Blox Fruits 1-of-1 Vault**, priced in MMK, paid via AShop Wallet and/or KBZPay (1–4 receipt screenshots). Owner: Acey (`AceyBluee`).

## Commands

```bash
npm install
npm run dev                 # http://localhost:5173/?mock=1  (full mock API, tree-shaken out of prod)
npx tsc --noEmit            # must be 0 errors
$env:VITE_API_BASE="https://staging-api.ashopmyanmar.com"; npm run build
```

## Hosting (VPS nginx — NOT Cloudflare Workers)
- Production: `https://app.ashopmyanmar.com` (`/home/ashop/ashop-miniapp`), API `https://api.ashopmyanmar.com` (`:8000`)
- Staging: `https://staging-app.ashopmyanmar.com` (`/home/ashop/ashop-miniapp-staging`), API `https://staging-api.ashopmyanmar.com` (`:8002`)
- Deployed via tarball upload to VPS nginx (Cloudflare Workers config and GitHub Actions workflow were retired because Cloudflare proxy/Workers are unreliable in Myanmar without VPN).

## Stack & Layout
React 19 + TypeScript + Vite 8 + Tailwind v4 + `lucide-react`.
- `src/App.tsx` — tab router, full-screen page stack, cart with 20-min auto-remove timer in localStorage, unified Telegram BackButton with nested view support, lazy-loaded secondary sheets
- `src/lib/api.ts` — typed API client (`Authorization: tma <initData>`), `calculateProductMmk`, `compressReceiptImage`, Blox Fruits Vault API helpers, admin inbox action helpers
- `src/lib/bfAssets.ts` + `src/components/BfItemIcon.tsx` — optimized 96×96 WebP Blox Fruits icons
- `src/lib/mockApi.ts` — dev-only mock (`?mock=1`), strictly excluded from production builds
- `src/lib/telegram.ts` (WebApp wrapper, safe HTTPS link opener, dev-only initData fallback) · `src/lib/theme.ts` (light lock) · `src/lib/i18n.ts` (EN + Burmese)
- `src/pages/` — `HomeTab`, `CatalogTab`, `CartTab`, `OrdersTab`, `ProfileTab`, `BloxFruitsVaultPage`
- `src/components/` — `ProductConfigSheet`, `BloxFruitDetailSheet`, `CheckoutSetupPage`, `CheckoutModal`, `OrderDetailSheet`, `OrderChatSheet`, `WalletSheet`, `UserInboxSheet`, `AdminInboxSheet`, `LeaderboardSheet`, `PlusLimitSheet`, `ReceiveCheckSheet`, `GroupRequirementsSheet`, `SettingsSheet`, `EditProfileSheet`, `DeliveryGuidesSheet`, `BottomNav`, `NativeSheet`
- `public/telegram-web-app.js` is self-hosted on purpose (telegram.org is unreliable in Myanmar without VPN).

## Guardrails
1. Light mode only: white `#FFFFFF` / `#F4F5F7` surfaces, `#111111` ink, `#0284C7` blue accents/CTAs. No large black cards, no `dark:` classes, no BShop dark-green clone.
2. Zero-trust pricing: server recomputes every price, stock reservation, and warranty fee on `POST /checkouts`.
3. Never expose OCR internals, wholesale costs (`cost_price`, `price_mmk`, `discount_percent`), or other buyers' data.
4. Blox Fruits credentials are shown ONLY to the owner on completed orders in `OrderDetailSheet` — never in PNG receipts or list endpoints.
5. Never ask buyers for Roblox passwords, 2FA, or tokens (public username only for Robux).
6. Keep `compressReceiptImage`, polling ≥15 s, numbers as `1,000` (never `1k`), EN + Burmese (`my`) fitting 360–430 px.
7. `AdminInboxSheet` is strictly UI chrome; every admin route is gated server-side by `is_admin(uid)`.

---
## 4. Repository File Maps (Code Only)
### Backend (`AceyBluee/ashopbot`)
- `.env.example` (74 lines, 3.2 KB)
- `.gitignore` (60 lines, 1.6 KB)
- `.vscode/settings.json` (3 lines, 0.0 KB)
- `AGENTS.md` (95 lines, 8.0 KB)
- `assets/fonts/font_bold.ttf` (22637 lines, 925.2 KB)
- `assets/fonts/font_regular.ttf` (19141 lines, 937.6 KB)
- `assets/fonts/JetBrainsMono-Bold.ttf` (3079 lines, 267.7 KB)
- `assets/fonts/JetBrainsMono-ExtraBold.ttf` (3061 lines, 269.4 KB)
- `assets/fonts/JetBrainsMono-SemiBold.ttf` (3071 lines, 267.1 KB)
- `assets/fonts/Lato-Bold.ttf` (12524 lines, 641.2 KB)
- `assets/fonts/Lato-Regular.ttf` (13382 lines, 641.2 KB)
- `assets/fonts/Outfit-Black.ttf` (300 lines, 47.2 KB)
- `assets/fonts/Outfit-Bold.ttf` (292 lines, 47.2 KB)
- `assets/fonts/Outfit-ExtraBold.ttf` (317 lines, 47.1 KB)
- `assets/fonts/Outfit-Medium.ttf` (304 lines, 46.7 KB)
- `assets/fonts/Outfit-SemiBold.ttf` (302 lines, 47.3 KB)
- `bshop_client.py` (959 lines, 33.6 KB)
- `CHECKPOINT_BLOXFRUITS.md` (39 lines, 4.2 KB)
- `config_db.py` (2755 lines, 111.5 KB)
- `deploy/ashop-api.service` (33 lines, 1.0 KB)
- `deploy.ps1` (119 lines, 4.4 KB)
- `gemini-code-1794546958576.md` (15 lines, 1.1 KB)
- `HANDOFF.md` (41 lines, 6.1 KB)
- `kpay_ocr.py` (1720 lines, 66.7 KB)
- `main.py` (2667 lines, 116.0 KB)
- `miniapp_api.py` (4902 lines, 211.6 KB)
- `miniapp_auth.py` (142 lines, 5.1 KB)
- `orders_crm.py` (10727 lines, 487.9 KB)
- `plan.md` (337 lines, 36.0 KB)
- `README.md` (39 lines, 3.4 KB)
- `receipt_gen.py` (1998 lines, 74.6 KB)
- `requirements.txt` (11 lines, 0.2 KB)
- `scripts/build_ai_context.py` (185 lines, 7.1 KB)
- `scripts/optimize_bf_icons.py` (192 lines, 6.8 KB)
- `tests/test_bloxfruits_v1.py` (296 lines, 13.9 KB)
- `tests/test_kpay_ocr.py` (267 lines, 12.2 KB)
- `tests/test_miniapp_v3.py` (430 lines, 19.9 KB)
- `tests/test_security_and_timing.py` (206 lines, 9.9 KB)
- `web_api.py` (689 lines, 24.2 KB)

### Frontend (`AceyBluee/ashop-miniapp`)
- `.claude/skills/ashop-ui-review/shoot.mjs` (151 lines, 6.2 KB)
- `.claude/skills/ashop-ui-review/SKILL.md` (59 lines, 4.1 KB)
- `.gitignore` (11 lines, 0.1 KB)
- `CLAUDE.md` (37 lines, 3.3 KB)
- `docs/API_CONTRACT_AND_COLLAB.md` (162 lines, 8.6 KB)
- `docs/MASTER_ONBOARDING_PROMPT.md` (132 lines, 11.0 KB)
- `index.html` (19 lines, 1.0 KB)
- `package-lock.json` (2208 lines, 69.3 KB)
- `package.json` (28 lines, 0.7 KB)
- `public/fonts/dm-sans-latin-ext.woff2` (245 lines, 30.6 KB)
- `public/fonts/dm-sans-latin.woff2` (481 lines, 61.3 KB)
- `public/fonts/jetbrains-mono-latin-ext.woff2` (91 lines, 11.4 KB)
- `public/fonts/jetbrains-mono-latin.woff2` (222 lines, 30.7 KB)
- `public/fonts/OFL-dm-sans.txt` (93 lines, 4.5 KB)
- `public/fonts/OFL-jetbrains-mono.txt` (93 lines, 4.5 KB)
- `public/fonts/OFL-outfit.txt` (93 lines, 4.4 KB)
- `public/fonts/outfit-latin-ext.woff2` (96 lines, 14.5 KB)
- `public/fonts/outfit-latin.woff2` (254 lines, 31.5 KB)
- `public/telegram-web-app.js` (3737 lines, 124.8 KB)
- `src/App.tsx` (834 lines, 26.0 KB)
- `src/components/AdminInboxSheet.tsx` (526 lines, 23.2 KB)
- `src/components/BfItemIcon.tsx` (67 lines, 1.7 KB)
- `src/components/BloxFruitDetailSheet.tsx` (383 lines, 15.9 KB)
- `src/components/BottomNav.tsx` (90 lines, 3.4 KB)
- `src/components/CheckoutModal.tsx` (713 lines, 30.3 KB)
- `src/components/CheckoutSetupPage.tsx` (887 lines, 38.4 KB)
- `src/components/DeliveryGuidesSheet.tsx` (237 lines, 13.3 KB)
- `src/components/EditProfileSheet.tsx` (210 lines, 8.8 KB)
- `src/components/GroupRequirementsSheet.tsx` (151 lines, 6.3 KB)
- `src/components/LeaderboardSheet.tsx` (197 lines, 8.5 KB)
- `src/components/NativeSheet.tsx` (84 lines, 2.8 KB)
- `src/components/OrderChatSheet.tsx` (315 lines, 12.4 KB)
- `src/components/OrderDetailSheet.tsx` (865 lines, 38.7 KB)
- `src/components/PlusLimitSheet.tsx` (295 lines, 12.9 KB)
- `src/components/ProductArtwork.tsx` (82 lines, 2.5 KB)
- `src/components/ProductConfigSheet.tsx` (872 lines, 36.9 KB)
- `src/components/ReceiveCheckSheet.tsx` (278 lines, 11.8 KB)
- `src/components/RobuxHexIcon.tsx` (33 lines, 1.2 KB)
- `src/components/SettingsSheet.tsx` (284 lines, 11.7 KB)
- `src/components/UserInboxSheet.tsx` (190 lines, 7.4 KB)
- `src/components/WalletSheet.tsx` (834 lines, 38.0 KB)
- `src/fonts.css` (185 lines, 8.0 KB)
- `src/index.css` (196 lines, 5.1 KB)
- `src/lib/api.ts` (964 lines, 32.3 KB)
- `src/lib/bfAssets.ts` (126 lines, 7.1 KB)
- `src/lib/i18n.ts` (204 lines, 7.5 KB)
- `src/lib/mockApi.ts` (857 lines, 27.1 KB)
- `src/lib/telegram.ts` (204 lines, 5.8 KB)
- `src/lib/theme.ts` (34 lines, 1.2 KB)
- `src/main.tsx` (11 lines, 0.3 KB)
- `src/pages/BloxFruitsVaultPage.tsx` (314 lines, 13.3 KB)
- `src/pages/CartTab.tsx` (237 lines, 10.8 KB)
- `src/pages/CatalogTab.tsx` (306 lines, 12.2 KB)
- `src/pages/HomeTab.tsx` (617 lines, 27.1 KB)
- `src/pages/OrdersTab.tsx` (535 lines, 22.0 KB)
- `src/pages/ProfileTab.tsx` (297 lines, 12.4 KB)
- `src/vite-env.d.ts` (1 lines, 0.0 KB)
- `tsconfig.json` (16 lines, 0.4 KB)
- `vite.config.ts` (7 lines, 0.2 KB)

---
## 5. SQLite Database Schema (No Real Data)
- **a_coins_ledger**: id (INTEGER), tg_user_id (INTEGER), delta (INTEGER), balance_after (INTEGER), reason (TEXT), ref_id (TEXT), created_at (TEXT)
- **admins**: user_id (INTEGER), label (TEXT), enabled (INTEGER), added_by (INTEGER), added_at (TEXT)
- **bot_config**: key (TEXT), value (TEXT)
- **collab_dm_messages**: id (INTEGER), chat_id (INTEGER), sender_id (INTEGER), sender_name (TEXT), direction (TEXT), text (TEXT), message_id (INTEGER), business_connection_id (TEXT), created_at (TEXT)
- **custom_buttons**: id (INTEGER), name (TEXT), url (TEXT)
- **customers**: tg_user_id (INTEGER), username (TEXT), full_name (TEXT), roblox_usernames (TEXT), total_orders (INTEGER), total_robux (INTEGER), total_spent_mmk (INTEGER), first_order_at (TEXT), last_order_at (TEXT), has_vouched (INTEGER), vouch_count (INTEGER), vouch_stars (INTEGER), vouch_text (TEXT), last_vouched_at (TEXT)
- **debt_ledger**: id (INTEGER), timestamp (TEXT), actor_id (INTEGER), event_type (TEXT), ref_id (TEXT), delta (INTEGER), balance_before (INTEGER), balance_after (INTEGER), note (TEXT)
- **dm_sessions**: tg_user_id (INTEGER), business_connection_id (TEXT), state (TEXT), draft_json (TEXT), last_welcome_at (TEXT), paused_until (TEXT), active_menu_msg_id (INTEGER), updated_at (TEXT)
- **miniapp_catalog**: product_id (TEXT), category_id (TEXT), category_name_en (TEXT), category_name_my (TEXT), title_en (TEXT), title_my (TEXT), method (TEXT), badge_en (TEXT), badge_my (TEXT), in_stock (INTEGER), sort_order (INTEGER), icon_key (TEXT)
- **miniapp_checkouts**: checkout_id (TEXT), tg_user_id (INTEGER), tg_username (TEXT), tg_full_name (TEXT), status (TEXT), quoted_total_mmk (INTEGER), paid_to (TEXT), kpay_name_snapshot (TEXT), kpay_phone_snapshot (TEXT), items_json (TEXT), verification_summary_json (TEXT), ops_message_id (INTEGER), ops_chat_id (INTEGER), reviewed_by (INTEGER), review_note (TEXT), created_at (TEXT), expires_at (TEXT), updated_at (TEXT)
- **miniapp_receipts**: id (INTEGER), checkout_id (TEXT), tg_user_id (INTEGER), image_sha256 (TEXT), tg_file_id (TEXT), qr_raw (TEXT), qr_txn_id (TEXT), qr_amount_mmk (INTEGER), ocr_txn_id (TEXT), ocr_amount_mmk (INTEGER), ocr_raw (TEXT), resolved_txn_id (TEXT), resolved_amount_mmk (INTEGER), verify_status (TEXT), warning_flags (TEXT), is_active (INTEGER), created_at (TEXT)
- **miniapp_saved_roblox**: id (INTEGER), tg_user_id (INTEGER), roblox_username (TEXT), roblox_user_id (INTEGER), avatar_url (TEXT), last_used_at (TEXT)
- **orders**: ref_id (TEXT), customer (TEXT), roblox_user (TEXT), robux_amount (INTEGER), sale_price (INTEGER), cost_price (INTEGER), profit (INTEGER), start_time (TEXT), end_time (TEXT), duration_seconds (INTEGER), status (TEXT), method (TEXT), paid_to (TEXT), settled (INTEGER), receipt_file_id (TEXT), customer_chat_id (INTEGER), customer_bconn_id (TEXT), kpay_txn_id (TEXT), own_stock (INTEGER), delivered_robux (INTEGER), first_done_time (TEXT), source (TEXT), exclude_timer (INTEGER), prev_status (TEXT), prev_delivered_robux (INTEGER), supplier (TEXT), supplier_order_number (TEXT), supplier_status (TEXT), supplier_error (TEXT), idempotency_key (TEXT), supplier_sent_robux (INTEGER), checkout_id (TEXT), giftcard_code (TEXT)
- **reviews**: id (INTEGER), ref_id (TEXT), tg_user_id (INTEGER), username (TEXT), full_name (TEXT), stars (INTEGER), review_text (TEXT), is_public (INTEGER), created_at (TEXT)
- **support_messages**: id (INTEGER), ref_id (TEXT), tg_user_id (INTEGER), sender_role (TEXT), sender_name (TEXT), text (TEXT), tg_msg_id (INTEGER), read_by_admin (INTEGER), read_by_buyer (INTEGER), created_at (TEXT)
- **user_settings**: user_id (INTEGER), lang (TEXT)
- **wallet_ledger**: id (INTEGER), tg_user_id (INTEGER), delta_mmk (INTEGER), balance_after (INTEGER), tx_type (TEXT), ref_id (TEXT), note (TEXT), created_at (TEXT)
- **wallet_topups**: topup_id (TEXT), tg_user_id (INTEGER), tg_username (TEXT), tg_full_name (TEXT), amount_mmk (INTEGER), paid_to (TEXT), kpay_name_snapshot (TEXT), kpay_phone_snapshot (TEXT), status (TEXT), receipt_file_id (TEXT), receipt_sha256 (TEXT), resolved_txn_id (TEXT), qr_raw (TEXT), verification_json (TEXT), ops_message_id (INTEGER), ops_chat_id (INTEGER), reviewed_by (INTEGER), review_note (TEXT), client_request_id (TEXT), is_receipt_active (INTEGER), created_at (TEXT), expires_at (TEXT), updated_at (TEXT)

---
## 6. FastAPI Endpoints
- `GET /api/health` (web_api.py)
- `GET /api/stats` (web_api.py)
- `GET /api/recent-orders` (web_api.py)
- `GET /api/reviews` (web_api.py)
- `GET /api/order/{ref_id}` (web_api.py)
- `GET /api/miniapp/bootstrap` (miniapp_api.py)
- `GET /api/miniapp/roblox/lookup` (miniapp_api.py)
- `POST /api/miniapp/saved-roblox` (miniapp_api.py)
- `POST /api/miniapp/checkouts` (miniapp_api.py)
- `GET /api/miniapp/checkouts/{checkout_id}` (miniapp_api.py)
- `GET /api/miniapp/checkouts/{checkout_id}/kpay-qr` (miniapp_api.py)
- `POST /api/miniapp/checkouts/{checkout_id}/send-qr-dm` (miniapp_api.py)
- `POST /api/miniapp/checkouts/{checkout_id}/receipts` (miniapp_api.py)
- `DELETE /api/miniapp/checkouts/{checkout_id}/receipts/{receipt_id}` (miniapp_api.py)
- `POST /api/miniapp/checkouts/{checkout_id}/receipts/{receipt_id}/remove` (miniapp_api.py)
- `POST /api/miniapp/checkouts/{checkout_id}/submit` (miniapp_api.py)
- `POST /api/miniapp/checkouts/{checkout_id}/cancel` (miniapp_api.py)
- `GET /api/miniapp/orders` (miniapp_api.py)
- `GET /api/miniapp/orders/{order_id}` (miniapp_api.py)
- `GET /api/miniapp/orders/{order_id}/receipt-image` (miniapp_api.py)
- `POST /api/miniapp/orders/{order_id}/review` (miniapp_api.py)
- `GET /api/miniapp/support/my-threads` (miniapp_api.py)
- `GET /api/miniapp/support/{ref_id}` (miniapp_api.py)
- `POST /api/miniapp/support/{ref_id}` (miniapp_api.py)
- `GET /api/miniapp/admin/inbox` (miniapp_api.py)
- `POST /api/miniapp/admin/checkouts/{checkout_id}/action` (miniapp_api.py)
- `POST /api/miniapp/admin/topups/{topup_id}/action` (miniapp_api.py)
- `GET /api/miniapp/download/{token}` (miniapp_api.py)
- `POST /api/miniapp/checkouts/{checkout_id}/qr-download-url` (miniapp_api.py)
- `POST /api/miniapp/orders/{order_id}/receipt-download-url` (miniapp_api.py)
- `POST /api/miniapp/orders/{order_id}/send-receipt-dm` (miniapp_api.py)
- `GET /api/miniapp/wallet` (miniapp_api.py)
- `POST /api/miniapp/wallet/topups` (miniapp_api.py)
- `GET /api/miniapp/wallet/topups/{topup_id}` (miniapp_api.py)
- `GET /api/miniapp/wallet/topups/{topup_id}/kpay-qr` (miniapp_api.py)
- `POST /api/miniapp/wallet/topups/{topup_id}/qr-download-url` (miniapp_api.py)
- `POST /api/miniapp/wallet/topups/{topup_id}/send-qr-dm` (miniapp_api.py)
- `POST /api/miniapp/wallet/topups/{topup_id}/receipt` (miniapp_api.py)
- `POST /api/miniapp/wallet/topups/{topup_id}/submit` (miniapp_api.py)
- `POST /api/miniapp/wallet/topups/{topup_id}/cancel` (miniapp_api.py)
- `PATCH /api/miniapp/profile` (miniapp_api.py)
- `POST /api/miniapp/profile` (miniapp_api.py)
- `DELETE /api/miniapp/profile/saved-roblox/{username}` (miniapp_api.py)
- `POST /api/miniapp/profile/saved-roblox/{username}/remove` (miniapp_api.py)
- `GET /api/miniapp/tools/plus-limit` (miniapp_api.py)
- `GET /api/miniapp/tools/roblox-groups` (miniapp_api.py)
- `GET /api/miniapp/leaderboard` (miniapp_api.py)
- `GET /api/miniapp/blox-fruits/facets` (miniapp_api.py)
- `GET /api/miniapp/blox-fruits/values` (miniapp_api.py)
- `GET /api/miniapp/blox-fruits/accounts` (miniapp_api.py)
- `GET /api/miniapp/blox-fruits/accounts/{account_id}` (miniapp_api.py)

---
## 7. Telegram Bot Commands
- `"start"` → `cmd_start`
- `"ping"` → `cmd_ping`
- `"calc"` → `cmd_calc`
- `"emoji"` → `cmd_emoji`
- `["admin", "help"]` → `cmd_admin`
- `"admins"` → `cmd_admins`
- `"addadmin"` → `cmd_addadmin`
- `"removeadmin"` → `cmd_removeadmin`
- `"scan"` → `cmd_scan`
- `"enhance"` → `cmd_enhance`
- `"bshop"` → `cmd_bshop`
- `"bshopsend"` → `cmd_bshop_send`
- `"bshopcheck"` → `cmd_bshop_check`
- `"bshopcancel"` → `cmd_bshop_cancel`
- `"bshoplimit"` → `cmd_bshop_limit`
- `"togglefwd"` → `cmd_togglefwd`
- `["settings", "rates"]` → `cmd_settings`
- `"backup"` → `cmd_backup`
- `"setplus"` → `cmd_setplus`
- `"setgp"` → `cmd_setgp`
- `"setgc"` → `cmd_setgc`
- `"setrate"` → `cmd_setrate`
- `"setfriend"` → `cmd_setfriend`
- `"setnotigroup"` → `cmd_setnotigroup`
- `"setkpaygp"` → `cmd_setkpaygp`
- `"setsupportgp"` → `cmd_setsupportgp`
- `"setreviewchannel"` → `cmd_setreviewchannel`
- `"setordergroup"` → `cmd_setordergroup`
- `"setplusguide"` → `cmd_setplusguide`
- `"setdonetext"` → `cmd_setdonetext`
- `"setvouchpost"` → `cmd_setvouchpost`
- `"setvouchcount"` → `cmd_setvouchcount`
- `"setkpayphone"` → `cmd_setkpayphone`
- `"setkpayqr"` → `cmd_setkpayqr`
- `"setstock"` → `cmd_setstock`
- `"setbfmarkup"` → `cmd_setbfmarkup`
- `"setminiapp"` → `cmd_setminiapp`
- `"setrblxgroups"` → `cmd_setrblxgroups`
- `"walletadd"` → `cmd_walletadd`
- `"autobackup"` → `cmd_autobackup`
- `["orders", "table"]` → `cmd_orders`
- `"search"` → `cmd_search`
- `"pause"` → `cmd_pause`
- `"resume"` → `cmd_resume`
- `"addkpay"` → `cmd_addkpay`
- `["partner", "debt"]` → `cmd_partner`
- `"setdebt"` → `cmd_setdebt`
- `"adddebt"` → `cmd_adddebt`
- `"subdebt"` → `cmd_subdebt`
- `"debtlog"` → `cmd_debtlog`
- `"ownstock"` → `cmd_ownstock`
- `"buttons"` → `cmd_buttons`
- `"addbtn"` → `cmd_addbtn`
- `"delbtn"` → `cmd_delbtn`
- `"setpostchannel"` → `cmd_setpostchannel`
- `"settestchannel"` → `cmd_settestchannel`
- `"order"` → `cmd_order`
- `"sale"` → `cmd_sale`
- `"gporder"` → `cmd_gporder`
- `"gpsale"` → `cmd_gpsale`
- `"gcorder"` → `cmd_gcorder`
- `"gcsale"` → `cmd_gcsale`
- `"giftcard"` → `cmd_giftcard`
- `"giftlog"` → `cmd_giftlog`
- `"giftdone"` → `cmd_giftdone`
- `"notime"` → `cmd_notime`
- `"ttorder"` → `cmd_ttorder`
- `"ttsale"` → `cmd_ttsale`
- `"ttgporder"` → `cmd_ttgporder`
- `"ttgpsale"` → `cmd_ttgpsale`
- `["batchsale", "bsale"]` → `cmd_batchsale`
- `"preorder"` → `cmd_preorder`
- `["receipt", "sendreceipt"]` → `cmd_receipt`
- `"done"` → `cmd_done`
- `["doneall", "completeall"]` → `cmd_doneall`
- `"refund"` → `cmd_refund`
- `["edit", "editorder"]` → `cmd_edit_order`
- `"hold"` → `cmd_hold`
- `["user", "roblox", "lookup"]` → `cmd_user_lookup`
- `["cust", "customer", "profile"]` → `cmd_customer_lookup`
- `"undo"` → `cmd_undo`
- `"check"` → `cmd_check`
- `["checkouts", "reviews"]` → `cmd_checkouts`
- `"delete"` → `cmd_delete`
- `"pending"` → `cmd_pending`
- `["holds", "onhold"]` → `cmd_holds`
- `"preorders"` → `cmd_preorders`
- `"stats"` → `cmd_stats`
- `"today"` → `cmd_today`
- `["monthly", "summary"]` → `cmd_monthly`
- `"export"` → `cmd_export`
- `"post"` → `handle_admin_post_message`

**Dot commands (Business DM / Ops):** `.adddebt`, `.addkpay`, `.ai`, `.backup`, `.bshop`, `.bshopsend`, `.check`, `.completeall`, `.cust`, `.customer`, `.debt`, `.debtlog`, `.delete`, `.done`, `.doneall`, `.edit`, `.enhance`, `.export`, `.gc`, `.gcs`, `.giftcard`, `.giftdone`, `.gp`, `.gs`, `.guide`, `.hold`, `.holds`, `.kpay`, `.lookup`, `.menu`, `.monthly`, `.notime`, `.nt`, `.onhold`, `.onholds`, `.orders`, `.ownstock`, `.partner`, `.pause`, `.pending`, `.ping`, `.plus`, `.price`, `.profile`, `.ps`, `.rates`, `.rec`, `.receipt`, `.refund`, `.resume`, `.roblox`, `.scan`, `.setdebt`, `.setgc`, `.setgp`, `.setplus`, `.setrate`, `.settings`, `.stats`, `.subdebt`, `.table`, `.today`, `.undo`, `.user`

---
## 8. Blox Fruits Status (CHECKPOINT_BLOXFRUITS.md)
# Blox Fruits 1-of-1 Vault Implementation — Live Progress Checkpoint

> Updated `2026-12-20`. Full design spec in [plan.md](file:///c:/Users/HP/OneDrive/Desktop/Ashopbottest/plan.md).

## Current Status: PHASES 1–4 COMPLETE & DEPLOYED TO STAGING

### Completed & Verified
- **Phase 0 (Live BShop Schema Verified):**
  - Inspected `GET /api/wholesale/blox-fruits/facets`, `GET /api/wholesale/blox-fruits/accounts?page=1&page_size=1`, and `GET /api/wholesale/blox-fruits/accounts/329`.
  - Found & fixed real schema wrappers: `bshop_bf_get_account` now unwraps `{"account": {...}}`; `get_bf_facets` strips wholesale `price_range`; `list_bf_accounts` passes `params=params`; `normalize_bf_account` strips `price_mmk`, `discount_percent`, `cost_price`, `wholesale_price_mmk`, `credentials` and maps nested `inventory`, `reservation`, and `valuation`.
  - Confirmed **no BShop Gift Card wholesale API exists** (all candidate endpoints returned 404).
- **Phase 1 (Backend Core):**
  - `bshop_client.py` (12 `bshop_bf_*` functions, idempotency enforcement, `max_retries=0` on non-idempotent POSTs, nested unwrap on facets & account detail).
  - `config_db.py` (`orders.bf_*`/`warranty_*`, `miniapp_checkouts.bf_hold_*`, `bf_markup_mmk`, wallet idempotency, hold release in `expire_stale_miniapp_checkouts`).
  - `receipt_gen.py` (vouch-safe BF voucher rendering, multi-code gift card voucher rendering, zero credentials printed).
- **Phase 2 (APIs & CRM):**
  - `miniapp_api.py` (TTL caches, `normalize_bf_account`, 3-tier warranties `none` 0% / `basic_24h` +10% / `full_7d` +30%, `/blox-fruits/{facets,values,accounts,accounts/{id}}`, Path A wallet instant buy & auto-refund, Path B 15-min holds with atomic rollback & max 2 accounts, owner-only `bf_credentials` on `GET /orders/{id}` only).
  - `orders_crm.py` & `main.py` (`BLOXFRUIT` approval/rejection/hold release, `ma_bf_refund_wallet:`, `/setbfmarkup`, stats/table/search support, null-safe `o_cust` guards).
- **Phase 3 (Icon Pack):**
  - `scripts/optimize_bf_icons.py --from-vps` synced **110 unique WebP icons** into `C:\ashopmyanmar\ashop-miniapp\public\assets\bloxfruits\` and generated `src/lib/bfAssets.ts`.
  - Created `src/components/BfItemIcon.tsx` (lazy WebP + remote HTTPS fallback + neutral initials).
- **Phase 4 (Mini App Frontend + Staging Deploy):**
  - Built `src/pages/BloxFruitsVaultPage.tsx` and `src/components/BloxFruitDetailSheet.tsx` (light mode `#FFFFFF`/`#F4F5F7`/`#111111`/`#0284C7`, EN + Burmese, `toLocaleString()`, `page`/`page_size` pagination, 3-tier warranty default `basic_24h`).
  - Wired into `App.tsx` (with `React.lazy` + `Suspense`), `HomeTab.tsx`, `CatalogTab.tsx`, `CartTab.tsx`, `CheckoutSetupPage.tsx`, `CheckoutModal.tsx`, `OrderDetailSheet.tsx`, `OrdersTab.tsx`, `ProductArtwork.tsx`.
  - Frontend verification: `npx tsc --noEmit` (0 errors), `VITE_API_BASE=https://staging-api.ashopmyanmar.com npm run build` (1.72s, `index.js` 116.27 kB gzip, `index.css` 9.02 kB gzip).
  - Deployed to **staging only**:
    - Backend: `.\deploy.ps1 -Env staging` → pre-deploy backup `/home/ashop/ashopbot-staging/backups/pre_deploy_20261220_071853.db` (`217,088` bytes), `ashop-bot-staging` active, `https://staging-api.ashopmyanmar.com/api/health` → `{"status":"ok","db":"connected"}`, `/api/miniapp/blox-fruits/facets` → `401` unauthenticated.
    - Frontend: deployed to `/home/ashop/ashop-miniapp-staging`, `https://staging-app.ashopmyanmar.com/` → `HTTP/1.1 200 OK` (`1,110` bytes).
- **Tests (All Green):**
  - `python -m py_compile` on all 8 backend modules: exit 0
  - `tests.test_miniapp_v3`: 8/8 OK
  - `tests.test_bloxfruits_v1`: 6/6 OK
  - `tests.test_security_and_timing`: 8/8 OK
  - `tests/test_kpay_ocr.py`: 13/13 OK

### Open Items Before Production Promotion
- **BShop Staging API Key (`401`):** `staging-api.bshopmyanmar.com` returned `401 INVALID_WHOLESALE_API_KEY` when called with the production key. Staging `.env` needs a valid BShop staging key from the BShop owner before live Blox Fruits browsing/sandbox holds can be tested on staging.
- **Final `bf_markup_mmk`** decision (currently `0`, configurable anytime via `/setbfmarkup <mmk>`).
- **User testing on staging** → explicit approval before promoting backend or frontend to production.
