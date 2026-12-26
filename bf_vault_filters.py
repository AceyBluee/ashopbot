"""
Pure, deterministic Blox Fruits Vault feature extraction, filtering, sorting, and facet counting.
Zero network or DB I/O — safe to unit test directly and reuse across routes.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

MYTHICAL_PRIORITY: list[str] = [
    "Dragon",
    "Kitsune",
    "Magnet",
    "Control",
    "Yeti",
    "Tiger",
    "Dough",
    "Gas",
    "T-Rex",
    "Spirit",
    "Venom",
    "Shadow",
    "Mammoth",
    "Gravity",
]

TOP_MYTHICALS: set[str] = {
    "dragon", "kitsune", "magnet", "control", "yeti", "tiger", "dough", "gas",
}
MYTHICAL_SET: set[str] = {x.lower() for x in MYTHICAL_PRIORITY}

POPULAR_LEGENDARY: list[str] = [
    "Buddha",
    "Portal",
    "Lightning",
    "Blizzard",
    "Pain",
    "Phoenix",
    "Sound",
]

KEY_ITEMS: list[str] = [
    "Sanguine Art",
    "Godhuman",
    "Cursed Dual Katana",
    "True Triple Katana",
    "Soul Guitar",
    "Mirror Fractal",
    "Valkyrie Helm",
]

ACCOUNT_TYPE_LABELS: dict[str, str] = {
    "GOD_CDK": "God CDK",
    "SANGUINE_CDK": "Sanguine CDK",
    "V4_READY": "V4 Ready",
    "MYTHICAL_FRUIT": "Mythical Fruit",
    "LEVELED": "Leveled",
}

RACE_ORDER: list[str] = ["Human", "Shark", "Angel", "Rabbit", "Ghoul", "Cyborg", "Draco"]

_ALIAS_MAP: dict[str, list[str]] = {
    "cdk": ["cursed dual katana", "cdk"],
    "cursed dual katana": ["cursed dual katana", "cdk"],
    "ttk": ["true triple katana", "ttk"],
    "true triple katana": ["true triple katana", "ttk"],
    "soul guitar": ["soul guitar", "skull guitar"],
    "skull guitar": ["skull guitar", "soul guitar"],
    "rumble": ["lightning", "rumble"],
    "lightning": ["lightning", "rumble"],
    "leopard": ["tiger", "leopard"],
    "tiger": ["tiger", "leopard"],
    "barrier": ["creation", "barrier"],
    "creation": ["creation", "barrier"],
    "falcon": ["eagle", "falcon"],
    "eagle": ["eagle", "falcon"],
    "mink": ["rabbit", "mink"],
    "rabbit": ["rabbit", "mink"],
}

_SHORT_DISPLAY: dict[str, str] = {
    "cursed dual katana": "CDK",
    "true triple katana": "TTK",
    "skull guitar": "Soul Guitar",
}


def _norm(val: Any) -> str:
    return " ".join(str(val or "").strip().lower().split())


def _expand_aliases(term: str) -> set[str]:
    t = _norm(term)
    if not t:
        return set()
    return set(_ALIAS_MAP.get(t, [t]))


def _extract_names(seq: Any) -> list[str]:
    if not isinstance(seq, list):
        return []
    out: list[str] = []
    for entry in seq:
        if isinstance(entry, str) and entry.strip():
            out.append(entry.strip())
        elif isinstance(entry, dict):
            n = entry.get("name") or entry.get("item") or entry.get("label") or ""
            if str(n).strip():
                out.append(str(n).strip())
    return out


def _get_inventory_lists(acct: dict[str, Any]) -> dict[str, Any]:
    inv = acct.get("inventory") if isinstance(acct.get("inventory"), dict) else {}
    equipped = str(acct.get("equipped_fruit") or inv.get("equipped_fruit") or "").strip()
    stored = _extract_names(acct.get("stored_fruits") if "stored_fruits" in acct else inv.get("stored_fruits"))
    perms = _extract_names(acct.get("perm_fruits") if "perm_fruits" in acct else inv.get("perm_fruits"))
    styles = _extract_names(acct.get("fighting_styles") if "fighting_styles" in acct else inv.get("fighting_styles"))
    swords = _extract_names(acct.get("swords") if "swords" in acct else inv.get("swords"))
    guns = _extract_names(acct.get("guns") if "guns" in acct else inv.get("guns"))
    accessories = _extract_names(acct.get("accessories") if "accessories" in acct else inv.get("accessories"))
    materials = _extract_names(acct.get("materials") if "materials" in acct else inv.get("materials"))
    return {
        "equipped": equipped,
        "stored": stored,
        "perms": perms,
        "styles": styles,
        "swords": swords,
        "guns": guns,
        "accessories": accessories,
        "materials": materials,
    }


def _find_canonical(names: list[str], target: str) -> str | None:
    aliases = _expand_aliases(target)
    for n in names:
        if _norm(n) in aliases:
            return target
    return None


def extract_bf_feature_tags(acct: dict[str, Any]) -> dict[str, Any]:
    """
    Computes hero_item, highlight_items (max 5), and featured_score for a normalized BF account.
    Pure function; does not mutate the caller's dict.
    """
    inv = _get_inventory_lists(acct)
    all_fruits = ([inv["equipped"]] if inv["equipped"] else []) + inv["stored"] + inv["perms"]
    all_fruits_norm = {_norm(f) for f in all_fruits if f}
    all_styles_norm = {_norm(x) for x in inv["styles"]}
    all_swords_norm = {_norm(x) for x in inv["swords"]}
    all_guns_norm = {_norm(x) for x in inv["guns"]}
    all_acc_norm = {_norm(x) for x in inv["accessories"]}
    all_mat_norm = {_norm(x) for x in inv["materials"]}
    all_non_fruit = inv["styles"] + inv["swords"] + inv["guns"] + inv["accessories"] + inv["materials"]
    all_non_fruit_norm = all_styles_norm | all_swords_norm | all_guns_norm | all_acc_norm | all_mat_norm

    def has_any(norm_set: set[str], term: str) -> bool:
        return bool(norm_set & _expand_aliases(term))

    # 1. hero_item priority
    hero_item = ""
    for f in MYTHICAL_PRIORITY:
        if has_any(all_fruits_norm, f):
            hero_item = f
            break
    if not hero_item:
        for f in POPULAR_LEGENDARY:
            if has_any(all_fruits_norm, f):
                hero_item = f
                break
    if not hero_item and inv["equipped"]:
        hero_item = inv["equipped"]
    if not hero_item and inv["stored"]:
        hero_item = inv["stored"][0]
    if not hero_item:
        for k in KEY_ITEMS:
            if has_any(all_non_fruit_norm, k):
                hero_item = k
                break
    if not hero_item:
        hero_item = "Blox Fruits"

    # 2. highlight_items (max 5 unique)
    highlights: list[dict[str, str]] = []
    seen_hl: set[str] = set()

    def add_hl(canonical_name: str, kind: str) -> None:
        if len(highlights) >= 5:
            return
        k = _norm(canonical_name)
        if not k or k in seen_hl:
            return
        seen_hl.add(k)
        display = _SHORT_DISPLAY.get(k, canonical_name)
        highlights.append({"name": display, "icon": canonical_name, "kind": kind})

    # Top Mythical/Legendary fruits (max 2)
    fruit_added = 0
    for f in MYTHICAL_PRIORITY + POPULAR_LEGENDARY:
        if fruit_added >= 2:
            break
        if has_any(all_fruits_norm, f):
            add_hl(f, "fruit")
            fruit_added += 1
    if fruit_added == 0 and inv["equipped"]:
        add_hl(inv["equipped"], "fruit")
        fruit_added += 1

    # Fighting styles
    for s in ("Sanguine Art", "Godhuman"):
        if has_any(all_styles_norm, s):
            add_hl(s, "style")

    # Weapons
    for w in ("Cursed Dual Katana", "True Triple Katana"):
        if has_any(all_swords_norm, w):
            add_hl(w, "sword")
    if has_any(all_guns_norm, "Soul Guitar") or has_any(all_swords_norm, "Soul Guitar"):
        add_hl("Soul Guitar", "sword")

    # Key materials / accessories
    if has_any(all_mat_norm, "Mirror Fractal"):
        add_hl("Mirror Fractal", "material")
    if has_any(all_acc_norm, "Valkyrie Helm"):
        add_hl("Valkyrie Helm", "item")

    # Fill remaining slots up to 5 with stored fruits or notable gear
    for f in inv["stored"]:
        if len(highlights) >= 5:
            break
        add_hl(f, "fruit")
    for w in inv["swords"]:
        if len(highlights) >= 5:
            break
        add_hl(w, "sword")

    # 3. featured_score
    notable_count = (
        len(all_fruits_norm)
        + len(all_styles_norm)
        + len(all_swords_norm)
        + len(all_guns_norm)
        + len(all_acc_norm)
        + len(all_mat_norm)
    )
    score = min(notable_count, 20) * 15

    top_myth_score = 0
    other_myth_score = 0
    for f in MYTHICAL_PRIORITY:
        if has_any(all_fruits_norm, f):
            if f.lower() in TOP_MYTHICALS:
                top_myth_score += 120
            else:
                other_myth_score += 60
    score += top_myth_score + min(other_myth_score, 240)

    v4_ready = bool(acct.get("v4_ready") or acct.get("v4_full_gear"))
    if v4_ready or has_any(all_mat_norm, "Mirror Fractal"):
        score += 90
    if has_any(all_styles_norm, "Godhuman") or has_any(all_styles_norm, "Sanguine Art"):
        score += 60
    if (
        has_any(all_swords_norm, "Cursed Dual Katana")
        or has_any(all_swords_norm, "True Triple Katana")
        or has_any(all_guns_norm | all_swords_norm, "Soul Guitar")
    ):
        score += 50

    level = int(acct.get("level") or 0)
    if level >= 2550:
        score += 40
    elif level >= 2000:
        score += 20

    price = int(acct.get("display_price_mmk") or acct.get("base_price_mmk") or acct.get("retail_price_mmk") or 0)
    score += min(max(0, price) // 5000, 30)

    return {
        "hero_item": hero_item,
        "highlight_items": highlights,
        "featured_score": score,
    }


def _split_multi(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return [p.strip() for p in str(raw).split(",") if p.strip()]


def _acct_price(acct: dict[str, Any]) -> int:
    return int(acct.get("display_price_mmk") or acct.get("base_price_mmk") or acct.get("retail_price_mmk") or 0)


def _compute_facet_counts(accounts: list[dict[str, Any]]) -> dict[str, Any]:
    type_counts: Counter[str] = Counter()
    sea_counts: Counter[str] = Counter()
    race_counts: Counter[str] = Counter()
    fruit_counts: Counter[str] = Counter()
    item_counts: Counter[str] = Counter()

    for acct in accounts:
        at = str(acct.get("account_type") or "").strip().upper()
        if at:
            type_counts[at] += 1
        sea = int(acct.get("sea") or 0)
        if sea in (1, 2, 3):
            sea_counts[str(sea)] += 1
        race = str(acct.get("race") or "").strip()
        if race:
            race_counts[race] += 1

        inv = _get_inventory_lists(acct)
        seen_f: set[str] = set()
        for f in ([inv["equipped"]] if inv["equipped"] else []) + inv["stored"] + inv["perms"]:
            fn = _norm(f)
            if fn and fn not in seen_f:
                seen_f.add(fn)
                fruit_counts[f] += 1

        non_fruit_norm = {
            _norm(x) for x in inv["styles"] + inv["swords"] + inv["guns"] + inv["accessories"] + inv["materials"]
        }
        for k in KEY_ITEMS:
            if non_fruit_norm & _expand_aliases(k):
                item_counts[k] += 1

    # Ordered account types
    ordered_types = list(ACCOUNT_TYPE_LABELS.keys())
    for k in sorted(type_counts.keys()):
        if k not in ordered_types:
            ordered_types.append(k)
    acct_types_out = [
        {"key": k.lower(), "label": ACCOUNT_TYPE_LABELS.get(k, k.replace("_", " ").title()), "count": type_counts[k]}
        for k in ordered_types
    ]

    seas_out = [
        {"key": s, "label": f"Sea {s}", "count": sea_counts[s]}
        for s in ("3", "2", "1")
    ]

    seen_races = set()
    races_out = []
    for r in RACE_ORDER:
        seen_races.add(r.lower())
        cnt = sum(v for k, v in race_counts.items() if k.lower() == r.lower())
        if cnt > 0 or r in RACE_ORDER:
            races_out.append({"key": r, "label": r, "count": cnt})
    for r, cnt in sorted(race_counts.items()):
        if r.lower() not in seen_races:
            races_out.append({"key": r, "label": r, "count": cnt})

    # Prioritize mythical/popular fruits then count desc
    prio_rank = {n.lower(): idx for idx, n in enumerate(MYTHICAL_PRIORITY + POPULAR_LEGENDARY)}
    fruits_sorted = sorted(
        fruit_counts.items(),
        key=lambda kv: (0 if kv[0].lower() in prio_rank else 1, -kv[1], prio_rank.get(kv[0].lower(), 999), kv[0]),
    )[:20]
    fruits_out = [{"key": k, "label": k, "count": v} for k, v in fruits_sorted]

    key_items_out = [
        {"key": k, "label": _SHORT_DISPLAY.get(_norm(k), k), "count": item_counts[k]}
        for k in KEY_ITEMS
    ]

    return {
        "total_available": len(accounts),
        "account_types": acct_types_out,
        "seas": seas_out,
        "races": races_out,
        "fruits": fruits_out,
        "key_items": key_items_out,
    }


def filter_and_sort_bf_accounts(
    accounts: list[dict[str, Any]],
    params: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Filters and sorts the full available BF catalog, returning (filtered_accounts, facet_counts).
    Facet counts are computed across the full available catalog.
    """
    p = params or {}
    facets = _compute_facet_counts(accounts)

    q = _norm(p.get("q") or p.get("search") or "")
    acct_types = {_norm(x).replace(" ", "_") for x in _split_multi(p.get("account_type"))}
    seas = {str(x).strip() for x in _split_multi(p.get("sea")) if str(x).strip().isdigit()}
    races = {_norm(x) for x in _split_multi(p.get("race"))}
    fruits = _split_multi(p.get("fruit"))
    eaten_fruits = _split_multi(p.get("eaten_fruit"))
    stored_fruits = _split_multi(p.get("stored_fruit"))
    items_req = _split_multi(p.get("item"))
    try:
        min_level = int(p.get("min_level")) if p.get("min_level") not in (None, "", 0, "0") else 0
    except (TypeError, ValueError):
        min_level = 0
    v4_full_gear = p.get("v4_full_gear")

    filtered: list[dict[str, Any]] = []
    for acct in accounts:
        inv = _get_inventory_lists(acct)
        eq_norm = _norm(inv["equipped"])
        stored_norm = {_norm(x) for x in inv["stored"] + inv["perms"]}
        all_fruits_norm = ({eq_norm} if eq_norm else set()) | stored_norm
        non_fruit_norm = {
            _norm(x) for x in inv["styles"] + inv["swords"] + inv["guns"] + inv["accessories"] + inv["materials"]
        }

        if acct_types:
            at = _norm(acct.get("account_type")).replace(" ", "_")
            if at not in acct_types:
                continue

        if seas:
            if str(int(acct.get("sea") or 0)) not in seas:
                continue

        if min_level > 0:
            if int(acct.get("level") or 0) < min_level:
                continue

        if races:
            r_norm = _norm(acct.get("race"))
            r_aliases = _expand_aliases(r_norm)
            if not any((_expand_aliases(req) & r_aliases) for req in races):
                continue

        if v4_full_gear is True and not acct.get("v4_full_gear"):
            continue
        if v4_full_gear is False and acct.get("v4_full_gear"):
            continue

        if fruits:
            if not any(bool(all_fruits_norm & _expand_aliases(f)) for f in fruits):
                continue

        if eaten_fruits:
            if not any(eq_norm in _expand_aliases(f) for f in eaten_fruits):
                continue

        if stored_fruits:
            if not any(bool(stored_norm & _expand_aliases(f)) for f in stored_fruits):
                continue

        if items_req:
            ok_all = True
            for req in items_req:
                aliases = _expand_aliases(req)
                if not ((non_fruit_norm | all_fruits_norm) & aliases):
                    ok_all = False
                    break
            if not ok_all:
                continue

        if q:
            hay_parts = [
                str(acct.get("display_title") or acct.get("title") or ""),
                str(acct.get("account_code") or ""),
                str(acct.get("race") or ""),
                str(acct.get("account_type") or ""),
                str(acct.get("subtitle") or ""),
                inv["equipped"],
                " ".join(inv["stored"]),
                " ".join(inv["perms"]),
                " ".join(inv["styles"]),
                " ".join(inv["swords"]),
                " ".join(inv["guns"]),
                " ".join(inv["accessories"]),
                " ".join(inv["materials"]),
            ]
            hay = " ".join(hay_parts).lower()
            aliases = _expand_aliases(q)
            if not any(a in hay for a in aliases):
                continue

        filtered.append(acct)

    sort_key = _norm(p.get("sort") or "featured") or "featured"
    if sort_key == "price_asc":
        filtered.sort(key=lambda a: (_acct_price(a), -int(a.get("level") or 0)))
    elif sort_key == "price_desc":
        filtered.sort(key=lambda a: (-_acct_price(a), -int(a.get("level") or 0)))
    elif sort_key == "level_desc":
        filtered.sort(key=lambda a: (-int(a.get("level") or 0), -int(a.get("featured_score") or 0)))
    elif sort_key == "newest":
        filtered.sort(key=lambda a: (-int(a.get("account_id") or 0),))
    else:
        filtered.sort(key=lambda a: (-int(a.get("featured_score") or 0), -int(a.get("level") or 0), -_acct_price(a)))

    return filtered, facets
