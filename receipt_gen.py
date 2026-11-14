import asyncio
import base64
from datetime import datetime, timezone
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
_avatar_cache: dict[str, str | None] = {}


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


def _get_logo_data_uri() -> str:
    """Returns base64 data URI for the extracted AShop logo."""
    logo_path = os.path.join(BASE_DIR, "assets", "ashop_logo_trans.png")
    if os.path.exists(logo_path):
        try:
            with open(logo_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
                return f"data:image/png;base64,{b64}"
        except Exception:
            pass
    return ""


# Crisp 2D flat black Robux hexagon icon with genuine transparent cutout
SVG_ROBUX = (
    '<svg class="rbx-svg" viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg">'
    '<polygon points="60,8 105,34 105,86 60,112 15,86 15,34" '
    'fill="none" stroke="#0F172A" stroke-width="11" stroke-linejoin="round"/>'
    '<path fill-rule="evenodd" clip-rule="evenodd" fill="#0F172A" '
    'd="M60 22 L93 41 L93 79 L60 98 L27 79 L27 41 Z M48 48 H72 V72 H48 Z"/>'
    '</svg>'
)

SVG_ROBUX_SM = (
    '<svg class="rbx-svg-sm" viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg">'
    '<polygon points="60,8 105,34 105,86 60,112 15,86 15,34" '
    'fill="none" stroke="#0F172A" stroke-width="12" stroke-linejoin="round"/>'
    '<path fill-rule="evenodd" clip-rule="evenodd" fill="#0F172A" '
    'd="M60 22 L93 41 L93 79 L60 98 L27 79 L27 41 Z M48 48 H72 V72 H48 Z"/>'
    '</svg>'
)

SVG_DEFAULT_AVATAR = (
    '<svg class="def-avatar" viewBox="0 0 100 100" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<circle cx="50" cy="50" r="50" fill="#1E293B"/>'
    '<path d="M50 20 L76 35 L76 65 L50 80 L24 65 L24 35 Z" fill="#38BDF8" fill-opacity="0.25"/>'
    '<text x="50" y="59" font-family="\'JetBrains Mono\', monospace" font-size="28" font-weight="800" fill="#E0F2FE" text-anchor="middle">R$</text>'
    '</svg>'
)


CSS_STYLES = """
@import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@500;600;700;800&family=Outfit:wght@500;600;700;800;900&display=swap');
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
    margin: 0;
    padding: 0;
    background: transparent;
    font-family: 'Outfit', system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
    -webkit-font-smoothing: antialiased;
}
.receipt-card {
    width: 750px;
    min-height: 318px;
    background: linear-gradient(135deg, #E8F4FD 0%, #D9EEFC 48%, #CBE6FA 100%);
    border-radius: 22px;
    border: 2px solid #86B6DC;
    padding: 20px 26px 14px 26px;
    position: relative;
    overflow: hidden;
}
.inner-border {
    position: absolute;
    inset: 4px;
    border-radius: 17px;
    border: 2px solid rgba(255, 255, 255, 0.92);
    pointer-events: none;
    z-index: 3;
}
.grain-overlay {
    position: absolute;
    inset: 0;
    background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 200 200' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.85' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E");
    opacity: 0.025;
    pointer-events: none;
    z-index: 1;
}
.bg-art {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 1;
}
.content-layer {
    position: relative;
    z-index: 2;
    min-height: 280px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}
.header {
    display: flex;
    align-items: center;
    justify-content: space-between;
}
.brand {
    display: flex;
    align-items: center;
}
.brand-logo {
    height: 34px;
    object-fit: contain;
}
.status-badge {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 6px 18px;
    border-radius: 9999px;
    font-size: 12.5px;
    font-weight: 700;
    letter-spacing: 0.05em;
    text-transform: uppercase;
}
.badge-completed {
    background: #B8EBD0;
    color: #1E563B;
}
.badge-partial {
    background: #BAE6FD;
    color: #0369A1;
}
.badge-pending {
    background: #FDE68A;
    color: #78350F;
}
.badge-onhold {
    background: #FECACA;
    color: #7F1D1D;
}
.badge-star {
    font-size: 13px;
    line-height: 1;
    opacity: 0.85;
}

.single-body {
    display: flex;
    align-items: center;
    gap: 24px;
    margin: 10px 0 8px 0;
}
.avatar-container {
    position: relative;
    width: 138px;
    height: 138px;
    flex-shrink: 0;
    display: flex;
    align-items: center;
    justify-content: center;
}
.starry-ring-svg {
    position: absolute;
    inset: 0;
    width: 138px;
    height: 138px;
    pointer-events: none;
    z-index: 2;
}
.avatar-img, .def-avatar {
    width: 108px;
    height: 108px;
    border-radius: 50%;
    object-fit: cover;
    z-index: 1;
}
.ring-onhold-filter {
    filter: grayscale(45%) contrast(90%) opacity(82%);
}

.main-content {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 10px;
}
.user-row {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 12px;
}
.username-label {
    font-size: 27px;
    font-weight: 800;
    color: #243342;
    letter-spacing: -0.015em;
    line-height: 1.1;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.doc-type-label {
    font-size: 15.5px;
    font-weight: 500;
    letter-spacing: 0.08em;
    color: #36495E;
    text-transform: uppercase;
    flex-shrink: 0;
}
.amount-card {
    width: 100%;
    display: flex;
    align-items: center;
    background: rgba(255, 255, 255, 0.88);
    border: 1.5px solid #FFFFFF;
    border-radius: 16px;
    padding: 12px 16px;
    box-shadow: 0 2px 10px rgba(125, 168, 206, 0.14);
}
.col-half {
    flex: 1;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 4px;
}
.rbx-row {
    display: flex;
    align-items: center;
    gap: 9px;
}
.rbx-svg {
    width: 28px;
    height: 28px;
    flex-shrink: 0;
}
.rbx-svg-sm {
    width: 18px;
    height: 18px;
    flex-shrink: 0;
}
.rbx-val {
    font-size: 28px;
    font-weight: 800;
    color: #0F172A;
    line-height: 1;
    letter-spacing: -0.01em;
}
.price-val {
    font-size: 28px;
    font-weight: 800;
    color: #0F172A;
    line-height: 1;
    letter-spacing: -0.01em;
}
.col-caption {
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.08em;
    color: #475569;
    text-transform: uppercase;
}
.dotted-divider {
    border-left: 2px dashed #94A3B8;
    height: 52px;
    margin: 0 8px;
}
.ref-row {
    font-family: 'JetBrains Mono', monospace;
    font-size: 13.5px;
    font-weight: 600;
    color: #1E293B;
    letter-spacing: 0.03em;
    padding-left: 2px;
}

.multi-body {
    margin: 10px 0 8px 0;
    display: flex;
    flex-direction: column;
    gap: 7px;
}
.multi-top-bar {
    display: flex;
    justify-content: space-between;
    align-items: center;
}
.multi-list {
    display: flex;
    flex-direction: column;
    gap: 5px;
}
.multi-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    background: rgba(255, 255, 255, 0.88);
    border: 1px solid #FFFFFF;
    border-radius: 12px;
    padding: 6px 14px;
}
.multi-user-side {
    display: flex;
    align-items: center;
    gap: 9px;
}
.multi-thumb, .multi-def-thumb {
    width: 26px;
    height: 26px;
    border-radius: 50%;
    object-fit: cover;
    border: 1.5px solid #5C768D;
}
.multi-uname {
    font-size: 15px;
    font-weight: 800;
    color: #243342;
}
.multi-amt-side {
    display: flex;
    align-items: center;
    gap: 6px;
}
.multi-amt-val {
    font-size: 15.5px;
    font-weight: 800;
    color: #0F172A;
}
.summary-bar {
    background: rgba(255, 255, 255, 0.92);
    border: 1.5px solid #FFFFFF;
    border-radius: 12px;
    padding: 8px 16px;
    text-align: center;
    color: #0F172A;
    font-size: 15px;
    font-weight: 800;
    letter-spacing: 0.03em;
}
.summary-highlight {
    color: #2B6CB0;
}

.footer {
    margin-top: 6px;
    padding-top: 9px;
    border-top: 2px dashed rgba(125, 168, 206, 0.6);
    text-align: center;
}
.disclaimer {
    font-size: 11px;
    font-weight: 500;
    color: #1E293B;
    line-height: 1.3;
}
"""


def _build_starry_ring_svg(ring_stroke: str) -> str:
    """Renders the 2D double-circle starry ornamental frame around the avatar."""
    star_coords = [
        (69, 6),    # top
        (114, 24),  # top-right
        (132, 69),  # right
        (114, 114), # bottom-right
        (69, 132),  # bottom
        (24, 114),  # bottom-left
        (6, 69),    # left
        (24, 24),   # top-left
    ]
    stars_svg = []
    for cx, cy in star_coords:
        stars_svg.append(
            f'<g transform="translate({cx},{cy})">'
            '<polygon points="0,-5.5 1.6,-1.8 5.5,-1.4 2.5,1.2 3.4,5.0 0,2.9 -3.4,5.0 -2.5,1.2 -5.5,-1.4 -1.6,-1.8" '
            'fill="#DCEEFB" stroke="#4A637A" stroke-width="1.1" stroke-linejoin="round"/>'
            '</g>'
        )

    dot_angles = [22.5, 67.5, 112.5, 157.5, 202.5, 247.5, 292.5, 337.5]
    import math
    dots_svg = []
    for deg in dot_angles:
        for offset in (-3.2, 3.2):
            rad = math.radians(deg + offset)
            dx = 69 + 59.5 * math.cos(rad)
            dy = 69 + 59.5 * math.sin(rad)
            dots_svg.append(f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="1.15" fill="#4A637A"/>')

    return (
        '<svg class="starry-ring-svg" viewBox="0 0 138 138" xmlns="http://www.w3.org/2000/svg">'
        '<circle cx="69" cy="69" r="63" fill="none" stroke="#5C768D" stroke-width="1.4"/>'
        f'<circle cx="69" cy="69" r="56" fill="none" stroke="{ring_stroke}" stroke-width="2.2"/>'
        f'{"".join(dots_svg)}'
        f'{"".join(stars_svg)}'
        '</svg>'
    )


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
    is_partial = "PARTIAL" in status_upper

    if is_hold:
        badge_cls = "badge-onhold"
        badge_txt = "ORDER ON-HOLD"
        ring_stroke = "#DC2626"
        av_filter = "ring-onhold-filter"
    elif is_completed:
        badge_cls = "badge-completed"
        badge_txt = "ORDER COMPLETED"
        ring_stroke = "#4A637A"
        av_filter = ""
    elif is_partial:
        badge_cls = "badge-partial"
        badge_txt = "PARTIAL DELIVERY"
        ring_stroke = "#0284C7"
        av_filter = ""
    else:
        badge_cls = "badge-pending"
        badge_txt = "ORDER PENDING"
        ring_stroke = "#0284C7"
        av_filter = ""

    clean_ref = ref_id.strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    accounts = _parse_accounts_list(roblox_user, robux_amount)
    ring_svg = _build_starry_ring_svg(ring_stroke)

    if len(accounts) == 1:
        uname = accounts[0][0]
        av_uri = await fetch_roblox_avatar_b64(uname)
        if av_uri:
            av_html = f'<img class="avatar-img {av_filter}" src="{av_uri}" alt="{html.escape(uname)}"/>'
        else:
            av_html = SVG_DEFAULT_AVATAR

        body_html = f"""
        <div class="single-body">
            <div class="avatar-container">
                {ring_svg}
                {av_html}
            </div>
            <div class="main-content">
                <div class="user-row">
                    <div class="username-label">@{html.escape(uname)}</div>
                    <div class="doc-type-label">DIGITAL VOUCHER</div>
                </div>
                <div class="amount-card">
                    <div class="col-half">
                        <div class="rbx-row">
                            {SVG_ROBUX}
                            <span class="rbx-val">{robux_amount:,} R$</span>
                        </div>
                        <span class="col-caption">QUANTITY</span>
                    </div>
                    <div class="dotted-divider"></div>
                    <div class="col-half">
                        <div class="price-val">{sale_price:,} MMK</div>
                        <span class="col-caption">PRICE</span>
                    </div>
                </div>
                <div class="ref-row">REF: {html.escape(clean_ref)}</div>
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
                thumb = '<div class="multi-def-thumb" style="display:flex;align-items:center;justify-content:center;background:#1E293B;color:#E0F2FE;font-size:10px;font-weight:800;">R$</div>'

            rows_html.append(f"""
            <div class="multi-row">
                <div class="multi-user-side">
                    {thumb}
                    <span class="multi-uname">@{html.escape(uname)}</span>
                </div>
                <div class="multi-amt-side">
                    {SVG_ROBUX_SM}
                    <span class="multi-amt-val">{amt:,} R$</span>
                </div>
            </div>
            """)

        total_robux_calc = sum(a[1] for a in accounts)
        body_html = f"""
        <div class="multi-body">
            <div class="multi-top-bar">
                <div class="ref-row">REF: {html.escape(clean_ref)}</div>
                <div class="doc-type-label" style="font-size:13px;">DIGITAL VOUCHER</div>
            </div>
            <div class="multi-list">
                {''.join(rows_html)}
            </div>
            <div class="summary-bar">
                <span class="summary-highlight">TOTAL:</span> {total_robux_calc:,} R$ &nbsp;•&nbsp; {sale_price:,} MMK
            </div>
        </div>
        """

    logo_uri = _get_logo_data_uri()
    if logo_uri:
        logo_html = f'<img class="brand-logo" src="{logo_uri}" alt="ASHOP"/>'
        wm_nodes = (
            f'<image href="{logo_uri}" x="12" y="68" width="145" height="52" opacity="0.045" transform="rotate(-18 84 94)"/>'
            f'<image href="{logo_uri}" x="265" y="12" width="165" height="58" opacity="0.06" transform="rotate(-18 347 41)"/>'
            f'<image href="{logo_uri}" x="565" y="218" width="165" height="58" opacity="0.06" transform="rotate(-18 647 247)"/>'
        )
    else:
        logo_html = '<span style="font-family:\'Outfit\',sans-serif;font-size:26px;font-weight:900;letter-spacing:0.06em;color:#1E293B;">ASHOP</span>'
        wm_nodes = (
            '<text x="275" y="55" font-family="Outfit, sans-serif" font-weight="900" font-size="38" fill="#1E293B" opacity="0.05" transform="rotate(-18 330 45)">ASHOP</text>'
            '<text x="570" y="255" font-family="Outfit, sans-serif" font-weight="900" font-size="38" fill="#1E293B" opacity="0.05" transform="rotate(-18 625 245)">ASHOP</text>'
        )

    wave_paths = []
    for i in range(9):
        dy = i * 5.5
        wave_paths.append(
            f'<path d="M 380 {18+dy} C 470 {48+dy}, 550 {-12+dy}, 650 {38+dy} S 730 {58+dy}, 765 {32+dy}" '
            'stroke="rgba(255, 255, 255, 0.45)" stroke-width="1.1" fill="none"/>'
        )
        wave_paths.append(
            f'<path d="M -15 {195+dy} C 65 {165+dy}, 145 {225+dy}, 235 {185+dy}" '
            'stroke="rgba(255, 255, 255, 0.38)" stroke-width="1.1" fill="none"/>'
        )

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
    <div class="inner-border"></div>
    <div class="grain-overlay"></div>
    <svg class="bg-art" viewBox="0 0 750 318" xmlns="http://www.w3.org/2000/svg">
        {''.join(wave_paths)}
        {wm_nodes}
        <!-- Crisp white 4-point frost sparkles -->
        <path d="M510 36 Q510 48 522 48 Q510 48 510 60 Q510 48 498 48 Q510 48 510 36 Z" fill="#FFFFFF" opacity="0.9"/>
        <path d="M224 72 Q224 80 232 80 Q224 80 224 88 Q224 80 216 80 Q224 80 224 72 Z" fill="#FFFFFF" opacity="0.85"/>
        <path d="M200 102 Q200 108 206 108 Q200 108 200 114 Q200 108 194 108 Q200 108 200 102 Z" fill="#FFFFFF" opacity="0.75"/>
        <path d="M58 242 Q58 252 68 252 Q58 252 58 262 Q58 252 48 252 Q58 252 58 242 Z" fill="#FFFFFF" opacity="0.85"/>
        <path d="M36 212 Q36 217 41 217 Q36 217 36 222 Q36 217 31 217 Q36 217 36 212 Z" fill="#FFFFFF" opacity="0.7"/>
        <path d="M26 172 Q26 176 30 176 Q26 176 26 180 Q26 176 22 176 Q26 176 26 172 Z" fill="#FFFFFF" opacity="0.65"/>
        <!-- Subtle outlined frost diamond sparkles -->
        <path d="M600 72 Q600 77 605 77 Q600 77 600 82 Q600 77 595 77 Q600 77 600 72 Z" fill="none" stroke="#93B8D8" stroke-width="1"/>
        <path d="M715 76 Q715 82 721 82 Q715 82 715 88 Q715 82 709 82 Q715 82 715 76 Z" fill="none" stroke="#93B8D8" stroke-width="1"/>
        <path d="M668 82 Q668 85 671 85 Q668 85 668 88 Q668 85 665 85 Q668 85 668 82 Z" fill="#FFFFFF" opacity="0.8"/>
        <circle cx="435" cy="96" r="2" fill="#FFFFFF" opacity="0.85"/>
        <circle cx="412" cy="84" r="1.5" fill="#7DA8CE" opacity="0.6"/>
        <circle cx="176" cy="238" r="2" fill="#FFFFFF" opacity="0.8"/>
    </svg>
    <div class="content-layer">
        <div class="header">
            <div class="brand">
                {logo_html}
            </div>
            <div class="status-badge {badge_cls}">
                <span>{badge_txt}</span>
                <span class="badge-star">✧</span>
            </div>
        </div>
        {body_html}
        <div class="footer">
            <div class="disclaimer">This digital voucher only means you paid for the product, NOT whether you are eligible to receive the product.</div>
        </div>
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
    method: str = "PLUS",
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
        viewport={"width": 780, "height": 500},
        device_scale_factor=2,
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


def _format_compact_num(n: int | None) -> str:
    if n is None:
        return "N/A"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


async def fetch_roblox_profile(username: str) -> dict | None:
    """Fetches public Roblox user details, stats, and full-body avatar base64."""
    clean_user = username.strip().lstrip("@")
    if not clean_user:
        return None

    async with httpx.AsyncClient(timeout=5.0) as client:
        # 1. Resolve username -> user ID
        r_lookup = await client.post(
            "https://users.roblox.com/v1/usernames/users",
            json={"usernames": [clean_user], "excludeBannedUsers": False},
        )
        if r_lookup.status_code != 200:
            return None
        users_data = r_lookup.json().get("data", [])
        if not users_data:
            return None

        base_info = users_data[0]
        user_id = base_info["id"]

        # 2. Fetch profile info, friends, followers, and full-body avatar concurrently
        r_info, r_friends, r_followers, r_avatar = await asyncio.gather(
            client.get(f"https://users.roblox.com/v1/users/{user_id}"),
            client.get(f"https://friends.roblox.com/v1/users/{user_id}/friends/count"),
            client.get(f"https://friends.roblox.com/v1/users/{user_id}/followers/count"),
            client.get(
                f"https://thumbnails.roblox.com/v1/users/avatar?userIds={user_id}&size=352x352&format=Png&isCircular=false"
            ),
            return_exceptions=True,
        )

        info_json = r_info.json() if not isinstance(r_info, Exception) and r_info.status_code == 200 else {}
        friends_cnt = (
            r_friends.json().get("count")
            if not isinstance(r_friends, Exception) and r_friends.status_code == 200
            else None
        )
        followers_cnt = (
            r_followers.json().get("count")
            if not isinstance(r_followers, Exception) and r_followers.status_code == 200
            else None
        )

        # Parse join date & account age
        created_raw = info_json.get("created", "")
        joined_str = "Unknown"
        age_str = ""
        if created_raw:
            try:
                dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                joined_str = dt.strftime("%b %d, %Y")
                days = (datetime.now(timezone.utc) - dt).days
                if days >= 365:
                    age_str = f"{days // 365}y {(days % 365) // 30}m"
                else:
                    age_str = f"{days}d"
            except Exception:
                pass

        # Download full-body avatar PNG
        avatar_b64 = None
        if not isinstance(r_avatar, Exception) and r_avatar.status_code == 200:
            thumb_list = r_avatar.json().get("data", [])
            if thumb_list and thumb_list[0].get("imageUrl"):
                try:
                    img_resp = await client.get(thumb_list[0]["imageUrl"])
                    if img_resp.status_code == 200:
                        b64 = base64.b64encode(img_resp.content).decode("ascii")
                        avatar_b64 = f"data:image/png;base64,{b64}"
                except Exception:
                    pass

        return {
            "id": user_id,
            "name": info_json.get("name") or base_info.get("name", clean_user),
            "display_name": info_json.get("displayName") or base_info.get("displayName", clean_user),
            "has_verified": bool(info_json.get("hasVerifiedBadge") or base_info.get("hasVerifiedBadge")),
            "is_banned": bool(info_json.get("isBanned", False)),
            "joined_str": joined_str,
            "age_str": age_str,
            "friends": friends_cnt,
            "followers": followers_cnt,
            "description": (info_json.get("description") or "").strip(),
            "avatar_b64": avatar_b64,
        }


async def generate_user_card_image(profile: dict) -> io.BytesIO:
    """Renders an icy frost 2D Roblox user lookup card at 2x resolution."""
    display_name = html.escape(profile["display_name"])
    username = html.escape(profile["name"])
    user_id = profile["id"]
    is_banned = profile["is_banned"]
    has_verified = profile["has_verified"]

    badge_cls = "badge-onhold" if is_banned else "badge-completed"
    badge_txt = "BANNED ACCOUNT" if is_banned else "PLAYER PROFILE"

    verified_svg = (
        '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" style="flex-shrink:0;">'
        '<circle cx="12" cy="12" r="10" fill="#0284C7"/>'
        '<path d="M8 12.3L10.7 15L16.2 9.5" stroke="#FFFFFF" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>'
        '</svg>'
        if has_verified
        else ""
    )

    bio_raw = profile.get("description") or "No bio set."
    bio_text = html.escape(bio_raw[:135] + ("..." if len(bio_raw) > 135 else ""))

    if profile.get("avatar_b64"):
        avatar_html = f'<img class="full-avatar" src="{profile["avatar_b64"]}" alt="{username}"/>'
    else:
        avatar_html = '<div class="full-avatar-fallback">NO AVATAR</div>'

    logo_uri = _get_logo_data_uri()
    if logo_uri:
        logo_html = f'<img class="brand-logo" src="{logo_uri}" alt="ASHOP"/>'
        wm_nodes = (
            f'<image href="{logo_uri}" x="240" y="18" width="165" height="58" opacity="0.055" transform="rotate(-18 322 47)"/>'
            f'<image href="{logo_uri}" x="555" y="235" width="165" height="58" opacity="0.055" transform="rotate(-18 637 264)"/>'
        )
    else:
        logo_html = '<span style="font-size:24px;font-weight:900;color:#1E293B;">ASHOP</span>'
        wm_nodes = ""

    joined_display = profile["joined_str"]
    if profile["age_str"]:
        joined_display += f' ({profile["age_str"]})'

    html_content = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
{CSS_STYLES}
.user-card {{
    width: 750px;
    height: 348px;
    background: linear-gradient(135deg, #E8F4FD 0%, #D9EEFC 48%, #CBE6FA 100%);
    border-radius: 22px;
    border: 2px solid #86B6DC;
    padding: 18px 24px;
    position: relative;
    overflow: hidden;
}}
.profile-body {{
    display: flex;
    gap: 20px;
    margin-top: 12px;
    height: 256px;
}}
.avatar-panel {{
    width: 196px;
    height: 100%;
    flex-shrink: 0;
    background: rgba(255, 255, 255, 0.72);
    border: 1.5px solid #FFFFFF;
    border-radius: 18px;
    display: flex;
    align-items: center;
    justify-content: center;
    position: relative;
    overflow: hidden;
}}
.full-avatar {{
    width: 186px;
    height: 244px;
    object-fit: contain;
    z-index: 2;
    {"filter: grayscale(60%) opacity(80%);" if is_banned else ""}
}}
.full-avatar-fallback {{
    font-size: 13px;
    font-weight: 800;
    color: #64748B;
}}
.info-panel {{
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}}
.name-header {{
    display: flex;
    flex-direction: column;
    gap: 3px;
}}
.disp-row {{
    display: flex;
    align-items: center;
    gap: 8px;
}}
.disp-name {{
    font-size: 27px;
    font-weight: 900;
    color: #0F172A;
    line-height: 1.1;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}}
.sub-handle {{
    font-family: 'JetBrains Mono', monospace;
    font-size: 13.5px;
    font-weight: 600;
    color: #36495E;
}}
.stats-grid {{
    display: grid;
    grid-template-columns: 1.45fr 0.85fr 0.9fr;
    gap: 10px;
}}
.stat-box {{
    background: rgba(255, 255, 255, 0.86);
    border: 1.5px solid #FFFFFF;
    border-radius: 14px;
    padding: 10px 12px;
    display: flex;
    flex-direction: column;
    gap: 3px;
}}
.stat-label {{
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.08em;
    color: #475569;
    text-transform: uppercase;
}}
.stat-val {{
    font-size: 16.5px;
    font-weight: 800;
    color: #0F172A;
    white-space: nowrap;
}}
.bio-box {{
    background: rgba(255, 255, 255, 0.72);
    border: 1.5px solid rgba(255, 255, 255, 0.95);
    border-radius: 14px;
    padding: 10px 14px;
    height: 76px;
    display: flex;
    flex-direction: column;
    gap: 3px;
}}
.bio-text {{
    font-size: 12.5px;
    font-weight: 500;
    color: #1E293B;
    line-height: 1.35;
    display: -webkit-box;
    -webkit-line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
}}
</style>
</head>
<body>
<div class="user-card">
    <div class="inner-border"></div>
    <div class="grain-overlay"></div>
    <svg class="bg-art" viewBox="0 0 750 348" xmlns="http://www.w3.org/2000/svg">
        {wm_nodes}
        <path d="M515 32 Q515 44 527 44 Q515 44 515 56 Q515 44 503 44 Q515 44 515 32 Z" fill="#FFFFFF" opacity="0.9"/>
        <path d="M225 68 Q225 76 233 76 Q225 76 225 84 Q225 76 217 76 Q225 76 225 68 Z" fill="#FFFFFF" opacity="0.85"/>
        <path d="M705 290 Q705 300 715 300 Q705 300 705 310 Q705 300 695 300 Q705 300 705 290 Z" fill="#FFFFFF" opacity="0.85"/>
        <circle cx="445" cy="92" r="2" fill="#FFFFFF" opacity="0.85"/>
    </svg>
    <div class="content-layer" style="min-height: 308px;">
        <div class="header">
            <div class="brand">{logo_html}</div>
            <div class="status-badge {badge_cls}">
                <span>{badge_txt}</span>
                <span class="badge-star">✧</span>
            </div>
        </div>
        <div class="profile-body">
            <div class="avatar-panel">
                {avatar_html}
            </div>
            <div class="info-panel">
                <div class="name-header">
                    <div class="disp-row">
                        <span class="disp-name">{display_name}</span>
                        {verified_svg}
                    </div>
                    <div class="sub-handle">@{username} &nbsp;•&nbsp; ID: {user_id}</div>
                </div>
                <div class="stats-grid">
                    <div class="stat-box">
                        <span class="stat-label">JOINED</span>
                        <span class="stat-val">{html.escape(joined_display)}</span>
                    </div>
                    <div class="stat-box">
                        <span class="stat-label">FRIENDS</span>
                        <span class="stat-val">{_format_compact_num(profile["friends"])}</span>
                    </div>
                    <div class="stat-box">
                        <span class="stat-label">FOLLOWERS</span>
                        <span class="stat-val">{_format_compact_num(profile["followers"])}</span>
                    </div>
                </div>
                <div class="bio-box">
                    <span class="stat-label">ABOUT</span>
                    <div class="bio-text">{bio_text}</div>
                </div>
            </div>
        </div>
    </div>
</div>
</body>
</html>"""

    browser = await get_browser()
    context = await browser.new_context(
        viewport={"width": 780, "height": 500},
        device_scale_factor=2,
    )
    page = await context.new_page()
    try:
        await page.set_content(html_content, wait_until="domcontentloaded")
        card_el = await page.query_selector(".user-card")
        png_bytes = await card_el.screenshot(type="png") if card_el else await page.screenshot(type="png")
    finally:
        await page.close()
        await context.close()

    out_io = io.BytesIO(png_bytes)
    out_io.seek(0)
    return out_io

async def generate_stats_card_image(stats: dict) -> io.BytesIO:
    """Renders a full-bleed icy frost 2D business summary card at 2x resolution."""
    period_title = html.escape(str(stats.get("period_title", "DAILY SUMMARY")).upper())
    date_label = html.escape(str(stats.get("date_label", "")).upper())
    completed_cnt = int(stats.get("completed_count", 0))
    pending_cnt = int(stats.get("pending_count", 0))
    total_orders = completed_cnt + pending_cnt

    robux_sold = int(stats.get("robux_sold", 0))
    gross_revenue = int(stats.get("gross_revenue", 0))
    net_profit = int(stats.get("net_profit", 0))
    group_rbx = int(stats.get("group_robux", 0))
    plus_rbx = int(stats.get("plus_robux", 0))
    refreshed_at = html.escape(str(stats.get("refreshed_at", "")))

    eff_rate = (gross_revenue / robux_sold) if robux_sold > 0 else 0.0
    avg_order_val = round(gross_revenue / completed_cnt) if completed_cnt > 0 else 0
    profit_str = f"+{net_profit:,} MMK" if net_profit > 0 else f"{net_profit:,} MMK"

    robux_hex_svg = (
        '<svg viewBox="0 0 120 120" style="width: 32px; height: 32px; flex-shrink: 0;" xmlns="http://www.w3.org/2000/svg">'
        '<polygon points="60,8 105,34 105,86 60,112 15,86 15,34" '
        'fill="none" stroke="#0F172A" stroke-width="11" stroke-linejoin="round"/>'
        '<path fill-rule="evenodd" clip-rule="evenodd" fill="#0F172A" '
        'd="M60 22 L93 41 L93 79 L60 98 L27 79 L27 41 Z M48 48 H72 V72 H48 Z"/>'
        '</svg>'
    )

    logo_uri = _get_logo_data_uri()
    if logo_uri:
        logo_html = f'<img class="stats-logo" src="{logo_uri}" alt="ASHOP"/>'
        wm_nodes = (
            f'<image href="{logo_uri}" x="8" y="68" width="160" height="56" opacity="0.045" transform="rotate(-18 88 96)"/>'
            f'<image href="{logo_uri}" x="260" y="10" width="185" height="65" opacity="0.06" transform="rotate(-18 352 42)"/>'
            f'<image href="{logo_uri}" x="555" y="405" width="185" height="65" opacity="0.055" transform="rotate(-18 647 437)"/>'
            f'<image href="{logo_uri}" x="555" y="468" width="185" height="65" opacity="0.055" transform="rotate(-18 647 500)"/>'
        )
    else:
        logo_html = '<span style="font-size:30px;font-weight:900;color:#0F172A;">ASHOP</span>'
        wm_nodes = ""

    wave_paths = []
    for i in range(9):
        dy = i * 6.0
        wave_paths.append(
            f'<path d="M 380 {26+dy} C 470 {62+dy}, 555 {-8+dy}, 660 {48+dy} S 735 {72+dy}, 770 {42+dy}" '
            'stroke="rgba(255, 255, 255, 0.48)" stroke-width="1.2" fill="none"/>'
        )
        wave_paths.append(
            f'<path d="M -20 {390+dy} C 65 {355+dy}, 150 {420+dy}, 240 {375+dy}" '
            'stroke="rgba(255, 255, 255, 0.4)" stroke-width="1.2" fill="none"/>'
        )

    html_content = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
@import url('https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@500;600;700;800&family=Outfit:wght@500;600;700;800;900&display=swap');
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{
    margin: 0;
    padding: 0;
    background: transparent;
    font-family: 'Outfit', system-ui, -apple-system, BlinkMacSystemFont, sans-serif;
    -webkit-font-smoothing: antialiased;
}}
.stats-card {{
    width: 750px;
    height: 550px;
    background: linear-gradient(135deg, #E8F4FD 0%, #D9EEFC 48%, #CBE6FA 100%);
    padding: 26px 32px 20px 32px;
    position: relative;
    overflow: hidden;
}}
.bg-art {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 1;
}}
.stats-layer {{
    position: relative;
    z-index: 2;
    height: 100%;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}}
.stats-header {{
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
}}
.brand-col {{
    display: flex;
    flex-direction: column;
    gap: 6px;
}}
.stats-logo {{
    height: 44px;
    width: fit-content;
    object-fit: contain;
}}
.period-sub {{
    font-size: 15px;
    font-weight: 600;
    letter-spacing: 0.03em;
    color: #1E293B;
}}
.counts-pill {{
    font-size: 14.5px;
    font-weight: 600;
    letter-spacing: 0.03em;
    color: #0F172A;
    padding-top: 14px;
}}
.kpi-grid {{
    position: relative;
    display: grid;
    grid-template-columns: 1fr 1fr;
    grid-template-rows: 1fr 1fr;
    flex: 1;
    margin: 14px 0 10px 0;
}}
.kpi-grid::before {{
    content: "";
    position: absolute;
    top: 10px;
    bottom: 10px;
    left: 50%;
    border-left: 2px dashed rgba(100, 116, 139, 0.55);
}}
.kpi-grid::after {{
    content: "";
    position: absolute;
    left: 8px;
    right: 8px;
    top: 50%;
    border-top: 2px dashed rgba(100, 116, 139, 0.55);
}}
.kpi-cell {{
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    gap: 8px;
    padding: 12px;
    text-align: center;
}}
.kpi-title {{
    font-size: 14.5px;
    font-weight: 500;
    letter-spacing: 0.06em;
    color: #334155;
    text-transform: uppercase;
}}
.kpi-main {{
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    font-size: 36px;
    font-weight: 800;
    color: #0F172A;
    line-height: 1.05;
    letter-spacing: -0.015em;
}}
.kpi-sub {{
    font-size: 13.5px;
    font-weight: 500;
    letter-spacing: 0.04em;
    color: #1E293B;
    text-transform: uppercase;
}}
.stats-footer {{
    border-top: 2px dashed rgba(100, 116, 139, 0.5);
    padding-top: 12px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 12px;
    font-weight: 500;
    color: #1E293B;
    letter-spacing: 0.02em;
}}
.stats-footer strong {{
    font-weight: 800;
    color: #0F172A;
}}
</style>
</head>
<body>
<div class="stats-card">
    <svg class="bg-art" viewBox="0 0 750 550" xmlns="http://www.w3.org/2000/svg">
        {''.join(wave_paths)}
        {wm_nodes}
        <path d="M510 52 Q510 66 524 66 Q510 66 510 80 Q510 66 496 66 Q510 66 510 52 Z" fill="#FFFFFF" opacity="0.9"/>
        <path d="M220 112 Q220 120 228 120 Q220 120 220 128 Q220 120 212 120 Q220 120 220 112 Z" fill="#FFFFFF" opacity="0.8"/>
        <path d="M715 165 Q715 176 726 176 Q715 176 715 187 Q715 176 704 176 Q715 176 715 165 Z" fill="#FFFFFF" opacity="0.85"/>
        <path d="M68 452 Q68 464 80 464 Q68 464 68 476 Q68 464 56 464 Q68 464 68 452 Z" fill="#FFFFFF" opacity="0.85"/>
        <path d="M40 405 Q40 411 46 411 Q40 411 40 417 Q40 411 34 411 Q40 411 40 405 Z" fill="#FFFFFF" opacity="0.7"/>
        <circle cx="435" cy="145" r="2" fill="#FFFFFF" opacity="0.8"/>
        <circle cx="176" cy="442" r="2" fill="#FFFFFF" opacity="0.8"/>
    </svg>
    <div class="stats-layer">
        <div class="stats-header">
            <div class="brand-col">
                {logo_html}
                <div class="period-sub">{period_title} &bull; {date_label}</div>
            </div>
            <div class="counts-pill">{completed_cnt} COMPLETED &bull; {pending_cnt} PENDING</div>
        </div>
        <div class="kpi-grid">
            <div class="kpi-cell">
                <div class="kpi-title">ROBUX SOLD</div>
                <div class="kpi-main">
                    <span>{robux_sold:,} R$</span>
                    {robux_hex_svg}
                </div>
                <div class="kpi-sub">QUANTITY SOLD</div>
            </div>
            <div class="kpi-cell">
                <div class="kpi-title">GROSS REVENUE</div>
                <div class="kpi-main">{gross_revenue:,} MMK</div>
                <div class="kpi-sub">CUSTOMER PAYMENTS (KPay)</div>
            </div>
            <div class="kpi-cell">
                <div class="kpi-title">EST. NET PROFIT</div>
                <div class="kpi-main">{profit_str}</div>
                <div class="kpi-sub">REVENUE MINUS COST (OWN STOCK INCL.)</div>
            </div>
            <div class="kpi-cell">
                <div class="kpi-title">EFF. ROBUX RATE</div>
                <div class="kpi-main">{eff_rate:,.1f} MMK / R$</div>
                <div class="kpi-sub">AVERAGE RATE PER UNIT</div>
            </div>
        </div>
        <div class="stats-footer">
            <span>TOTAL ORDERS: <strong>{total_orders:,}</strong> &bull; AVG ORDER VALUE: <strong>{avg_order_val:,} MMK</strong></span>
            <span>GROUP/PLUS SPLIT: <strong>{group_rbx:,} R$ / {plus_rbx:,} R$</strong></span>
            <span>REFRESHED: <strong>{refreshed_at}</strong></span>
        </div>
    </div>
</div>
</body>
</html>"""

    browser = await get_browser()
    context = await browser.new_context(
        viewport={"width": 780, "height": 600},
        device_scale_factor=2,
    )
    page = await context.new_page()
    try:
        await page.set_content(html_content, wait_until="domcontentloaded")
        card_el = await page.query_selector(".stats-card")
        png_bytes = await card_el.screenshot(type="png") if card_el else await page.screenshot(type="png")
    finally:
        await page.close()
        await context.close()

    out_io = io.BytesIO(png_bytes)
    out_io.seek(0)
    return out_io
