# Blox Fruits Vault & Gamepasses — Live Checkpoint (2026-12-27)

> Full design spec in [plan.md](file:///c:/Users/HP/OneDrive/Desktop/Ashopbottest/plan.md). Overall app status in [HANDOFF.md](file:///c:/Users/HP/OneDrive/Desktop/Ashopbottest/HANDOFF.md).

## 1. Live on Production + Staging
- **Phases 1–4 — 1-of-1 Account Vault:** `bshop_client.py` (nested unwrap, idempotent mutations, `max_retries=0` on non-idempotent POSTs), wholesale/credential stripping, `bf_vault_filters.py`, **110+ WebP icons**, 3-tier warranties (`none` 0% / `basic_24h` +10% / `full_7d` +30%), 15-min holds (max 2 accounts/checkout), Path A instant wallet buy + auto-refund, Path B KPay approval + 1-tap refund, `bf_delivery.py` DM delivery + owner-only Order Detail vault, and immediate cache invalidation (`invalidate_bf_catalog_cache`) on hold/sale/release/expiry/markup changes.
- **Phases B & C — Perm Fruits, Gamepasses & Limited Items:** Full catalog (`bf_gamepasses.py`, `BloxFruitsGamepassPage.tsx`), `BF_GAMEPASS` order method, Chromatic Gacha Box & bundle icons, configurable Ks/R$ rate (`/setbfgprate`), unified cart flow.
- **Web, Guest & Dark Mode:** Works inside Telegram and standalone browsers (`app.ashopmyanmar.com`), Light & OLED Dark mode, guest browsing.
- **Environment Modes:**
  - **Production:** `BSHOP_DRY_RUN_PURCHASES=0` with live `BSHOP_WHOLESALE_KEY` + `SECRET` (real BShop auto-fulfillment active).
  - **Staging:** `BSHOP_DRY_RUN_PURCHASES=1` (safe simulated dry-run holds/purchases).
- **Tests Passed:** **58/58** backend unit tests (incl. `test_11_invalidate_bf_catalog_cache`), Mini App `npx tsc --noEmit` (`0` errors) + production build OK.

## 2. Production Config Values to Double-Check
- `bf_markup_mmk = 0`: **already earns 15.0% margin** because BShop charges wholesale at 15% off `retail_price_mmk` (`22.7%` with 24h warranty, `34.6%` with 7d warranty). Adjust with `/setbfmarkup <mmk>` only if you want extra on top of BShop retail.
- `bf_gp_rate_mmk = 35` Ks/R$ on prod DB — verify or update with `/setbfgprate <ks>`.
