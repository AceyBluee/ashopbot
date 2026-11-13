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


def _get_logo_data_uri() -> str:
    """Returns base64 data URI for the extracted AShop logo from 2.png."""
    logo_path = os.path.join(BASE_DIR, "assets", "ashop_logo_trans.png")
    if os.path.exists(logo_path):
        try:
            with open(logo_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
                return f"data:image/png;base64,{b64}"
        except Exception:
            pass
    return ""

def _get_robux_icon_data_uri() -> str:
    """Returns base64 data URI for the transparent black robux icon."""
    path = os.path.join(BASE_DIR, "assets", "robux_black.png")
    if os.path.exists(path):
        try:
            with open(path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
                return f"data:image/png;base64,{b64}"
        except Exception:
            pass
    return ""

# Exact 2D vector black Roblox Hexagon R$ Icon
SVG_ROBUX = (
    '<svg viewBox="0 0 120 120" style="width: 24px; height: 24px; fill: none; stroke: currentColor; stroke-width: 14;" xmlns="http://www.w3.org/2000/svg">'
    '<polygon points="60,8 108,35 108,85 60,112 12,85 12,35" stroke="black" stroke-width="12" fill="none" />'
    '<polygon points="60,18 100,41 100,79 60,102 20,79 20,41" fill="black" />'
    '<rect x="44" y="44" width="32" height="32" transform="rotate(15 60 60)" fill="white" />'
    '</svg>'
)

SVG_DEFAULT_AVATAR = (
    '<svg class="def-avatar" viewBox="0 0 100 100" fill="none" xmlns="http://www.w3.org/2000/svg">'
    '<circle cx="50" cy="50" r="50" fill="#0F172A"/>'
    '<path d="M50 20 L76 35 L76 65 L50 80 L24 65 L24 35 Z" fill="#4F46E5" fill-opacity="0.3"/>'
    '<text x="50" y="58" font-family="\'JetBrains Mono\', monospace" font-size="28" font-weight="800" fill="#E0E7FF" text-anchor="middle">R$</text>'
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
    width: 720px;
    min-height: 340px;
    box-sizing: border-box;
    background: linear-gradient(135deg, #E0F2FE 0%, #EBF4FE 45%, #E0E7FF 100%);
    border-radius: 20px;
    border: 1.5px solid rgba(79, 70, 229, 0.38);
    box-shadow: inset 0 0 0 1.5px rgba(255, 255, 255, 0.92), 0 4px 20px -2px rgba(186, 230, 253, 0.5);
    padding: 20px 24px 16px 24px;
    position: relative;
    overflow: hidden;
}
.grain-overlay {
    position: absolute;
    inset: 0;
    background-image: url("data:image/svg+xml,%3Csvg viewBox='0 0 200 200' xmlns='http://www.w3.org/2000/svg'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='0.8' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E");
    opacity: 0.04;
    pointer-events: none;
    z-index: 1;
}
.guilloche-bg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 1;
}
.watermark-bg {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    pointer-events: none;
    z-index: 1;
}
.stars-overlay {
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
    min-height: 298px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}
.header { display: flex; align-items: center; justify-content: space-between; }
.brand { display: flex; align-items: center; }
.brand-logo { height: 28px; object-fit: contain; }
.status-wrap { position: relative; display: inline-flex; align-items: center; }
.frost-sparkle {
    position: absolute;
    color: #4F46E5;
    opacity: 0.65;
    line-height: 1;
    pointer-events: none;
    user-select: none;
}
.sparkle-1 { top: -7px; left: -10px; font-size: 12px; }
.sparkle-2 { bottom: -6px; right: -9px; font-size: 10px; }
.status-badge {
    display: inline-flex; align-items: center; gap: 6px;
    padding: 5px 14px; border-radius: 9999px;
    font-size: 11px; font-weight: 800; letter-spacing: 0.08em;
    text-transform: uppercase;
}
.badge-pending { background: rgba(254, 243, 199, 0.9); color: #B45309; border: 1px solid rgba(245, 158, 11, 0.5); }
.badge-completed { background: rgba(209, 250, 229, 0.9); color: #047857; border: 1px solid rgba(16, 185, 129, 0.5); }
.badge-onhold { background: rgba(254, 226, 226, 0.9); color: #B91C1C; border: 1px solid rgba(239, 68, 68, 0.5); }
.badge-dot { width: 6.5px; height: 6.5px; border-radius: 50%; }
.badge-pending .badge-dot { background: #F59E0B; }
.badge-completed .badge-dot { background: #10B981; }
.badge-onhold .badge-dot { background: #EF4444; }
"""


CSS_STYLES += """
.single-body { display: flex; align-items: center; gap: 20px; margin: 16px 0 14px 0; }
.avatar-container {
    position: relative; width: 122px; height: 122px; flex-shrink: 0;
    display: flex; align-items: center; justify-content: center;
}
.starry-ring-svg {
    position: absolute; inset: 0; width: 122px; height: 122px;
    pointer-events: none; z-index: 2;
}
.avatar-img, .def-avatar {
    width: 104px; height: 104px; border-radius: 50%; object-fit: cover; z-index: 1;
}
.ring-onhold-filter { filter: grayscale(40%) contrast(90%) opacity(85%); }

.main-content { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 10px; }
.user-row { display: flex; align-items: baseline; justify-content: space-between; }
.username-label {
    font-size: 24px; font-weight: 800; color: #0F172A;
    letter-spacing: -0.01em; line-height: 1.1;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
}
.doc-type-label {
    font-family: 'JetBrains Mono', monospace;
    font-size: 10.5px; font-weight: 700; letter-spacing: 0.15em;
    color: #4F46E5; text-transform: uppercase;
}
.amount-card {
    width: 100%; box-sizing: border-box;
    display: flex; align-items: center; justify-content: space-between;
    background: rgba(255, 255, 255, 0.78);
    border: 1px solid rgba(255, 255, 255, 0.95);
    border-radius: 14px;
    padding: 12px 20px;
}
.col-group { display: flex; flex-direction: column; gap: 3px; }
.rbx-row { display: flex; align-items: center; gap: 8px; }
.rbx-icon-img { width: 24px; height: 24px; object-fit: contain; flex-shrink: 0; }
.rbx-icon-img-sm { width: 16px; height: 16px; object-fit: contain; flex-shrink: 0; }
.rbx-val { font-family: 'JetBrains Mono', monospace; font-size: 27px; font-weight: 800; color: #0F172A; line-height: 1; }
.col-caption {
    font-family: 'JetBrains Mono', monospace; font-size: 8.5px;
    font-weight: 700; letter-spacing: 0.08em; color: #64748B; text-transform: uppercase;
}
.dotted-divider { border-left: 1.5px dotted rgba(79, 70, 229, 0.35); height: 42px; margin: 0 12px; }
.price-row { display: flex; align-items: baseline; gap: 4px; }
.price-val { font-family: 'JetBrains Mono', monospace; font-size: 23px; font-weight: 700; color: #0F172A; line-height: 1; }
.price-curr { font-size: 13.5px; font-weight: 700; color: #4F46E5; }

.multi-body { margin: 10px 0 8px 0; }
.multi-list { display: flex; flex-direction: column; gap: 5px; }
.multi-row {
    display: flex; align-items: center; justify-content: space-between;
    background: rgba(255, 255, 255, 0.78); border: 1px solid rgba(255, 255, 255, 0.95); border-radius: 10px;
    padding: 6px 14px;
}
.multi-user-side { display: flex; align-items: center; gap: 8px; }
.multi-thumb, .multi-def-thumb {
    width: 26px; height: 26px; border-radius: 50%; object-fit: cover;
    border: 1.5px solid #4F46E5;
}
.multi-uname { font-size: 15px; font-weight: 800; color: #0F172A; }
.multi-amt-side { display: flex; align-items: center; gap: 6px; }
.multi-amt-val { font-family: 'JetBrains Mono', monospace; font-size: 15px; font-weight: 800; color: #4F46E5; }
.summary-bar {
    margin-top: 6px; background: #0F172A; border-radius: 10px;
    padding: 8px 16px; text-align: center; color: #FFFFFF;
    font-family: 'JetBrains Mono', monospace; font-size: 15px; font-weight: 800;
    letter-spacing: 0.03em;
}
.summary-highlight { color: #818CF8; }
.footer {
    margin-top: 10px; padding-top: 8px; border-top: 1px solid rgba(79, 70, 229, 0.12);
    display: flex; flex-direction: column; gap: 3px;
}
.ref-row {
    font-family: 'JetBrains Mono', monospace; font-size: 11px;
    font-weight: 700; color: #475569; letter-spacing: 0.02em;
}
.disclaimer {
    font-size: 9.5px; font-weight: 500; color: #64748B;
    line-height: 1.32; letter-spacing: -0.01em;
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
        ring_color = "#F87171"
        av_filter = "ring-onhold-filter"
    elif is_completed:
        badge_cls = "badge-completed"
        badge_txt = "ORDER COMPLETED"
        ring_color = "#34D399"
        av_filter = ""
    else:
        badge_cls = "badge-pending"
        badge_txt = "ORDER PENDING"
        ring_color = "#38BDF8"
        av_filter = ""

    clean_ref = ref_id.strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    accounts = _parse_accounts_list(roblox_user, robux_amount)
    robux_icon_uri = _get_robux_icon_data_uri()
    if robux_icon_uri:
        rbx_icon_html = f'<img class="rbx-icon-img" src="{robux_icon_uri}" alt="R$"/>'
        rbx_icon_sm_html = f'<img class="rbx-icon-img-sm" src="{robux_icon_uri}" alt="R$"/>'
    else:
        rbx_icon_html = SVG_ROBUX
        rbx_icon_sm_html = ""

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
                <svg class="starry-ring-svg" viewBox="0 0 122 122">
                    <circle cx="61" cy="61" r="57" fill="none" stroke="rgba(79, 70, 229, 0.25)" stroke-width="1.2" stroke-dasharray="3 3"/>
                    <circle cx="61" cy="61" r="53" fill="none" stroke="{ring_color}" stroke-width="2.5"/>
                    <text x="61" y="8" font-size="9" fill="#4F46E5" opacity="0.8" text-anchor="middle">✦</text>
                    <text x="117" y="64" font-size="8" fill="#4F46E5" opacity="0.8" text-anchor="middle">✧</text>
                    <text x="61" y="121" font-size="9" fill="#4F46E5" opacity="0.8" text-anchor="middle">✦</text>
                    <text x="4" y="64" font-size="8" fill="#4F46E5" opacity="0.8" text-anchor="middle">✧</text>
                    <circle cx="22" cy="22" r="1.5" fill="#4F46E5" opacity="0.5"/>
                    <circle cx="100" cy="22" r="1.5" fill="#4F46E5" opacity="0.5"/>
                    <circle cx="100" cy="100" r="1.5" fill="#4F46E5" opacity="0.5"/>
                    <circle cx="22" cy="100" r="1.5" fill="#4F46E5" opacity="0.5"/>
                </svg>
                {av_html}
            </div>
            <div class="main-content">
                <div class="user-row">
                    <div class="username-label">@{html.escape(uname)}</div>
                    <div class="doc-type-label">DIGITAL VOUCHER</div>
                </div>
                <div class="amount-card">
                    <div class="col-group">
                        <div class="rbx-row">
                            {rbx_icon_html}
                            <span class="rbx-val">{robux_amount:,} R$</span>
                        </div>
                        <span class="col-caption">QUANTITY</span>
                    </div>
                    <div class="dotted-divider"></div>
                    <div class="col-group" style="align-items: flex-end;">
                        <div class="price-row">
                            <span class="price-val">{sale_price:,}</span>
                            <span class="price-curr">MMK</span>
                        </div>
                        <span class="col-caption">PRICE</span>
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
                thumb = f'<div class="multi-def-thumb" style="display:flex;align-items:center;justify-content:center;background:#0F172A;color:#BAE6FD;font-size:10px;font-weight:800;">R$</div>'

            rows_html.append(f"""
            <div class="multi-row">
                <div class="multi-user-side">
                    {thumb}
                    <span class="multi-uname">@{html.escape(uname)}</span>
                </div>
                <div class="multi-amt-side">
                    {rbx_icon_sm_html}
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

    logo_uri = _get_logo_data_uri()
    if logo_uri:
        logo_html = f'<img class="brand-logo" src="{logo_uri}" alt="ASHOP"/>'
        wm_image = f'<image href="{logo_uri}" width="68" height="24" opacity="0.038"/>'
    else:
        logo_html = '<span style="font-family:\'Outfit\',sans-serif;font-size:22px;font-weight:900;letter-spacing:0.12em;color:#0F172A;">ASHOP</span>'
        wm_image = '<text x="10" y="20" font-family="Outfit, sans-serif" font-weight="900" font-size="14" fill="#0F172A" opacity="0.035">ASHOP</text>'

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
    <div class="grain-overlay"></div>
    <svg class="guilloche-bg" viewBox="0 0 720 340" fill="none" xmlns="http://www.w3.org/2000/svg">
        <path d="M-20 50 C 120 10, 240 90, 380 50 C 520 10, 640 90, 740 50" stroke="rgba(79, 70, 229, 0.05)" stroke-width="1.2"/>
        <path d="M-20 70 C 120 30, 240 110, 380 70 C 520 30, 640 110, 740 70" stroke="rgba(79, 70, 229, 0.04)" stroke-width="1.2"/>
        <path d="M-20 230 C 120 190, 240 270, 380 230 C 520 190, 640 270, 740 230" stroke="rgba(79, 70, 229, 0.05)" stroke-width="1.2"/>
        <path d="M-20 250 C 120 210, 240 290, 380 250 C 520 210, 640 290, 740 250" stroke="rgba(79, 70, 229, 0.04)" stroke-width="1.2"/>
        <circle cx="720" cy="0" r="160" stroke="rgba(79, 70, 229, 0.04)" stroke-width="1"/>
        <circle cx="720" cy="0" r="120" stroke="rgba(79, 70, 229, 0.04)" stroke-width="1"/>
        <circle cx="0" cy="340" r="160" stroke="rgba(79, 70, 229, 0.04)" stroke-width="1"/>
        <circle cx="0" cy="340" r="120" stroke="rgba(79, 70, 229, 0.04)" stroke-width="1"/>
    </svg>
    <svg class="watermark-bg" viewBox="0 0 720 340" xmlns="http://www.w3.org/2000/svg">
        <defs>
            <pattern id="wm-pattern" width="144" height="72" patternTransform="rotate(-18)">
                {wm_image}
            </pattern>
        </defs>
        <rect width="100%" height="100%" fill="url(#wm-pattern)"/>
    </svg>
    <svg class="stars-overlay" viewBox="0 0 720 340" xmlns="http://www.w3.org/2000/svg">
        <text x="60" y="38" font-size="11" fill="#4F46E5" opacity="0.22">✦</text>
        <text x="160" y="26" font-size="9" fill="#FFFFFF" opacity="0.65">✧</text>
        <text x="270" y="40" font-size="12" fill="#818CF8" opacity="0.28">⋆</text>
        <text x="410" y="30" font-size="10" fill="#4F46E5" opacity="0.2">✦</text>
        <text x="590" y="28" font-size="12" fill="#FFFFFF" opacity="0.7">✨</text>
        <text x="130" y="150" font-size="8" fill="#4F46E5" opacity="0.25">✧</text>
        <text x="230" y="115" font-size="11" fill="#FFFFFF" opacity="0.65">✦</text>
        <text x="460" y="100" font-size="10" fill="#818CF8" opacity="0.3">✧</text>
        <text x="640" y="140" font-size="13" fill="#4F46E5" opacity="0.22">✦</text>
        <text x="45" y="265" font-size="10" fill="#FFFFFF" opacity="0.65">✧</text>
        <text x="210" y="275" font-size="12" fill="#818CF8" opacity="0.25">⋆</text>
        <text x="390" y="290" font-size="9" fill="#4F46E5" opacity="0.25">✦</text>
        <text x="570" y="255" font-size="10" fill="#FFFFFF" opacity="0.7">✧</text>
        <text x="660" y="285" font-size="12" fill="#818CF8" opacity="0.3">✦</text>
        <circle cx="320" cy="105" r="1.5" fill="#4F46E5" opacity="0.25"/>
        <circle cx="540" cy="75" r="1.5" fill="#FFFFFF" opacity="0.5"/>
        <circle cx="105" cy="235" r="1.5" fill="#4F46E5" opacity="0.25"/>
        <circle cx="490" cy="270" r="1.5" fill="#FFFFFF" opacity="0.5"/>
    </svg>
    <div class="content-layer">
        <div class="header">
            <div class="brand">
                {logo_html}
            </div>
            <div class="status-wrap">
                <span class="frost-sparkle sparkle-1">✦</span>
                <div class="status-badge {badge_cls}">
                    <span class="badge-dot"></span>
                    <span>{badge_txt}</span>
                </div>
                <span class="frost-sparkle sparkle-2">✦</span>
            </div>
        </div>
        {body_html}
        <div class="footer">
            <div class="ref-row">REF: {html.escape(clean_ref)}</div>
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
        viewport={"width": 720, "height": 450},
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
