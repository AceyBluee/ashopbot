import asyncio
import base64
import html
import io
import os
import httpx
from playwright.async_api import async_playwright, Browser, Playwright

# Workspace base
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Persistent Playwright browser instance across orders
_playwright: Playwright | None = None
_browser: Browser | None = None
_browser_lock = asyncio.Lock()
_browser_loop = None

# In-memory avatar base64 cache to ensure sub-300ms renders
_avatar_cache: dict[str, str] = {}

async def get_browser() -> Browser:
    """Lazily initializes and maintains a single headless Chromium instance."""
    global _playwright, _browser, _browser_loop
    current_loop = asyncio.get_running_loop()
    if _browser and _browser.is_connected() and _browser_loop == current_loop:
        return _browser

    async with _browser_lock:
        if _browser and _browser.is_connected() and _browser_loop == current_loop:
            return _browser

        if _browser:
            try:
                await _browser.close()
            except Exception:
                pass
            _browser = None

        if _playwright:
            try:
                await _playwright.stop()
            except Exception:
                pass
            _playwright = None

        _playwright = await async_playwright().start()
        _browser = await _playwright.chromium.launch(
            headless=True,
            args=[
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--font-render-hinting=medium",
            ],
        )
        _browser_loop = current_loop
        return _browser

async def cleanup_receipt_engine():
    """Cleanup hook to gracefully close the persistent browser on bot shutdown."""
    global _browser, _playwright, _browser_loop
    async with _browser_lock:
        if _browser:
            try:
                await _browser.close()
            except Exception:
                pass
            _browser = None
        if _playwright:
            try:
                await _playwright.stop()
            except Exception:
                pass
            _playwright = None
        _browser_loop = None

close_browser = cleanup_receipt_engine


async def fetch_roblox_avatar_b64(username: str) -> str | None:
    """Fetches high-res Roblox avatar headshot as base64 data URI (cached)."""
    if not username or username == "N/A":
        return None
    clean_user = username.split(":")[0].strip().lstrip("@")
    if not clean_user:
        return None

    if clean_user.lower() in _avatar_cache:
        return _avatar_cache[clean_user.lower()]

    async with httpx.AsyncClient(timeout=3.0) as client:
        try:
            r_user = await client.post(
                "https://users.roblox.com/v1/usernames/users",
                json={"usernames": [clean_user], "excludeBannedUsers": False},
            )
            if r_user.status_code != 200:
                _avatar_cache[clean_user.lower()] = None
                return None
            data = r_user.json().get("data", [])
            if not data:
                _avatar_cache[clean_user.lower()] = None
                return None
            user_id = data[0]["id"]

            r_thumb = await client.get(
                f"https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds={user_id}&size=420x420&format=Png&isCircular=false"
            )
            if r_thumb.status_code != 200:
                _avatar_cache[clean_user.lower()] = None
                return None
            thumb_data = r_thumb.json().get("data", [])
            if not thumb_data or not thumb_data[0].get("imageUrl"):
                _avatar_cache[clean_user.lower()] = None
                return None

            img_url = thumb_data[0]["imageUrl"]
            r_img = await client.get(img_url)
            if r_img.status_code == 200:
                b64 = base64.b64encode(r_img.content).decode("ascii")
                data_uri = f"data:image/png;base64,{b64}"
                _avatar_cache[clean_user.lower()] = data_uri
                return data_uri
        except Exception as e:
            print(f"[AVATAR FETCH ERROR for {clean_user}]: {e}")
    _avatar_cache[clean_user.lower()] = None
    return None

def _parse_accounts_list(roblox_user: str, total_robux: int) -> list[tuple[str, int]]:
    """Parses accounts format 'u1:200, u2:300' or single user string."""
    if ":" in roblox_user and ("," in roblox_user or "\n" in roblox_user):
        sep = "," if "," in roblox_user else "\n"
        accounts = []
        for part in roblox_user.split(sep):
            part = part.strip()
            if ":" in part:
                u, a = part.split(":", 1)
                clean_a = "".join(c for c in a if c.isdigit())
                if clean_a:
                    accounts.append((u.strip().lstrip("@"), int(clean_a)))
        if accounts:
            return accounts
    return [(roblox_user.strip().lstrip("@"), total_robux)]


SVG_ROBUX = (
    '<svg class="rbx-icon" viewBox="0 0 100 100" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<path d="M50 5 L89 27.5 L89 72.5 L50 95 L11 72.5 L11 27.5 Z" fill="#0f172a"/>'
    '<rect x="36" y="36" width="28" height="28" rx="4" transform="rotate(45 50 50)" fill="#38bdf8"/>'
    '</svg>'
)

SVG_LOGO_MARK = (
    '<svg class="logo-mark" viewBox="0 0 32 32" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<rect width="32" height="32" rx="8" fill="url(#logo-grad)"/>'
    '<path d="M16 6L24 16L16 26L8 16L16 6Z" fill="white" fill-opacity="0.95"/>'
    '<circle cx="16" cy="16" r="3" fill="#0284c7"/>'
    '<defs>'
    '<linearGradient id="logo-grad" x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">'
    '<stop stop-color="#38bdf8"/>'
    '<stop offset="1" stop-color="#0284c7"/>'
    '</linearGradient>'
    '</defs>'
    '</svg>'
)

SVG_DEFAULT_AVATAR = (
    '<svg class="def-avatar" viewBox="0 0 100 100" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<circle cx="50" cy="50" r="50" fill="#0f172a"/>'
    '<path d="M50 20 L76 35 L76 65 L50 80 L24 65 L24 35 Z" fill="#38bdf8" fill-opacity="0.3"/>'
    '<text x="50" y="58" font-family="\'JetBrains Mono\', monospace" font-size="28" font-weight="800" fill="#bae6fd" text-anchor="middle">R$</text>'
    '</svg>'
)


CSS_STYLES = """
@import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@500;600;700;800&family=Outfit:wght@500;600;700;800;900&display=swap');
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
    margin: 0; padding: 0; background: transparent;
    font-family: 'Outfit', system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
    -webkit-font-smoothing: antialiased;
}
.receipt-card {
    width: 900px;
    background: radial-gradient(#38bdf8 0.75px, transparent 0.75px), linear-gradient(135deg, #f0f9ff 0%, #e0f2fe 50%, #dbeafe 100%);
    background-size: 14px 14px, 100% 100%;
    border-radius: 24px;
    border: 1.5px solid rgba(255, 255, 255, 0.9);
    box-shadow: 0 4px 6px -1px rgba(15, 23, 42, 0.05), 0 20px 25px -5px rgba(56, 189, 248, 0.16), 0 0 0 1px rgba(186, 230, 253, 0.6);
    padding: 22px 28px 16px 28px;
    position: relative;
    overflow: hidden;
}
.header { display: flex; align-items: center; justify-content: space-between; }
.brand { display: flex; align-items: center; gap: 10px; }
.logo-mark { width: 32px; height: 32px; filter: drop-shadow(0 2px 4px rgba(2, 132, 199, 0.3)); }
.brand-title {
    font-size: 24px; font-weight: 900; letter-spacing: 0.14em;
    color: #0f172a; line-height: 1; text-transform: uppercase;
}
.brand-subtitle {
    font-size: 9px; font-weight: 700; letter-spacing: 0.16em;
    color: #0284c7; text-transform: uppercase; margin-top: 3px;
}
.status-badge {
    display: inline-flex; align-items: center; gap: 8px;
    padding: 6px 16px; border-radius: 9999px;
    font-size: 12px; font-weight: 800; letter-spacing: 0.08em;
    text-transform: uppercase;
}
.badge-pending { background: #fef3c7; color: #b45309; border: 1.5px solid #f59e0b; box-shadow: 0 2px 8px rgba(245, 158, 11, 0.2); }
.badge-completed { background: #d1fae5; color: #047857; border: 1.5px solid #10b981; box-shadow: 0 2px 8px rgba(16, 185, 129, 0.2); }
.badge-onhold { background: #fee2e2; color: #b91c1c; border: 1.5px solid #ef4444; box-shadow: 0 2px 8px rgba(239, 68, 68, 0.2); }
.badge-dot { width: 8px; height: 8px; border-radius: 50%; }
.badge-pending .badge-dot { background: #f59e0b; }
.badge-completed .badge-dot { background: #10b981; }
.badge-onhold .badge-dot { background: #ef4444; }

.single-body { display: flex; align-items: center; gap: 24px; margin: 16px 0 14px 0; }
.avatar-wrap { position: relative; width: 136px; height: 136px; flex-shrink: 0; }
.avatar-img, .def-avatar {
    width: 136px; height: 136px; border-radius: 50%; object-fit: cover;
    box-shadow: 0 8px 18px -2px rgba(14, 165, 233, 0.28);
}
.ring-pending { border: 4px solid #38bdf8; }
.ring-completed { border: 4px solid #10b981; }
.ring-onhold { border: 4px solid #ef4444; filter: grayscale(40%) contrast(90%) opacity(85%); }

.main-content { flex: 1; min-width: 0; }
.username-label {
    font-size: 26px; font-weight: 800; color: #0f172a;
    letter-spacing: -0.01em; margin-bottom: 8px;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.pill-container {
    display: inline-flex; align-items: center;
    background: #ffffff;
    border: 1.5px solid #bae6fd;
    border-radius: 18px;
    padding: 10px 24px;
    box-shadow: 0 6px 16px -2px rgba(14, 165, 233, 0.12), inset 0 1px 0 rgba(255, 255, 255, 0.9);
    gap: 18px;
}
.rbx-section { display: flex; align-items: center; gap: 10px; }
.rbx-icon { width: 34px; height: 34px; flex-shrink: 0; }
.rbx-val { font-family: 'JetBrains Mono', monospace; font-size: 32px; font-weight: 800; color: #0f172a; }
.pill-divider { width: 1.5px; height: 32px; background: #cbd5e1; }
.price-val { font-family: 'JetBrains Mono', monospace; font-size: 24px; font-weight: 700; color: #334155; }
.price-curr { font-size: 15px; font-weight: 700; color: #0284c7; margin-left: 4px; }
"""


CSS_STYLES += """
.multi-body { margin: 12px 0 10px 0; }
.multi-list { display: flex; flex-direction: column; gap: 6px; }
.multi-row {
    display: flex; align-items: center; justify-content: space-between;
    background: #ffffff; border: 1.5px solid #bae6fd; border-radius: 12px;
    padding: 6px 16px; box-shadow: 0 2px 6px rgba(14, 165, 233, 0.08);
}
.multi-user-side { display: flex; align-items: center; gap: 10px; }
.multi-thumb, .multi-def-thumb {
    width: 28px; height: 28px; border-radius: 50%; object-fit: cover;
    border: 1.5px solid #38bdf8;
}
.multi-uname { font-size: 16px; font-weight: 800; color: #0f172a; }
.multi-amt-side { display: flex; align-items: center; gap: 6px; }
.multi-amt-val { font-family: 'JetBrains Mono', monospace; font-size: 16px; font-weight: 800; color: #0284c7; }
.summary-bar {
    margin-top: 8px; background: #0f172a; border-radius: 14px;
    padding: 9px 18px; text-align: center; color: #f8fafc;
    font-family: 'JetBrains Mono', monospace; font-size: 17px; font-weight: 800;
    box-shadow: 0 4px 12px rgba(15, 23, 42, 0.18);
    letter-spacing: 0.03em;
}
.summary-highlight { color: #38bdf8; }
.footer {
    margin-top: 12px; padding-top: 10px; border-top: 1px dashed #94a3b8;
    display: flex; flex-direction: column; gap: 5px;
}
.ref-row {
    font-family: 'JetBrains Mono', monospace; font-size: 12.5px;
    font-weight: 700; color: #475569; letter-spacing: 0.02em;
}
.disclaimer {
    font-size: 10.5px; font-weight: 500; color: #64748b;
    line-height: 1.35; letter-spacing: -0.01em;
}
"""


async def _build_receipt_html(
    ref_id: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    status: str = "PENDING",
) -> str:
    status_upper = status.upper().replace("-", "_").strip()
    is_hold = status_upper in ("ON_HOLD", "HOLD", "FAILED")
    is_completed = status_upper == "COMPLETED"

    if is_hold:
        badge_cls = "badge-onhold"
        badge_txt = "ORDER ON-HOLD"
        ring_cls = "ring-onhold"
    elif is_completed:
        badge_cls = "badge-completed"
        badge_txt = "ORDER COMPLETED"
        ring_cls = "ring-completed"
    else:
        badge_cls = "badge-pending"
        badge_txt = "ORDER PENDING"
        ring_cls = "ring-pending"

    clean_ref = ref_id.strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    accounts = _parse_accounts_list(roblox_user, robux_amount)

    if len(accounts) == 1:
        uname = accounts[0][0]
        av_uri = await fetch_roblox_avatar_b64(uname)
        if av_uri:
            av_html = f'<img class="avatar-img {ring_cls}" src="{av_uri}" alt="{html.escape(uname)}"/>'
        else:
            av_html = SVG_DEFAULT_AVATAR

        body_html = f"""
        <div class="single-body">
            <div class="avatar-wrap">
                {av_html}
            </div>
            <div class="main-content">
                <div class="username-label">@{html.escape(uname)}</div>
                <div class="pill-container">
                    <div class="rbx-section">
                        {SVG_ROBUX}
                        <span class="rbx-val">{robux_amount:,} R$</span>
                    </div>
                    <div class="pill-divider"></div>
                    <div class="price-section">
                        <span class="price-val">{sale_price:,}</span>
                        <span class="price-curr">MMK</span>
                    </div>
                </div>
            </div>
        </div>
        """
    else:
        rows_html = []
        for uname, amt in accounts:
            av_uri = await fetch_roblox_avatar_b64(uname)
            if av_uri:
                thumb = f'<img class="multi-thumb" src="{av_uri}" alt="{html.escape(uname)}"/>'
            else:
                thumb = f'<div class="multi-def-thumb" style="display:flex;align-items:center;justify-content:center;background:#0f172a;color:#bae6fd;font-size:10px;font-weight:800;">R$</div>'

            rows_html.append(f"""
            <div class="multi-row">
                <div class="multi-user-side">
                    {thumb}
                    <span class="multi-uname">@{html.escape(uname)}</span>
                </div>
                <div class="multi-amt-side">
                    <span class="multi-amt-val">{amt:,} R$</span>
                </div>
            </div>
            """)

        total_robux_calc = sum(a[1] for a in accounts)
        body_html = f"""
        <div class="multi-body">
            <div class="multi-list">
                {''.join(rows_html)}
            </div>
            <div class="summary-bar">
                <span class="summary-highlight">TOTAL:</span> {total_robux_calc:,} R$ &nbsp;•&nbsp; {sale_price:,} MMK
            </div>
        </div>
        """


    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
{CSS_STYLES}
</style>
</head>
<body>
<div class="receipt-card">
    <div class="header">
        <div class="brand">
            {SVG_LOGO_MARK}
            <div>
                <div class="brand-title">ASHOP</div>
                <div class="brand-subtitle">DIGITAL VOUCHER</div>
            </div>
        </div>
        <div class="status-badge {badge_cls}">
            <span class="badge-dot"></span>
            <span>{badge_txt}</span>
        </div>
    </div>
    {body_html}
    <div class="footer">
        <div class="ref-row">REF: {html.escape(clean_ref)}</div>
        <div class="disclaimer">This digital voucher only means you paid for the product, NOT whether you are eligible to receive the product.</div>
    </div>
</div>
</body>
</html>"""

async def generate_order_receipt_image(
    ref_id: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    status: str = "PENDING",
    method: str = "PLUS"
) -> io.BytesIO:
    """Renders high-craft receipt card at 2x retina resolution using persistent Chromium."""
    html_content = await _build_receipt_html(
        ref_id=ref_id,
        roblox_user=roblox_user,
        robux_amount=robux_amount,
        sale_price=sale_price,
        status=status,
    )

    browser = await get_browser()
    context = await browser.new_context(
        viewport={"width": 900, "height": 700},
        device_scale_factor=2
    )
    page = await context.new_page()
    try:
        await page.set_content(html_content, wait_until="domcontentloaded")
        card_el = await page.query_selector(".receipt-card")
        if card_el:
            png_bytes = await card_el.screenshot(type="png")
        else:
            png_bytes = await page.screenshot(type="png")
    finally:
        await page.close()
        await context.close()

    out_io = io.BytesIO(png_bytes)
    out_io.seek(0)
    return out_io
