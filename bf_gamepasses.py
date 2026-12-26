"""Isolated Blox Fruits Gamepasses & Perm Fruits catalog + zero-trust pricing + DM alias parser."""

from __future__ import annotations

import html
import math
import re
from typing import Any

DEFAULT_BF_GP_RATE_MMK = 35
DEFAULT_BF_GP_BUY_RATE_MMK = 29

BF_GP_RARITY_ORDER = ("MYTHICAL", "LEGENDARY", "RARE", "UNCOMMON", "COMMON")


def calc_bf_gp_mmk(robux: int, rate_mmk: int = DEFAULT_BF_GP_RATE_MMK) -> int:
    """Computes server-side MMK price rounded UP to the nearest 50 Ks."""
    r = max(0, int(robux))
    rate = max(1, int(rate_mmk))
    return int(math.ceil((r * rate) / 50) * 50)


BF_GAMEPASSES: tuple[dict[str, Any], ...] = (
    {"id": "refund_stats", "name": "Refund Stats", "robux": 75, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "refund-stats", "short": "refund"},
    {"id": "fast_boats", "name": "Fast Boats", "robux": 350, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "fast-boats", "short": "boats"},
    {"id": "2x_boss_drops", "name": "2x Boss Drops Chance", "robux": 350, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "2x-boss-drops", "short": "boss"},
    {"id": "fruit_storage", "name": "+1 Fruit Storage", "robux": 400, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "fruit-storage", "short": "storage"},
    {"id": "2x_money", "name": "2x Money", "robux": 450, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "2x-money", "short": "money"},
    {"id": "2x_mastery", "name": "2x Mastery", "robux": 450, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "2x-mastery", "short": "mastery"},
    {"id": "dark_blade", "name": "Dark Blade", "robux": 1200, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "dark-blade", "short": "db"},
    {"id": "fruit_notifier", "name": "Fruit Notifier", "robux": 2700, "category": "gamepass", "rarity": "PASS", "badge": "PASS", "icon": "fruit-notifier", "short": "notifier"},
)

BF_PERM_FRUITS: tuple[dict[str, Any], ...] = (
    # MYTHICAL (14)
    {"id": "perm_dragon", "name": "Dragon", "robux": 5000, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "dragon", "short": "dragon"},
    {"id": "perm_control", "name": "Control", "robux": 4000, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "control", "short": "control"},
    {"id": "perm_kitsune", "name": "Kitsune", "robux": 4000, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "kitsune", "short": "kitsune"},
    {"id": "perm_magnet", "name": "Magnet", "robux": 3500, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "magnet", "short": "magnet"},
    {"id": "perm_yeti", "name": "Yeti", "robux": 3000, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "yeti", "short": "yeti"},
    {"id": "perm_tiger", "name": "Tiger", "robux": 3000, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "tiger", "short": "tiger"},
    {"id": "perm_spirit", "name": "Spirit", "robux": 2550, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "spirit", "short": "spirit"},
    {"id": "perm_gas", "name": "Gas", "robux": 2500, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "gas", "short": "gas"},
    {"id": "perm_venom", "name": "Venom", "robux": 2450, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "venom", "short": "venom"},
    {"id": "perm_shadow", "name": "Shadow", "robux": 2425, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "shadow", "short": "shadow"},
    {"id": "perm_dough", "name": "Dough", "robux": 2400, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "dough", "short": "dough"},
    {"id": "perm_trex", "name": "T-Rex", "robux": 2350, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "t-rex", "short": "trex"},
    {"id": "perm_mammoth", "name": "Mammoth", "robux": 2350, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "mammoth", "short": "mammoth"},
    {"id": "perm_gravity", "name": "Gravity", "robux": 2300, "category": "perm_fruit", "rarity": "MYTHICAL", "badge": "MYTHICAL", "icon": "gravity", "short": "gravity"},
    # LEGENDARY (11)
    {"id": "perm_blizzard", "name": "Blizzard", "robux": 2250, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "blizzard", "short": "blizzard"},
    {"id": "perm_pain", "name": "Pain", "robux": 2200, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "pain", "short": "pain"},
    {"id": "perm_lightning", "name": "Lightning", "robux": 2100, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "lightning", "short": "lightning"},
    {"id": "perm_portal", "name": "Portal", "robux": 2000, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "portal", "short": "portal"},
    {"id": "perm_phoenix", "name": "Phoenix", "robux": 2000, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "phoenix", "short": "phoenix"},
    {"id": "perm_sound", "name": "Sound", "robux": 1900, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "sound", "short": "sound"},
    {"id": "perm_spider", "name": "Spider", "robux": 1800, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "spider", "short": "spider"},
    {"id": "perm_creation", "name": "Creation", "robux": 1750, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "creation", "short": "creation"},
    {"id": "perm_love", "name": "Love", "robux": 1700, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "love", "short": "love"},
    {"id": "perm_buddha", "name": "Buddha", "robux": 1650, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "buddha", "short": "buddha"},
    {"id": "perm_quake", "name": "Quake", "robux": 1500, "category": "perm_fruit", "rarity": "LEGENDARY", "badge": "LEGENDARY", "icon": "quake", "short": "quake"},
    # RARE (4)
    {"id": "perm_magma", "name": "Magma", "robux": 1300, "category": "perm_fruit", "rarity": "RARE", "badge": "RARE", "icon": "magma", "short": "magma"},
    {"id": "perm_ghost", "name": "Ghost", "robux": 1275, "category": "perm_fruit", "rarity": "RARE", "badge": "RARE", "icon": "ghost", "short": "ghost"},
    {"id": "perm_rubber", "name": "Rubber", "robux": 1200, "category": "perm_fruit", "rarity": "RARE", "badge": "RARE", "icon": "rubber", "short": "rubber"},
    {"id": "perm_light", "name": "Light", "robux": 1100, "category": "perm_fruit", "rarity": "RARE", "badge": "RARE", "icon": "light", "short": "light"},
    # UNCOMMON (6)
    {"id": "perm_diamond", "name": "Diamond", "robux": 1000, "category": "perm_fruit", "rarity": "UNCOMMON", "badge": "UNCOMMON", "icon": "diamond", "short": "diamond"},
    {"id": "perm_eagle", "name": "Eagle", "robux": 975, "category": "perm_fruit", "rarity": "UNCOMMON", "badge": "UNCOMMON", "icon": "eagle", "short": "eagle"},
    {"id": "perm_dark", "name": "Dark", "robux": 950, "category": "perm_fruit", "rarity": "UNCOMMON", "badge": "UNCOMMON", "icon": "dark", "short": "dark"},
    {"id": "perm_sand", "name": "Sand", "robux": 850, "category": "perm_fruit", "rarity": "UNCOMMON", "badge": "UNCOMMON", "icon": "sand", "short": "sand"},
    {"id": "perm_ice", "name": "Ice", "robux": 750, "category": "perm_fruit", "rarity": "UNCOMMON", "badge": "UNCOMMON", "icon": "ice", "short": "ice"},
    {"id": "perm_flame", "name": "Flame", "robux": 550, "category": "perm_fruit", "rarity": "UNCOMMON", "badge": "UNCOMMON", "icon": "flame", "short": "flame"},
    # COMMON (1)
    {"id": "perm_spike", "name": "Spike", "robux": 380, "category": "perm_fruit", "rarity": "COMMON", "badge": "COMMON", "icon": "spike", "short": "spike"},
)

BF_GP_TOTAL_COUNT = len(BF_GAMEPASSES) + len(BF_PERM_FRUITS)

_BF_GP_INDEX: dict[str, dict[str, Any]] = {
    it["id"].lower(): it for it in (*BF_GAMEPASSES, *BF_PERM_FRUITS)
}

BF_GP_ALIASES: dict[str, str] = {
    # Gamepasses
    "refund": "refund_stats",
    "stats": "refund_stats",
    "rs": "refund_stats",
    "statreset": "refund_stats",
    "reset": "refund_stats",
    "refundstats": "refund_stats",
    "boats": "fast_boats",
    "boat": "fast_boats",
    "fastboats": "fast_boats",
    "fb": "fast_boats",
    "boss": "2x_boss_drops",
    "bossdrops": "2x_boss_drops",
    "2xboss": "2x_boss_drops",
    "2xbossdrops": "2x_boss_drops",
    "2xbossdropschance": "2x_boss_drops",
    "bd": "2x_boss_drops",
    "drop": "2x_boss_drops",
    "drops": "2x_boss_drops",
    "storage": "fruit_storage",
    "fs": "fruit_storage",
    "+1": "fruit_storage",
    "1storage": "fruit_storage",
    "+1storage": "fruit_storage",
    "+1fruitstorage": "fruit_storage",
    "fruitstorage": "fruit_storage",
    "store": "fruit_storage",
    "money": "2x_money",
    "2xmoney": "2x_money",
    "2xm": "2x_money",
    "beli": "2x_money",
    "mastery": "2x_mastery",
    "2xmastery": "2x_mastery",
    "mas": "2x_mastery",
    "mast": "2x_mastery",
    "db": "dark_blade",
    "darkblade": "dark_blade",
    "yoru": "dark_blade",
    "blade": "dark_blade",
    "notifier": "fruit_notifier",
    "fn": "fruit_notifier",
    "noti": "fruit_notifier",
    "fruitnotifier": "fruit_notifier",
    # Perm fruit nicknames
    "drag": "perm_dragon",
    "ctrl": "perm_control",
    "kit": "perm_kitsune",
    "leo": "perm_tiger",
    "leopard": "perm_tiger",
    "buda": "perm_buddha",
    "bhudda": "perm_buddha",
    "budha": "perm_buddha",
    "mam": "perm_mammoth",
    "grav": "perm_gravity",
    "bliz": "perm_blizzard",
    "rumble": "perm_lightning",
    "barrier": "perm_creation",
    "falcon": "perm_eagle",
    "trex": "perm_trex",
}


def _normalize_bf_key(raw: str) -> str:
    s = str(raw or "").strip().lower()
    if s.startswith("bfgp-"):
        s = s[5:]
    # Preserve leading + for "+1"
    if s == "+1":
        return "+1"
    return s.replace(" ", "").replace("-", "").replace("_", "")


# Auto-build normalized alias lookup from canonical ids, shorts, and fruit names
_BF_NORM_LOOKUP: dict[str, str] = {}
for _it in (*BF_GAMEPASSES, *BF_PERM_FRUITS):
    _cid = _it["id"]
    _BF_NORM_LOOKUP[_normalize_bf_key(_cid)] = _cid
    _BF_NORM_LOOKUP[_normalize_bf_key(_it["name"])] = _cid
    _BF_NORM_LOOKUP[_normalize_bf_key(_it["icon"])] = _cid
    if _it.get("short"):
        _BF_NORM_LOOKUP[_normalize_bf_key(_it["short"])] = _cid
    if _cid.startswith("perm_"):
        _BF_NORM_LOOKUP[_normalize_bf_key(_cid[5:])] = _cid
        _BF_NORM_LOOKUP[_normalize_bf_key("p" + _cid[5:])] = _cid
for _alias, _cid in BF_GP_ALIASES.items():
    _BF_NORM_LOOKUP[_normalize_bf_key(_alias)] = _cid


def get_bf_gp_item(item_id: str) -> dict[str, Any] | None:
    """Looks up a Blox Fruits gamepass or perm fruit by id (strips optional 'bfgp-' prefix)."""
    key = str(item_id or "").strip().lower()
    if key.startswith("bfgp-"):
        key = key[5:]
    item = _BF_GP_INDEX.get(key)
    if item:
        return dict(item)
    mapped = _BF_NORM_LOOKUP.get(_normalize_bf_key(key))
    if mapped and mapped in _BF_GP_INDEX:
        return dict(_BF_GP_INDEX[mapped])
    return None


def resolve_bf_gp_token(raw: str) -> tuple[dict[str, Any], int] | None:
    """Resolves a short DM token like `storage`, `2xstorage`, `darkblade`, `db`, `buddha`, `perm_kit`."""
    tok = str(raw or "").strip().lower()
    if not tok:
        return None

    # Exact match FIRST so `2xmoney`, `2xmastery`, `2xboss`, `2x_money` are never stripped as qty=2!
    direct_cid = _BF_NORM_LOOKUP.get(_normalize_bf_key(tok))
    if direct_cid and direct_cid in _BF_GP_INDEX:
        return dict(_BF_GP_INDEX[direct_cid]), 1

    # Check optional quantity prefix: e.g. `2xstorage`, `3x_fruit_storage`, `2xmoney` (already matched above!)
    m_qty = re.match(r"^(\d{1,2})[x\*]_?(.+)$", tok)
    if m_qty:
        qty = int(m_qty.group(1))
        rest = m_qty.group(2)
        if 1 <= qty <= 20:
            rest_cid = _BF_NORM_LOOKUP.get(_normalize_bf_key(rest))
            if rest_cid and rest_cid in _BF_GP_INDEX:
                return dict(_BF_GP_INDEX[rest_cid]), qty

    # Optional `perm_` prefix strip
    if tok.startswith("perm") and len(tok) > 4:
        sub = tok[4:].lstrip("_-")
        sub_cid = _BF_NORM_LOOKUP.get(_normalize_bf_key(sub))
        if sub_cid and sub_cid in _BF_GP_INDEX:
            return dict(_BF_GP_INDEX[sub_cid]), 1

    return None


def format_bf_gp_display_name(item: dict[str, Any]) -> str:
    if str(item.get("category") or "") == "perm_fruit":
        return f"Permanent {item['name']}"
    return str(item["name"])


def format_bf_gp_order_label(item: dict[str, Any], quantity: int = 1) -> str:
    qty = max(1, int(quantity or 1))
    base = format_bf_gp_display_name(item)
    return f"{qty}x {base}" if qty > 1 else base


def format_bf_multi_items(resolved: list[tuple[dict[str, Any], int]]) -> tuple[str, int, str]:
    """Merges duplicate item IDs while preserving order and returns (item_label, total_robux, icon_slugs_csv)."""
    merged: dict[str, tuple[dict[str, Any], int]] = {}
    for item, qty in resolved:
        cid = str(item["id"])
        q = max(1, int(qty or 1))
        if cid in merged:
            prev_item, prev_qty = merged[cid]
            merged[cid] = (prev_item, prev_qty + q)
        else:
            merged[cid] = (item, q)

    labels: list[str] = []
    icon_slugs: list[str] = []
    total_robux = 0
    for item, qty in merged.values():
        labels.append(format_bf_gp_order_label(item, qty))
        slug = str(item.get("icon") or "blox-fruits").strip()
        if slug and slug not in icon_slugs:
            icon_slugs.append(slug)
        total_robux += int(item["robux"]) * qty

    item_label = " + ".join(labels) if labels else "Blox Fruits Gamepass"
    icon_csv = ",".join(icon_slugs) if icon_slugs else "blox-fruits"
    return item_label, total_robux, icon_csv


def _serialize_item(item: dict[str, Any], rate_mmk: int) -> dict[str, Any]:
    return {
        "id": item["id"],
        "name": item["name"],
        "display_name": format_bf_gp_display_name(item),
        "robux": int(item["robux"]),
        "price_mmk": calc_bf_gp_mmk(int(item["robux"]), rate_mmk),
        "category": item["category"],
        "rarity": item["rarity"],
        "badge": item["badge"],
        "icon": item["icon"],
    }


def build_bf_gp_catalog(rate_mmk: int = DEFAULT_BF_GP_RATE_MMK) -> dict[str, Any]:
    """Builds the full Mini App catalog response for Gamepasses & Perm Fruits."""
    eff_rate = int(rate_mmk) if 1 <= int(rate_mmk or 0) <= 500 else DEFAULT_BF_GP_RATE_MMK
    gamepasses = [_serialize_item(it, eff_rate) for it in BF_GAMEPASSES]
    perm_fruits = [_serialize_item(it, eff_rate) for it in BF_PERM_FRUITS]
    return {
        "rate_mmk": eff_rate,
        "counts": {
            "gamepasses": len(gamepasses),
            "perm_fruits": len(perm_fruits),
            "total": len(gamepasses) + len(perm_fruits),
        },
        "gamepasses": gamepasses,
        "perm_fruits": perm_fruits,
    }


def build_bf_catalog_help_html(
    sell_rate: int = DEFAULT_BF_GP_RATE_MMK,
    buy_rate: int = DEFAULT_BF_GP_BUY_RATE_MMK,
) -> str:
    """Compact Telegram HTML cheat sheet for `/bf` and `.bf` (no args)."""
    s_rate = int(sell_rate or DEFAULT_BF_GP_RATE_MMK)
    b_rate = int(buy_rate or DEFAULT_BF_GP_BUY_RATE_MMK)

    gp_lines = []
    for it in BF_GAMEPASSES:
        rbx = int(it["robux"])
        mmk = calc_bf_gp_mmk(rbx, s_rate)
        code = html.escape(str(it.get("short") or it["id"]))
        nm = html.escape(str(it["name"]))
        gp_lines.append(f"• <code>{code}</code> — {nm} · {rbx:,} R$ (<b>{mmk:,}</b>)")

    fruit_lines = []
    for rar in BF_GP_RARITY_ORDER:
        items = [it for it in BF_PERM_FRUITS if it["rarity"] == rar]
        if not items:
            continue
        chips = ", ".join(
            f"<code>{html.escape(str(it.get('short') or it['name'].lower()))}</code> ({int(it['robux']):,})"
            for it in items
        )
        fruit_lines.append(f"<b>{rar}:</b> {chips}")

    return (
        f"🎮 <b>Blox Fruits Gamepasses &amp; Perm Fruits</b>\n"
        f"Rate: Sell <b>{s_rate:,} Ks/R$</b> | Buy <code>{b_rate:,} Ks/R$</code>\n\n"
        f"<b>Gamepasses ({len(BF_GAMEPASSES)})</b>\n"
        + "\n".join(gp_lines)
        + f"\n\n<b>Perm Fruits ({len(BF_PERM_FRUITS)}) — code (R$)</b>\n"
        + "\n".join(fruit_lines)
        + "\n\n<b>Quick Commands (DM)</b>\n"
        "• Quote: <code>.bf darkblade</code> | <code>.bf money storage</code> | <code>.pass 100</code>\n"
        "• Order: <code>.bf user money storage [paid] [cost] [me|fr] [nt]</code>\n"
        "• Qty: <code>.bf user 2xstorage</code>  <i>(multi-item + qty supported)</i>\n"
        "• Gift Pass: <code>.pass 100 user [tag] [paid] [cost] [me|fr] [nt]</code>\n"
        "• Silent Sale: <code>.bfs user money</code> | <code>.passs 100 user</code>\n"
        "• Preview Card: <code>.receipt bf user money db</code> | <code>.receipt pass 100 user</code>\n"
        "• Set Rate: <code>/setbfgprate 35 29</code>"
    )
