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
