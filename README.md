# AShopBot

A Telegram-based Roblox reseller bot with order management, receipt generation, KPay OCR, and partner ledger tracking.

## Features

- **Order management** — log, complete, hold, and undo orders via Business DM commands (`.p`, `.g`, `.hold`, `.done`, etc.)
- **Receipt cards** — bespoke HTML/CSS receipts rendered at 2× retina resolution via headless Chromium (Playwright), with live Roblox avatar fetching
- **Multi-account orders** — single or multi-user layouts with a TOTAL summary bar
- **Status badges** — `PENDING` (amber), `COMPLETED` (emerald), `ON_HOLD` (crimson)
- **KPay OCR** — scans KPay receipt screenshots for transaction ID and amount validation
- **Partner debt ledger** — tracks per-partner payables and settlements
- **Inline & callback UI** — rate calculator, quick-reply buttons, admin settings panel

## Setup

### 1. Clone & install dependencies

```bash
git clone https://github.com/aceybluee/ashopbot.git
cd ashopbot
pip install -r requirements.txt
python -m playwright install chromium
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env with your real bot token, admin ID, channel IDs, etc.
```

### 3. Run

```bash
python main.py
```

## Stack

- **Python 3.12+**
- [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot) v21+
- [Playwright](https://playwright.dev/python/) — headless Chromium for receipt rendering
- [aiosqlite](https://github.com/omnilib/aiosqlite) — async SQLite
- [httpx](https://www.python-httpx.org/) — async HTTP (Roblox API)
- [rapidocr-onnxruntime](https://github.com/RapidAI/RapidOCR) — KPay OCR (optional)

## Commands

| Command | Where | Description |
|---------|-------|-------------|
| `.p` / `.g` | Business DM | Log PLUS / GROUP order |
| `.hold` | Business DM | Put order ON_HOLD |
| `.done` | Business DM | Complete order |
| `/hold` | Bot chat | Hold order by ref |
| `/receipt` | Bot chat | Resend receipt |
| `/orders` | Bot chat | View orders table |
| `/partner` | Bot chat | Partner debt ledger |
| `/stats` | Bot chat | Sales stats |

## License

MIT

