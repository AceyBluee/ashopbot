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
