"""
Fetches missing Blox Fruits WebP icons (core currencies/logo, 8 Gamepasses,
36 Perm Fruits, key items & races) from the Blox Fruits Fandom Wiki MediaWiki API,
converts them to 96x96 transparent WebPs (quality=82, method=6), validates each file,
and updates C:\\ashopmyanmar\\ashop-miniapp\\src\\lib\\bfAssets.ts with icons + aliases.

Usage:
    python scripts/fetch_missing_bf_icons.py
    python scripts/fetch_missing_bf_icons.py --force
"""

from __future__ import annotations

import argparse
import io
import json
import re
import time
from pathlib import Path

import httpx
from PIL import Image

MINIAPP_ROOT = Path(r"C:\ashopmyanmar\ashop-miniapp")
OUT_BASE = MINIAPP_ROOT / "public" / "assets" / "bloxfruits"
TS_OUT = MINIAPP_ROOT / "src" / "lib" / "bfAssets.ts"
WIKI_API = "https://blox-fruits.fandom.com/api.php"
HEADERS = {"User-Agent": "AShopAssetFetcher/1.0 (+https://ashopmyanmar.com)"}

# (folder, key_name, list_of_wiki_file_candidates, search_query)
TARGETS: list[tuple[str, str, list[str], str]] = [
    # Core & currencies
    ("items", "blox fruits", ["Blox_Fruits_Icon.png", "Blox_Fruits.png", "Game_Icon.png"], "Blox Fruits Icon"),
    ("items", "beli", ["MoneyIcon.png", "Beli.png", "Beli_Icon.png", "Money.png"], "MoneyIcon Beli"),
    ("items", "fragments", ["FragmentIcon.png", "Fragments.png", "Fragment.png"], "FragmentIcon"),
    ("items", "mirror fractal", ["Mirror_Fractal.png", "MirrorFractal.png"], "Mirror Fractal"),
    # 8 Gamepasses
    ("gamepasses", "refund stats", ["Stat_Refund.png", "Refund_Stats.png", "Stat_Reset.png"], "Stat Refund gamepass"),
    ("gamepasses", "fast boats", ["Fast_Boats.png", "FastBoats.png"], "Fast Boats gamepass"),
    ("gamepasses", "2x boss drops", ["2x_Boss_Drops.png", "2x_Drop_Chance.png", "2xBossDrops.png"], "2x Boss Drops"),
    ("gamepasses", "fruit storage", ["+1_Fruit_Storage.png", "Fruit_Storage.png", "Extra_Fruit_Storage.png"], "Fruit Storage gamepass"),
    ("gamepasses", "2x money", ["2x_Money.png", "2xMoney.png"], "2x Money gamepass"),
    ("gamepasses", "2x mastery", ["2x_Mastery.png", "2xMastery.png"], "2x Mastery gamepass"),
    ("gamepasses", "dark blade", ["Dark_Blade.png", "Yoru.png", "DarkBlade.png"], "Dark Blade"),
    ("gamepasses", "fruit notifier", ["Fruit_Notifier.png", "FruitNotifier.png"], "Fruit Notifier"),
    # Missing fruits from the 36 Perm Fruits list
    ("fruits", "dragon", ["Dragon_Fruit.png", "East_Dragon_Fruit.png", "Dragon_(East)_Fruit.png", "Dragon.png"], "Dragon Fruit"),
    ("fruits", "yeti", ["Yeti_Fruit.png", "Yeti.png"], "Yeti Fruit"),
    ("fruits", "venom", ["Venom_Fruit.png", "Venom.png"], "Venom Fruit"),
    # Key items & races
    ("styles", "sanguine art", ["Sanguine_Art.png", "SanguineArt.png"], "Sanguine Art"),
    ("weapons", "true triple katana", ["True_Triple_Katana.png", "TTK.png"], "True Triple Katana"),
    ("races", "ghoul", ["Ghoul.png", "Ghoul_Icon.png"], "Ghoul race"),
    ("races", "cyborg", ["Cyborg.png", "Cyborg_Icon.png"], "Cyborg race"),
    ("races", "draco", ["Draco.png", "Draco_Icon.png"], "Draco race"),
]

ALIASES: dict[str, str] = {
    "cdk": "cursed dual katana",
    "ttk": "true triple katana",
    "soul guitar": "skull guitar",
    "money": "beli",
    "frags": "fragments",
    "2x boss drops chance": "2x boss drops",
    "2x drop chance": "2x boss drops",
    "+1 fruit storage": "fruit storage",
    "stat refund": "refund stats",
    "leopard": "tiger",
    "rumble": "lightning",
    "barrier": "creation",
    "falcon": "eagle",
    "mink": "rabbit",
    "yoru": "dark blade",
    "blox fruit": "blox fruits",
}


def slugify(value: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return s or "item"


def wiki_file_url(client: httpx.Client, filenames: list[str], search_query: str) -> str | None:
    # 1. Exact File: lookup
    titles = "|".join(f"File:{f}" for f in filenames)
    try:
        r = client.get(WIKI_API, params={
            "action": "query",
            "titles": titles,
            "prop": "imageinfo",
            "iiprop": "url",
            "format": "json",
        })
        if r.status_code == 200:
            pages = (r.json().get("query") or {}).get("pages") or {}
            # Preserve candidate priority order
            by_title: dict[str, str] = {}
            for p in pages.values():
                if not isinstance(p, dict) or "missing" in p:
                    continue
                ii = p.get("imageinfo") or []
                if ii and ii[0].get("url"):
                    t = str(p.get("title") or "").replace("File:", "").replace(" ", "_").lower()
                    by_title[t] = str(ii[0]["url"])
            for f in filenames:
                hit = by_title.get(f.replace(" ", "_").lower())
                if hit:
                    return hit
            if by_title:
                return next(iter(by_title.values()))
    except Exception:
        pass

    # 2. Search fallback in File namespace (ns=6)
    try:
        r = client.get(WIKI_API, params={
            "action": "query",
            "list": "search",
            "srsearch": search_query,
            "srnamespace": 6,
            "srlimit": 5,
            "format": "json",
        })
        if r.status_code == 200:
            results = (r.json().get("query") or {}).get("search") or []
            cand_titles = [str(it.get("title") or "") for it in results if it.get("title")]
            if cand_titles:
                r2 = client.get(WIKI_API, params={
                    "action": "query",
                    "titles": "|".join(cand_titles),
                    "prop": "imageinfo",
                    "iiprop": "url",
                    "format": "json",
                })
                if r2.status_code == 200:
                    pages2 = (r2.json().get("query") or {}).get("pages") or {}
                    for ct in cand_titles:
                        for p in pages2.values():
                            if str(p.get("title") or "").lower() == ct.lower():
                                ii = p.get("imageinfo") or []
                                if ii and ii[0].get("url"):
                                    url = str(ii[0]["url"])
                                    if not url.lower().endswith(".gif"):
                                        return url
    except Exception:
        pass
    return None


def download_to_webp(client: httpx.Client, url: str, out_path: Path) -> bool:
    clean_url = url.split("/revision/")[0] if "/revision/" in url else url
    for attempt_url in (clean_url, url):
        try:
            r = client.get(attempt_url, follow_redirects=True)
            if r.status_code != 200 or len(r.content) < 100:
                continue
            with Image.open(io.BytesIO(r.content)) as im:
                im = im.convert("RGBA")
                im.thumbnail((96, 96), Image.Resampling.LANCZOS)
                canvas = Image.new("RGBA", (96, 96), (0, 0, 0, 0))
                ox = (96 - im.width) // 2
                oy = (96 - im.height) // 2
                canvas.paste(im, (ox, oy), im)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                canvas.save(out_path, format="WEBP", quality=82, method=6)
            with Image.open(out_path) as check:
                check.verify()
            return True
        except Exception:
            continue
    return False


def scan_existing_mapping() -> dict[str, str]:
    mapping: dict[str, str] = {}
    if TS_OUT.exists():
        txt = TS_OUT.read_text(encoding="utf-8")
        for m in re.finditer(r'^\s*"([^"]+)":\s*"([^"]+)",', txt, flags=re.M):
            k, v = m.group(1), m.group(2)
            # Only keep if file exists on disk
            fp = MINIAPP_ROOT / "public" / v.lstrip("/")
            if fp.exists() and fp.stat().st_size > 100:
                mapping[k] = v
    return mapping


def write_manifest(mapping: dict[str, str]) -> None:
    lines = [
        "// Auto-generated by scripts/optimize_bf_icons.py & scripts/fetch_missing_bf_icons.py",
        "export const BF_ICON_MAP: Record<string, string> = {",
    ]
    for k in sorted(mapping.keys()):
        lines.append(f"  {json.dumps(k)}: {json.dumps(mapping[k])},")
    lines.extend([
        "};",
        "",
        "export const BF_ICON_ALIASES: Record<string, string> = {",
    ])
    for ak in sorted(ALIASES.keys()):
        if ALIASES[ak] in mapping:
            lines.append(f"  {json.dumps(ak)}: {json.dumps(ALIASES[ak])},")
    lines.extend([
        "};",
        "",
        "export function normalizeBfKey(name?: string | null): string {",
        "  return (name || '').trim().toLowerCase().replace(/\\s+/g, ' ');",
        "}",
        "",
        "export function getBfIconPath(name?: string | null, _kind?: string): string | null {",
        "  const key = normalizeBfKey(name);",
        "  if (!key) return null;",
        "  if (BF_ICON_MAP[key]) return BF_ICON_MAP[key];",
        "  if (BF_ICON_ALIASES[key] && BF_ICON_MAP[BF_ICON_ALIASES[key]]) {",
        "    return BF_ICON_MAP[BF_ICON_ALIASES[key]];",
        "  }",
        "  // Strip common prefixes/suffixes (e.g. 'Perm Kitsune' -> 'kitsune', 'Shark V4' -> 'shark')",
        "  const stripped = key",
        "    .replace(/^(perm|permanent)\\s+/, '')",
        "    .replace(/\\s+v[1-4]$/, '')",
        "    .replace(/\\s+fruit$/, '')",
        "    .trim();",
        "  if (BF_ICON_MAP[stripped]) return BF_ICON_MAP[stripped];",
        "  if (BF_ICON_ALIASES[stripped] && BF_ICON_MAP[BF_ICON_ALIASES[stripped]]) {",
        "    return BF_ICON_MAP[BF_ICON_ALIASES[stripped]];",
        "  }",
        "  return null;",
        "}",
        "",
    ])
    TS_OUT.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    mapping = scan_existing_mapping()
    ok_count = 0
    failed: list[str] = []

    with httpx.Client(timeout=20.0, follow_redirects=True, headers=HEADERS) as client:
        for folder, key, cands, search_q in TARGETS:
            slug = slugify(key)
            out_path = OUT_BASE / folder / f"{slug}.webp"
            rel_url = f"/assets/bloxfruits/{folder}/{slug}.webp"

            if out_path.exists() and out_path.stat().st_size > 100 and not args.force:
                mapping[key] = rel_url
                print(f"[CACHED] {key} -> {rel_url}")
                ok_count += 1
                continue

            url = wiki_file_url(client, cands, search_q)
            if not url:
                print(f"[MISS]   {key} (no wiki URL found)")
                failed.append(key)
                continue

            if download_to_webp(client, url, out_path):
                mapping[key] = rel_url
                print(f"[OK]     {key} -> {rel_url} ({out_path.stat().st_size}B)")
                ok_count += 1
            else:
                print(f"[FAIL]   {key} <- {url}")
                failed.append(key)
            time.sleep(0.15)

    write_manifest(mapping)
    print(f"\nDone: {ok_count}/{len(TARGETS)} target icons ready; total manifest entries={len(mapping)}")
    if failed:
        print(f"Failed ({len(failed)}): {failed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
