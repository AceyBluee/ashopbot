# AShop Myanmar — Telegram CRM Bot & Mini App Backend

Backend for **AShop Myanmar** (`@ashopautobot` / `ashopmyanmar.com`): a Telegram CRM bot for Robux (Plus Transfer, Group Payout), Roblox Gift Cards (single & multi-code orders), and the Blox Fruits 1-of-1 Vault, plus the FastAPI backend powering the Telegram Mini App and public storefront.

## Tech Stack
- **Python 3.12** on VPS (nginx + Let's Encrypt, systemd)
- **Bot & API:** `python-telegram-bot`, `fastapi`, `uvicorn` (run in-process by `main.py` on `WEB_API_PORT`)
- **Database:** SQLite via `aiosqlite` (WAL mode, online backups, automatic retention pruning)
- **Receipts & Cards:** **Pillow** (2×-DPI pure-Pillow rendering — **no Playwright/Chromium**)
- **KPay Verification:** `rapidocr-onnxruntime` + `zxing-cpp` + `opencv-python-headless` (offline QR decode, anti-tamper checks, duplicate detection)
- **Supplier Integration:** BShop Wholesale API v1 (`bshop_client.py`) for Plus auto-send & Blox Fruits Vault

## Key Modules
- `main.py` — Bot entrypoint, command/callback routing, in-process FastAPI, background loops (BShop poller, checkout expiry sweeper, stale alerts, auto DB backup)
- `orders_crm.py` — Order lifecycle, multi-giftcard delivery, timer pause/resume, partner running balance, receipts/vouches, KPay 2nd-receipt attach, BShop sync, Mini App approvals, Blox Fruits Phase 2
- `miniapp_api.py` — Authenticated `/api/miniapp/*` REST API (bootstrap, soft stock reservation, multi-account checkout, AShop Wallet, receipts, orders, reviews, support chat, actionable admin inbox, tools, leaderboard, Blox Fruits Vault)
- `miniapp_auth.py` — Telegram WebApp `initData` HMAC verification & sliding-window rate limiter
- `web_api.py` — Public storefront API (`/api/health`, `/api/stats`, `/api/recent-orders`, `/api/reviews`, `/api/order/{ref_id}`)
- `config_db.py` — Env config, SQLite schema/migrations, `bot_config` write-through cache, `MMT_TZ` helpers, atomic wallet ledger, online backup helpers
- `kpay_ocr.py` — KPay receipt OCR/QR cross-check, clean QR generator, anti-fraud checks
- `bshop_client.py` — Typed BShop Wholesale client (Robux + Blox Fruits)
- `receipt_gen.py` — Pillow order receipts, multi-code gift card vouchers, vouch-safe Blox Fruits vouchers, Roblox user cards, stats dashboards

## Local Setup & Commands (PowerShell 5.1)
```powershell
python -m venv venv; .\venv\Scripts\Activate.ps1; pip install -r requirements.txt
Copy-Item .env.example .env   # fill in your values; never commit .env
python main.py                # starts Telegram polling + FastAPI on 127.0.0.1:$WEB_API_PORT
python -m py_compile main.py orders_crm.py miniapp_api.py miniapp_auth.py config_db.py bshop_client.py receipt_gen.py kpay_ocr.py web_api.py
python -m unittest tests.test_miniapp_v3 tests.test_bloxfruits_v1 tests.test_security_and_timing
```

## Deployment (Staging First!)
Hosting runs directly on the VPS via nginx + Let's Encrypt (no Cloudflare Workers/Tunnel).
```powershell
.\deploy.ps1 -Env staging                  # safe default -> ashopbot-staging / ashop-bot-staging (:8002)
.\deploy.ps1 -Env prod -ConfirmProd        # ONLY after staging QA and explicit owner approval (:8000)
```
Every deploy runs local `py_compile`, excludes real receipt samples (`assets/realkpayexample.jpg`), takes a pre-deploy SQLite online backup, extracts, runs remote `py_compile`, restarts the target systemd unit, and verifies `/api/health`.
