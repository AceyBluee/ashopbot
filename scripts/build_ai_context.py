"""
Generates a single, compact, secret-free context file (AI_STUDIO_CONTEXT.md)
for pasting or uploading into Google AI Studio, Gemini app, or Gemini Tasks
so you can plan there and bring crisp specs back to Antigravity to execute.

Usage:
    python scripts/build_ai_context.py
"""

from __future__ import annotations

import asyncio
import datetime
import os
import pathlib
import re
import sqlite3
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
MINIAPP_ROOT = pathlib.Path(r"C:\ashopmyanmar\ashop-miniapp")
OUT_PATH = ROOT / "AI_STUDIO_CONTEXT.md"

SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", "dist", "venv", ".venv",
    "backups", "kpay_samples", ".agent", "scratch", "test_out",
}
SKIP_FILES = {
    ".env", "realkpayexample.jpg", "collab_bridge.py", "owner_dm_bridge.py",
    "AI_STUDIO_CONTEXT.md",
}
SECRET_PATTERNS = [
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b"), "TELEGRAM_BOT_TOKEN"),
    (re.compile(r"AIza[0-9A-Za-z_\-]{25,}"), "GEMINI_API_KEY"),
    (re.compile(r"BSHOP_WHOLESALE_(?:KEY|SECRET)\s*=\s*['\"]?[A-Za-z0-9_\-]{12,}"), "BSHOP_CRED"),
    (re.compile(r"\b(?!127\.0\.0\.1\b)(?!0\.0\.0\.0\b)(?!100\.64\.0\.0\b)\d{1,3}(?:\.\d{1,3}){3}\b"), "IPV4_ADDRESS"),
]


def read_safe(path: pathlib.Path, max_chars: int = 12000) -> str:
    if not path.exists():
        return "_(missing)_"
    txt = path.read_text(encoding="utf-8", errors="ignore").strip()
    if len(txt) > max_chars:
        return txt[:max_chars].rstrip() + "\n...(truncated)"
    return txt


def build_tree(base: pathlib.Path, max_depth: int = 3) -> str:
    if not base.exists():
        return f"_(not found: {base})_"
    lines: list[str] = []
    for p in sorted(base.rglob("*")):
        rel = p.relative_to(base)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if p.name in SKIP_FILES or p.suffix in {".db", ".db-wal", ".db-shm", ".tsv", ".csv", ".pyc", ".webp", ".png", ".jpg"}:
            continue
        if len(rel.parts) > max_depth:
            continue
        if p.is_file():
            try:
                lc = sum(1 for _ in p.open("r", encoding="utf-8", errors="ignore"))
                kb = p.stat().st_size / 1024
                lines.append(f"- `{rel.as_posix()}` ({lc} lines, {kb:.1f} KB)")
            except Exception:
                lines.append(f"- `{rel.as_posix()}`")
    return "\n".join(lines)


def extract_db_schema() -> str:
    sys.path.insert(0, str(ROOT))
    import config_db
    with tempfile.TemporaryDirectory() as td:
        old = config_db.DB_PATH
        config_db.DB_PATH = os.path.join(td, "schema_tmp.db")
        try:
            asyncio.run(config_db.init_db())
            conn = sqlite3.connect(config_db.DB_PATH)
            rows = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            conn.close()
        finally:
            config_db.DB_PATH = old
    blocks = []
    for name, sql in rows:
        cols_match = re.findall(r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+([A-Z]+[^,\n]*)", sql or "", flags=re.M)
        col_list = ", ".join(f"{c} ({t.split()[0]})" for c, t in cols_match if c.upper() not in {"CREATE", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK"})
        blocks.append(f"- **{name}**: {col_list}")
    return "\n".join(blocks)


def extract_routes() -> str:
    lines: list[str] = []
    for fname, prefix in (("web_api.py", ""), ("miniapp_api.py", "/api/miniapp")):
        txt = (ROOT / fname).read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r'@(?:app|router)\.(get|post|put|patch|delete)\("([^"]+)"', txt):
            method, path = m.group(1).upper(), m.group(2)
            full = f"{prefix}{path}" if prefix and not path.startswith("/api/") else path
            lines.append(f"- `{method} {full}` ({fname})")
    return "\n".join(lines)


def extract_commands() -> str:
    main_txt = (ROOT / "main.py").read_text(encoding="utf-8", errors="ignore")
    slash = []
    for pat, fn in re.findall(r'CommandHandler\(\s*(\[[^\]]+\]|"[^"]+")\s*,\s*([a-zA-Z0-9_]+)', main_txt):
        slash.append(f"- `{pat}` → `{fn}`")
    orders_txt = (ROOT / "orders_crm.py").read_text(encoding="utf-8", errors="ignore")
    dots = sorted(set(re.findall(r'"(\.[a-z]{2,14})"', "\n".join(
        ln for ln in orders_txt.splitlines() if "cmd ==" in ln or "cmd in (" in ln
    ))))
    return "\n".join(slash) + ("\n\n**Dot commands (Business DM / Ops):** " + ", ".join(f"`{d}`" for d in dots) if dots else "")


def scan_secrets(text: str) -> list[str]:
    hits = []
    for pat, label in SECRET_PATTERNS:
        for m in pat.finditer(text):
            hits.append(f"{label}: {m.group(0)[:24]}...")
    return hits


def main() -> None:
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=6, minutes=30))).strftime("%Y-%m-%d %H:%M MMT")
    sections = [
        f"# AShop Myanmar — AI Studio / Gemini Context Pack",
        f"> Auto-generated on `{now}` by `scripts/build_ai_context.py`. Zero secrets, zero customer data.",
        "",
        "## How to Use This File (Copy-Paste Prompt for AI Studio / Gemini)",
        "```text",
        "You are my technical architect & planner for AShop Myanmar (Telegram CRM bot + FastAPI + React Telegram Mini App).",
        "Read the context below carefully. Do NOT ask me for API keys, tokens, or database dumps.",
        "Respect every constraint (staging-first for Mini App, zero-trust money paths, 1 GB VPS RAM limit, light-only UI, EN + Burmese).",
        "When we finish discussing, output a crisp, file-by-file EXECUTION PLAN for my coding agent (Antigravity) specifying exact files, functions, edge cases, and verification tests.",
        "```",
        "",
        "---",
        "## 1. Current Live State & Recent Work (HANDOFF.md)",
        read_safe(ROOT / "HANDOFF.md"),
        "",
        "---",
        "## 2. Backend Rules & Architecture (AGENTS.md)",
        read_safe(ROOT / "AGENTS.md"),
        "",
        "---",
        "## 3. Mini App Frontend Rules (ashop-miniapp/CLAUDE.md)",
        read_safe(MINIAPP_ROOT / "CLAUDE.md", max_chars=7000),
        "",
        "---",
        "## 4. Repository File Maps (Code Only)",
        "### Backend (`AceyBluee/ashopbot`)",
        build_tree(ROOT, max_depth=3),
        "",
        "### Frontend (`AceyBluee/ashop-miniapp`)",
        build_tree(MINIAPP_ROOT, max_depth=4),
        "",
        "---",
        "## 5. SQLite Database Schema (No Real Data)",
        extract_db_schema(),
        "",
        "---",
        "## 6. FastAPI Endpoints",
        extract_routes(),
        "",
        "---",
        "## 7. Telegram Bot Commands",
        extract_commands(),
        "",
        "---",
        "## 8. Blox Fruits Status (CHECKPOINT_BLOXFRUITS.md)",
        read_safe(ROOT / "CHECKPOINT_BLOXFRUITS.md", max_chars=5000),
    ]
    out = "\n".join(sections).strip() + "\n"
    hits = scan_secrets(out)
    if hits:
        raise SystemExit("ABORT: Potential secret/IP detected:\n" + "\n".join(hits))
    OUT_PATH.write_text(out, encoding="utf-8")
    print(f"Wrote {OUT_PATH} ({len(out):,} chars, ~{len(out)//4:,} tokens, secrets_check=PASS)")


if __name__ == "__main__":
    main()
