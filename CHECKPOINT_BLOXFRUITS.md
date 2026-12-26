# Blox Fruits Vault & Gamepasses — Live Checkpoint (2026-12-26)

> Full design spec in [plan.md](file:///c:/Users/HP/OneDrive/Desktop/Ashopbottest/plan.md). Overall app status in [HANDOFF.md](file:///c:/Users/HP/OneDrive/Desktop/Ashopbottest/HANDOFF.md).

## 1. Finished & Verified (Live on Staging Only)
- **Phases 1–4 — 1-of-1 Account Vault:**
  - `bshop_client.py` (nested `{"account": ...}` unwrap, idempotent mutations, `max_retries=0` on non-idempotent POSTs), wholesale/credential stripping, `bf_vault_filters.py` server-side search/facet filters.
  - **110+ WebP icons** + official Blox Fruits logo synced in Mini App (`bfAssets.ts`, `BfItemIcon`).
  - 3-tier warranties (`none` 0% / `basic_24h` +10% / `full_7d` +30%), 15-min holds (max 2 accounts/checkout), Path A instant wallet buy + auto-refund (`CHECKOUT_BF_FAILED_REFUND`), Path B KPay approval purchase + 1-tap admin refund button (`ma_bf_refund_wallet:`).
  - `bf_delivery.py` DM credential delivery + owner-only in-app credential vault on `GET /api/miniapp/orders/{id}` (zero credentials in PNGs, TSVs, or group logs).
- **Phases B & C — Perm Fruits & Gamepasses:**
  - Full catalog (`bf_gamepasses.py`, `BloxFruitsGamepassPage.tsx`), `BF_GAMEPASS` order method, configurable Ks/R$ rate (`/setbfgprate`), unified Add-to-Cart flow, fulfillment cards & receipts.
- **Web, Guest & Dark Mode Compatibility:**
  - Works in Light and OLED Dark mode; `/api/miniapp/blox-fruits/*` supports guest browsing in standalone browsers (login required at checkout).
  - Web-only buyers safely skip Telegram DM sends while still getting credentials in their Order Detail vault + in-app Notification Inbox.
- **Dry-Run Safety:** `BSHOP_DRY_RUN_PURCHASES=1` supported for testing holds/purchases on staging without spending real BShop balance.
- **Tests Passed:** `test_bloxfruits_v1` + `test_bf_gamepasses` (part of **57/57 passing** backend tests), Mini App `npx tsc --noEmit` (`0` errors) + staging build OK.

## 2. Waiting on Testing or Setup
- **Staging BShop key:** staging `.env` currently holds a read-only `BSHOP_WHOLESALE_KEY` (no `SECRET`) so browsing the live catalog is safe without real purchases. To test checkout/delivery on staging, either turn on `BSHOP_DRY_RUN_PURCHASES=1` or request a BShop staging sandbox key/secret.
- **Hands-on staging walkthrough:** Acey to test 1-of-1 account cart/hold/checkout + Perm Fruit/Gamepass checkout on `https://staging-app.ashopmyanmar.com` (both inside Telegram and in a normal browser).

## 3. Important Things to Know (Plain English)
- Buyers never see wholesale prices (`price_mmk`, `discount_percent`, `price_range`).
- Passwords/credentials never appear in receipt images, group alerts, TSV exports, or order lists — only in the buyer's own Order Detail view (and private Telegram DM if linked).
- `bf_markup_mmk` defaults to `0` Ks on top of BShop price until you change it with `/setbfmarkup <mmk>`.

## 4. Next Steps to Ship to Production
1. Test a dry-run (or sandbox) 1-of-1 account order and a `BF_GAMEPASS` order on staging.
2. Confirm your desired `/setbfmarkup` and `/setbfgprate` values.
3. Promote to production alongside the Mini App + Web Auth release (prod `.env` already has `BSHOP_API_BASE`, `KEY`, and `SECRET`).
