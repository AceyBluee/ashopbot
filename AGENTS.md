# AGENTS.md — AShop Bot + Mini App Backend

## Overview
AShop Myanmar (`@ashopautobot`, ashopmyanmar.com) sells Roblox Robux (Plus transfer, Group payout), $10 Roblox gift cards, Blox Fruits 1-of-1 accounts (Vault), and Blox Fruits Perm Fruits & Gamepasses to mostly kids/teens in Myanmar, priced in MMK and paid by **KBZPay (KPay) receipt screenshots** reviewed by admins, or by the prepaid **AShop Wallet**. This repo (`AceyBluee/ashopbot`) is the backend: a Telegram CRM bot (orders, partner debt ledger, receipts, KPay OCR, BShop supplier auto-send) plus the FastAPI backend for the Web App / Telegram Mini App (`app.ashopmyanmar.com`). **Current live state (2026-12-29):** v4 + v5 + Wave 1 Ops are LIVE on production; staging bot (`ashop-bot-staging`) is temporarily stopped & disabled to save RAM. Always treat `HANDOFF.md` as the latest live source of truth.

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
orders_crm.py      ~600 KB core: order commands, approvals, KPay Setup Center, stats, export, BShop sync
miniapp_api.py     FastAPI router /api/miniapp/* (bootstrap, checkouts, receipts, orders, wallet, support, tools, leaderboard, BF)
miniapp_auth.py    Telegram initData HMAC + browser session cookie auth + in-memory rate_limiter
web_api.py         FastAPI app (public storefront API) + includes miniapp & web_auth routers
web_auth.py        Browser auth (/api/auth/*): Email+Password (scrypt), Google OAuth, Telegram Login Widget
email_service.py   Resend REST API transactional email (verification + password reset OTP)
bf_delivery.py     Blox Fruits credential DM delivery helpers
bf_gamepasses.py   Blox Fruits Perm Fruits & Gamepasses catalog and pricing
bf_vault_filters.py Blox Fruits Vault search/filter/sort helpers
config_db.py       Env loading, DB schema/migrations, bot_config, group routing, wallet ledger helpers, pricing
bshop_client.py    Typed BShop Wholesale client (Robux + Blox Fruits endpoints, retries, idempotency)
kpay_ocr.py        KPay receipt OCR + QR decode + fraud/duplicate checks
receipt_gen.py     Pillow receipts, vouchers (gift card, Blox Fruits), stats/user cards
deploy.ps1         Windows → VPS deploy (-Env staging default; -Env prod -ConfirmProd for prod)
deploy/            systemd unit template
assets/            fonts + receipt templates (tracked)
tests/             test_miniapp_v3.py, test_bloxfruits_v1.py, test_bf_gamepasses.py, test_kpay_debt_audit.py, test_security_and_timing.py, test_web_auth_v5.py, test_wave1_ops.py, test_kpay_ocr.py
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

- **UI rules (Mini App)**
- Supports **Light + OLED Dark Mode** (default clean neutral light: `#FFFFFF` / `#F4F5F7` surfaces, `#111111` ink, `#0284C7` blue accents; OLED dark mode supported via theme toggle). No gradients/glow "AI slop", no clone of BShop's dark green.
- 5 tabs (Home, Shop, Cart, Orders, Profile), Apple-style bottom bar. Every string in EN + Burmese; must fit 360–430 px.
- Numbers as `1,000` not `1k`. Disable all inputs while a request is in flight. Robux min 100 per account on multi-account orders.
- No buzzwords exposing internals ("checking KPay OCR", "compressing…").

## Secrets policy
- Secrets only in `.env` (local/VPS) and GitHub Actions secrets (`CLOUDFLARE_API_TOKEN`). Never commit, log, echo, or paste them into docs/chat logs.
- `BSHOP_WHOLESALE_SECRET` is server‑only and sent only on mutating BShop calls.
- Real KPay receipts, sales exports (`*.tsv`), and DBs are personal data — keep them gitignored.

## Working style (owner is not a coder/designer)
- **Self-verify before finishing:** Always run the relevant checks (`py_compile`, unit tests, `npx tsc --noEmit`, build) and for UI changes check the actual rendered screen/mobile layout (360–430 px). Fix errors before reporting back; never claim something works without verifying it.
- **Flag what I might miss:** After finishing a task or reviewing code, briefly call out in plain English (no jargon):
  - Any bugs, security, or money/double-spend risks
  - UX/design issues (clutter, confusing labels, Burmese text wrapping, mobile tap targets, loading/error states)
  - 1–3 simple suggestions that would noticeably improve the app or website
- **Plain English:** Explain trade-offs simply. Give a clear recommendation when asking me to decide.
- **Context hygiene:** When a chat gets long or a milestone wraps up, remind me to start a new chat and update `HANDOFF.md` (and `CHECKPOINT_BLOXFRUITS.md` when working on Blox Fruits) with a short handoff summary so I can continue cleanly without wasting usage.
