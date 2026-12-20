# AShop Blox Fruits 1-of-1 Vault & Warranty System — Master Engineering Plan

> **Purpose:** Self-contained implementation & safety specification for integrating **BShop Blox Fruits 1-of-1 Accounts** (browse, multi-item filtering/sorting, 3-tier AShop Warranty options, dual AShop Wallet + KBZPay checkout, hold management, credential vault, and compressed local WebP item icons) into AShop Telegram Bot & Mini App.
>
> **Important Execution Rule:** Deploy and test **ONLY on Staging** first (`ashop-bot-staging` / `staging-app.ashopmyanmar.com`). **NEVER** deploy to Production (`/home/ashop/ashopbot` / `/home/ashop/ashop-miniapp`) until Acey explicitly approves after live staging verification.

---

## 1. System Context, Repositories, VPS & Hard Guardrails

### Local Repositories
- **Backend / Telegram Bot / FastAPI API:** `c:\Users\HP\OneDrive\Desktop\Ashopbottest` (`origin`: `AceyBluee/ashopbot.git`)
  - Local OS & Shell: Windows, **PowerShell 5.1** (use `;` and check `$LASTEXITCODE`, NEVER use `&&` or `||`).
- **Mini App Frontend (React + Vite + Tailwind):** `C:\ashopmyanmar\ashop-miniapp` (`origin`: `AceyBluee/ashop-miniapp.git`)

### VPS Environments (`ssh ashop-vps`, ~1 GB RAM)
- **Staging (DEPLOY & VERIFY HERE FIRST):**
  - Backend directory: `/home/ashop/ashopbot-staging` (`systemd`: `ashop-bot-staging`, FastAPI on `127.0.0.1:8002` → `https://staging-api.ashopmyanmar.com`)
  - Frontend webroot: `/home/ashop/ashop-miniapp-staging` → `https://staging-app.ashopmyanmar.com` (build with `$env:VITE_API_BASE='https://staging-api.ashopmyanmar.com'; npm run build`)
  - DB: `staging_orders.db`
- **Production (DO NOT TOUCH UNTIL APPROVED):**
  - Backend directory: `/home/ashop/ashopbot` (`systemd`: `ashop-bot`, FastAPI on `127.0.0.1:8000` → `https://api.ashopmyanmar.com`)
  - Frontend webroot: `/home/ashop/ashop-miniapp` → `https://app.ashopmyanmar.com`
- **Deploy Rule:** Always package multiple files into a single `.tar.gz`, upload via `scp ... ashop-vps:/tmp/`, extract on VPS (`tar -xzf`), and remove temp tarballs. **NEVER** use multi-file `scp -r`, and **NEVER** overwrite `.env`, `*.db`, or `venv/`. Clear `/home/ashop/ashop-miniapp-staging/assets` before extracting a new frontend bundle so old hashed assets don't pile up on disk.

### Brand, UX & Privacy Guardrails
- **Target Audience:** Myanmar kids and teenagers on Telegram Mobile (`360px–390px` viewports, **English + Burmese Unicode** `en` / `mm`).
- **Visual Theme (`C:\ashopmyanmar\ashop-miniapp\src\index.css`):**
  - Apple-clean neutral light surfaces (`--ashop-bg: #FFFFFF`, `--ashop-surface-alt: #F4F5F7`, `--ashop-frost: #F0F7FF`) with AShop Blue strictly for accents (`--ashop-accent: #0284C7`, `--ashop-accent-dark: #0369A1`).
  - **NO large black cards** anywhere! Black (`#111111`) is allowed only on small pills, tabs, and compact CTA buttons. **Do NOT copy BShop's dark green theme** from reference screenshots.
- **Data Privacy / Anti-Leak Rules:**
  - **NEVER** expose BShop wholesale cost (`price_mmk`), `discount_percent`, internal supplier profit, or supplier order numbers in public/customer Mini App JSON responses (`_serialize_*` must strip them).
  - **NEVER** print Blox Fruits account `username` / `password` inside generated PNG vouchers (`receipt_gen.py`) or TSV exports (`orders_crm.py`), and omit credentials from list endpoints (`GET /api/miniapp/orders`).
  - Keep customer copy free of technical jargon (never mention API polling, holds internals, wholesale discounts, OCR, etc.).

---

## 2. Confirmed Business Rules: Pricing & 3-Tier AShop Warranties

### Supplier Cost & Retail Pricing
- BShop's Wholesale Blox Fruits API sells 1-of-1 accounts strictly **as-is** (`has_warranty: false`, `warranty_status: "none"`).
- Resellers receive a flat **15% wholesale discount** off retail: `price_mmk = ceil(retail_price_mmk * 0.85)` (if BShop ever applies an explicit custom override where `discount_percent == 0`, always treat `price_mmk` as the authoritative cost debited from BShop Dealer Balance).
- **AShop Base Retail Price:** Equals BShop's `retail_price_mmk` + optional admin markup `bf_markup_mmk` (`bot_config`, default `'0'`).
  - Example: If BShop lists an account at `retail_price_mmk = 35,000 Ks`, your supplier cost is `price_mmk = 29,750 Ks` (profit `5,250 Ks`).

### 3 AShop-Managed Warranty Tiers (Buyer Selects Per Account)
AShop bears warranty risk in exchange for an explicit per-account warranty fee added on top of `retail_price_mmk`:

| Tier Key (`warranty_tier`) | Rate (`retail_price_mmk` multiplier) | Duration After Delivery | Auto-Selected? | Coverage Summary (EN / MM) |
| :--- | :---: | :--- | :---: | :--- |
| `none` | **`+0%`** (`0 Ks`) | None | No | Sold strictly as-is. Change password & bind email immediately upon login. *(MM: အာမခံမပါ — အကောင့်ရရှိပြီး Password ချက်ချင်းပြောင်းပါ)* |
| `basic_24h` | **`+10%`** (`ceil(retail * 0.10)`) | **24 hours** | **YES (Default)** | Covers basic access / wrong-credentials / initial recovery issues within 24 hours of delivery. *(MM: ၂၄ နာရီ အခြေခံအာမခံ — ဝင်မရခြင်း/အခြေခံပြဿနာများ)* |
| `full_7d` | **`+30%`** (`ceil(retail * 0.30)`) | **7 days (168h)** | No | Full 1-week protection covering all account recovery/access issues for 7 days. *(MM: ၇ ရက် အပြည့်အဝအာမခံ — ပြဿနာအားလုံး တာဝန်ယူသည်)* |

#### Example Numbers (`retail_price_mmk = 35,000 Ks`, `cost_price = 29,750 Ks`, `bf_markup_mmk = 0`):
- **No Warranty (`none`):** Customer pays `35,000 Ks` | Cost `29,750 Ks` | Margin `5,250 Ks` (`15.0%`)
- **24h Basic (`basic_24h` — DEFAULT):** Customer pays `35,000 + 3,500 = 38,500 Ks` | Cost `29,750 Ks` | Gross Profit `8,750 Ks` (`22.7%`)
- **1-Week Full (`full_7d`):** Customer pays `35,000 + 10,500 = 45,500 Ks` | Cost `29,750 Ks` | Gross Profit `15,750 Ks` (`34.6%`)

### Zero-Trust Pricing & Quantity Rules
- **NEVER trust prices or warranty fees from the client.** Frontend submits ONLY `{ method: "BLOXFRUIT", bf_account_id: int, warranty_tier: "none" | "basic_24h" | "full_7d" }`.
- Backend fetches fresh BShop account data (`GET /api/wholesale/blox-fruits/accounts/{account_id}`, bypassing cache), validates `warranty_tier`, and computes:
  - `base_retail = int(account["retail_price_mmk"]) + int(bf_markup_mmk)`
  - `warranty_fee_mmk = 0` (`none`) | `math.ceil(base_retail * 0.10)` (`basic_24h`) | `math.ceil(base_retail * 0.30)` (`full_7d`)
  - `sale_price = base_retail + warranty_fee_mmk`
  - `cost_price = int(account["price_mmk"])`
  - `profit = sale_price - cost_price`
- Each 1-of-1 account has `quantity = 1` (cannot add duplicate `bf_account_id` in the same cart or checkout).
- **Max 2 Blox Fruits accounts per checkout** (matching reference UI: `1-of-1 · Up to 2 accounts per order`). Enforce cleanly server-side & client-side.

---

## 3. Exact BShop Wholesale Blox Fruits API Reference (v1)

### Base URLs & Auth Privilege Separation
- **Production:** `https://api.bshopmyanmar.com`
- **Staging / Sandbox:** `https://staging-api.bshopmyanmar.com`
- **Headers:**
  - Read endpoints (`GET` facets, values, accounts, account detail, holds list, orders list): send **`X-Wholesale-Key`** ONLY. **NEVER send `X-Wholesale-Secret` on read-only requests.**
  - Mutating endpoints (`POST /holds`, `DELETE /holds/{account_id}`, `POST /orders`, `/sandbox/*` mutations) + sensitive detail (`GET /orders/{order_number}` when fetching credentials): send BOTH **`X-Wholesale-Key`** AND **`X-Wholesale-Secret`**.
  - `POST /api/wholesale/blox-fruits/orders` **strictly requires `X-Idempotency-Key: <uuid4>`**.
- **Rate Limits (per 60s window):**
  - `POST /api/wholesale/blox-fruits/orders`: `10 req / 60s`
  - `POST|DELETE /api/wholesale/blox-fruits/holds*`: `30 req / 60s`
  - `/api/wholesale/sandbox/*`: `20 req / 60s`
  - General reads: `120 req / 60s`

### Production Blox Fruits Endpoints
1. `GET /api/wholesale/blox-fruits/facets` (Key only) — Live filter counts (`account_type`, `race`, `race_stage`, `styles`, `fruits`, `swords`, `accessories`, `gamepasses`, `v4_full_gear_count`, `total_active`, `price_range`).
2. `GET /api/wholesale/blox-fruits/values` (Key only) — Full `bloxfruitsvalues.com` (snapshot `2026-11-30`, 1M scale) reference catalog used to score account items.
3. `GET /api/wholesale/blox-fruits/accounts` (Key only) — Query params:
   - `availability`, `search`, `account_type`, `race`, `race_stage`, `sea`, `min_level`, `max_level`, `min_price`, `max_price`, `min_value`, `max_value`, `min_fragments`, `min_beli`, `min_bounty`, `fruit`, `perm_fruit`, `fighting_style`, `weapon`, `accessory`, `gamepass`, `v4_full_gear`, `v4_ready`, `sort`, `page`, `page_size`, `include_item_values`.
   - Note: `min_price`/`max_price` filter on BShop wholesale `price_mmk`; if the Mini App UI filters by customer base retail price (`Ks`), backend converts `retail_filter_mmk * 0.85` (minus `bf_markup_mmk`) before querying BShop and post-filters exact retail bounds so counts match!
4. `GET /api/wholesale/blox-fruits/accounts/{account_id}` (Key only) — Full normalized inventory arrays, stats, hold status, `price_mmk`, `retail_price_mmk`, `discount_percent`, itemized valuation.
5. `GET /api/wholesale/blox-fruits/holds` (Key only) — Active holds, remaining TTL, held price total, slots used (`max 5`), remaining balance capacity.
6. `POST /api/wholesale/blox-fruits/holds` (Key + Secret, body `{"account_id": int}`) — Reserves listing for **15 min (`900s` TTL)**. Balance-backed (`dealer balance >= sum(active_held_prices) + target_price`, no debit on hold). Re-holding an active hold owned by you is idempotent without extending TTL.
7. `DELETE /api/wholesale/blox-fruits/holds/{account_id}` (Key + Secret) — Releases active hold early, freeing slot immediately and triggering a **5-min (`300s`) cooldown** on `(dealer, account_id)`.
8. `POST /api/wholesale/blox-fruits/orders` (Key + Secret + `X-Idempotency-Key`, body `{"account_id": int, "notes": str}`) — Dealer Balance-only atomic debit, dispenses cookie-stripped `{username, password, raw}` synchronously, `status="completed"`, `has_warranty=false`.
9. `GET /api/wholesale/blox-fruits/orders` (Key only, params `status`, `page`, `page_size`) — Lists past orders (credentials omitted).
10. `GET /api/wholesale/blox-fruits/orders/{order_number}` (Key + Secret for plaintext credentials; key-only returns `credentials=null, credentials_redacted=true`).

### Staging Sandbox Endpoints (`https://staging-api.bshopmyanmar.com` ONLY — HTTP 404 on Prod)
- `POST /api/wholesale/sandbox/blox-fruits/seed` (Key + Secret, body `{"count": 1..10, "preset": "mixed" | "mythic" | "v4_ready" | "god_cdk"}`, max 20 active per dealer).
- `POST /api/wholesale/sandbox/blox-fruits/holds/{account_id}/expire` (Key + Secret) — Force-expires active hold and triggers `HOLD_COOLDOWN_ACTIVE`.

### Error Codes to Map Explicitly in `bshop_client.py`
`INSUFFICIENT_BALANCE_FOR_HOLD` (400), `IDEMPOTENCY_KEY_REQUIRED` (400), `INVALID_SANDBOX_PRESET` (400), `SANDBOX_BLOX_CAP_EXCEEDED` (400), `RESELLER_NOT_ENTITLED` (403), `ACCOUNT_NOT_FOUND` (404), `HOLD_NOT_FOUND` (404), `ACCOUNT_SOLD` (409), `LISTING_RESERVED` (409), `TOO_MANY_ACTIVE_HOLDS` (409), `HOLD_COOLDOWN_ACTIVE` (429).

### Phase 0 Mandatory Pre-Flight Check Before Coding Normalizer
Before finalizing field extraction in `miniapp_api.py` and `BloxFruitDetailSheet.tsx`, run a quick read-only script against BShop Staging (or seed 2 sandbox accounts on Staging and inspect) for:
- `GET /api/wholesale/blox-fruits/facets`
- `GET /api/wholesale/blox-fruits/accounts?page=1&page_size=2&include_item_values=true`
- `GET /api/wholesale/blox-fruits/accounts/{id}`
Inspect the exact key names returned by BShop (e.g., `ate_fruit` / `equipped_fruit` / `fruit_ate`, `stored_fruits` vs `fruits`, `fighting_styles` vs `styles`, `swords` vs `weapons`, `fragments`, `beli`, `bounty`, `total_value_m`, item rarity/value fields) and centralize all shape adaptation into **one** helper `normalize_bf_account(raw, bf_markup_mmk=0)` in `miniapp_api.py`.

---

## 4. End-to-End Checkout, Hold & Warranty Lifecycle (Anti-Exploit Design)

### Rule 1: NEVER Hold on Browse or Add to Cart
- BShop caps dealers at **5 concurrent holds**, and releasing a hold triggers a 5-min cooldown.
- Holding on "Add to Cart" would allow 1 malicious buyer to lock 5 accounts for free and DoS the shop.
- Holds are created **ONLY** when the buyer confirms checkout via `POST /api/miniapp/checkouts`.
- Pre-checkout checkouts work seamlessly alongside the existing **max 1 active unpaid checkout per user** (`409 active_checkout_id`) and **`client_request_id` idempotency**.

### Rule 2: Two Checkout Paths (Wallet Instant vs. KBZPay / Hybrid 15-Min Hold)

#### Path A — 100% AShop Wallet Payment (Instant Auto-Delivery)
1. Validate cart contains valid `BLOXFRUIT` items (max 2 unique `account_id`s, no Roblox username required).
2. Re-fetch each `account_id` from BShop (no cache) to get exact authoritative `retail_price_mmk` & `price_mmk` + confirm `available`.
3. Atomically debit total `sale_price` from `customers.wallet_balance_mmk` via `debit_wallet_mmk(..., tx_type='ORDER_PAY', ref_id=checkout_id)`.
4. Pre-check BShop dealer readiness (`bshop_get_balance()` or let BShop order validate balance).
5. For each `BLOXFRUIT` item in checkout:
   - Generate deterministic/persisted UUID `idempotency_key` stored on the order row (`orders` created as `PENDING` or in-flight record first, or checkout idempotency map).
   - Call `bshop_bf_create_order(account_id, idempotency_key, notes=f"AShop {ref_id}")`.
   - Extract sanitized `credentials = {"username": ..., "password": ..., "raw": ...}`.
   - Store order in `orders` with `method="BLOXFRUIT"`, `status="COMPLETED"`, `roblox_user="BLOX_FRUIT"`, `robux_amount=0`, `bf_account_id`, `bf_account_code`, `bf_title`, `bf_credentials_json`, `warranty_tier`, `warranty_fee_mmk`, `warranty_expires_at`, `supplier="BSHOP"`, `supplier_order_number`, `idempotency_key`.
   - **Rollback Safety (Partial / Total Failure Guard):** If buying Account #1 or Account #2 fails (`ACCOUNT_SOLD`, `LISTING_RESERVED`, `INSUFFICIENT_DEALER_BALANCE`, `5xx`), immediately credit the buyer's AShop Wallet back (`CHECKOUT_BF_FAILED_REFUND`) for every unfulfilled item (`sale_price` of that item) so a buyer is NEVER charged for an account they didn't receive.
6. Notify Orders group cleanly (without printing passwords in public group messages unless ops channel policy allows, or DM credentials privately to buyer + unlock them in Mini App Order Detail).

#### Path B — KBZPay Slip or Hybrid (Partial Wallet + KBZPay)
1. Validate cart (`<= 2` unique `BLOXFRUIT` accounts) and fetch fresh prices from BShop.
2. Call `POST /api/wholesale/blox-fruits/holds` sequentially for each account:
   - **Atomic 2-Account Hold Cleanup:** If holding Account #2 fails (e.g. `TOO_MANY_ACTIVE_HOLDS`, `INSUFFICIENT_BALANCE_FOR_HOLD`, `LISTING_RESERVED`), immediately call `DELETE /api/wholesale/blox-fruits/holds/{account_1_id}` and abort cleanly with HTTP `409`/`400` **before** debiting any partial `wallet_used_mmk`!
3. If `use_wallet=True`, atomically debit `wallet_used_mmk` (`ORDER_PAY`).
4. Set `checkout.expires_at = min(now + 15m, hold_expires_at)` and persist `bf_hold_account_ids_json` + `bf_hold_expires_at` on `miniapp_checkouts`.
5. **Cancellation / Expiry Cleanup:**
   - In both `POST /checkouts/{id}/cancel` and `expire_stale_miniapp_checkouts()` (`config_db.py`), read `bf_hold_account_ids_json`, call `bshop_bf_release_hold(aid)` (ignore 404/already expired cleanly), AND run `refund_checkout_wallet_if_any(...)`.
6. **Slip Upload & Admin Approval (`orders_crm.py` → `approve_miniapp_checkout`):**
   - Buyer uploads KBZPay slip (goes through existing 422 non-receipt check + anti-fraud hash/txn checks, quiet customer UI).
   - Admin KPay Verify card displays account code/title, selected Warranty tier (`No Warranty` / `24h Basic +10%` / `1w Full +30%`), hold expiry timestamp/remaining minutes, and **`✅ Approve & Buy from BShop`**.
   - On Admin approval: call `bshop_bf_create_order(account_id, idempotency_key)` for each item:
     - **Success:** Create `COMPLETED` order with `bf_credentials_json`, `warranty_tier`, `warranty_expires_at`, send vouch-safe PNG + private DM login credentials to buyer, unlock Order Detail vault.
     - **BShop Failure (e.g. hold expired & `409 ACCOUNT_SOLD` or `400 INSUFFICIENT_DEALER_BALANCE`):** Do NOT mark completed; keep checkout in safe error/review state and provide Admin an inline callback button **`💳 Credit Buyer Wallet (+X Ks)`** (`ma_bf_refund_wallet:<checkout_id>`) using idempotent `CHECKOUT_BF_SOLD_REFUND`.

---

## 5. File-by-File Implementation Plan

### A. Backend & Database (`c:\Users\HP\OneDrive\Desktop\Ashopbottest`)

#### 1. `config_db.py`
- **`orders` schema migrations** (`_ensure_column` inside `init_db()`):
  - `bf_account_id INTEGER`
  - `bf_account_code TEXT DEFAULT ''`
  - `bf_title TEXT DEFAULT ''`
  - `bf_credentials_json TEXT DEFAULT ''` *(stored only for authorized owner `GET /orders/{id}` reveal; NEVER exported in TSV or printed in receipts)*
  - `warranty_tier TEXT DEFAULT 'none'` (`'none' | 'basic_24h' | 'full_7d'`)
  - `warranty_fee_mmk INTEGER DEFAULT 0`
  - `warranty_expires_at TEXT DEFAULT ''`
- **`miniapp_checkouts` schema migrations:**
  - `bf_hold_account_ids_json TEXT DEFAULT '[]'`
  - `bf_hold_expires_at TEXT DEFAULT ''`
- **`bot_config` default:** `('bf_markup_mmk', '0')`.
- **`idx_wallet_ledger_idemp`:** Include `'CHECKOUT_BF_FAILED_REFUND'` and `'CHECKOUT_BF_SOLD_REFUND'` (if recreating partial unique index cleanly during migration, use distinct `ref_id` format `f"{checkout_id}:BF:{account_id}"` for partial multi-item refunds so 2 failed items don't collide while staying idempotent!).
- **Expiry sweep (`expire_stale_miniapp_checkouts`):** Also clean up any expired `BLOXFRUIT` checkout holds best-effort via a helper or callback registered by `orders_crm` / `bshop_client`.

#### 2. `bshop_client.py`
Add async helpers respecting key vs. secret privilege separation (`_request(method, path, require_secret=False, ...)`):
- Read-only (`require_secret=False`):
  - `bshop_bf_get_facets()` → `GET /api/wholesale/blox-fruits/facets`
  - `bshop_bf_get_values()` → `GET /api/wholesale/blox-fruits/values`
  - `bshop_bf_list_accounts(params: dict[str, Any])` → `GET /api/wholesale/blox-fruits/accounts`
  - `bshop_bf_get_account(account_id: int, include_item_values: bool = True)` → `GET /api/wholesale/blox-fruits/accounts/{account_id}`
  - `bshop_bf_list_holds()` → `GET /api/wholesale/blox-fruits/holds`
  - `bshop_bf_list_orders(status: str | None = None, page: int = 1, page_size: int = 20)` → `GET /api/wholesale/blox-fruits/orders`
- Secret-required (`require_secret=True`):
  - `bshop_bf_create_hold(account_id: int)` → `POST /api/wholesale/blox-fruits/holds`
  - `bshop_bf_release_hold(account_id: int)` → `DELETE /api/wholesale/blox-fruits/holds/{account_id}`
  - `bshop_bf_create_order(account_id: int, idempotency_key: str, notes: str = "")` → `POST /api/wholesale/blox-fruits/orders`
  - `bshop_bf_get_order(order_number: str, include_credentials: bool = True)` → `GET /api/wholesale/blox-fruits/orders/{order_number}`
  - Staging sandbox: `bshop_bf_sandbox_seed(count: int = 5, preset: str = "mixed")`, `bshop_bf_sandbox_expire_hold(account_id: int)`.
- Extend `_ERROR_HINTS` with all 11 new error codes (`INSUFFICIENT_BALANCE_FOR_HOLD`, `TOO_MANY_ACTIVE_HOLDS`, `HOLD_COOLDOWN_ACTIVE`, `LISTING_RESERVED`, `ACCOUNT_SOLD`, `ACCOUNT_NOT_FOUND`, `HOLD_NOT_FOUND`, `RESELLER_NOT_ENTITLED`, `IDEMPOTENCY_KEY_REQUIRED`, `SANDBOX_BLOX_CAP_EXCEEDED`, `INVALID_SANDBOX_PRESET`).

#### 3. `miniapp_api.py`
- **Bounded In-Memory TTL Cache (1 GB VPS safe):**
  - `_bf_facets_cache` (300s TTL, single entry)
  - `_bf_values_cache` (300s TTL, single entry)
  - `_bf_list_cache` (30s TTL, `OrderedDict` max 32 entries keyed by canonical query tuple)
  - `_bf_detail_cache` (20s TTL, `OrderedDict` max 64 entries)
- **Public-Safe Customer Normalizer `normalize_bf_account(raw, bf_markup_mmk)`:**
  - Strips `price_mmk` and `discount_percent` completely!
  - Computes `base_price_mmk = retail_price_mmk + bf_markup_mmk`, plus `warranty_options`:
    - `none`: `fee_mmk = 0`, `total_mmk = base_price_mmk`
    - `basic_24h`: `fee_mmk = math.ceil(base_price_mmk * 0.10)`, `total_mmk = base_price_mmk + fee_mmk`
    - `full_7d`: `fee_mmk = math.ceil(base_price_mmk * 0.30)`, `total_mmk = base_price_mmk + fee_mmk`
  - Normalizes `ate_fruit`, `perm_fruits`, `stored_fruits`, `fighting_styles`, `weapons` (swords/guns), `accessories`, `materials`, `gamepasses`, `stats` (`level`, `sea`, `race`, `race_stage`, `v4_ready`, `v4_full_gear`, `fragments`, `beli`, `bounty`, `total_value_m`).
- **New Routes under `@router`:**
  - `GET /api/miniapp/blox-fruits/facets` → returns live facets + `bf_markup_mmk` + `available_count`.
  - `GET /api/miniapp/blox-fruits/values` → returns reference values catalog.
  - `GET /api/miniapp/blox-fruits/accounts` → supports search/filter/sort/pagination (`page`, `page_size`), returns normalized list cards (without wholesale price) + cache invalidation if hold changed.
  - `GET /api/miniapp/blox-fruits/accounts/{account_id}` → returns full normalized inventory & tiered items + warranty pricing options.
  - Update `GET /api/miniapp/bootstrap` → add `bf_available_count: int` & `bf_enabled: bool` inside `store` (fetch cached facets with fast timeout fallback so bootstrap never blocks if BShop is slow!).
- **Checkout & Order Updates:**
  - Extend `CheckoutItemIn` (`bf_account_id: int | None = None`, `warranty_tier: str = "none"`), bypass `roblox_username` validation for `method == "BLOXFRUIT"`.
  - Implement Path A (100% Wallet instant buy + per-item rollback refund) and Path B (KBZPay/Hybrid hold creation + rollback release on 2nd failure + 15-min hold window).
  - Release holds (`bshop_bf_release_hold`) on `POST /checkouts/{id}/cancel` and `_expire_user_checkouts`.
  - In `GET /api/miniapp/orders` & `GET /api/miniapp/orders/{order_id}`: include `bf_account_code`, `bf_title`, `warranty_tier`, `warranty_fee_mmk`, `warranty_expires_at`, and ONLY on `GET /orders/{order_id}` include sanitized `bf_credentials: {username, password, raw}` for completed `BLOXFRUIT` orders owned by the caller!

#### 4. `orders_crm.py`, `receipt_gen.py` & `main.py`
- **`orders_crm.py`:**
  - Guard all GROUP stock deductions and Robux supplier dispatch against `method == "BLOXFRUIT"`.
  - Update `approve_miniapp_checkout` to detect `BLOXFRUIT` items, call `bshop_bf_create_order`, persist order rows + `warranty_expires_at`, and DM buyer their private login credentials + warranty badge + vouch-safe PNG voucher. Handle `409 ACCOUNT_SOLD` / `400 INSUFFICIENT_DEALER_BALANCE` gracefully by presenting Admin with callback `ma_bf_refund_wallet:<checkout_id>`.
  - Update daily/monthly revenue/profit summaries and TSV exports to include `BLOXFRUIT` counts, revenue, COGS, and profit separately alongside `PLUS`, `GROUP`, and `GIFTCARD` — **explicitly excluding `bf_credentials_json` from TSV exports**.
  - Add `/setbfmarkup <mmk>` admin command to configure extra per-account retail markup (default `0`).
- **`receipt_gen.py`:**
  - Add `BLOXFRUIT` visual support in `_render_receipt_sync` (or dedicated clean `BLOXFRUIT` card header): displays AShop branding, `Ref ID`, `Account Code & Title` (e.g. `Lv.2800 God CDK · Kitsune`), selected **Warranty Tier badge** (`24h Basic Warranty` / `1-Week Full Protection` / `Standard As-Is`), Amount Paid, Status `DELIVERED` — **ZERO password/login details printed**.
- **`main.py`:** Register `/setbfmarkup` command and `ma_bf_refund_wallet:` callback handler.

---

### B. WebP Icon Folder & Optimization Pipeline (`C:\ashopmyanmar\ashop-miniapp`)

#### Answer to Acey's Question #3 ("How do we populate & optimize Blox Fruits images?")
Do **NOT** hotlink third-party fandom/wiki URLs at runtime (slow/blocked in Myanmar without VPN and causes broken images). Instead:
1. Build an automated fetcher + optimizer script **`scripts/fetch_and_optimize_bf_icons.py`** (or local folder drop-in optimizer) targeting **`public/assets/bloxfruits/`**:
   ```text
   public/assets/bloxfruits/
     fruits/     # kitsune.webp, dragon.webp, gas.webp, yeti.webp, leopard.webp, dough.webp, portal.webp, buddha.webp, light.webp, magma.webp, flame.webp ...
     styles/     # godhuman.webp, sanguine-art.webp, sharkman-karate.webp, dragon-talon.webp, electric-claw.webp, death-step.webp, superhuman.webp
     weapons/    # cursed-dual-katana.webp, soul-guitar.webp, true-triple-katana.webp, shark-anchor.webp, hallow-scythe.webp, dark-blade.webp, ttk.webp ...
     items/      # mirror-fractal.webp, valkyrie-helm.webp, pale-scarf.webp, leviathan-shield.webp, 2x-mastery.webp, 2x-money.webp, fruit-notifier.webp, fast-boats.webp ...
   ```
2. **Sourcing Strategy (Two clean options in `scripts/optimize_bf_icons.py`):**
   - **Primary (`--from-api`):** Inspect BShop's `GET /api/wholesale/blox-fruits/accounts` & `/values` responses first during Phase 0 — if BShop exposes icon filenames/paths or canonical item lists, fetch/mirror those exact icons once at build-time into `public/assets/bloxfruits/` OR pull clean game item sprites from Blox Fruits Wiki / CDN during setup, then **freeze them locally** inside our git repo as static `.webp` files!
   - **Custom Override (`--from-folder <dir>`):** Acey can also drop any custom PNG/JPG icons into a staging folder anytime and re-run `python scripts/optimize_bf_icons.py --from-folder ...` to normalize & compress them.
3. **Optimization Spec (Pillow):**
   - Strip metadata, trim excess transparent margins (`getbbox()`), pad centered into a `1:1` square transparent RGBA canvas, resize cleanly with `Image.Resampling.LANCZOS` to **`96×96 px`** (`192×192` only if crisp Retina needed, still `< 8 KB`), save as lossless/high-quality WebP (`method=6, quality=82`). Target **2–6 KB per icon** (~250 KB total for 60+ items = instant loading even on slow 3G/4G in Myanmar).
4. **Resilient Frontend Resolver (`src/lib/bfAssets.ts` + `src/components/BfItemIcon.tsx`):**
   - Normalizes names & abbreviations (`"CDK"` → `weapons/cursed-dual-katana.webp`, `"TTK"` → `weapons/true-triple-katana.webp`, `"Sanguine"` → `styles/sanguine-art.webp`, `"Dragon (East)"` → `fruits/dragon.webp`).
   - Maps item rarity tiers (`MYTHICAL`, `LEGENDARY`, `RARE`, `UNCOMMON`, `COMMON`) matching in-game Blox Fruits tiers for subtle border/pill accents on our light background.
   - If an unknown new game update item appears without a local `.webp`, `BfItemIcon` falls back smoothly (`onError`) to a clean tier-colored monogram chip so **zero broken-image icons** ever render.

---

### C. Mini App Frontend (`C:\ashopmyanmar\ashop-miniapp\src\`)

1. **`src/lib/api.ts` & `src/lib/mockApi.ts`:**
   - Add `'BLOXFRUIT'` to product/order method types, plus types `BfWarrantyTier` (`'none' | 'basic_24h' | 'full_7d'`), `BfItemEntry`, `BfWarrantyOption`, `BfAccountSummary`, `BfAccountDetail`, `BfFacets`, `BfSearchParams`, `BfCredentials`.
   - Extend `CartDraftItem` & `CheckoutItemPayload` with optional `bf_account_id?: number`, `warranty_tier?: BfWarrantyTier`, `bf_account_code?: string`, `base_price_mmk?: number`.
   - Add `fetchBfFacets()`, `fetchBfAccounts(params)`, `fetchBfAccountDetail(accountId)`.
   - Add realistic mock Blox Fruits accounts (Lv.2800 God CDK Kitsune, Sanguine CDK, V4 Ready) in `mockApi.ts` so full UI QA runs cleanly under `?mock=1`.
2. **`src/components/BfItemIcon.tsx`:** Displays local WebP icon (`fruits/`, `styles/`, `weapons/`, `items/`) with rarity tint & clean fallback badge.
3. **`src/components/BloxFruitsVaultPage.tsx` (Reimagining BShop Screenshot #1 in AShop White/Grey + Blue):**
   - Top header: `< Back`, `Blox Fruits Vault` + live count pill (`170`), Help (`?`) sheet explaining how 1-of-1 accounts + warranties work, Cart shortcut icon with count badge.
   - Search input (`Search account, fruit, race, sword...` — English & Burmese placeholders).
   - Action row: **`Filters`** button (opens slide-up multi-select Filter Sheet: **Account Build**, **Fruits**, **Perm Fruits**, **Fighting Styles**, **Weapons / Swords**, **Accessories**, **Gamepasses**, **Race / V4 Ready / Full Gear**, **Min Level / Sea**, **Price Min–Max**) + **Sort select** (`Featured`, `Price: Low → High`, `Price: High → Low`, `Highest Value`, `Highest Level`, `Most Fragments`).
   - Horizontal quick-filter pills with live facet counts (`GOD CDK 144`, `SANGUINE CDK`, `V4 READY`, `KITSUNE`, etc.).
   - Scrollable 1-of-1 Account Cards on `#F4F5F7` (`var(--ashop-surface-alt)`) cards with crisp white inset pills (NO black/dark green card fills!):
     - Primary fruit WebP thumbnail + Title (`Lv.2800 God CDK · Kitsune`) + `AVAILABLE` emerald pill + Account code (`BF-...`).
     - Key metadata badges (`GOD CDK`, `Lv 2800 · Sea 3`).
     - Top highlight item chips with mini WebP icons (`Kitsune`, `Gas`, `Godhuman`, `CDK`, `Mirror Fractal`).
     - Footer: `Delivered with password · full access` + **`35,000 Ks >`** (plus subtle `24h Warranty available` tag).
   - `"Load More"` pagination button.
4. **`src/components/BloxFruitDetailSheet.tsx` (Reimagining BShop Screenshot #2 + 3-Tier Warranty):**
   - Header card: Fruit icon, title, account code, Level / Sea / Race / V4 status, **Fragments**, **Beli**, **Bounty**, and **Estimated Value (M)** stats strip.
   - 4 clean segmented tabs:
     - **`Fruits (N)`:** **ATE / EQUIPPED FRUIT** card (`ATE` blue pill), **PERM FRUITS**, and **STORED FRUITS** grouped strictly by rarity tier (**MYTHICAL** amber tint, **LEGENDARY** blue tint, **RARE** emerald tint, **UNCOMMON** teal tint, **COMMON** neutral grey) in a 2-column grid of crisp white cards with WebP icons.
     - **`Loadout (N)`:** Fighting Styles, Race & V4 Gear details, Gamepasses.
     - **`Armory (N)`:** Weapons / Swords, Guns, Accessories, Key Materials (`Mirror Fractal`, etc.) grouped by tier.
     - **`Protection & Info`:** Clear checklist explaining 1-of-1 delivery & changing password right after login.
   - **AShop Warranty Selector Card (Directly above sticky footer):**
     - **Option 1 — 24h Basic Warranty (`+10%`):** **AUTO-SELECTED BY DEFAULT** with subtle `Recommended` pill, showing exact `+X Ks` fee.
     - **Option 2 — 1-Week Full Protection (`+30%`):** Covers all issues for 7 days, showing exact `+X Ks` fee.
     - **Option 3 — No Warranty (`+0%`):** Standard as-is delivery, base retail price only.
   - **Sticky Footer Bar:** Live dynamically updated price (`base + selected warranty fee`), `1-of-1 · Up to 2 accounts per order`, **`Add to Cart`** button (and **`Buy Now`** quick checkout button).
5. **Updates to Existing Mini App Screens:**
   - `HomeTab.tsx`: Add **Blox Fruits Vault** featured card showing live `bf_available_count` and entry CTA (white/grey card + blue accent).
   - `CatalogTab.tsx`: Include **Blox Fruits** category card (`Accounts · Live Stock`) opening `BloxFruitsVaultPage`.
   - `CartTab.tsx`: Render `BLOXFRUIT` items nicely (fruit icon, title, selected warranty pill badge, dynamic total, enforce max 2 Blox Fruits accounts per order note).
   - `CheckoutSetupPage.tsx`: Skip Roblox username inputs for `BLOXFRUIT` items! Show each account's selected warranty tier (with quick option to toggle tier before locking Pay), `Use AShop Wallet` hybrid toggle, `Pay` button (creating 15-min hold or instant wallet buy).
   - `CheckoutModal.tsx`: Show **15-minute Hold Timer** banner cleanly when paying by KBZPay for `BLOXFRUIT` items (`Account reserved while you pay — expires in MM:SS`).
   - `OrderDetailSheet.tsx`: For completed `BLOXFRUIT` orders, render **Login Credentials Vault** (`Username` + masked `Password` with `Tap to Reveal` eye toggle + separate 1-tap `Copy Username` & `Copy Password` buttons) + **Warranty Status Card** (Active badge, exact `warranty_expires_at` countdown, or `Sold As-Is`), plus security reminder (`Change password & link email right now` in EN & MM).
   - `App.tsx`: Wire `bfVaultOpen`, `selectedBfAccountId`, Telegram `BackButton` stack priority, and cart duplicate-account guard (`no duplicate bf_account_id` + `max 2 BLOXFRUIT in cart`).

---

## 6. Verification, Testing & Staging Deployment Checklist

### Automated Backend Tests (`tests/test_bloxfruits_v1.py`)
1. `test_server_side_warranty_pricing_ignores_client_tampering`: Verify `none (+0%)`, `basic_24h (+10% ceil)`, and `full_7d (+30% ceil)` pricing calculation ignoring any client-submitted numbers.
2. `test_wallet_100pct_instant_buy_and_sold_rollback`: Verify 100% AShop Wallet debit → BShop `POST /orders` → credentials saved → order `COMPLETED`; plus if BShop raises `409 ACCOUNT_SOLD`, buyer's AShop Wallet is atomically refunded via `CHECKOUT_BF_FAILED_REFUND`.
3. `test_kpay_hold_lifecycle_and_two_account_rollback`: Verify `POST /holds` called on checkout create, hold #1 released via `DELETE /holds/{id}` if hold #2 fails, hold released on buyer cancel & expiry sweep.
4. `test_max_two_bf_accounts_and_no_duplicate_id`: Enforce `max 2` Blox Fruits accounts per checkout and reject duplicates.
5. `test_credential_privacy_in_list_tsv_and_png`: Verify `GET /orders` list, TSV exports, and PNG receipt image contain **zero** plaintext passwords; only `GET /orders/{id}` for the owning `tg_user_id` returns `bf_credentials`.
6. Re-run existing suites (`python tests/test_kpay_ocr.py` + `python tests/test_miniapp_v3.py`) to guarantee zero regressions.

### Staging Sandbox End-to-End Test
- Call BShop Staging sandbox `POST /api/wholesale/sandbox/blox-fruits/seed` (`preset='mixed'`, `count=5`) to populate realistic mock listings.
- Test listing/facets/filters, hold creation, forced expiration (`POST /sandbox/blox-fruits/holds/{id}/expire`), wallet instant purchase, and KBZPay slip approval end-to-end against Staging.

### Frontend Build & Playwright Mobile QA (`C:\ashopmyanmar\ashop-miniapp`)
- Run `npx tsc --noEmit` and `npm run build` (must exit `0`).
- Playwright audit at `390×844` (EN) & `360×780` (MM) under `?mock=1` covering:
  - Vault listing cards, Search, Filters sheet, Sort dropdown
  - Account Detail: tier-grouped Stored Fruits, Loadout, Armory tabs, default auto-selected **`24h Basic Warranty (+10%)`**, switching to `No Warranty` (`0%`) and `1-Week Full Protection` (`+30%`) updates footer price live
  - Cart & Checkout Setup (no Roblox username required, 2-account limit, Wallet toggle)
  - Order Detail Credential Vault (masked → reveal password → copy) & Warranty timer badge
  - Verify `0` console/page errors, `0` horizontal overflows, `0` broken images, and NO large black or dark-green cards.

### Staging-Only Deploy
- Package backend Python modules into `.tar.gz`, upload to `/home/ashop/ashopbot-staging`, restart `ashop-bot-staging`, verify `/api/health` + clean `journalctl`.
- Build frontend with `VITE_API_BASE=https://staging-api.ashopmyanmar.com`, upload `public/assets/bloxfruits` + `dist/` via `.tar.gz` to `/home/ashop/ashop-miniapp-staging`, verify `HTTP/2 200` on `https://staging-app.ashopmyanmar.com/`.

---

## 7. Top 10 Pitfalls the Next AI Must Avoid
1. **NEVER** create a BShop hold on Browse or Add to Cart — holds only happen inside `POST /api/miniapp/checkouts` (5-slot dealer limit + 5-min cooldown on release!).
2. **NEVER** release an unfinished 2-account checkout with Hold #1 dangling if Hold #2 fails — always `DELETE /holds/{first_id}` in `except` before returning error or debiting Wallet.
3. **NEVER** expose BShop `price_mmk` (your 15% wholesale cost) or `discount_percent` to customers in `miniapp_api.py`.
4. **NEVER** trust client-submitted prices or `warranty_fee_mmk` — always recompute from live BShop `retail_price_mmk` + server `bf_markup_mmk` + `warranty_tier`.
5. **NEVER** print Blox Fruits account passwords on PNG vouchers (`receipt_gen.py`), TSV exports, public group notifications, or list APIs.
6. **NEVER** trigger `GROUP` stock deduction or Robux auto-delivery logic for `method == "BLOXFRUIT"`.
7. **NEVER** send `X-Wholesale-Secret` on read-only BShop endpoints (`GET /facets`, `/values`, `/accounts`, `/accounts/{id}`, `/holds`, list `/orders`).
8. **NEVER** use the same `idx_wallet_ledger_idemp` `ref_id` for two different items refunded inside the same checkout — use `f"{checkout_id}:BF:{account_id}"`.
9. **NEVER** invent BShop JSON field names before running Phase 0 against live/staging `/accounts` & `/facets` to confirm exact keys.
10. **NEVER** deploy to `/home/ashop/ashopbot` or `/home/ashop/ashop-miniapp` (Production) — always Staging first!
