import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
import io
import json
import os
import re
import time
import httpx
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
FONTS_DIR = os.path.join(ASSETS_DIR, "fonts")
TEMPLATES_DIR = os.path.join(ASSETS_DIR, "templates")

# Bounded in-memory caches:
# - _user_id_cache: {username_lower: (user_dict_or_None, cached_at_monotonic)}
# - _avatar_cache: {username_lower: (headshot_png_bytes_or_None, cached_at_monotonic)}
# - _full_avatar_cache: {user_id: (fullbody_png_bytes_or_None, cached_at_monotonic)}
_USER_ID_CACHE_MAX = 256
_AVATAR_CACHE_MAX = 64
_FULL_AVATAR_CACHE_MAX = 24
_NEG_CACHE_TTL_SEC = 60.0

_user_id_cache: OrderedDict[str, tuple[dict | None, float]] = OrderedDict()
_avatar_cache: OrderedDict[str, tuple[bytes | None, float]] = OrderedDict()
_full_avatar_cache: OrderedDict[int, tuple[bytes | None, float]] = OrderedDict()

# Bounded render concurrency semaphore to keep peak Pillow/NumPy RAM safe on 1 GB VPS
_RENDER_SEMAPHORE = asyncio.Semaphore(1)

# Shared IPv4 httpx.AsyncClient (fallback if curl binary is unavailable)
_http_client: httpx.AsyncClient | None = None
_http_client_loop = None
_curl_available: bool | None = None

_ROBLOX_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "application/json",
}

# Static template & font caches
_template_cache: dict[str, Image.Image | None] = {}
_font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
_robux_icon_cache: dict[int, Image.Image] = {}


def _fmt_exc(e: Exception) -> str:
    return f"{type(e).__name__}: {e!r}"


def get_roblox_http_client() -> httpx.AsyncClient:
    """Returns a shared IPv4-forced httpx.AsyncClient (fallback when curl is unavailable)."""
    global _http_client, _http_client_loop
    try:
        curr_loop = asyncio.get_running_loop()
    except RuntimeError:
        curr_loop = None

    if _http_client is not None and not _http_client.is_closed and _http_client_loop == curr_loop:
        return _http_client

    transport = httpx.AsyncHTTPTransport(local_address="0.0.0.0", retries=2)
    _http_client = httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(10.0, connect=5.0, read=10.0),
        headers=_ROBLOX_HEADERS,
        follow_redirects=True,
    )
    _http_client_loop = curr_loop
    return _http_client


async def close_roblox_http_client():
    """Gracefully closes the shared httpx.AsyncClient on bot shutdown."""
    global _http_client, _http_client_loop
    if _http_client is not None:
        try:
            await _http_client.aclose()
        except Exception as e:
            print(f"[ROBLOX HTTP CLOSE ERR] {_fmt_exc(e)}")
        _http_client = None
        _http_client_loop = None


async def _curl_request(
    method: str,
    url: str,
    json_body: dict | None = None,
    timeout: int = 8,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    """
    Executes an IPv4 HTTP request via async `curl -4` subprocess.
    Handles both JSON GET/POST requests and binary PNG downloads cleanly.
    When extra_headers are supplied (e.g. Cookie), passes them via `-K -` stdin
    so secrets never appear in process argv / /proc/<pid>/cmdline.
    Raises FileNotFoundError if `curl` is not installed.
    """
    if not str(url or "").startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS URL in curl request: {url!r}")
    cmd = [
        "curl",
        "-4",
        "-sS",
        "-L",
        "--proto", "=https",
        "--connect-timeout", "5",
        "--max-time", str(timeout),
        "-X", method.upper(),
        "-A", _ROBLOX_HEADERS["User-Agent"],
        "-w", "\n%{http_code}",
    ]
    stdin_bytes: bytes | None = None
    if extra_headers and json_body is None:
        cfg_lines: list[str] = []
        for hk, hv in extra_headers.items():
            clean_k = str(hk).replace("\r", "").replace("\n", "").strip()
            clean_v = str(hv).replace("\r", "").replace("\n", "").strip()
            escaped = f"{clean_k}: {clean_v}".replace("\\", "\\\\").replace('"', '\\"')
            cfg_lines.append(f'header = "{escaped}"')
        cmd.extend(["-K", "-"])
        stdin_bytes = ("\n".join(cfg_lines) + "\n").encode("utf-8")
        if not any(str(k).lower() == "accept" for k in extra_headers):
            cmd.extend(["-H", "Accept: application/json"])
    elif json_body is not None:
        stdin_bytes = json.dumps(json_body).encode("utf-8")
        cmd.extend([
            "-H", "Content-Type: application/json",
            "-H", "Accept: application/json",
            "--data-binary", "@-",
        ])
    else:
        cmd.extend(["-H", "Accept: application/json, image/png, */*"])

    cmd.extend(["--", url])

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE if stdin_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(
            proc.communicate(input=stdin_bytes),
            timeout=timeout + 3,
        )
    except asyncio.TimeoutError:
        try:
            proc.kill()
            await proc.wait()
        except Exception:
            pass
        raise TimeoutError(f"curl timed out after {timeout}s")

    if proc.returncode != 0:
        err_txt = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"curl exit {proc.returncode}: {err_txt or 'unknown error'}")

    body, sep, code_raw = stdout.rpartition(b"\n")
    code_str = code_raw.strip().decode("ascii", errors="replace") if sep else ""
    if not code_str.isdigit():
        raise RuntimeError(f"curl invalid HTTP status trailer: {code_raw!r}")

    return int(code_str), body


async def roblox_http_request(
    method: str,
    url: str,
    json_body: dict | None = None,
    timeout: int = 8,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    """
    Primary Roblox HTTP helper: uses `curl -4` first (avoids httpx TLS tarpit on VPS),
    falling back to the shared IPv4 `httpx.AsyncClient` only if `curl` is missing
    (or when both extra_headers and json_body are supplied together).
    """
    global _curl_available
    if _curl_available is not False and not (extra_headers and json_body is not None):
        try:
            status, body = await _curl_request(
                method,
                url,
                json_body=json_body,
                timeout=timeout,
                extra_headers=extra_headers,
            )
            _curl_available = True
            return status, body
        except FileNotFoundError:
            _curl_available = False
            print("[ROBLOX HTTP] curl binary not found — falling back to IPv4 httpx client.")

    client = get_roblox_http_client()
    hdrs = dict(extra_headers) if extra_headers else None
    if method.upper() == "POST":
        resp = await client.post(url, json=json_body, headers=hdrs)
    else:
        resp = await client.get(url, headers=hdrs)
    return resp.status_code, resp.content


def get_avatar_cache_size() -> int:
    return len(_avatar_cache)


def _load_template(filename: str) -> Image.Image | None:
    if filename in _template_cache:
        return _template_cache[filename]
    path = os.path.join(TEMPLATES_DIR, filename)
    if os.path.exists(path):
        try:
            img = Image.open(path).convert("RGBA")
            _template_cache[filename] = img
            return img
        except Exception as e:
            print(f"[TEMPLATE LOAD ERR {filename}] {_fmt_exc(e)}")
    _template_cache[filename] = None
    return None


def _load_asset_image(filename: str) -> Image.Image | None:
    cache_key = f"__asset__:{filename}"
    if cache_key in _template_cache:
        return _template_cache[cache_key]
    path = os.path.join(ASSETS_DIR, filename)
    if os.path.exists(path):
        try:
            img = Image.open(path).convert("RGBA")
            _template_cache[cache_key] = img
            return img
        except Exception as e:
            print(f"[ASSET LOAD ERR {filename}] {_fmt_exc(e)}")
    _template_cache[cache_key] = None
    return None


def _load_logo() -> Image.Image | None:
    return _load_asset_image("ashop_logo_trans.png")


def _get_font(font_file: str, size: int) -> ImageFont.FreeTypeFont:
    key = (font_file, size)
    if key in _font_cache:
        return _font_cache[key]

    candidates = [
        os.path.join(FONTS_DIR, font_file),
        os.path.join(FONTS_DIR, "Outfit-Bold.ttf"),
        os.path.join(FONTS_DIR, "Lato-Bold.ttf"),
        os.path.join(FONTS_DIR, "font_bold.ttf"),
    ]
    for p in candidates:
        if os.path.exists(p):
            try:
                fnt = ImageFont.truetype(p, size)
                _font_cache[key] = fnt
                return fnt
            except Exception:
                continue

    fnt = ImageFont.load_default()
    _font_cache[key] = fnt
    return fnt


def _get_robux_icon(size_px: int) -> Image.Image | None:
    if size_px in _robux_icon_cache:
        return _robux_icon_cache[size_px]
    base = _load_template("robux_icon.png")
    if base is None:
        return None
    resized = base.resize((size_px, size_px), Image.Resampling.LANCZOS)
    _robux_icon_cache[size_px] = resized
    return resized


def _mask_username(username: str) -> str:
    """Partially masks a Roblox username for public vouch banners."""
    if not username or username == "N/A":
        return "N/A"
    if len(username) <= 4:
        return username[0] + "***" + username[-1]
    return username[:3] + ("*" * (len(username) - 5)) + username[-2:]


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


def _format_compact_num(n: int | None) -> str:
    if n is None:
        return "N/A"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


# ==========================================
# ROBLOX API FETCHERS (IPV4 SHARED CLIENT + CACHED)
# ==========================================
def _lru_get(cache: OrderedDict, key, neg_ttl: float = _NEG_CACHE_TTL_SEC) -> tuple[bool, object]:
    """Returns (hit, value). Expired negative entries are evicted and treated as misses."""
    if key not in cache:
        return False, None
    val, ts = cache[key]
    if val is not None or (time.monotonic() - ts) < neg_ttl:
        cache.move_to_end(key)
        return True, val
    cache.pop(key, None)
    return False, None


def _lru_put(cache: OrderedDict, key, val, max_size: int):
    cache[key] = (val, time.monotonic())
    cache.move_to_end(key)
    while len(cache) > max_size:
        cache.popitem(last=False)


async def _resolve_roblox_user(clean_user: str) -> tuple[dict | None, str | None]:
    """
    Resolves a Roblox username to its base user dict (cached in _user_id_cache).
    Returns (user_dict_or_None, error_reason_or_None).
    - Genuine 'user not found' returns (None, None) and caches None for 60s.
    - Network/HTTP API failures return (None, '<step>: <reason>') without negative-caching.
    """
    key = clean_user.lower()
    hit, cached = _lru_get(_user_id_cache, key)
    if hit:
        return cached, None

    try:
        status, body = await roblox_http_request(
            "POST",
            "https://users.roblox.com/v1/usernames/users",
            json_body={"usernames": [clean_user], "excludeBannedUsers": False},
        )
    except Exception as e:
        return None, f"users API {_fmt_exc(e)}"

    if status != 200:
        return None, f"users API HTTP {status}"

    try:
        data = json.loads(body).get("data", [])
    except Exception as e:
        return None, f"users API JSON parse {_fmt_exc(e)}"

    if not data:
        _lru_put(_user_id_cache, key, None, _USER_ID_CACHE_MAX)
        return None, None

    user_info = data[0]
    _lru_put(_user_id_cache, key, user_info, _USER_ID_CACHE_MAX)
    return user_info, None


async def fetch_roblox_avatar_bytes_with_error(username: str) -> tuple[bytes | None, str | None]:
    """
    Fetches high-res Roblox avatar headshot PNG bytes using curl -4 (with IPv4 httpx fallback) & caches.
    Returns (png_bytes_or_None, error_reason_or_None).
    """
    if not username or username.strip().upper() in ("N/A", "GIFT_CARD"):
        return None, None
    clean_user = username.split(":")[0].strip().lstrip("@")
    if not clean_user:
        return None, None

    key = clean_user.lower()
    hit, cached = _lru_get(_avatar_cache, key)
    if hit:
        return cached, None

    user_info, user_err = await _resolve_roblox_user(clean_user)
    if user_err:
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {user_err}")
        return None, user_err
    if not user_info:
        _lru_put(_avatar_cache, key, None, _AVATAR_CACHE_MAX)
        return None, None

    user_id = user_info["id"]

    try:
        t_status, t_body = await roblox_http_request(
            "GET",
            f"https://thumbnails.roblox.com/v1/users/avatar-headshot?userIds={user_id}&size=420x420&format=Png&isCircular=false",
        )
    except Exception as e:
        err = f"headshot API {_fmt_exc(e)}"
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {err}")
        return None, err

    if t_status != 200:
        err = f"headshot API HTTP {t_status}"
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {err}")
        return None, err

    try:
        thumb_data = json.loads(t_body).get("data", [])
    except Exception as e:
        err = f"headshot API JSON parse {_fmt_exc(e)}"
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {err}")
        return None, err

    if not thumb_data or not thumb_data[0].get("imageUrl"):
        state = thumb_data[0].get("state") if thumb_data else "empty"
        err = f"headshot thumbnail URL missing (state={state})"
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {err}")
        return None, err

    img_url = thumb_data[0]["imageUrl"]
    try:
        i_status, i_body = await roblox_http_request("GET", img_url)
    except Exception as e:
        err = f"headshot CDN {_fmt_exc(e)}"
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {err}")
        return None, err

    if i_status != 200 or not i_body:
        err = f"headshot CDN HTTP {i_status} (len={len(i_body or b'')})"
        print(f"[AVATAR FETCH ERROR for {clean_user}]: {err}")
        return None, err

    _lru_put(_avatar_cache, key, i_body, _AVATAR_CACHE_MAX)
    return i_body, None


async def get_roblox_display_name(username: str) -> str | None:
    """Returns cached or fetched Roblox Display Name for a username (reuses _user_id_cache)."""
    if not username or username.strip().upper() in ("N/A", "GIFT_CARD"):
        return None
    clean_user = username.split(":")[0].strip().lstrip("@")
    if not clean_user:
        return None
    user_info, _ = await _resolve_roblox_user(clean_user)
    if isinstance(user_info, dict):
        dn = str(user_info.get("displayName") or "").strip()
        return dn or None
    return None


async def prefetch_roblox_accounts(roblox_user: str) -> None:
    """Pre-resolves Roblox user IDs, display names, and avatar PNGs into memory concurrently."""
    if not roblox_user or roblox_user.strip().upper() in ("N/A", "GIFT_CARD"):
        return
    accounts = _parse_accounts_list(roblox_user, 1)
    if not accounts:
        return
    await asyncio.gather(*(fetch_roblox_avatar_bytes_with_error(u) for u, _ in accounts), return_exceptions=True)


async def fetch_roblox_profile(username: str, raise_on_api_error: bool = False) -> dict | None:
    """Fetches public Roblox user details, stats, and full-body avatar PNG bytes (curl -4 + cached)."""
    clean_user = username.strip().lstrip("@")
    if not clean_user:
        return None

    base_info, lookup_err = await _resolve_roblox_user(clean_user)
    if lookup_err:
        print(f"[ROBLOX PROFILE LOOKUP ERR for {clean_user}]: {lookup_err}")
        if raise_on_api_error:
            raise RuntimeError(f"@{clean_user}: {lookup_err}")
        return None
    if not base_info:
        return None

    user_id = base_info["id"]
    warnings: list[str] = []

    hit_full, cached_full = _lru_get(_full_avatar_cache, user_id)

    async def _noop():
        return None

    r_info, r_friends, r_followers, r_avatar = await asyncio.gather(
        roblox_http_request("GET", f"https://users.roblox.com/v1/users/{user_id}"),
        roblox_http_request("GET", f"https://friends.roblox.com/v1/users/{user_id}/friends/count"),
        roblox_http_request("GET", f"https://friends.roblox.com/v1/users/{user_id}/followers/count"),
        _noop() if hit_full else roblox_http_request(
            "GET",
            f"https://thumbnails.roblox.com/v1/users/avatar?userIds={user_id}&size=352x352&format=Png&isCircular=false",
        ),
        return_exceptions=True,
    )

    info_json = {}
    if isinstance(r_info, Exception):
        warnings.append(f"profile info {_fmt_exc(r_info)}")
    elif r_info[0] == 200:
        try:
            info_json = json.loads(r_info[1])
        except Exception as e:
            warnings.append(f"profile info JSON parse {_fmt_exc(e)}")
    else:
        warnings.append(f"profile info HTTP {r_info[0]}")

    friends_cnt = None
    if isinstance(r_friends, Exception):
        warnings.append(f"friends API {_fmt_exc(r_friends)}")
    elif r_friends[0] == 200:
        try:
            friends_cnt = json.loads(r_friends[1]).get("count")
        except Exception as e:
            warnings.append(f"friends API JSON parse {_fmt_exc(e)}")
    else:
        warnings.append(f"friends API HTTP {r_friends[0]}")

    followers_cnt = None
    if isinstance(r_followers, Exception):
        warnings.append(f"followers API {_fmt_exc(r_followers)}")
    elif r_followers[0] == 200:
        try:
            followers_cnt = json.loads(r_followers[1]).get("count")
        except Exception as e:
            warnings.append(f"followers API JSON parse {_fmt_exc(e)}")
    else:
        warnings.append(f"followers API HTTP {r_followers[0]}")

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
        except Exception as e:
            print(f"[ROBLOX DATE PARSE ERR for {clean_user}]: {_fmt_exc(e)}")

    avatar_bytes = cached_full if hit_full else None
    if not hit_full:
        if isinstance(r_avatar, Exception):
            warnings.append(f"avatar thumbnail API {_fmt_exc(r_avatar)}")
        elif r_avatar is not None and r_avatar[0] == 200:
            try:
                thumb_list = json.loads(r_avatar[1]).get("data", [])
            except Exception as e:
                thumb_list = []
                warnings.append(f"avatar thumbnail JSON parse {_fmt_exc(e)}")
            if thumb_list and thumb_list[0].get("imageUrl"):
                try:
                    img_status, img_body = await roblox_http_request("GET", thumb_list[0]["imageUrl"])
                    if img_status == 200 and img_body:
                        avatar_bytes = img_body
                        _lru_put(_full_avatar_cache, user_id, avatar_bytes, _FULL_AVATAR_CACHE_MAX)
                    else:
                        warnings.append(f"avatar CDN HTTP {img_status}")
                except Exception as e:
                    warnings.append(f"avatar CDN {_fmt_exc(e)}")
            elif not warnings:
                state = thumb_list[0].get("state") if thumb_list else "empty"
                warnings.append(f"avatar thumbnail URL missing (state={state})")
        elif r_avatar is not None:
            warnings.append(f"avatar thumbnail API HTTP {r_avatar[0]}")

    if warnings:
        print(f"[ROBLOX PROFILE PARTIAL WARN for {clean_user}]: {'; '.join(warnings)}")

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
        "avatar_bytes": avatar_bytes,
        "warnings": warnings,
    }


# ==========================================
# LOW-LEVEL PIL DRAWING PRIMITIVES (2x DPI)
# ==========================================
def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _truncate_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    if not text:
        return ""
    w, _ = _text_size(draw, text, font)
    if w <= max_width:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        tw, _ = _text_size(draw, text[:mid] + ell, font)
        if tw <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return text[: max(1, lo)] + ell


def _wrap_text_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 2,
) -> list[str]:
    clean = " ".join((text or "").split())
    if not clean:
        return []
    words = clean.split(" ")
    lines: list[str] = []
    cur = ""
    idx = 0
    while idx < len(words):
        word = words[idx]
        trial = f"{cur} {word}".strip() if cur else word
        tw, _ = _text_size(draw, trial, font)
        if tw <= max_width:
            cur = trial
            idx += 1
        else:
            if not cur:
                lines.append(_truncate_text(draw, word, font, max_width))
                idx += 1
            else:
                lines.append(cur)
                cur = ""
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if idx < len(words) and lines:
        lines[-1] = _truncate_text(draw, lines[-1] + " " + " ".join(words[idx:]), font, max_width)
    return lines[:max_lines]


def _draw_dashed_line(
    draw: ImageDraw.ImageDraw,
    start: tuple[int, int],
    end: tuple[int, int],
    color: tuple[int, int, int, int],
    width: int = 4,
    dash_len: int = 12,
    gap_len: int = 10,
):
    x0, y0 = start
    x1, y1 = end
    dx = x1 - x0
    dy = y1 - y0
    dist = (dx * dx + dy * dy) ** 0.5
    if dist <= 0:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    while pos < dist:
        seg_end = min(pos + dash_len, dist)
        sx, sy = x0 + ux * pos, y0 + uy * pos
        ex, ey = x0 + ux * seg_end, y0 + uy * seg_end
        draw.line([(sx, sy), (ex, ey)], fill=color, width=width)
        pos += dash_len + gap_len


def _draw_four_point_star(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    color: tuple[int, int, int, int],
):
    r_in = radius * 0.28
    pts = [
        (cx, cy - radius),
        (cx + r_in, cy - r_in),
        (cx + radius, cy),
        (cx + r_in, cy + r_in),
        (cx, cy + radius),
        (cx - r_in, cy + r_in),
        (cx - radius, cy),
        (cx - r_in, cy - r_in),
    ]
    draw.polygon(pts, fill=color)


def _draw_glass_box(
    canvas: Image.Image,
    box: tuple[int, int, int, int],
    radius: int,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int] = (255, 255, 255, 255),
    outline_width: int = 3,
    shadow: bool = False,
):
    x0, y0, x1, y1 = box
    if shadow:
        pad = 24
        sw = (x1 - x0) + pad * 2
        sh = (y1 - y0) + pad * 2
        shadow_layer = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        sd = ImageDraw.Draw(shadow_layer)
        sd.rounded_rectangle(
            [pad, pad + 4, pad + (x1 - x0), pad + (y1 - y0) + 4],
            radius=radius,
            fill=(125, 168, 206, 42),
        )
        shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=9))
        canvas.alpha_composite(shadow_layer, dest=(x0 - pad, y0 - pad))

    overlay = Image.new("RGBA", (x1 - x0 + 2, y1 - y0 + 2), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    od.rounded_rectangle(
        [0, 0, x1 - x0, y1 - y0],
        radius=radius,
        fill=fill,
        outline=outline,
        width=outline_width,
    )
    canvas.alpha_composite(overlay, dest=(x0, y0))


def _make_circular_avatar(avatar_bytes: bytes | None, size_px: int, muted: bool = False) -> Image.Image:
    """Creates a crisp circular avatar (or default R$ badge) of diameter size_px."""
    if avatar_bytes:
        try:
            av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA")
            av = ImageOps.fit(av, (size_px, size_px), method=Image.Resampling.LANCZOS)
            if muted:
                gray = ImageOps.grayscale(av.convert("RGB")).convert("RGBA")
                av = Image.blend(av, gray, 0.55)
                r, g, b, a = av.split()
                a = a.point(lambda p: int(p * 0.82))
                av = Image.merge("RGBA", (r, g, b, a))
            # Anti-aliased circular mask (2x supersampled)
            mask = Image.new("L", (size_px * 2, size_px * 2), 0)
            ImageDraw.Draw(mask).ellipse([0, 0, size_px * 2 - 1, size_px * 2 - 1], fill=255)
            mask = mask.resize((size_px, size_px), Image.Resampling.LANCZOS)
            out = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
            out.paste(av, (0, 0), mask)
            return out
        except Exception as e:
            print(f"[AVATAR DECODE ERR] {_fmt_exc(e)}")

    # Default slate circular R$ avatar
    out = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    d.ellipse([0, 0, size_px - 1, size_px - 1], fill=(30, 41, 59, 255))
    # Subtle sky-blue hexagon accent
    cx, cy = size_px / 2, size_px / 2
    rad = size_px * 0.31
    hex_pts = [
        (cx, cy - rad),
        (cx + rad * 0.866, cy - rad * 0.5),
        (cx + rad * 0.866, cy + rad * 0.5),
        (cx, cy + rad),
        (cx - rad * 0.866, cy + rad * 0.5),
        (cx - rad * 0.866, cy - rad * 0.5),
    ]
    hex_layer = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
    ImageDraw.Draw(hex_layer).polygon(hex_pts, fill=(56, 189, 248, 64))
    out.alpha_composite(hex_layer)
    fnt = _get_font("JetBrainsMono-ExtraBold.ttf", max(16, int(size_px * 0.28)))
    d2 = ImageDraw.Draw(out)
    d2.text((cx, cy), "R$", font=fnt, fill=(224, 242, 254, 255), anchor="mm")
    return out


def _draw_brand_logo(canvas: Image.Image, x: int, y: int, target_h: int, shop_name: str = "ASHOP"):
    logo = _load_logo()
    if logo is not None:
        ratio = target_h / max(1, logo.height)
        new_w = max(1, int(round(logo.width * ratio)))
        scaled = logo.resize((new_w, target_h), Image.Resampling.LANCZOS)
        canvas.alpha_composite(scaled, dest=(x, y))
    else:
        draw = ImageDraw.Draw(canvas)
        fnt = _get_font("Outfit-Black.ttf", int(target_h * 0.78))
        draw.text((x, y + target_h // 2), shop_name.upper(), font=fnt, fill=(30, 41, 59, 255), anchor="lm")


def _draw_status_badge(
    canvas: Image.Image,
    right_x: int,
    center_y: int,
    text: str,
    bg_color: tuple[int, int, int, int],
    fg_color: tuple[int, int, int, int],
):
    font = _get_font("Outfit-Bold.ttf", 25)
    tmp_draw = ImageDraw.Draw(canvas)
    tw, th = _text_size(tmp_draw, text, font)
    pad_x = 34
    star_gap = 14
    star_r = 9
    pill_w = pad_x * 2 + tw + star_gap + star_r * 2
    pill_h = 54
    x0 = right_x - pill_w
    y0 = center_y - pill_h // 2

    pill = Image.new("RGBA", (pill_w + 2, pill_h + 2), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill)
    pd.rounded_rectangle([0, 0, pill_w, pill_h], radius=pill_h // 2, fill=bg_color)
    pd.text((pad_x, pill_h // 2), text, font=font, fill=fg_color, anchor="lm")
    star_cx = pad_x + tw + star_gap + star_r
    star_col = (fg_color[0], fg_color[1], fg_color[2], 215)
    _draw_four_point_star(pd, star_cx, pill_h / 2, star_r, star_col)
    canvas.alpha_composite(pill, dest=(x0, y0))
    return pill_w


def _draw_promo_badge(
    canvas: Image.Image,
    right_x: int,
    center_y: int,
    text: str,
    fill_rgba: tuple[int, int, int, int] = (224, 242, 254, 255),
    text_rgba: tuple[int, int, int, int] = (3, 105, 161, 255),
) -> int:
    font = _get_font("Outfit-Bold.ttf", 24)
    tmp_draw = ImageDraw.Draw(canvas)
    tw, _ = _text_size(tmp_draw, text, font)
    pad_x = 28
    pill_w = pad_x * 2 + tw
    pill_h = 54
    x0 = right_x - pill_w
    y0 = center_y - pill_h // 2

    pill = Image.new("RGBA", (pill_w + 2, pill_h + 2), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill)
    pd.rounded_rectangle([0, 0, pill_w, pill_h], radius=pill_h // 2, fill=fill_rgba)
    pd.text((pill_w // 2, pill_h // 2), text, font=font, fill=text_rgba, anchor="mm")
    canvas.alpha_composite(pill, dest=(x0, y0))
    return pill_w


def _build_dynamic_frost_card(
    width: int,
    height: int,
    overlay_before_clip: Image.Image | None = None,
) -> Image.Image:
    """
    Constructs a variable-height icy-frost rounded card (2x DPI) for multi-account receipts,
    compositing the baked frost waves/sparkles art with crisp borders so corners never stretch.
    """
    # 135-deg linear gradient: #E8F4FD -> #D9EEFC (48%) -> #CBE6FA (100%)
    xs = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    ys = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    t = (xs + ys) * 0.5

    c0 = np.array([232, 244, 253], dtype=np.float32)
    c1 = np.array([217, 238, 252], dtype=np.float32)
    c2 = np.array([203, 230, 250], dtype=np.float32)

    low_mask = t <= 0.48
    t_low = np.clip(t / 0.48, 0.0, 1.0)[..., None]
    t_high = np.clip((t - 0.48) / 0.52, 0.0, 1.0)[..., None]

    rgb = np.where(
        low_mask[..., None],
        c0 + (c1 - c0) * t_low,
        c1 + (c2 - c1) * t_high,
    )
    rgba = np.empty((height, width, 4), dtype=np.uint8)
    rgba[..., :3] = np.clip(rgb, 0, 255).astype(np.uint8)
    rgba[..., 3] = 255
    base = Image.fromarray(rgba, mode="RGBA")

    # Composite baked transparent frost art (waves + watermarks + sparkles)
    frost_art = _load_template("receipt_frost_art.png")
    if frost_art is not None:
        if height <= frost_art.height:
            base.alpha_composite(frost_art.crop((0, 0, width, height)), dest=(0, 0))
        else:
            # Anchor top decorative band at top & bottom band at bottom
            top_h = min(320, frost_art.height)
            bot_h = min(260, frost_art.height - top_h)
            base.alpha_composite(frost_art.crop((0, 0, width, top_h)), dest=(0, 0))
            base.alpha_composite(
                frost_art.crop((0, frost_art.height - bot_h, width, frost_art.height)),
                dest=(0, height - bot_h),
            )

    if overlay_before_clip is not None:
        base.alpha_composite(overlay_before_clip, dest=(0, 0))

    # Anti-aliased outer rounded clip mask
    radius = 44
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width - 1, height - 1], radius=radius, fill=255)
    card = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    card.paste(base, (0, 0), mask)

    # Outer border (#86B6DC, 4px) + inner crisp white border (inset 8px, 4px)
    border_layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    bd = ImageDraw.Draw(border_layer)
    bd.rounded_rectangle(
        [0, 0, width - 1, height - 1],
        radius=radius,
        outline=(134, 182, 220, 255),
        width=4,
    )
    bd.rounded_rectangle(
        [8, 8, width - 9, height - 9],
        radius=34,
        outline=(255, 255, 255, 235),
        width=4,
    )
    card.alpha_composite(border_layer)
    return card


# ==========================================
# CARD 1: ORDER RECEIPT RENDERER (PIL)
# ==========================================
def _render_receipt_sync(
    ref_id: str,
    accounts: list[tuple[str, int]],
    avatars: list[bytes | None],
    robux_amount: int,
    sale_price: int,
    status: str,
    censor: bool,
    shop_name: str,
    method: str = "PLUS",
    display_names: list[str | None] | None = None,
    order_date_str: str = "",
    promo_tag: str = "",
    bonus_robux: int = 0,
) -> io.BytesIO:
    is_giftcard = str(method or "PLUS").upper().strip() == "GIFTCARD"
    promo_clean = (promo_tag or "").strip()
    bonus_val = max(0, int(bonus_robux or 0))
    has_promo = bool(promo_clean or bonus_val > 0)
    is_xmas_promo = promo_clean.upper().startswith("XMAS")
    if is_xmas_promo:
        promo_pill_txt = "XMAS PROMO"
        promo_fill_rgba = (220, 38, 38, 255)
        promo_text_rgba = (255, 255, 255, 255)
    elif promo_clean.upper() == "APP_FIRST_5PCT":
        promo_pill_txt = "FIRST APP +5%"
        promo_fill_rgba = (224, 242, 254, 255)
        promo_text_rgba = (3, 105, 161, 255)
    elif promo_clean:
        promo_pill_txt = promo_clean.upper().replace("_", " ")[:18]
        promo_fill_rgba = (224, 242, 254, 255)
        promo_text_rgba = (3, 105, 161, 255)
    else:
        promo_pill_txt = "BONUS ROBUX"
        promo_fill_rgba = (224, 242, 254, 255)
        promo_text_rgba = (3, 105, 161, 255)
    status_upper = status.upper().replace("-", "_").strip()
    is_hold = status_upper in ("ON_HOLD", "HOLD", "FAILED")
    is_completed = status_upper == "COMPLETED"
    is_partial = "PARTIAL" in status_upper

    if is_hold:
        badge_bg, badge_fg = (254, 202, 202, 255), (127, 29, 29, 255)
        badge_txt = "ORDER ON-HOLD"
        ring_file = "ring_onhold.png"
    elif is_completed:
        badge_bg, badge_fg = (184, 235, 208, 255), (30, 86, 59, 255)
        badge_txt = "ORDER COMPLETED"
        ring_file = "ring_completed.png"
    elif is_partial:
        badge_bg, badge_fg = (186, 230, 253, 255), (3, 105, 161, 255)
        badge_txt = "PARTIAL DELIVERY"
        ring_file = "ring_pending.png"
    else:
        badge_bg, badge_fg = (253, 230, 138, 255), (120, 53, 15, 255)
        badge_txt = "ORDER PENDING"
        ring_file = "ring_pending.png"

    clean_ref = ref_id.strip()
    if not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    W = 1500
    PAD_X = 52
    DISCLAIMER = "This digital voucher only means you paid for the product, NOT whether you are eligible to receive the product."

    if len(accounts) == 1:
        bg = _load_template("receipt_single_bg.png")
        H = 636
        canvas = bg.copy() if bg is not None else _build_dynamic_frost_card(W, H)

        # Header
        _draw_brand_logo(canvas, PAD_X, 40, target_h=68, shop_name=shop_name)
        status_w = _draw_status_badge(canvas, W - PAD_X, 74, badge_txt, badge_bg, badge_fg)
        if has_promo:
            _draw_promo_badge(canvas, W - PAD_X - status_w - 16, 74, promo_pill_txt, promo_fill_rgba, promo_text_rgba)

        # Avatar + starry ring
        av_container_x = PAD_X
        av_container_y = 186
        av_img = _make_circular_avatar(avatars[0], size_px=216, muted=is_hold)
        canvas.alpha_composite(av_img, dest=(av_container_x + 30, av_container_y + 30))
        ring_img = _load_template(ring_file)
        if ring_img is not None:
            if ring_img.size != (276, 276):
                ring_img = ring_img.resize((276, 276), Image.Resampling.LANCZOS)
            canvas.alpha_composite(ring_img, dest=(av_container_x, av_container_y))

        # Main right column
        col_x0 = av_container_x + 276 + 48
        col_x1 = W - PAD_X
        draw = ImageDraw.Draw(canvas)

        uname = accounts[0][0]
        raw_dname = (display_names[0] or "").strip() if display_names else ""
        handle_txt = f"@{_mask_username(uname) if censor else uname}"
        f_doc = _get_font("Outfit-Medium.ttf", 31)
        doc_txt = "DIGITAL VOUCHER"
        doc_w, _ = _text_size(draw, doc_txt, f_doc)
        max_user_w = (col_x1 - col_x0) - doc_w - 28

        if is_giftcard:
            f_user = _get_font("Outfit-ExtraBold.ttf", 54)
            disp_uname = _truncate_text(draw, "Roblox Gift Card", f_user, max_user_w)
            draw.text((col_x0, 214), disp_uname, font=f_user, fill=(36, 51, 66, 255), anchor="ls")
        elif raw_dname and raw_dname.lower() != uname.strip().lower():
            # Keep Display Name UNMASKED even on public censored receipts; only mask @username
            f_dname = _get_font("Outfit-ExtraBold.ttf", 40)
            f_handle = _get_font("Outfit-SemiBold.ttf", 23)
            fit_dname = _truncate_text(draw, raw_dname, f_dname, max_user_w)
            fit_handle = _truncate_text(draw, handle_txt, f_handle, max_user_w)
            draw.text((col_x0, 192), fit_dname, font=f_dname, fill=(36, 51, 66, 255), anchor="ls")
            draw.text((col_x0, 222), fit_handle, font=f_handle, fill=(82, 101, 122, 255), anchor="ls")
        else:
            f_user = _get_font("Outfit-ExtraBold.ttf", 54)
            disp_uname = _truncate_text(draw, handle_txt, f_user, max_user_w)
            draw.text((col_x0, 214), disp_uname, font=f_user, fill=(36, 51, 66, 255), anchor="ls")

        draw.text((col_x1, 212), doc_txt, font=f_doc, fill=(54, 73, 94, 255), anchor="rs")

        # Glass amount card
        box_y0, box_y1 = 236, 400
        _draw_glass_box(
            canvas,
            (col_x0, box_y0, col_x1, box_y1),
            radius=32,
            fill=(255, 255, 255, 224),
            outline=(255, 255, 255, 255),
            outline_width=3,
            shadow=True,
        )

        draw = ImageDraw.Draw(canvas)
        mid_x = (col_x0 + col_x1) // 2
        _draw_dashed_line(draw, (mid_x, box_y0 + 30), (mid_x, box_y1 - 30), color=(148, 163, 184, 255), width=4, dash_len=10, gap_len=8)

        # Left half: Robux icon + value + QUANTITY (or Gift Card item)
        left_cx = (col_x0 + mid_x) // 2
        if is_giftcard:
            qty = max(1, int(robux_amount or 1))
            rbx_txt = "$10 Card" if qty == 1 else f"{qty}x $10 Card"
            val_size = 50
            f_val = _get_font("Outfit-ExtraBold.ttf", val_size)
            while val_size > 30:
                tw, _ = _text_size(draw, rbx_txt, f_val)
                if tw <= (mid_x - col_x0 - 44):
                    break
                val_size -= 4
                f_val = _get_font("Outfit-ExtraBold.ttf", val_size)
            val_cy = box_y0 + 64
            draw.text((left_cx, val_cy), rbx_txt, font=f_val, fill=(15, 23, 42, 255), anchor="mm")
        else:
            rbx_txt = f"{robux_amount:,} R$"
            val_size = 56
            f_val = _get_font("Outfit-ExtraBold.ttf", val_size)
            icon_sz = 56
            gap = 16
            while val_size > 34:
                tw, _ = _text_size(draw, rbx_txt, f_val)
                if tw + icon_sz + gap <= (mid_x - col_x0 - 44):
                    break
                val_size -= 4
                f_val = _get_font("Outfit-ExtraBold.ttf", val_size)

            tw, _ = _text_size(draw, rbx_txt, f_val)
            total_w = icon_sz + gap + tw
            start_x = left_cx - total_w // 2
            val_cy = box_y0 + 64
            rbx_icon = _get_robux_icon(icon_sz)
            if rbx_icon is not None:
                canvas.alpha_composite(rbx_icon, dest=(start_x, val_cy - icon_sz // 2))
            draw = ImageDraw.Draw(canvas)
            draw.text((start_x + icon_sz + gap, val_cy), rbx_txt, font=f_val, fill=(15, 23, 42, 255), anchor="lm")

        f_cap = _get_font("Outfit-SemiBold.ttf", 21)
        if not is_giftcard and bonus_val > 0:
            is_partial_st = str(status or "").upper().strip() == "PARTIAL"
            cap_txt = f"SENT SO FAR · ORDER +{bonus_val:,} R$" if is_partial_st else f"INCL. +{bonus_val:,} R$ BONUS"
            cap_fill = (3, 105, 161, 255) if is_partial_st else (21, 128, 61, 255)
            cap_sz = 20
            f_bcap = _get_font("Outfit-Bold.ttf", cap_sz)
            max_cap_w = mid_x - col_x0 - 24
            while cap_sz > 15:
                cw, _ = _text_size(draw, cap_txt, f_bcap)
                if cw <= max_cap_w:
                    break
                cap_sz -= 2
                f_bcap = _get_font("Outfit-Bold.ttf", cap_sz)
            draw.text((left_cx, box_y1 - 34), cap_txt, font=f_bcap, fill=cap_fill, anchor="mm")
        else:
            draw.text((left_cx, box_y1 - 34), "QUANTITY", font=f_cap, fill=(71, 85, 105, 255), anchor="mm")

        # Right half: Price value + PRICE
        right_cx = (mid_x + col_x1) // 2
        price_txt = f"{sale_price:,} MMK"
        p_size = 56
        f_pval = _get_font("Outfit-ExtraBold.ttf", p_size)
        while p_size > 32:
            pw, _ = _text_size(draw, price_txt, f_pval)
            if pw <= (col_x1 - mid_x - 40):
                break
            p_size -= 4
            f_pval = _get_font("Outfit-ExtraBold.ttf", p_size)

        draw.text((right_cx, val_cy), price_txt, font=f_pval, fill=(15, 23, 42, 255), anchor="mm")
        draw.text((right_cx, box_y1 - 34), "PRICE", font=f_cap, fill=(71, 85, 105, 255), anchor="mm")

        # Ref line + right-aligned MMT date
        f_ref = _get_font("JetBrainsMono-SemiBold.ttf", 26)
        draw.text((col_x0 + 4, 444), f"REF: {clean_ref}", font=f_ref, fill=(30, 41, 59, 255), anchor="lm")
        if order_date_str:
            f_dt = _get_font("Outfit-Medium.ttf", 24)
            draw.text((col_x1 - 4, 444), order_date_str, font=f_dt, fill=(71, 85, 105, 255), anchor="rm")

        footer_y = H - 84
    else:
        # Dynamic height multi-account receipt
        n_rows = len(accounts)
        row_h = 84
        row_gap = 12
        top_section_h = 196
        rows_total_h = n_rows * row_h + max(0, n_rows - 1) * row_gap
        summary_h = 78
        footer_h = 96
        H = max(636, top_section_h + rows_total_h + 24 + summary_h + 26 + footer_h)

        canvas = _build_dynamic_frost_card(W, H)

        # Header
        _draw_brand_logo(canvas, PAD_X, 40, target_h=68, shop_name=shop_name)
        status_w = _draw_status_badge(canvas, W - PAD_X, 74, badge_txt, badge_bg, badge_fg)
        if has_promo:
            _draw_promo_badge(canvas, W - PAD_X - status_w - 16, 74, promo_pill_txt, promo_fill_rgba, promo_text_rgba)

        draw = ImageDraw.Draw(canvas)
        f_ref = _get_font("JetBrainsMono-SemiBold.ttf", 27)
        f_doc = _get_font("Outfit-Medium.ttf", 25)
        draw.text((PAD_X, 152), f"REF: {clean_ref}", font=f_ref, fill=(30, 41, 59, 255), anchor="lm")
        right_hdr = f"DIGITAL VOUCHER  •  {order_date_str}" if order_date_str else "DIGITAL VOUCHER"
        draw.text((W - PAD_X, 152), right_hdr, font=f_doc, fill=(54, 73, 94, 255), anchor="rm")

        cur_y = top_section_h
        f_row_user = _get_font("Outfit-ExtraBold.ttf", 30)
        f_row_dn = _get_font("Outfit-ExtraBold.ttf", 26)
        f_row_hnd = _get_font("Outfit-SemiBold.ttf", 20)
        f_row_amt = _get_font("Outfit-ExtraBold.ttf", 31)
        sm_icon = _get_robux_icon(36)

        for idx, (uname, amt) in enumerate(accounts):
            handle_txt = f"@{_mask_username(uname) if censor else uname}"
            raw_dn = (display_names[idx] or "").strip() if (display_names and idx < len(display_names)) else ""
            _draw_glass_box(
                canvas,
                (PAD_X, cur_y, W - PAD_X, cur_y + row_h),
                radius=24,
                fill=(255, 255, 255, 224),
                outline=(255, 255, 255, 255),
                outline_width=2,
            )

            # Small circular avatar with border
            thumb_sz = 52
            av_b = avatars[idx] if idx < len(avatars) else None
            thumb = _make_circular_avatar(av_b, size_px=thumb_sz, muted=is_hold)
            tx = PAD_X + 26
            ty = cur_y + (row_h - thumb_sz) // 2
            canvas.alpha_composite(thumb, dest=(tx, ty))
            draw = ImageDraw.Draw(canvas)
            draw.ellipse([tx - 2, ty - 2, tx + thumb_sz + 1, ty + thumb_sz + 1], outline=(92, 118, 141, 255), width=3)

            amt_txt = f"{amt:,} R$"
            amt_w, _ = _text_size(draw, amt_txt, f_row_amt)
            max_u_w = (W - PAD_X * 2) - 120 - amt_w - 60
            cy_row = cur_y + row_h // 2

            if raw_dn and raw_dn.lower() != uname.strip().lower():
                fit_dn = _truncate_text(draw, raw_dn, f_row_dn, max_u_w)
                fit_hnd = _truncate_text(draw, handle_txt, f_row_hnd, max_u_w)
                draw.text((tx + thumb_sz + 20, cy_row - 13), fit_dn, font=f_row_dn, fill=(36, 51, 66, 255), anchor="lm")
                draw.text((tx + thumb_sz + 20, cy_row + 15), fit_hnd, font=f_row_hnd, fill=(82, 101, 122, 255), anchor="lm")
            else:
                disp_uname = _truncate_text(draw, handle_txt, f_row_user, max_u_w)
                draw.text((tx + thumb_sz + 20, cy_row), disp_uname, font=f_row_user, fill=(36, 51, 66, 255), anchor="lm")

            draw.text((W - PAD_X - 28, cy_row), amt_txt, font=f_row_amt, fill=(15, 23, 42, 255), anchor="rm")
            if sm_icon is not None:
                canvas.alpha_composite(sm_icon, dest=(W - PAD_X - 28 - amt_w - 48, cy_row - 18))

            cur_y += row_h + row_gap

        # Summary bar
        sum_y = cur_y + 12
        _draw_glass_box(
            canvas,
            (PAD_X, sum_y, W - PAD_X, sum_y + summary_h),
            radius=24,
            fill=(255, 255, 255, 235),
            outline=(255, 255, 255, 255),
            outline_width=3,
        )
        draw = ImageDraw.Draw(canvas)
        tot_rbx = sum(a[1] for a in accounts)
        part1 = "TOTAL: "
        part2 = f"{tot_rbx:,} R$  •  {sale_price:,} MMK"
        part3 = f"  (+{bonus_val:,} BONUS)" if bonus_val > 0 else ""
        sum_size = 30
        f_sum = _get_font("Outfit-ExtraBold.ttf", sum_size)
        max_sum_w = (W - PAD_X * 2) - 48
        while sum_size > 20:
            w1, _ = _text_size(draw, part1, f_sum)
            w2, _ = _text_size(draw, part2, f_sum)
            w3, _ = _text_size(draw, part3, f_sum) if part3 else (0, 0)
            if w1 + w2 + w3 <= max_sum_w:
                break
            sum_size -= 2
            f_sum = _get_font("Outfit-ExtraBold.ttf", sum_size)
        w1, _ = _text_size(draw, part1, f_sum)
        w2, _ = _text_size(draw, part2, f_sum)
        w3, _ = _text_size(draw, part3, f_sum) if part3 else (0, 0)
        sx = (W - (w1 + w2 + w3)) // 2
        sy = sum_y + summary_h // 2
        draw.text((sx, sy), part1, font=f_sum, fill=(43, 108, 176, 255), anchor="lm")
        draw.text((sx + w1, sy), part2, font=f_sum, fill=(15, 23, 42, 255), anchor="lm")
        if part3:
            draw.text((sx + w1 + w2, sy), part3, font=f_sum, fill=(21, 128, 61, 255), anchor="lm")

        footer_y = H - 84

    # Footer dashed line + disclaimer
    draw = ImageDraw.Draw(canvas)
    _draw_dashed_line(
        draw,
        (PAD_X, footer_y),
        (W - PAD_X, footer_y),
        color=(125, 168, 206, 155),
        width=4,
        dash_len=12,
        gap_len=10,
    )
    f_disc = _get_font("Outfit-Medium.ttf", 22)
    draw.text((W // 2, footer_y + 40), DISCLAIMER, font=f_disc, fill=(30, 41, 59, 255), anchor="mm")

    out_io = io.BytesIO()
    canvas.save(out_io, format="PNG", compress_level=1)
    out_io.seek(0)
    return out_io


def _build_corner_giftcard_overlay(width: int, height: int) -> Image.Image | None:
    """Creates a zoomed, rotated bottom-right corner gift card graphic like modern fintech cards."""
    raw_gc = _load_asset_image("robuxgiftcard.png")
    if raw_gc is None:
        return None

    # Crop below the transparent top peg-slot so the card face looks sleek and credit-card-like
    crop_box = (94, 82, min(418, raw_gc.width), min(507, raw_gc.height))
    card_face = raw_gc.crop(crop_box).convert("RGBA")

    # Zoom in cleanly for crisp corner presence
    target_w = 560
    target_h = int(round(card_face.height * (target_w / max(1, card_face.width))))
    card_zoomed = card_face.resize((target_w, target_h), Image.Resampling.LANCZOS)

    # Apply smooth rounded corners to the card face
    c_mask = Image.new("L", (target_w * 2, target_h * 2), 0)
    ImageDraw.Draw(c_mask).rounded_rectangle(
        [0, 0, target_w * 2 - 1, target_h * 2 - 1],
        radius=56,
        fill=255,
    )
    c_mask = c_mask.resize((target_w, target_h), Image.Resampling.LANCZOS)
    rounded_card = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    rounded_card.paste(card_zoomed, (0, 0), c_mask)

    # Subtle glass specular rim on the card edge
    rim = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle(
        [1, 1, target_w - 2, target_h - 2],
        radius=28,
        outline=(255, 255, 255, 115),
        width=3,
    )
    rounded_card.alpha_composite(rim)

    # Add soft ambient shadow before rotating
    pad = 40
    with_shadow = Image.new("RGBA", (target_w + pad * 2, target_h + pad * 2), (0, 0, 0, 0))
    shadow_alpha = rounded_card.split()[3].point(lambda p: int(p * 0.34))
    shadow_img = Image.new("RGBA", (target_w, target_h), (15, 23, 42, 0))
    shadow_img.putalpha(shadow_alpha)
    with_shadow.paste(shadow_img, (pad - 10, pad + 14))
    with_shadow = with_shadow.filter(ImageFilter.GaussianBlur(radius=18))
    with_shadow.alpha_composite(rounded_card, dest=(pad, pad))

    # Tilt stylishly and anchor into the bottom-right corner so it bleeds off the card edges
    tilted = with_shadow.rotate(20, resample=Image.Resampling.BICUBIC, expand=True)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    dest_x = width - tilted.width + 235
    dest_y = height - tilted.height + 245
    layer.alpha_composite(tilted, dest=(dest_x, dest_y))
    return layer


def _render_giftcard_voucher_sync(
    ref_id: str,
    robux_amount: int,
    sale_price: int,
    masked_code: str = "",
    status: str = "DELIVERED",
    timestamp_str: str = "",
    shop_name: str = "ASHOP",
) -> io.BytesIO:
    """Renders a redesigned AShop Gift Card digital voucher receipt with corner-embedded card art."""
    from config_db import MMT_TZ, format_giftcard_item_label

    status_upper = (status or "DELIVERED").upper().replace("-", "_").strip()
    if status_upper in ("ON_HOLD", "HOLD", "FAILED"):
        badge_bg, badge_fg = (254, 202, 202, 255), (127, 29, 29, 255)
        badge_txt = "ON-HOLD"
    elif status_upper in ("COMPLETED", "DELIVERED"):
        badge_bg, badge_fg = (184, 235, 208, 255), (30, 86, 59, 255)
        badge_txt = "DELIVERED"
    else:
        badge_bg, badge_fg = (253, 230, 138, 255), (120, 53, 15, 255)
        badge_txt = "PENDING"

    clean_ref = (ref_id or "").strip()
    if clean_ref and not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    if not timestamp_str:
        timestamp_str = datetime.now(MMT_TZ).strftime("%b %d, %Y  •  %I:%M %p").replace("  0", "  ")

    item_title = format_giftcard_item_label(robux_amount, short=False)
    from config_db import mask_giftcard_code, parse_giftcard_codes
    raw_lines = [ln.strip() for ln in str(masked_code or "").splitlines() if ln.strip()]
    safe_lines = [
        (ln if "XXXX" in ln.upper() else mask_giftcard_code(ln))
        for ln in raw_lines
    ]
    if not safe_lines:
        parsed_any = parse_giftcard_codes(masked_code or "")
        safe_lines = [mask_giftcard_code(c) for c in parsed_any]
    code_display = safe_lines[0] if safe_lines else "PENDING DELIVERY"
    amount_display = f"{int(sale_price or 0):,} MMK"

    W, H = 1500, 760
    PAD_X = 56
    CONTENT_R = 985

    corner_overlay = _build_corner_giftcard_overlay(W, H)
    canvas = _build_dynamic_frost_card(W, H, overlay_before_clip=corner_overlay)

    # Header
    _draw_brand_logo(canvas, PAD_X, 42, target_h=68, shop_name=shop_name)
    _draw_status_badge(canvas, W - PAD_X, 76, badge_txt, badge_bg, badge_fg)

    draw = ImageDraw.Draw(canvas)
    f_eyebrow = _get_font("Outfit-Bold.ttf", 22)
    draw.text((PAD_X, 158), "DIGITAL GIFT CARD VOUCHER", font=f_eyebrow, fill=(43, 108, 176, 255), anchor="lm")

    # Item Title (kept cleanly in left/main column away from the corner-embedded card)
    title_sz = 42
    f_title = _get_font("Outfit-ExtraBold.ttf", title_sz)
    max_title_w = 840
    while title_sz > 26:
        tw, _ = _text_size(draw, item_title, f_title)
        if tw <= max_title_w:
            break
        title_sz -= 2
        f_title = _get_font("Outfit-ExtraBold.ttf", title_sz)
    item_fit = _truncate_text(draw, item_title, f_title, max_title_w)
    draw.text((PAD_X, 206), item_fit, font=f_title, fill=(15, 23, 42, 255), anchor="lm")

    # Masked Code Glass Card
    code_y0, code_y1 = 258, 426
    _draw_glass_box(
        canvas,
        (PAD_X, code_y0, CONTENT_R, code_y1),
        radius=30,
        fill=(255, 255, 255, 235),
        outline=(134, 182, 220, 255),
        outline_width=3,
        shadow=True,
    )
    draw = ImageDraw.Draw(canvas)
    f_cap = _get_font("Outfit-SemiBold.ttf", 19)
    f_sec = _get_font("Outfit-Medium.ttf", 18)
    code_cap_label = f"VOUCHER CODES ({len(safe_lines)}x PROTECTED)" if len(safe_lines) > 1 else "VOUCHER CODE (PROTECTED)"
    draw.text((PAD_X + 32, code_y0 + 34), code_cap_label, font=f_cap, fill=(71, 85, 105, 255), anchor="lm")
    draw.text((CONTENT_R - 32, code_y0 + 34), "MASKED FOR SECURITY", font=f_sec, fill=(100, 116, 139, 255), anchor="rm")

    max_code_w = (CONTENT_R - PAD_X) - 64
    if len(safe_lines) > 1:
        shown_lines = safe_lines[:2]
        if len(safe_lines) > 2:
            shown_lines[-1] = f"{shown_lines[-1]}  (+{len(safe_lines) - 2} more)"
        line_sz = 31
        f_code = _get_font("JetBrainsMono-ExtraBold.ttf", line_sz)
        while line_sz > 20:
            if all(_text_size(draw, ln, f_code)[0] <= max_code_w for ln in shown_lines):
                break
            line_sz -= 2
            f_code = _get_font("JetBrainsMono-ExtraBold.ttf", line_sz)
        y_centers = [code_y0 + 88, code_y0 + 132]
        for ln, yc in zip(shown_lines, y_centers):
            draw.text(((PAD_X + CONTENT_R) // 2, yc), _truncate_text(draw, ln, f_code, max_code_w), font=f_code, fill=(15, 23, 42, 255), anchor="mm")
    else:
        code_sz = 44
        f_code = _get_font("JetBrainsMono-ExtraBold.ttf", code_sz)
        while code_sz > 24:
            cw, _ = _text_size(draw, code_display, f_code)
            if cw <= max_code_w:
                break
            code_sz -= 2
            f_code = _get_font("JetBrainsMono-ExtraBold.ttf", code_sz)
        code_fit = _truncate_text(draw, code_display, f_code, max_code_w)
        draw.text(((PAD_X + CONTENT_R) // 2, code_y0 + 108), code_fit, font=f_code, fill=(15, 23, 42, 255), anchor="mm")

    # 3-Column Details Glass Row
    det_y0, det_y1 = 450, 610
    gap = 18
    avail_w = (CONTENT_R - PAD_X) - gap * 2
    w1 = int(round(avail_w * 0.36))
    w2 = int(round(avail_w * 0.35))
    w3 = avail_w - w1 - w2

    detail_cols = [
        (PAD_X, w1, "ORDER ID", clean_ref or "N/A", "JetBrainsMono-SemiBold.ttf", 24, 16),
        (PAD_X + w1 + gap, w2, "DATE & TIME", timestamp_str, "Outfit-Bold.ttf", 22, 16),
        (PAD_X + w1 + gap + w2 + gap, w3, "AMOUNT PAID", amount_display, "Outfit-ExtraBold.ttf", 29, 19),
    ]

    for cx0, cw, lbl, val, font_name, sz_start, sz_min in detail_cols:
        _draw_glass_box(
            canvas,
            (cx0, det_y0, cx0 + cw, det_y1),
            radius=24,
            fill=(255, 255, 255, 226),
            outline=(255, 255, 255, 255),
            outline_width=3,
        )
        draw = ImageDraw.Draw(canvas)
        draw.text((cx0 + 24, det_y0 + 36), lbl, font=f_cap, fill=(71, 85, 105, 255), anchor="lm")
        v_sz = sz_start
        f_val = _get_font(font_name, v_sz)
        while v_sz > sz_min:
            vw, _ = _text_size(draw, val, f_val)
            if vw <= cw - 44:
                break
            v_sz -= 1
            f_val = _get_font(font_name, v_sz)
        val_fit = _truncate_text(draw, val, f_val, cw - 44)
        draw.text((cx0 + 24, det_y0 + 102), val_fit, font=f_val, fill=(15, 23, 42, 255), anchor="lm")

    # Footer (aligned cleanly with left content column, avoiding corner gift card graphic)
    footer_y = 656
    draw = ImageDraw.Draw(canvas)
    _draw_dashed_line(
        draw,
        (PAD_X, footer_y),
        (CONTENT_R, footer_y),
        color=(125, 168, 206, 165),
        width=4,
        dash_len=12,
        gap_len=10,
    )
    f_foot = _get_font("Outfit-Medium.ttf", 21)
    foot_txt = f"Redeem at roblox.com/redeem  •  Official Digital Voucher by {shop_name.upper()}"
    draw.text((PAD_X, 700), foot_txt, font=f_foot, fill=(30, 41, 59, 255), anchor="lm")

    out_io = io.BytesIO()
    canvas.save(out_io, format="PNG", compress_level=1)
    out_io.seek(0)
    return out_io


async def generate_giftcard_voucher_image(
    ref_id: str,
    robux_amount: int,
    sale_price: int,
    masked_code: str = "",
    status: str = "DELIVERED",
    timestamp_str: str = "",
    shop_name: str = "ASHOP",
) -> io.BytesIO:
    """Renders a Gift Card digital voucher PNG without Roblox avatar or username."""
    return await asyncio.to_thread(
        _render_giftcard_voucher_sync,
        ref_id,
        robux_amount,
        sale_price,
        masked_code,
        status,
        timestamp_str,
        shop_name,
    )


def _render_bf_voucher_sync(
    ref_id: str,
    account_title: str,
    sale_price: int,
    warranty_label: str = "24h Basic Warranty",
    status: str = "DELIVERED",
    timestamp_str: str = "",
    shop_name: str = "ASHOP",
) -> io.BytesIO:
    """Renders a vouch-safe Blox Fruits 1-of-1 Account voucher PNG (NEVER prints credentials/password)."""
    from config_db import MMT_TZ

    status_upper = (status or "DELIVERED").upper().replace("-", "_").strip()
    if status_upper in ("ON_HOLD", "HOLD", "FAILED"):
        badge_bg, badge_fg = (254, 202, 202, 255), (127, 29, 29, 255)
        badge_txt = "ON-HOLD"
    elif status_upper in ("COMPLETED", "DELIVERED"):
        badge_bg, badge_fg = (184, 235, 208, 255), (30, 86, 59, 255)
        badge_txt = "DELIVERED"
    else:
        badge_bg, badge_fg = (253, 230, 138, 255), (120, 53, 15, 255)
        badge_txt = "PENDING"

    clean_ref = (ref_id or "").strip()
    if clean_ref and not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"

    if not timestamp_str:
        timestamp_str = datetime.now(MMT_TZ).strftime("%b %d, %Y  •  %I:%M %p").replace("  0", "  ")

    title_display = (account_title or "Blox Fruits 1-of-1 Account").strip()
    warranty_display = (warranty_label or "Standard (No Warranty)").strip()
    amount_display = f"{int(sale_price or 0):,} MMK"

    W, H = 1500, 760
    PAD_X = 56
    CONTENT_R = W - PAD_X

    canvas = _build_dynamic_frost_card(W, H)
    _draw_brand_logo(canvas, PAD_X, 42, target_h=68, shop_name=shop_name)
    _draw_status_badge(canvas, W - PAD_X, 76, badge_txt, badge_bg, badge_fg)

    draw = ImageDraw.Draw(canvas)
    f_eyebrow = _get_font("Outfit-Bold.ttf", 22)
    draw.text((PAD_X, 158), "BLOX FRUITS VAULT • 1-OF-1 ACCOUNT", font=f_eyebrow, fill=(43, 108, 176, 255), anchor="lm")

    title_sz = 42
    f_title = _get_font("Outfit-ExtraBold.ttf", title_sz)
    max_title_w = CONTENT_R - PAD_X
    while title_sz > 24:
        tw, _ = _text_size(draw, title_display, f_title)
        if tw <= max_title_w:
            break
        title_sz -= 2
        f_title = _get_font("Outfit-ExtraBold.ttf", title_sz)
    draw.text((PAD_X, 206), _truncate_text(draw, title_display, f_title, max_title_w), font=f_title, fill=(15, 23, 42, 255), anchor="lm")

    # Warranty & Protection Glass Card (credentials strictly hidden in DM & MiniApp only)
    box_y0, box_y1 = 258, 426
    _draw_glass_box(
        canvas,
        (PAD_X, box_y0, CONTENT_R, box_y1),
        radius=30,
        fill=(255, 255, 255, 235),
        outline=(134, 182, 220, 255),
        outline_width=3,
        shadow=True,
    )
    draw = ImageDraw.Draw(canvas)
    f_cap = _get_font("Outfit-SemiBold.ttf", 19)
    f_sec = _get_font("Outfit-Medium.ttf", 18)
    draw.text((PAD_X + 32, box_y0 + 34), "PROTECTION PLAN", font=f_cap, fill=(71, 85, 105, 255), anchor="lm")
    draw.text((CONTENT_R - 32, box_y0 + 34), "CREDENTIALS SENT PRIVATELY", font=f_sec, fill=(100, 116, 139, 255), anchor="rm")

    f_war = _get_font("Outfit-ExtraBold.ttf", 36)
    draw.text(
        ((PAD_X + CONTENT_R) // 2, box_y0 + 108),
        _truncate_text(draw, warranty_display, f_war, max_title_w - 64),
        font=f_war,
        fill=(15, 23, 42, 255),
        anchor="mm",
    )

    det_y0, det_y1 = 450, 610
    gap = 18
    avail_w = (CONTENT_R - PAD_X) - gap * 2
    w1 = int(round(avail_w * 0.36))
    w2 = int(round(avail_w * 0.35))
    w3 = avail_w - w1 - w2

    for cx0, cw, lbl, val, font_name, sz_start, sz_min in [
        (PAD_X, w1, "ORDER ID", clean_ref or "N/A", "JetBrainsMono-SemiBold.ttf", 24, 16),
        (PAD_X + w1 + gap, w2, "DATE & TIME", timestamp_str, "Outfit-Bold.ttf", 22, 16),
        (PAD_X + w1 + gap + w2 + gap, w3, "AMOUNT PAID", amount_display, "Outfit-ExtraBold.ttf", 29, 19),
    ]:
        _draw_glass_box(
            canvas,
            (cx0, det_y0, cx0 + cw, det_y1),
            radius=24,
            fill=(255, 255, 255, 226),
            outline=(255, 255, 255, 255),
            outline_width=3,
        )
        draw = ImageDraw.Draw(canvas)
        draw.text((cx0 + 24, det_y0 + 36), lbl, font=f_cap, fill=(71, 85, 105, 255), anchor="lm")
        v_sz = sz_start
        f_val = _get_font(font_name, v_sz)
        while v_sz > sz_min:
            vw, _ = _text_size(draw, val, f_val)
            if vw <= cw - 44:
                break
            v_sz -= 1
            f_val = _get_font(font_name, v_sz)
        draw.text((cx0 + 24, det_y0 + 102), _truncate_text(draw, val, f_val, cw - 44), font=f_val, fill=(15, 23, 42, 255), anchor="lm")

    footer_y = 656
    draw = ImageDraw.Draw(canvas)
    _draw_dashed_line(
        draw,
        (PAD_X, footer_y),
        (CONTENT_R, footer_y),
        color=(125, 168, 206, 165),
        width=4,
        dash_len=12,
        gap_len=10,
    )
    f_foot = _get_font("Outfit-Medium.ttf", 21)
    draw.text((PAD_X, 700), f"Login & password delivered in Telegram DM & Mini App  •  {shop_name.upper()}", font=f_foot, fill=(30, 41, 59, 255), anchor="lm")

    out_io = io.BytesIO()
    canvas.save(out_io, format="PNG", compress_level=1)
    out_io.seek(0)
    return out_io


async def generate_bf_voucher_image(
    ref_id: str,
    account_title: str,
    sale_price: int,
    warranty_label: str = "24h Basic Warranty",
    status: str = "DELIVERED",
    timestamp_str: str = "",
    shop_name: str = "ASHOP",
) -> io.BytesIO:
    """Renders a vouch-safe Blox Fruits Account PNG voucher without login credentials."""
    async with _RENDER_SEMAPHORE:
        return await asyncio.to_thread(
            _render_bf_voucher_sync,
            ref_id,
            account_title,
            sale_price,
            warranty_label,
            status,
            timestamp_str,
            shop_name,
        )


_BF_ICON_CACHE: OrderedDict[str, Image.Image] = OrderedDict()
_BF_ICON_CACHE_MAX = 64


def _load_bf_icon(slug: str) -> Image.Image | None:
    """Loads a Blox Fruits icon (.webp/.png) from assets/bf_icons/ with bounded LRU cache."""
    base_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "bf_icons")
    clean = str(slug or "").strip().lower().replace("_", "-").replace(" ", "-")
    clean = re.sub(r"[^a-z0-9\-]", "", clean)
    candidates = [clean, "blox-fruits"] if clean and clean != "blox-fruits" else ["blox-fruits"]
    for cand in candidates:
        if cand in _BF_ICON_CACHE:
            _BF_ICON_CACHE.move_to_end(cand)
            return _BF_ICON_CACHE[cand]
        for ext in (".webp", ".png"):
            fp = os.path.join(base_dir, f"{cand}{ext}")
            if os.path.isfile(fp):
                try:
                    img = Image.open(fp).convert("RGBA")
                    _BF_ICON_CACHE[cand] = img
                    if len(_BF_ICON_CACHE) > _BF_ICON_CACHE_MAX:
                        _BF_ICON_CACHE.popitem(last=False)
                    return img
                except Exception:
                    continue
    return None


def _fit_rgba_icon(img: Image.Image, box_px: int) -> Image.Image:
    w, h = img.size
    if w <= 0 or h <= 0:
        return img
    scale = min(box_px / w, box_px / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    return img.resize((nw, nh), Image.Resampling.LANCZOS)


def _render_bf_gp_receipt_sync(
    ref_id: str,
    item_label: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    status: str = "PENDING",
    censor: bool = False,
    timestamp_str: str = "",
    shop_name: str = "ASHOP",
    item_icons: str = "",
    avatar_bytes: bytes | None = None,
    display_name: str | None = None,
) -> io.BytesIO:
    from config_db import MMT_TZ, censor_roblox_name

    st_up = str(status or "PENDING").upper().replace("-", "_").strip()
    is_hold = st_up in ("ON_HOLD", "HOLD", "FAILED")
    if is_hold:
        badge_bg, badge_fg = (254, 202, 202, 255), (127, 29, 29, 255)
        badge_txt = "ORDER ON-HOLD"
    elif st_up in ("COMPLETED", "DELIVERED", "DONE"):
        badge_bg, badge_fg = (184, 235, 208, 255), (30, 86, 59, 255)
        badge_txt = "ORDER COMPLETED"
    elif "PARTIAL" in st_up:
        badge_bg, badge_fg = (186, 230, 253, 255), (3, 105, 161, 255)
        badge_txt = "PARTIAL DELIVERY"
    else:
        badge_bg, badge_fg = (253, 230, 138, 255), (120, 53, 15, 255)
        badge_txt = "ORDER PENDING"

    clean_ref = str(ref_id or "").strip()
    if clean_ref and not clean_ref.startswith("#"):
        clean_ref = f"#{clean_ref}"
    if not timestamp_str:
        timestamp_str = datetime.now(MMT_TZ).strftime("%d %b %Y • %H:%M")

    base_label = (item_label or "Blox Fruits Gamepass").strip()
    low_lbl = base_label.lower()
    raw_slugs = [s.strip() for s in str(item_icons or "").split(",") if s.strip()]
    if not raw_slugs:
        raw_slugs = ["blox-fruits"]
    is_gift_pass = (len(raw_slugs) == 1 and raw_slugs[0].lower() in ("blox-fruits", "blox-fruits-logo")) or ("gamepass gift" in low_lbl)
    is_gacha = "chromatic" in low_lbl or "gacha" in low_lbl
    is_limited_bundle = any(k in low_lbl for k in ("elemental bundle", "toxic bundle", "ultimate bundle"))
    is_perm = "permanent" in low_lbl and "+" not in low_lbl
    if is_gacha:
        kind_pill = "GACHA BOX"
        val_caption = "GACHA VALUE"
    elif is_limited_bundle:
        kind_pill = "LIMITED BUNDLE"
        val_caption = "BUNDLE VALUE"
    elif len(raw_slugs) > 1:
        kind_pill = "BF BUNDLE"
        val_caption = "BUNDLE VALUE"
    elif is_gift_pass:
        kind_pill = "GIFT PASS"
        val_caption = "GIFT VALUE"
    elif is_perm:
        kind_pill = "PERM FRUIT"
        val_caption = "PERM VALUE"
    else:
        kind_pill = "GAMEPASS"
        val_caption = "GAMEPASS VALUE"

    raw_uname = (roblox_user or "N/A").strip().lstrip("@")
    masked_uname = censor_roblox_name(raw_uname) if censor else raw_uname
    handle_txt = f"@{masked_uname}" if raw_uname.upper() != "N/A" else "Target Account"
    raw_dn = (display_name or "").strip()

    W, H = 1500, 680
    PAD_X = 52
    CONTENT_R = W - PAD_X
    DISCLAIMER = "In-game gift delivery voucher — confirms payment for the listed item(s)."

    canvas = _build_dynamic_frost_card(W, H)
    _draw_brand_logo(canvas, PAD_X, 40, target_h=68, shop_name=shop_name)
    _draw_status_badge(canvas, CONTENT_R, 74, badge_txt, badge_bg, badge_fg)

    # Left column: frosted icon showcase (276 x 276)
    ico_x, ico_y, ico_box = PAD_X, 168, 276
    _draw_glass_box(
        canvas,
        (ico_x, ico_y, ico_x + ico_box, ico_y + ico_box),
        radius=36,
        fill=(255, 255, 255, 236),
        outline=(134, 182, 220, 255),
        outline_width=3,
        shadow=True,
    )

    loaded_icons: list[Image.Image] = []
    for sl in raw_slugs:
        im = _load_bf_icon(sl)
        if im is not None:
            loaded_icons.append(im)
    if not loaded_icons:
        fb_im = _load_bf_icon("blox-fruits")
        if fb_im is not None:
            loaded_icons.append(fb_im)

    n_ico = len(loaded_icons)
    if n_ico == 1:
        src_im = loaded_icons[0]
        sw, sh = src_im.size
        # Wide banner art (limited bundles / gacha box): fill the frosted box cleanly with rounded clip
        if sw > sh * 1.35:
            fit = _fit_rgba_icon(src_im, ico_box - 20)
            mask = Image.new("L", fit.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, fit.width - 1, fit.height - 1], radius=16, fill=255)
            rounded = Image.new("RGBA", fit.size, (0, 0, 0, 0))
            rounded.paste(fit, (0, 0), mask)
            canvas.alpha_composite(rounded, dest=(ico_x + (ico_box - fit.width) // 2, ico_y + (ico_box - fit.height) // 2))
        else:
            fit = _fit_rgba_icon(src_im, 216)
            canvas.alpha_composite(fit, dest=(ico_x + (ico_box - fit.width) // 2, ico_y + (ico_box - fit.height) // 2))
    elif n_ico == 2:
        cell = 114
        gap = 12
        total_w = cell * 2 + gap
        sx = ico_x + (ico_box - total_w) // 2
        cy = ico_y + ico_box // 2
        for idx in range(2):
            fit = _fit_rgba_icon(loaded_icons[idx], cell)
            cx = sx + idx * (cell + gap) + cell // 2
            canvas.alpha_composite(fit, dest=(cx - fit.width // 2, cy - fit.height // 2))
    elif n_ico >= 3:
        cell = 108
        gap = 14
        grid_w = cell * 2 + gap
        gx = ico_x + (ico_box - grid_w) // 2
        gy = ico_y + (ico_box - grid_w) // 2
        show_overflow = n_ico > 4
        slots = 3 if show_overflow else min(4, n_ico)
        for idx in range(slots):
            r_i, c_i = divmod(idx, 2)
            fit = _fit_rgba_icon(loaded_icons[idx], cell)
            cx = (ico_x + ico_box // 2) if (n_ico == 3 and idx == 2) else (gx + c_i * (cell + gap) + cell // 2)
            cy = gy + r_i * (cell + gap) + cell // 2
            canvas.alpha_composite(fit, dest=(cx - fit.width // 2, cy - fit.height // 2))
        if show_overflow:
            extra_n = n_ico - 3
            cx0 = gx + (cell + gap)
            cy0 = gy + (cell + gap)
            pill = Image.new("RGBA", (cell, cell), (0, 0, 0, 0))
            pd = ImageDraw.Draw(pill)
            pd.rounded_rectangle([8, 8, cell - 8, cell - 8], radius=24, fill=(224, 242, 254, 255), outline=(125, 211, 252, 255), width=2)
            f_more = _get_font("Outfit-ExtraBold.ttf", 34)
            pd.text((cell // 2, cell // 2), f"+{extra_n}", font=f_more, fill=(3, 105, 161, 255), anchor="mm")
            canvas.alpha_composite(pill, dest=(cx0, cy0))

    # Small category pill beneath icon box
    draw = ImageDraw.Draw(canvas)
    f_kp = _get_font("Outfit-Bold.ttf", 20)
    kp_w, _ = _text_size(draw, kind_pill, f_kp)
    kp_pw = kp_w + 42
    kp_ph = 40
    kp_x0 = ico_x + (ico_box - kp_pw) // 2
    kp_y0 = ico_y + ico_box + 22
    kp_layer = Image.new("RGBA", (kp_pw + 2, kp_ph + 2), (0, 0, 0, 0))
    ImageDraw.Draw(kp_layer).rounded_rectangle([0, 0, kp_pw, kp_ph], radius=20, fill=(224, 242, 254, 255), outline=(125, 211, 252, 255), width=2)
    ImageDraw.Draw(kp_layer).text((kp_pw // 2, kp_ph // 2), kind_pill, font=f_kp, fill=(3, 105, 161, 255), anchor="mm")
    canvas.alpha_composite(kp_layer, dest=(kp_x0, kp_y0))

    # Right column
    col_x0 = ico_x + ico_box + 48
    col_x1 = CONTENT_R
    max_col_w = col_x1 - col_x0

    # Target user row (small circular avatar + Display Name / @handle + right label)
    av_sz = 56
    av_img = _make_circular_avatar(avatar_bytes, size_px=av_sz, muted=is_hold)
    av_y = 166
    canvas.alpha_composite(av_img, dest=(col_x0, av_y))
    draw = ImageDraw.Draw(canvas)
    draw.ellipse([col_x0 - 2, av_y - 2, col_x0 + av_sz + 1, av_y + av_sz + 1], outline=(92, 118, 141, 255), width=2)

    f_doc = _get_font("Outfit-Medium.ttf", 24)
    doc_txt = "IN-GAME GIFT"
    doc_w, _ = _text_size(draw, doc_txt, f_doc)
    draw.text((col_x1, av_y + av_sz // 2), doc_txt, font=f_doc, fill=(54, 73, 94, 255), anchor="rm")

    u_x = col_x0 + av_sz + 16
    max_u_w = max_col_w - av_sz - 16 - doc_w - 20
    if raw_dn and raw_dn.lower() != raw_uname.lower():
        f_dn = _get_font("Outfit-ExtraBold.ttf", 28)
        f_hd = _get_font("Outfit-SemiBold.ttf", 20)
        draw.text((u_x, av_y + 18), _truncate_text(draw, raw_dn, f_dn, max_u_w), font=f_dn, fill=(36, 51, 66, 255), anchor="lm")
        draw.text((u_x, av_y + 44), _truncate_text(draw, handle_txt, f_hd, max_u_w), font=f_hd, fill=(82, 101, 122, 255), anchor="lm")
    else:
        f_hd = _get_font("Outfit-ExtraBold.ttf", 32)
        draw.text((u_x, av_y + av_sz // 2), _truncate_text(draw, handle_txt, f_hd, max_u_w), font=f_hd, fill=(36, 51, 66, 255), anchor="lm")

    # Item Title
    t_sz = 42
    f_title = _get_font("Outfit-ExtraBold.ttf", t_sz)
    while t_sz > 24:
        tw, _ = _text_size(draw, base_label, f_title)
        if tw <= max_col_w:
            break
        t_sz -= 2
        f_title = _get_font("Outfit-ExtraBold.ttf", t_sz)
    draw.text((col_x0, 260), _truncate_text(draw, base_label, f_title, max_col_w), font=f_title, fill=(15, 23, 42, 255), anchor="lm")

    # Glass amount card (2 halves: Robux Value | MMK Price)
    box_y0, box_y1 = 300, 464
    _draw_glass_box(
        canvas,
        (col_x0, box_y0, col_x1, box_y1),
        radius=32,
        fill=(255, 255, 255, 224),
        outline=(255, 255, 255, 255),
        outline_width=3,
        shadow=True,
    )
    draw = ImageDraw.Draw(canvas)
    mid_x = (col_x0 + col_x1) // 2
    _draw_dashed_line(draw, (mid_x, box_y0 + 30), (mid_x, box_y1 - 30), color=(148, 163, 184, 255), width=4, dash_len=10, gap_len=8)

    # Left half: Robux icon + R$ value
    left_cx = (col_x0 + mid_x) // 2
    rbx_txt = f"{int(robux_amount or 0):,} R$"
    val_size = 54
    f_val = _get_font("Outfit-ExtraBold.ttf", val_size)
    icon_sz = 52
    gap = 14
    while val_size > 32:
        tw, _ = _text_size(draw, rbx_txt, f_val)
        if tw + icon_sz + gap <= (mid_x - col_x0 - 44):
            break
        val_size -= 4
        f_val = _get_font("Outfit-ExtraBold.ttf", val_size)
    tw, _ = _text_size(draw, rbx_txt, f_val)
    total_w = icon_sz + gap + tw
    start_x = left_cx - total_w // 2
    val_cy = box_y0 + 64
    rbx_icon = _get_robux_icon(icon_sz)
    if rbx_icon is not None:
        canvas.alpha_composite(rbx_icon, dest=(start_x, val_cy - icon_sz // 2))
    draw = ImageDraw.Draw(canvas)
    draw.text((start_x + icon_sz + gap, val_cy), rbx_txt, font=f_val, fill=(15, 23, 42, 255), anchor="lm")

    f_cap = _get_font("Outfit-SemiBold.ttf", 21)
    draw.text((left_cx, box_y1 - 34), val_caption, font=f_cap, fill=(71, 85, 105, 255), anchor="mm")

    # Right half: MMK price
    right_cx = (mid_x + col_x1) // 2
    price_txt = f"{int(sale_price or 0):,} MMK"
    p_size = 54
    f_pval = _get_font("Outfit-ExtraBold.ttf", p_size)
    while p_size > 30:
        pw, _ = _text_size(draw, price_txt, f_pval)
        if pw <= (col_x1 - mid_x - 40):
            break
        p_size -= 4
        f_pval = _get_font("Outfit-ExtraBold.ttf", p_size)
    draw.text((right_cx, val_cy), price_txt, font=f_pval, fill=(15, 23, 42, 255), anchor="mm")
    draw.text((right_cx, box_y1 - 34), "PRICE", font=f_cap, fill=(71, 85, 105, 255), anchor="mm")

    # Ref + date line
    f_ref = _get_font("JetBrainsMono-SemiBold.ttf", 26)
    draw.text((col_x0 + 4, 508), f"REF: {clean_ref or 'N/A'}", font=f_ref, fill=(30, 41, 59, 255), anchor="lm")
    if timestamp_str:
        f_dt = _get_font("Outfit-Medium.ttf", 24)
        draw.text((col_x1 - 4, 508), timestamp_str, font=f_dt, fill=(71, 85, 105, 255), anchor="rm")

    footer_y = H - 84
    _draw_dashed_line(
        draw,
        (PAD_X, footer_y),
        (CONTENT_R, footer_y),
        color=(125, 168, 206, 155),
        width=4,
        dash_len=12,
        gap_len=10,
    )
    f_disc = _get_font("Outfit-Medium.ttf", 22)
    draw.text((W // 2, footer_y + 40), f"{DISCLAIMER}  •  {shop_name.upper()}", font=f_disc, fill=(30, 41, 59, 255), anchor="mm")

    out_io = io.BytesIO()
    canvas.save(out_io, format="PNG", compress_level=1)
    out_io.seek(0)
    return out_io


async def generate_bf_gp_receipt_image(
    ref_id: str,
    item_label: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    status: str = "PENDING",
    censor: bool = False,
    timestamp_str: str = "",
    shop_name: str = "ASHOP",
    item_icons: str = "",
) -> io.BytesIO:
    """Renders a Blox Fruits Gamepass / Perm Fruit / Gift Pass PNG receipt with item icon(s) + avatar."""
    uname_clean = str(roblox_user or "").strip().lstrip("@")
    avatar_bytes: bytes | None = None
    display_name: str | None = None
    if uname_clean and uname_clean.upper() not in ("N/A", "GIFT_CARD"):
        av_res, display_name = await asyncio.gather(
            fetch_roblox_avatar_bytes_with_error(uname_clean),
            get_roblox_display_name(uname_clean),
        )
        avatar_bytes = av_res[0]
    async with _RENDER_SEMAPHORE:
        return await asyncio.to_thread(
            _render_bf_gp_receipt_sync,
            ref_id,
            item_label,
            roblox_user,
            robux_amount,
            sale_price,
            status,
            censor,
            timestamp_str,
            shop_name,
            item_icons,
            avatar_bytes,
            display_name,
        )


async def generate_order_receipt_image(
    ref_id: str,
    roblox_user: str,
    robux_amount: int,
    sale_price: int,
    status: str = "PENDING",
    method: str = "PLUS",
    censor: bool = False,
    shop_name: str = "ASHOP",
    bot=None,
    giftcard_code: str = "",
    timestamp_str: str = "",
    bf_title: str = "",
    warranty_label: str = "",
    item_label: str = "",
    item_icons: str = "",
    promo_tag: str = "",
    bonus_robux: int = 0,
) -> io.BytesIO:
    """Renders high-craft 2x receipt card using pure Pillow + baked templates."""
    method_up = str(method or "PLUS").upper().strip()
    if method_up == "GIFTCARD":
        from config_db import mask_giftcard_codes_list, parse_giftcard_codes
        codes = parse_giftcard_codes(giftcard_code) if giftcard_code else []
        masked = "\n".join(mask_giftcard_codes_list(codes)) if codes else ""
        st_up = str(status or "PENDING").upper().replace("-", "_").strip()
        v_status = "DELIVERED" if st_up == "COMPLETED" else st_up
        async with _RENDER_SEMAPHORE:
            return await generate_giftcard_voucher_image(
                ref_id=ref_id,
                robux_amount=robux_amount,
                sale_price=sale_price,
                masked_code=masked,
                status=v_status,
                timestamp_str=timestamp_str,
                shop_name=shop_name,
            )
    if method_up == "BLOXFRUIT":
        st_up = str(status or "PENDING").upper().replace("-", "_").strip()
        v_status = "DELIVERED" if st_up == "COMPLETED" else st_up
        return await generate_bf_voucher_image(
            ref_id=ref_id,
            account_title=bf_title or roblox_user or "Blox Fruits 1-of-1 Account",
            sale_price=sale_price,
            warranty_label=warranty_label or "Standard (No Warranty)",
            status=v_status,
            timestamp_str=timestamp_str,
            shop_name=shop_name,
        )
    if method_up == "BF_GAMEPASS":
        return await generate_bf_gp_receipt_image(
            ref_id=ref_id,
            item_label=item_label or bf_title or "Blox Fruits Gamepass",
            roblox_user=roblox_user or "N/A",
            robux_amount=int(robux_amount or 0),
            sale_price=int(sale_price or 0),
            status=status,
            censor=censor,
            timestamp_str=timestamp_str,
            shop_name=shop_name,
            item_icons=item_icons,
        )
    accounts = _parse_accounts_list(roblox_user, robux_amount)
    results = await asyncio.gather(*(fetch_roblox_avatar_bytes_with_error(u) for u, _ in accounts))
    avatars = [r[0] for r in results]
    display_names = await asyncio.gather(*(get_roblox_display_name(u) for u, _ in accounts))
    order_date_str = (timestamp_str or "").strip()
    if not order_date_str:
        from config_db import MMT_TZ
        order_date_str = datetime.now(MMT_TZ).strftime("%d %b %Y • %H:%M")

    api_errors = [f"@{accounts[i][0]}: {r[1]}" for i, r in enumerate(results) if r[1]]
    if api_errors and bot is not None:
        from config_db import notify_ops_error
        await notify_ops_error(
            bot,
            "ROBLOX_API",
            f"Receipt avatar fetch failed ({ref_id})",
            "\n".join(api_errors),
        )
    async with _RENDER_SEMAPHORE:
        return await asyncio.to_thread(
            _render_receipt_sync,
            ref_id,
            accounts,
            avatars,
            robux_amount,
            sale_price,
            status,
            censor,
            shop_name,
            method,
            list(display_names),
            order_date_str,
            promo_tag,
            bonus_robux,
        )


# ==========================================
# CARD 2: ROBLOX USER LOOKUP CARD (PIL)
# ==========================================
def _render_user_card_sync(profile: dict, shop_name: str) -> io.BytesIO:
    W, H = 1500, 696
    PAD_X = 48
    bg = _load_template("user_card_bg.png")
    canvas = bg.copy() if bg is not None else _build_dynamic_frost_card(W, H)

    is_banned = bool(profile.get("is_banned", False))
    has_verified = bool(profile.get("has_verified", False))
    badge_bg = (254, 202, 202, 255) if is_banned else (184, 235, 208, 255)
    badge_fg = (127, 29, 29, 255) if is_banned else (30, 86, 59, 255)
    badge_txt = "BANNED ACCOUNT" if is_banned else "PLAYER PROFILE"

    # Header
    _draw_brand_logo(canvas, PAD_X, 36, target_h=68, shop_name=shop_name)
    _draw_status_badge(canvas, W - PAD_X, 70, badge_txt, badge_bg, badge_fg)

    # Left avatar panel
    body_y0, body_y1 = 132, 644
    av_x0, av_x1 = PAD_X, PAD_X + 392
    _draw_glass_box(
        canvas,
        (av_x0, body_y0, av_x1, body_y1),
        radius=36,
        fill=(255, 255, 255, 184),
        outline=(255, 255, 255, 255),
        outline_width=3,
    )

    av_bytes = profile.get("avatar_bytes")
    if av_bytes:
        try:
            full_av = Image.open(io.BytesIO(av_bytes)).convert("RGBA")
            full_av = ImageOps.contain(full_av, (380, 480), method=Image.Resampling.LANCZOS)
            if is_banned:
                gray = ImageOps.grayscale(full_av.convert("RGB")).convert("RGBA")
                full_av = Image.blend(full_av, gray, 0.65)
                r, g, b, a = full_av.split()
                a = a.point(lambda p: int(p * 0.8))
                full_av = Image.merge("RGBA", (r, g, b, a))
            px = av_x0 + (392 - full_av.width) // 2
            py = body_y0 + (512 - full_av.height) // 2
            canvas.alpha_composite(full_av, dest=(px, py))
        except Exception as e:
            print(f"[FULL AVATAR RENDER ERR] {_fmt_exc(e)}")
    else:
        d = ImageDraw.Draw(canvas)
        f_no = _get_font("Outfit-ExtraBold.ttf", 26)
        d.text(((av_x0 + av_x1) // 2, (body_y0 + body_y1) // 2), "NO AVATAR", font=f_no, fill=(100, 116, 139, 255), anchor="mm")

    # Right info panel
    info_x0 = av_x1 + 40
    info_x1 = W - PAD_X
    info_w = info_x1 - info_x0
    draw = ImageDraw.Draw(canvas)

    disp_name = str(profile.get("display_name") or profile.get("name") or "Unknown")
    username = str(profile.get("name") or "Unknown")
    user_id = profile.get("id", 0)

    f_disp = _get_font("Outfit-Black.ttf", 54)
    v_space = 56 if has_verified else 0
    disp_fit = _truncate_text(draw, disp_name, f_disp, info_w - v_space)
    draw.text((info_x0, body_y0 + 34), disp_fit, font=f_disp, fill=(15, 23, 42, 255), anchor="lm")
    if has_verified:
        dw, _ = _text_size(draw, disp_fit, f_disp)
        v_icon = _load_template("verified_badge.png")
        if v_icon is not None:
            v_sm = v_icon.resize((42, 42), Image.Resampling.LANCZOS)
            canvas.alpha_composite(v_sm, dest=(info_x0 + dw + 14, body_y0 + 13))

    draw = ImageDraw.Draw(canvas)
    f_sub = _get_font("JetBrainsMono-SemiBold.ttf", 27)
    sub_txt = f"@{username}  •  ID: {user_id}"
    sub_txt = _truncate_text(draw, sub_txt, f_sub, info_w)
    draw.text((info_x0, body_y0 + 88), sub_txt, font=f_sub, fill=(54, 73, 94, 255), anchor="lm")

    # 3-column stats grid (ratios 1.45 : 0.85 : 0.90)
    grid_y0, grid_y1 = body_y0 + 144, body_y0 + 296
    gap = 20
    avail_w = info_w - gap * 2
    w_col1 = int(round(avail_w * (1.45 / 3.20)))
    w_col2 = int(round(avail_w * (0.85 / 3.20)))
    w_col3 = avail_w - w_col1 - w_col2

    joined_disp = str(profile.get("joined_str") or "Unknown")
    if profile.get("age_str"):
        joined_disp += f" ({profile['age_str']})"

    stat_cols = [
        (info_x0, w_col1, "JOINED", joined_disp),
        (info_x0 + w_col1 + gap, w_col2, "FRIENDS", _format_compact_num(profile.get("friends"))),
        (info_x0 + w_col1 + gap + w_col2 + gap, w_col3, "FOLLOWERS", _format_compact_num(profile.get("followers"))),
    ]

    f_slbl = _get_font("Outfit-Bold.ttf", 20)
    for cx0, cw, lbl, val in stat_cols:
        _draw_glass_box(
            canvas,
            (cx0, grid_y0, cx0 + cw, grid_y1),
            radius=28,
            fill=(255, 255, 255, 220),
            outline=(255, 255, 255, 255),
            outline_width=3,
        )
        draw = ImageDraw.Draw(canvas)
        draw.text((cx0 + 24, grid_y0 + 36), lbl, font=f_slbl, fill=(71, 85, 105, 255), anchor="lm")
        v_sz = 33
        f_sval = _get_font("Outfit-ExtraBold.ttf", v_sz)
        while v_sz > 22:
            vw, _ = _text_size(draw, val, f_sval)
            if vw <= cw - 44:
                break
            v_sz -= 2
            f_sval = _get_font("Outfit-ExtraBold.ttf", v_sz)
        val_fit = _truncate_text(draw, val, f_sval, cw - 44)
        draw.text((cx0 + 24, grid_y0 + 96), val_fit, font=f_sval, fill=(15, 23, 42, 255), anchor="lm")

    # Bio box
    bio_y0, bio_y1 = body_y0 + 332, body_y1
    _draw_glass_box(
        canvas,
        (info_x0, bio_y0, info_x1, bio_y1),
        radius=28,
        fill=(255, 255, 255, 184),
        outline=(255, 255, 255, 242),
        outline_width=3,
    )
    draw = ImageDraw.Draw(canvas)
    draw.text((info_x0 + 28, bio_y0 + 32), "ABOUT", font=f_slbl, fill=(71, 85, 105, 255), anchor="lm")
    bio_raw = (profile.get("description") or "").strip() or "No bio set."
    f_bio = _get_font("Outfit-Medium.ttf", 25)
    bio_lines = _wrap_text_lines(draw, bio_raw, f_bio, info_w - 56, max_lines=2)
    for i, ln in enumerate(bio_lines):
        draw.text((info_x0 + 28, bio_y0 + 74 + i * 36), ln, font=f_bio, fill=(30, 41, 59, 255), anchor="lm")

    out_io = io.BytesIO()
    canvas.save(out_io, format="PNG", compress_level=1)
    out_io.seek(0)
    return out_io


async def generate_user_card_image(profile: dict, shop_name: str = "ASHOP") -> io.BytesIO:
    """Renders an icy frost 2D Roblox user lookup card at 2x resolution via pure Pillow."""
    return await asyncio.to_thread(_render_user_card_sync, profile, shop_name)


# ==========================================
# CARD 3: /TODAY STATS DASHBOARD CARD (PIL)
# ==========================================
def _render_stats_card_sync(stats: dict, shop_name: str) -> io.BytesIO:
    W, H = 1500, 1100
    PAD_X = 64
    bg = _load_template("stats_card_bg.png")
    canvas = bg.copy() if bg is not None else _build_dynamic_frost_card(W, H)

    period_title = str(stats.get("period_title", "DAILY SUMMARY")).upper()
    date_label = str(stats.get("date_label", "")).upper()
    completed_cnt = int(stats.get("completed_count", 0))
    pending_cnt = int(stats.get("pending_count", 0))
    total_orders = completed_cnt + pending_cnt

    robux_sold = int(stats.get("robux_sold", 0))
    gross_revenue = int(stats.get("gross_revenue", 0))
    net_profit = int(stats.get("net_profit", 0))
    group_rbx = int(stats.get("group_robux", 0))
    plus_rbx = int(stats.get("plus_robux", 0))
    giftcard_cnt = int(stats.get("giftcard_count", 0))
    refreshed_at = str(stats.get("refreshed_at", ""))

    if "plus_revenue" in stats or "group_revenue" in stats:
        direct_rev = int(stats.get("plus_revenue", 0)) + int(stats.get("group_revenue", 0))
    else:
        direct_rev = gross_revenue

    eff_rate = (direct_rev / robux_sold) if robux_sold > 0 else 0.0
    avg_order_val = round(gross_revenue / completed_cnt) if completed_cnt > 0 else 0
    profit_str = f"+{net_profit:,} MMK" if net_profit > 0 else f"{net_profit:,} MMK"

    # Header
    _draw_brand_logo(canvas, PAD_X, 52, target_h=88, shop_name=shop_name)
    draw = ImageDraw.Draw(canvas)
    f_sub = _get_font("Outfit-SemiBold.ttf", 30)
    f_cnt = _get_font("Outfit-SemiBold.ttf", 29)
    draw.text((PAD_X, 168), f"{period_title}  •  {date_label}", font=f_sub, fill=(30, 41, 59, 255), anchor="lm")
    draw.text(
        (W - PAD_X, 94),
        f"{completed_cnt} COMPLETED  •  {pending_cnt} PENDING",
        font=f_cnt,
        fill=(15, 23, 42, 255),
        anchor="rm",
    )

    # 2x2 KPI Grid dividers
    grid_y0, grid_y1 = 228, 956
    mid_x = W // 2
    mid_y = (grid_y0 + grid_y1) // 2
    div_col = (100, 116, 139, 140)
    _draw_dashed_line(draw, (mid_x, grid_y0 + 18), (mid_x, grid_y1 - 18), color=div_col, width=4, dash_len=12, gap_len=10)
    _draw_dashed_line(draw, (PAD_X + 12, mid_y), (W - PAD_X - 12, mid_y), color=div_col, width=4, dash_len=12, gap_len=10)

    f_ktitle = _get_font("Outfit-Medium.ttf", 29)
    f_ksub = _get_font("Outfit-Medium.ttf", 27)

    cells = [
        ((PAD_X + mid_x) // 2, (grid_y0 + mid_y) // 2, "ROBUX SOLD", f"{robux_sold:,} R$", "QUANTITY SOLD", True),
        ((mid_x + W - PAD_X) // 2, (grid_y0 + mid_y) // 2, "GROSS REVENUE", f"{gross_revenue:,} MMK", "CUSTOMER PAYMENTS (KPAY)", False),
        ((PAD_X + mid_x) // 2, (mid_y + grid_y1) // 2, "EST. NET PROFIT", profit_str, "REVENUE MINUS COST (OWN STOCK INCL.)", False),
        ((mid_x + W - PAD_X) // 2, (mid_y + grid_y1) // 2, "EFF. ROBUX RATE", f"{eff_rate:,.1f} MMK / R$", "AVERAGE RATE PER UNIT", False),
    ]

    max_cell_w = (mid_x - PAD_X) - 48
    for cx, cy, title, main_val, sub, has_icon in cells:
        draw = ImageDraw.Draw(canvas)
        draw.text((cx, cy - 82), title, font=f_ktitle, fill=(51, 65, 85, 255), anchor="mm")

        m_sz = 72
        f_kmain = _get_font("Outfit-ExtraBold.ttf", m_sz)
        icon_extra = 82 if has_icon else 0
        while m_sz > 40:
            mw, _ = _text_size(draw, main_val, f_kmain)
            if mw + icon_extra <= max_cell_w:
                break
            m_sz -= 4
            f_kmain = _get_font("Outfit-ExtraBold.ttf", m_sz)

        if has_icon:
            mw, _ = _text_size(draw, main_val, f_kmain)
            icon_sz = 64
            gap = 18
            total_w = mw + gap + icon_sz
            sx = cx - total_w // 2
            draw.text((sx, cy), main_val, font=f_kmain, fill=(15, 23, 42, 255), anchor="lm")
            rbx_ic = _get_robux_icon(icon_sz)
            if rbx_ic is not None:
                canvas.alpha_composite(rbx_ic, dest=(sx + mw + gap, cy - icon_sz // 2))
            draw = ImageDraw.Draw(canvas)
        else:
            draw.text((cx, cy), main_val, font=f_kmain, fill=(15, 23, 42, 255), anchor="mm")

        s_sz = 27
        f_sub_fit = f_ksub
        while s_sz > 20:
            sw, _ = _text_size(draw, sub, f_sub_fit)
            if sw <= max_cell_w:
                break
            s_sz -= 2
            f_sub_fit = _get_font("Outfit-Medium.ttf", s_sz)
        draw.text((cx, cy + 78), sub, font=f_sub_fit, fill=(30, 41, 59, 255), anchor="mm")

    # Footer
    footer_y = 992
    draw = ImageDraw.Draw(canvas)
    _draw_dashed_line(draw, (PAD_X, footer_y), (W - PAD_X, footer_y), color=(100, 116, 139, 130), width=4, dash_len=12, gap_len=10)

    f_sz = 22
    f_fmed = _get_font("Outfit-Medium.ttf", f_sz)
    f_fbold = _get_font("Outfit-ExtraBold.ttf", f_sz)
    fy = 1044

    left_segs = [
        ("TOTAL ORDERS: ", False),
        (f"{total_orders:,}", True),
        ("  •  AVG ORDER: ", False),
        (f"{avg_order_val:,} MMK", True),
    ]
    if giftcard_cnt > 0:
        mid_segs = [
            ("SPLIT: ", False),
            (f"G {group_rbx:,} / P {plus_rbx:,} / GC {giftcard_cnt:,}", True),
        ]
    else:
        mid_segs = [
            ("GROUP/PLUS SPLIT: ", False),
            (f"{group_rbx:,} R$ / {plus_rbx:,} R$", True),
        ]
    right_segs = [
        ("REFRESHED: ", False),
        (refreshed_at, True),
    ]

    def _measure_rich(segs: list[tuple[str, bool]], f_reg, f_bld) -> int:
        return sum(_text_size(draw, t, f_bld if b else f_reg)[0] for t, b in segs)

    while f_sz > 16:
        f_fmed = _get_font("Outfit-Medium.ttf", f_sz)
        f_fbold = _get_font("Outfit-ExtraBold.ttf", f_sz)
        total_need = (
            _measure_rich(left_segs, f_fmed, f_fbold)
            + _measure_rich(mid_segs, f_fmed, f_fbold)
            + _measure_rich(right_segs, f_fmed, f_fbold)
            + 48
        )
        if total_need <= (W - PAD_X * 2):
            break
        f_sz -= 1

    def _draw_rich_segments(start_x: int, y_pos: int, segs: list[tuple[str, bool]]):
        x_cur = start_x
        for txt, is_bold in segs:
            fnt = f_fbold if is_bold else f_fmed
            col = (15, 23, 42, 255) if is_bold else (30, 41, 59, 255)
            draw.text((x_cur, y_pos), txt, font=fnt, fill=col, anchor="lm")
            w_seg, _ = _text_size(draw, txt, fnt)
            x_cur += w_seg

    _draw_rich_segments(PAD_X, fy, left_segs)
    right_w = _measure_rich(right_segs, f_fmed, f_fbold)
    _draw_rich_segments(W - PAD_X - right_w, fy, right_segs)

    left_end = PAD_X + _measure_rich(left_segs, f_fmed, f_fbold)
    right_start = W - PAD_X - right_w
    mid_w = _measure_rich(mid_segs, f_fmed, f_fbold)
    mid_start = left_end + max(16, (right_start - left_end - mid_w) // 2)
    _draw_rich_segments(mid_start, fy, mid_segs)

    out_io = io.BytesIO()
    canvas.save(out_io, format="PNG", compress_level=1)
    out_io.seek(0)
    return out_io


async def generate_stats_card_image(stats: dict, shop_name: str = "ASHOP") -> io.BytesIO:
    """Renders a full-bleed icy frost 2D business summary card at 2x resolution via pure Pillow."""
    async with _RENDER_SEMAPHORE:
        try:
            return await asyncio.to_thread(_render_stats_card_sync, stats, shop_name)
        finally:
            try:
                from config_db import trim_process_memory
                trim_process_memory()
            except Exception:
                pass
