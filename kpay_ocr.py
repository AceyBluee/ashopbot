import asyncio
import base64
from collections import OrderedDict
import datetime
import hashlib
import html
import io
import json
import os
import re
import threading
import time
import aiosqlite
import numpy as np
from PIL import Image, ImageOps
from config_db import DB_PATH, MMT_TZ, get_config, is_feature_enabled, trim_process_memory

# Lazy-loaded heavy vision libraries to keep idle 1 GB VPS RAM low at boot
cv2 = None
_cv2_attempted = False
_cv2_lock = threading.Lock()
_RapidOCR = None
_rapidocr_attempted = False

try:
    import zxingcpp
except ImportError:
    zxingcpp = None

_ocr_engine = None
_ocr_init_attempted = False
_ocr_last_used_mono = 0.0
_ocr_lock = threading.Lock()
# Global concurrency semaphore shared by ALL OCR/enhance callers to protect 1 GB VPS RAM
OCR_SEMAPHORE = asyncio.Semaphore(1)
Image.MAX_IMAGE_PIXELS = 25_000_000
_MAX_INPUT_PIXELS = 20_000_000

KBZPAY_EPOCH = datetime.date(2015, 1, 1)

_QR_CACHE_MAX = 128
_qr_payload_cache: OrderedDict[str, str] = OrderedDict()
_qr_cache_lock = threading.Lock()

_EDITOR_SIGNATURES = (
    "photoshop",
    "adobe",
    "picsart",
    "canva",
    "pixellab",
    "snapseed",
    "gimp",
    "lightroom",
    "meitu",
    "inshot",
    "capcut",
    "facetune",
    "ibis paint",
    "ibispaint",
    "phonto",
    "Polish",
)


def _get_cv2():
    """Lazily imports OpenCV only when image enhancement or QR fallback needs it."""
    global cv2, _cv2_attempted
    if cv2 is not None:
        return cv2
    if _cv2_attempted:
        return None
    with _cv2_lock:
        if cv2 is None and not _cv2_attempted:
            _cv2_attempted = True
            try:
                import cv2 as _cv2_mod
                cv2 = _cv2_mod
            except ImportError:
                cv2 = None
    return cv2


def _get_ocr_engine():
    """Lazily initializes RapidOCR on first scan with minimal RAM/threads for 1 GB VPS."""
    global _ocr_engine, _ocr_init_attempted, _ocr_last_used_mono, _RapidOCR, _rapidocr_attempted
    if os.getenv("DISABLE_RAPIDOCR", "").strip().lower() in ("1", "true", "yes"):
        return None
    if _ocr_engine is not None:
        _ocr_last_used_mono = time.monotonic()
        return _ocr_engine
    if _ocr_init_attempted:
        return None
    with _ocr_lock:
        if _ocr_engine is None and not _ocr_init_attempted:
            _ocr_init_attempted = True
            if not _rapidocr_attempted:
                _rapidocr_attempted = True
                try:
                    from rapidocr_onnxruntime import RapidOCR as _RO
                    _RapidOCR = _RO
                except ImportError:
                    _RapidOCR = None
                    print("[KPAY OCR] rapidocr-onnxruntime not installed.")
            if _RapidOCR is None:
                return None
            for kwargs in (
                {"intra_op_num_threads": 1, "inter_op_num_threads": 1, "enable_cpu_mem_arena": False},
                {"intra_op_num_threads": 1, "inter_op_num_threads": 1},
                {},
            ):
                try:
                    _ocr_engine = _RapidOCR(**kwargs)
                    _ocr_last_used_mono = time.monotonic()
                    break
                except TypeError:
                    continue
                except Exception as exc:
                    print(f"[KPAY OCR] Failed to initialize RapidOCR: {exc}")
                    _ocr_engine = None
                    break
    return _ocr_engine


def unload_idle_ocr_engine(idle_sec: float = 180.0) -> bool:
    """Releases RapidOCR ONNX Runtime session when idle to reclaim RAM on 1 GB VPS."""
    global _ocr_engine, _ocr_init_attempted, _ocr_last_used_mono
    with _ocr_lock:
        if _ocr_engine is None:
            return False
        if (time.monotonic() - _ocr_last_used_mono) < idle_sec:
            return False
        _ocr_engine = None
        _ocr_init_attempted = False
        _ocr_last_used_mono = 0.0
    trim_process_memory()
    return True


def cache_qr_payload(qr_raw: str) -> str:
    """Stores a decoded QR string in a small bounded LRU (~35 KB max) and returns a 12-char key."""
    raw = (qr_raw or "").strip()
    if not raw:
        return ""
    key = hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:12]
    with _qr_cache_lock:
        _qr_payload_cache[key] = raw
        _qr_payload_cache.move_to_end(key)
        while len(_qr_payload_cache) > _QR_CACHE_MAX:
            _qr_payload_cache.popitem(last=False)
    return key


def get_cached_qr_payload(key: str) -> str | None:
    k = (key or "").strip()
    if not k:
        return None
    with _qr_cache_lock:
        val = _qr_payload_cache.get(k)
        if val is not None:
            _qr_payload_cache.move_to_end(k)
        return val


def render_clean_qr_png(qr_raw: str, size: int = 600) -> bytes | None:
    """Renders a crisp black-and-white QR PNG from a decoded QR payload string for 1-tap KBZPay app verification."""
    raw = (qr_raw or "").strip()
    if not raw or zxingcpp is None:
        return None
    try:
        if hasattr(zxingcpp, "create_barcode") and hasattr(zxingcpp, "write_barcode_to_image"):
            bc = zxingcpp.create_barcode(raw, zxingcpp.BarcodeFormat.QRCode)
            qr_img_obj = zxingcpp.write_barcode_to_image(bc)
        else:
            qr_img_obj = zxingcpp.write_barcode(zxingcpp.BarcodeFormat.QRCode, raw)
        arr = np.asarray(qr_img_obj)
        pil_qr = Image.fromarray(arr).convert("L")
        border = 36
        inner_size = max(120, int(size) - border * 2)
        scaled = pil_qr.resize((inner_size, inner_size), Image.Resampling.NEAREST)
        canvas = Image.new("RGB", (inner_size + border * 2, inner_size + border * 2), (255, 255, 255))
        canvas.paste(scaled.convert("RGB"), (border, border))
        buf = io.BytesIO()
        canvas.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception as exc:
        print(f"[KPAY CLEAN QR RENDER ERR] {exc}")
        return None


def enhance_kpay_receipt_photo(image_bytes: bytes) -> dict:
    """
    Enhances an entire blurry / low-res / phone-of-phone receipt photo cleanly:
    - Lanczos4 upscale up to 2x (target 1920px max dim)
    - Fast bilateral denoise (removes screen moire & JPEG ringing without blurring edges)
    - LAB luminance-only CLAHE + unsharp sharpening
    - Attempts QR decode on the enhanced frame; returns clean_qr_bytes if unlocked.
    """
    if not image_bytes:
        return {"ok": False, "error": "Empty image"}
    try:
        t0 = os.times().elapsed if hasattr(os, "times") else 0.0
        with Image.open(io.BytesIO(image_bytes)) as im_in:
            im_t = ImageOps.exif_transpose(im_in).convert("RGB")
            rgb = np.array(im_t)

        h, w = rgb.shape[:2]
        max_dim = max(h, w)
        target_max = 1920
        cv2_mod = _get_cv2()
        if max_dim < target_max and cv2_mod is not None:
            scale = min(2.0, target_max / float(max_dim))
            if scale > 1.05:
                up = cv2_mod.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2_mod.INTER_LANCZOS4)
                del rgb
                rgb = up

        if cv2_mod is not None:
            smooth = cv2_mod.bilateralFilter(rgb, d=5, sigmaColor=22, sigmaSpace=22)
            del rgb
            lab = cv2_mod.cvtColor(smooth, cv2_mod.COLOR_RGB2LAB)
            del smooth
            l_ch, a_ch, b_ch = cv2_mod.split(lab)
            del lab
            l_clahe = cv2_mod.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8)).apply(l_ch)
            l_mix = cv2_mod.addWeighted(l_ch, 0.55, l_clahe, 0.45, 0)
            del l_ch, l_clahe
            bal = cv2_mod.cvtColor(cv2_mod.merge((l_mix, a_ch, b_ch)), cv2_mod.COLOR_LAB2RGB)
            del l_mix, a_ch, b_ch
            blur = cv2_mod.GaussianBlur(bal, (0, 0), 1.15)
            sharp = cv2_mod.addWeighted(bal, 1.75, blur, -0.75, 0)
            del bal, blur
        else:
            sharp = rgb

        eh, ew = sharp.shape[:2]
        out_buf = io.BytesIO()
        Image.fromarray(sharp).save(out_buf, format="JPEG", quality=95, subsampling=0)
        enh_bytes = out_buf.getvalue()

        qr_raw, qr_engine = _decode_qr_multipass(sharp)
        del sharp
        qr_cache_key = cache_qr_payload(qr_raw) if qr_raw else ""
        clean_qr_bytes = render_clean_qr_png(qr_raw, size=512) if qr_raw else None
        t1 = os.times().elapsed if hasattr(os, "times") else t0
        return {
            "ok": True,
            "enhanced_bytes": enh_bytes,
            "width": ew,
            "height": eh,
            "qr_raw": qr_raw,
            "qr_engine": qr_engine,
            "qr_cache_key": qr_cache_key,
            "clean_qr_bytes": clean_qr_bytes,
            "elapsed_ms": int(round(max(0.0, t1 - t0) * 1000)),
        }
    except Exception as exc:
        print(f"[KPAY ENHANCE PHOTO ERR] {exc}")
        return {"ok": False, "error": str(exc)}


async def enhance_kpay_receipt_photo_async(image_bytes: bytes) -> dict:
    async with OCR_SEMAPHORE:
        return await asyncio.to_thread(enhance_kpay_receipt_photo, image_bytes)


async def ensure_kpay_column():
    """Ensures optional migration columns exist in the orders table."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("PRAGMA table_info(orders)")
        cols = [r[1] for r in await cursor.fetchall()]
        changed = False
        for col_name, col_def in (
            ("kpay_txn_id", "TEXT"),
            ("prev_status", "TEXT"),
            ("prev_delivered_robux", "INTEGER"),
            ("supplier", "TEXT DEFAULT 'LOCAL'"),
            ("supplier_order_number", "TEXT"),
            ("supplier_status", "TEXT"),
            ("supplier_error", "TEXT"),
            ("idempotency_key", "TEXT"),
            ("supplier_sent_robux", "INTEGER DEFAULT 0"),
            ("supplier_synced_robux", "INTEGER DEFAULT 0"),
            ("checkout_id", "TEXT"),
            ("source", "TEXT DEFAULT 'TELEGRAM'"),
            ("exclude_timer", "INTEGER DEFAULT 0"),
            ("giftcard_code", "TEXT"),
        ):
            if col_name not in cols:
                await db.execute(f"ALTER TABLE orders ADD COLUMN {col_name} {col_def}")
                changed = True
        if changed:
            await db.commit()


async def check_duplicate_txn_id(txn_id: str) -> tuple[bool, str | None, str | None]:
    """Checks if a KPay Transaction ID was already used in orders (incl. multi-slip JSON), Mini App receipts, or Wallet top-ups."""
    if not txn_id:
        return False, None, None
    clean_tid = str(txn_id).strip()
    if not clean_tid:
        return False, None, None
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA busy_timeout = 5000")
        cursor = await db.execute(
            """
            SELECT ref_id, customer FROM orders
            WHERE kpay_txn_id = ?
               OR COALESCE(kpay_txn_ids_json, '[]') LIKE ?
            LIMIT 1
            """,
            (clean_tid, f'%"{clean_tid}"%'),
        )
        row = await cursor.fetchone()
        if row:
            return True, row[0], row[1]

        tbl_cur = await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'miniapp_receipts' LIMIT 1"
        )
        if await tbl_cur.fetchone():
            cur_ma = await db.execute(
                """
                SELECT r.checkout_id, c.tg_username
                FROM miniapp_receipts r
                LEFT JOIN miniapp_checkouts c ON c.checkout_id = r.checkout_id
                WHERE r.resolved_txn_id = ?
                  AND COALESCE(r.is_active, 1) = 1
                  AND COALESCE(c.status, '') NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED')
                LIMIT 1
                """,
                (clean_tid,),
            )
            ma_row = await cur_ma.fetchone()
            if ma_row:
                return True, ma_row[0], ma_row[1] or "MiniApp User"

        wt_cur = await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wallet_topups' LIMIT 1"
        )
        if await wt_cur.fetchone():
            cur_wt = await db.execute(
                """
                SELECT topup_id, tg_username
                FROM wallet_topups
                WHERE resolved_txn_id = ?
                  AND COALESCE(is_receipt_active, 1) = 1
                  AND status NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED')
                LIMIT 1
                """,
                (clean_tid,),
            )
            wt_row = await cur_wt.fetchone()
            if wt_row:
                return True, wt_row[0], wt_row[1] or "Wallet Top-Up"
    return False, None, None


async def check_duplicate_receipt_hash(image_sha256: str) -> tuple[bool, str | None]:
    """Checks if the exact image SHA-256 hash already exists on a non-rejected Mini App receipt or Wallet top-up."""
    if not image_sha256:
        return False, None
    async with aiosqlite.connect(DB_PATH) as db:
        tbl_cur = await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'miniapp_receipts' LIMIT 1"
        )
        if await tbl_cur.fetchone():
            cur = await db.execute(
                """
                SELECT r.checkout_id
                FROM miniapp_receipts r
                LEFT JOIN miniapp_checkouts c ON c.checkout_id = r.checkout_id
                WHERE r.image_sha256 = ?
                  AND COALESCE(r.is_active, 1) = 1
                  AND COALESCE(c.status, '') NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED')
                LIMIT 1
                """,
                (image_sha256,),
            )
            row = await cur.fetchone()
            if row:
                return True, row[0]

        wt_cur = await db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'wallet_topups' LIMIT 1"
        )
        if await wt_cur.fetchone():
            cur_w = await db.execute(
                """
                SELECT topup_id
                FROM wallet_topups
                WHERE receipt_sha256 = ?
                  AND COALESCE(is_receipt_active, 1) = 1
                  AND status NOT IN ('REJECTED', 'EXPIRED', 'CANCELLED')
                LIMIT 1
                """,
                (image_sha256,),
            )
            wrow = await cur_w.fetchone()
            if wrow:
                return True, wrow[0]
    return False, None


async def estimate_robux_from_mmk(mmk_amount: int, method: str = "PLUS") -> int:
    """Reverse-calculates Robux amount from a KPay MMK payment."""
    if mmk_amount <= 0:
        return 0
    if method == "GROUP":
        gp_sell = float(await get_config("gp_sell_rate", "46"))
        return int(round(mmk_amount / gp_sell)) if gp_sell > 0 else 0

    t3 = float(await get_config("tier3_rate", "57"))

    if await is_feature_enabled("toggle_plus_tiered"):
        t1 = float(await get_config("tier1_rate", "59"))
        t2 = float(await get_config("tier2_rate", "58"))
        t2_5 = (t2 + t3) / 2.0

        if mmk_amount >= 500 * t3:
            return int(round(mmk_amount / t3)) if t3 > 0 else 0
        elif mmk_amount >= 400 * t2_5:
            return int(round(mmk_amount / t2_5)) if t2_5 > 0 else 0
        elif mmk_amount >= 200 * t2:
            return int(round(mmk_amount / t2)) if t2 > 0 else 0
        else:
            return int(round(mmk_amount / t1)) if t1 > 0 else 0
    else:
        return int(round(mmk_amount / t3)) if t3 > 0 else 0


_DATE_TIME_RE = re.compile(r"\b(?:19|20)\d{2}[/-]\d{1,2}[/-]\d{1,2}\b|\b\d{1,2}[/-]\d{1,2}[/-](?:19|20)\d{2}\b")
_PHONE_RE = re.compile(r"(?:^|\s|[\(（])(?:\+?959|09)[-−–\s]?\d{6,9}(?:\s|[\)）]|$)")
_TXN_LABEL_RE = re.compile(r"(?:trans(?:action)?\s*no|txn|ref|no\.?|ငွေလွှဲ|အမှတ်|voucher)", re.IGNORECASE)
_KPAY_TXN_STRICT_RE = re.compile(r"0100\d{16}")
_DMY_TIME_RE = re.compile(r"(\d{1,2})[/-](\d{1,2})[/-]((?:19|20)\d{2})\s*(\d{2}):(\d{2})(?::(\d{2}))?")
_DMY_COMPACT_TIME_RE = re.compile(r"(\d{1,2})[/-](\d{1,2})[/-]((?:19|20)\d{2})\s*(\d{2})(\d{2}):(\d{2})")
_YMD_TIME_RE = re.compile(r"((?:19|20)\d{2})[/-](\d{1,2})[/-](\d{1,2})\s*(\d{2}):(\d{2})(?::(\d{2}))?")
_MASKED_PHONE_REC_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9\s.'-]{1,45}?)\s*[\(（]\s*[*×xX·•.+\-]{2,12}(\d{4})\s*[\)）]"
)
_LAST4_IN_PARENS_RE = re.compile(r"[\(（]\s*[*×xX·•.\D]{0,14}(\d{4})\s*[\)）]")


def _clean_int_amount(num_str: str) -> int | None:
    digits = re.sub(r"[^\d]", "", num_str or "")
    if not digits.isdigit():
        return None
    val = int(digits)
    if 100 <= val <= 5_000_000:
        return val
    return None


def _is_valid_0100_txn(txn_id: str | None) -> bool:
    return bool(txn_id and re.fullmatch(r"0100\d{16}", str(txn_id).strip()))


def _decode_kpay_txn_date(txn_id: str | None) -> datetime.date | None:
    """Decodes digits [4:8] of a 0100DDDD... KBZPay Transaction ID (days since 2015-01-01)."""
    if not _is_valid_0100_txn(txn_id):
        return None
    try:
        days = int(str(txn_id)[4:8])
        if 3000 <= days <= 10000:
            return KBZPAY_EPOCH + datetime.timedelta(days=days)
    except Exception:
        pass
    return None


def _extract_txn_id(lines: list[str], qr_data: str) -> tuple[str | None, str | None]:
    """Returns (txn_id, invalid_candidate_or_None)."""
    invalid_candidate: str | None = None

    for ln in lines:
        if _DATE_TIME_RE.search(ln):
            continue
        compact_digits = re.sub(r"[^\d]", "", ln)
        m_strict = _KPAY_TXN_STRICT_RE.search(compact_digits)
        if m_strict and 20 <= len(compact_digits) <= 22:
            return m_strict.group(0), None

    for idx, ln in enumerate(lines):
        if _TXN_LABEL_RE.search(ln) and not re.search(r"type|time|date|to", ln, re.IGNORECASE):
            for probe in (ln, lines[idx + 1] if idx + 1 < len(lines) else ""):
                if not probe or _DATE_TIME_RE.search(probe):
                    continue
                compact = re.sub(r"[^\d]", "", probe)
                m_strict = _KPAY_TXN_STRICT_RE.search(compact)
                if m_strict and len(compact) == 20:
                    return m_strict.group(0), None
                if 10 <= len(compact) <= 25:
                    invalid_candidate = compact
                    return compact, compact

    for ln in lines:
        if _DATE_TIME_RE.search(ln) or _PHONE_RE.search(ln):
            continue
        stripped = ln.strip()
        letters = re.findall(r"[A-Za-z]", stripped)
        if len(letters) > 4:
            continue
        compact = re.sub(r"[^\d]", "", stripped)
        if 15 <= len(compact) <= 22:
            if not _is_valid_0100_txn(compact):
                invalid_candidate = compact
            return compact, invalid_candidate

    safe_lines = [ln for ln in lines if not _DATE_TIME_RE.search(ln)]
    combined = "\n".join(safe_lines) + (f"\n{qr_data}" if qr_data else "")
    m_strict_any = _KPAY_TXN_STRICT_RE.findall(combined.replace(" ", ""))
    if m_strict_any:
        return m_strict_any[0], None
    m_any = re.findall(r"(?<!\d)(\d{15,22})(?!\d)", combined.replace(" ", ""))
    if m_any:
        cand = m_any[0]
        return cand, None if _is_valid_0100_txn(cand) else cand
    return None, None


def _extract_all_mmk_amounts(lines: list[str]) -> tuple[int | None, list[int]]:
    """
    Extracts all valid MMK transaction amounts shown on the receipt (header + detail table)
    to detect dual-amount editing tampering, handling both '62,000.00' and OCR-glitched '62.000.00Ks'.
    Returns (primary_amount, ordered_unique_amounts).
    """
    safe_lines = []
    for ln in lines:
        cleaned = _DATE_TIME_RE.sub(" ", ln)
        cleaned = _PHONE_RE.sub(" ", cleaned)
        cleaned = _LAST4_IN_PARENS_RE.sub(" ", cleaned)
        cleaned = cleaned.strip()
        if cleaned:
            safe_lines.append(cleaned)

    neg_pattern = re.compile(
        r"(?:^|(?<=\s))[-−–]\s*([0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{3,7})(?:[.,]00)?(?=\s*(?:\(?\s*(?:Ks|MMK|Kyat|ks|ကျပ်)\s*\)?|$))"
    )
    dec_pattern = re.compile(
        r"(?<![\w/+#-])([0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{3,7})\.00(?=\s*(?:\(?\s*(?:Ks|MMK|Kyat|ks|ကျပ်)\s*\)?|\b|$))"
    )
    ks_pattern = re.compile(
        r"(?<![\w/+#-])([0-9]{1,3}(?:[,.][0-9]{3})+|[0-9]{3,7})(?:[.,]\d{2})?\s*\(?\s*(?:Ks|MMK|Kyat|ks|ကျပ်)\s*\)?"
    )

    neg_vals: list[int] = []
    for ln in safe_lines:
        for match in neg_pattern.findall(ln):
            val = _clean_int_amount(match)
            if val is not None:
                neg_vals.append(val)

    dec_vals: list[int] = []
    for ln in safe_lines:
        for match in dec_pattern.findall(ln):
            val = _clean_int_amount(match)
            if val is not None:
                dec_vals.append(val)

    ks_vals: list[int] = []
    for ln in safe_lines:
        for match in ks_pattern.findall(ln):
            val = _clean_int_amount(match)
            if val is not None:
                ks_vals.append(val)

    def _uniq(seq: list[int]) -> list[int]:
        out: list[int] = []
        for x in seq:
            if x not in out:
                out.append(x)
        return out

    # Merge ALL amount sources so editing only header or only detail row always triggers AMOUNT_DUAL_MISMATCH
    all_unique = _uniq(neg_vals + dec_vals + ks_vals)
    if neg_vals:
        return neg_vals[0], all_unique
    if dec_vals:
        return max(_uniq(dec_vals)), all_unique
    if ks_vals:
        return max(_uniq(ks_vals)), all_unique
    return None, []


def _extract_mmk_amount(lines: list[str]) -> int | None:
    primary, _ = _extract_all_mmk_amounts(lines)
    return primary


def _extract_label_value(lines: list[str], label_re: re.Pattern) -> str | None:
    """Finds value either on the same line after a label or on the immediately following line."""
    for idx, ln in enumerate(lines):
        m = label_re.search(ln)
        if not m:
            continue
        tail = ln[m.end():].strip(" :-\t")
        if tail:
            return tail
        if idx + 1 < len(lines):
            nxt = lines[idx + 1].strip(" :-\t")
            if nxt:
                return nxt
    return None


def _extract_txn_type(lines: list[str]) -> str | None:
    # 1. Exact known KBZPay transaction-type keywords anywhere (immune to tilted-row ordering)
    for ln in lines:
        s = ln.strip()
        if s.lower() in ("transfer", "cash in", "cash out", "top up", "payment", "gift"):
            return s
    # 2. Label-anchored fallback (rejecting mis-ordered amount/name/date/txn lines)
    raw = _extract_label_value(
        lines,
        re.compile(r"trans(?:action)?\s*type|လုပ်ငန်းအမျိုးအစား", re.IGNORECASE),
    )
    if raw:
        cleaned = re.split(r"[:|]", raw)[0].strip()
        if (
            cleaned
            and not _LAST4_IN_PARENS_RE.search(_normalize_parens(cleaned))
            and not _DATE_TIME_RE.search(cleaned)
            and not re.search(r"(?:Ks|MMK|Kyat)|0100\d{12}", cleaned, re.IGNORECASE)
        ):
            return cleaned
    return None


def _normalize_parens(text: str) -> str:
    return (text or "").replace("（", "(").replace("）", ")").strip()


def _extract_last4_from_raw(text: str) -> str | None:
    if not text:
        return None
    m = _LAST4_IN_PARENS_RE.search(text)
    if m:
        return m.group(1)
    m2 = re.search(r"[*×xX·•.]{2,10}(\d{4})\b", text)
    return m2.group(1) if m2 else None


def _looks_non_recipient(val: str) -> bool:
    v = (val or "").strip()
    if not v or len(v) < 2:
        return True
    if _DATE_TIME_RE.search(v) or _KPAY_TXN_STRICT_RE.search(re.sub(r"[^\d]", "", v)):
        return True
    if re.search(r"(?:^|\d)\s*(?:Ks|MMK|Kyat|ကျပ်)\b", v, re.IGNORECASE):
        return True
    if re.fullmatch(r"[-−–+\d,.\s]+", v):
        return True
    if v.lower() in ("transfer", "cash in", "cash out", "payment", "amount", "notes", "ok"):
        return True
    return False


def _extract_recipient(lines: list[str]) -> tuple[str | None, str | None, str | None]:
    """
    Language-independent & tilt-resistant recipient extractor:
    1. Universal masked-phone signature 'Name (******1232)' or 'Name (....1232)'
    2. Label-anchored ('Transfer To' / Burmese) skipping shifted amount/date rows
    3. Positional fallback after 'Transfer'
    Returns (recipient_raw, recipient_name, recipient_last4).
    """
    # Tier 1: Universal KBZPay masked phone pattern "Name (******1232)" / "Name (....1232)"
    for ln in lines:
        norm_ln = _normalize_parens(ln)
        m = _MASKED_PHONE_REC_RE.search(norm_ln)
        if m:
            cand_name = re.sub(r"\s{2,}", " ", m.group(1)).strip(" -|")
            last4 = m.group(2)
            cand_raw = f"{cand_name} (******{last4})"
            return cand_raw, cand_name, last4

    # Tier 2: Label-anchored (English + Burmese), rejecting mis-aligned amounts/dates
    raw = _extract_label_value(
        lines,
        re.compile(r"(?:transfer\s*to|paid\s*to|recipient|ငွေလွှဲမည်(?:\s*သို့)?|လက်ခံသူ)", re.IGNORECASE),
    )
    if raw:
        raw_clean = _normalize_parens(re.split(r"\b(?:Amount|Notes?)\b", raw, flags=re.IGNORECASE)[0])
        if raw_clean and not _looks_non_recipient(raw_clean):
            last4 = _extract_last4_from_raw(raw_clean)
            name_only = re.sub(r"\([^)]*\)", "", raw_clean).strip()
            name_only = re.sub(r"\s{2,}", " ", name_only).strip(" -|")
            return raw_clean, (name_only or raw_clean), last4

    # Tier 3: Positional fallback right after "Transfer" line and before detail amount
    for idx, ln in enumerate(lines):
        if ln.strip().lower() in ("transfer", "cash in", "cash out", "payment"):
            for probe in lines[idx + 1 : idx + 4]:
                p = _normalize_parens(probe)
                if not p or _looks_non_recipient(p):
                    continue
                if any(ui in p.lower() for ui in ("kbz", "e-receipt", "ereceipt", "thankyou", "thank you", "amount", "notes")):
                    continue
                if re.search(r"[A-Za-z]{2,}", p):
                    last4 = _extract_last4_from_raw(p)
                    name_only = re.sub(r"\([^)]*\)", "", p).strip(" -|")
                    return p, (name_only or p), last4
            break

    return None, None, None


def _parse_datetime_from_text(text: str) -> tuple[str | None, str | None]:
    """Parses DD/MM/YYYY[ ]HH:MM[:SS] (including OCR-dropped colon HHMM:SS) or YYYY-MM-DD HH:MM[:SS] in MMT."""
    if not text:
        return None, None
    for pat in (_DMY_TIME_RE, _DMY_COMPACT_TIME_RE):
        m_dmy = pat.search(text)
        if m_dmy:
            day, mon, yr, hh, mm, ss = (
                int(m_dmy.group(1)),
                int(m_dmy.group(2)),
                int(m_dmy.group(3)),
                int(m_dmy.group(4)),
                int(m_dmy.group(5)),
                int(m_dmy.group(6) or 0),
            )
            try:
                dt = datetime.datetime(yr, mon, day, hh, mm, ss, tzinfo=MMT_TZ)
                return dt.strftime("%d/%m/%Y %H:%M:%S"), dt.isoformat()
            except ValueError:
                pass

    m_ymd = _YMD_TIME_RE.search(text)
    if m_ymd:
        yr, mon, day, hh, mm, ss = (
            int(m_ymd.group(1)),
            int(m_ymd.group(2)),
            int(m_ymd.group(3)),
            int(m_ymd.group(4)),
            int(m_ymd.group(5)),
            int(m_ymd.group(6) or 0),
        )
        try:
            dt = datetime.datetime(yr, mon, day, hh, mm, ss, tzinfo=MMT_TZ)
            return dt.strftime("%d/%m/%Y %H:%M:%S"), dt.isoformat()
        except ValueError:
            pass
    return None, None


def _extract_txn_time(lines: list[str]) -> tuple[str | None, str | None]:
    raw_val = _extract_label_value(
        lines,
        re.compile(r"trans(?:action)?\s*time|date\s*&?\s*time|နေ့စွဲ|အချိန်", re.IGNORECASE),
    )
    if raw_val:
        disp, iso = _parse_datetime_from_text(raw_val)
        if disp and iso:
            return disp, iso
    for ln in lines:
        disp, iso = _parse_datetime_from_text(ln)
        if disp and iso:
            return disp, iso
    return None, None


def _normalize_name(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def _normalize_nospace(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def _levenshtein_le(a: str, b: str, max_d: int = 1) -> bool:
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > max_d:
        return False
    min_len = 10 if max_d >= 2 else 8
    if min(la, lb) < min_len or max(la, lb) > 64:
        return False
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            v = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr.append(v)
            if v < row_min:
                row_min = v
        if row_min > max_d:
            return False
        prev = curr
    return prev[-1] <= max_d


def _matches_candidate_name(
    norm_rec: str,
    rec_nospace: str,
    candidate: str,
    *,
    last4_matches: bool = False,
) -> tuple[bool, str | None]:
    """Returns (matched, canonical_name_if_confirmed). Prevents short single-token spoofing."""
    nc = _normalize_name(candidate)
    if not nc:
        return False, None
    max_d = 2 if last4_matches else 1
    nc_nospace = _normalize_nospace(candidate)
    # Full candidate name inside recipient string (never allow short norm_rec inside nc!)
    if nc in norm_rec:
        return True, (candidate.strip() if (rec_nospace == nc_nospace or last4_matches) else None)
    if nc_nospace and len(rec_nospace) >= 6 and (
        nc_nospace == rec_nospace or _levenshtein_le(rec_nospace, nc_nospace, max_d)
    ):
        return True, (candidate.strip() if (rec_nospace == nc_nospace or last4_matches) else None)

    nc_no_title = re.sub(r"^(?:mg|ma|u|daw|ko)\s+", "", nc).strip()
    nc_no_title_ns = _normalize_nospace(nc_no_title)
    if len(nc_no_title_ns) >= 6 and len(rec_nospace) >= 6:
        if nc_no_title in norm_rec or nc_no_title_ns in rec_nospace or _levenshtein_le(rec_nospace, nc_no_title_ns, max_d):
            return True, (candidate.strip() if (rec_nospace == nc_no_title_ns or last4_matches) else None)

    # Multi-token overlap (at least 2 distinct significant tokens, never single-token 'Mg'/'Aung')
    ignore_titles = {"mg", "ma", "u", "daw", "ko", "sayar"}
    cand_toks = {t for t in nc.split() if len(t) >= 2 and t not in ignore_titles}
    rec_toks = {t for t in norm_rec.split() if len(t) >= 2 and t not in ignore_titles}
    if len(cand_toks) >= 2 and len(cand_toks & rec_toks) >= 2:
        return True, (candidate.strip() if last4_matches else None)
    return False, None


def match_kpay_collector(
    recipient_raw: str | None,
    *,
    recipient_last4: str | None = None,
    my_names: list[str] | None = None,
    friend_names: list[str] | None = None,
    my_last4: str | None = "2010",
    friend_last4: str | None = "1232",
) -> tuple[str | None, bool, str | None]:
    """
    Matches recipient name + masked last-4 phone against ME / FRIEND configs.
    Returns (role_or_UNKNOWN_or_None, phone_mismatch, canonical_name_or_None).
    """
    if not recipient_raw:
        return None, False, None
    cleaned = re.sub(r"[\(（][^\)）]*[\)）]", "", recipient_raw)
    norm_rec = _normalize_name(cleaned)
    rec_nospace = _normalize_nospace(cleaned)
    if not norm_rec or not rec_nospace:
        return None, False, None

    rec_l4 = re.sub(r"[^\d]", "", recipient_last4 or "")[-4:] if recipient_last4 else (_extract_last4_from_raw(_normalize_parens(recipient_raw)) or "")
    exp_my_l4 = re.sub(r"[^\d]", "", my_last4 or "")[-4:]
    exp_fr_l4 = re.sub(r"[^\d]", "", friend_last4 or "")[-4:]
    my_l4_ok = bool(rec_l4 and exp_my_l4 and rec_l4 == exp_my_l4)
    fr_l4_ok = bool(rec_l4 and exp_fr_l4 and rec_l4 == exp_fr_l4)

    for candidate in (my_names or ["Mg Wai Yan Phyo"]):
        matched, canon = _matches_candidate_name(norm_rec, rec_nospace, candidate, last4_matches=my_l4_ok)
        if matched:
            mismatch = bool(rec_l4 and exp_my_l4 and rec_l4 != exp_my_l4)
            return "ME", mismatch, canon

    for candidate in (friend_names or ["Sitt Nyein Aung"]):
        matched, canon = _matches_candidate_name(norm_rec, rec_nospace, candidate, last4_matches=fr_l4_ok)
        if matched:
            mismatch = bool(rec_l4 and exp_fr_l4 and rec_l4 != exp_fr_l4)
            return "FRIEND", mismatch, canon

    return "UNKNOWN", False, None


def evaluate_receipt_time_drift(
    txn_time_iso: str | None,
    reference_dt: datetime.datetime | None = None,
) -> tuple[int | None, str, str | None, str | None]:
    """
    Compares authoritative receipt time (MMT) against reference_dt.
    Returns (drift_seconds, human_label, warning_code_or_None, note_or_None).
    """
    if not txn_time_iso:
        return None, "Unknown", None, None
    try:
        rec_dt = datetime.datetime.fromisoformat(txn_time_iso)
        if rec_dt.tzinfo is None:
            rec_dt = rec_dt.replace(tzinfo=MMT_TZ)
        else:
            rec_dt = rec_dt.astimezone(MMT_TZ)
    except Exception:
        return None, "Unknown", None, None

    if reference_dt is None:
        ref = datetime.datetime.now(MMT_TZ)
    elif reference_dt.tzinfo is None:
        ref = reference_dt.replace(tzinfo=MMT_TZ)
    else:
        ref = reference_dt.astimezone(MMT_TZ)

    drift_sec = int(round((ref - rec_dt).total_seconds()))
    abs_sec = abs(drift_sec)
    if abs_sec < 60:
        span = f"{abs_sec}s"
    elif abs_sec < 3600:
        span = f"{abs_sec // 60}m"
    elif abs_sec < 86400:
        hrs = abs_sec // 3600
        mins = (abs_sec % 3600) // 60
        span = f"{hrs}h {mins}m" if mins else f"{hrs}h"
    else:
        days = abs_sec // 86400
        hrs = (abs_sec % 86400) // 3600
        span = f"{days}d {hrs}h" if hrs else f"{days}d"

    if drift_sec < -300:
        return (
            drift_sec,
            f"+{span} IN FUTURE",
            "TIME_DRIFT_FUTURE",
            f"Receipt time is {span} in the future (check phone timezone or edited receipt).",
        )
    if drift_sec <= 7200:
        return drift_sec, (f"{span} ago" if drift_sec >= 0 else "Just now"), None, None
    if drift_sec <= 21600:
        return (
            drift_sec,
            f"{span} ago",
            None,
            f"Receipt sent {span} earlier (KPay shop transfer or earlier order?).",
        )
    return (
        drift_sec,
        f"{span} ago",
        "TIME_DRIFT_OLD",
        f"Receipt is {span} old (check for reuse, KPay shop delay, or old screenshot).",
    )


def _format_tz_offset(diff_sec: float) -> str | None:
    """
    If diff_sec = (phone_ocr - server_qr) is within +-120s of a standard 30-min timezone multiple
    (and within +-14h), returns a compact offset string like '+2h30m' or '-6h30m'; else None.
    """
    abs_d = abs(diff_sec)
    if abs_d <= 120 or abs_d > 14 * 3600 + 120:
        return None
    nearest_slot = round(diff_sec / 1800.0) * 1800
    if abs(diff_sec - nearest_slot) > 120 or nearest_slot == 0:
        return None
    sign = "+" if nearest_slot > 0 else "-"
    mins_total = abs(int(nearest_slot)) // 60
    hrs, mins = divmod(mins_total, 60)
    return f"{sign}{hrs}h{mins:02d}m" if mins else f"{sign}{hrs}h"


def _decode_qr_multipass(img_rgb: np.ndarray) -> tuple[str, str]:
    """
    5-pass offline QR decoder tuned for low-RAM VPS:
    1. Full original-resolution RGB (~8ms fast path)
    2. Full-frame CLAHE + unsharp mask (phone glare / low contrast)
    3. Bottom half 2x & 3x Lanczos4 upscale + unsharp (always upscales narrow 575x1024 saved slips)
    4. Bottom half 3x Lanczos4 with Otsu + Adaptive Gaussian thresholding
    5. OpenCV QRCodeDetector fallback
    """
    if img_rgb is None or img_rgb.size == 0:
        return "", "none"

    def _try_zxing(frame) -> str:
        res = zxingcpp.read_barcodes(
            frame,
            formats=zxingcpp.BarcodeFormat.QRCode,
            try_rotate=True,
            try_downscale=True,
        )
        for item in res or ():
            txt = (getattr(item, "text", "") or "").strip()
            if txt:
                return txt
        return ""

    if zxingcpp is not None:
        # Pass 1: Full original frame
        try:
            txt = _try_zxing(img_rgb)
            if txt:
                return txt, "zxingcpp"
        except Exception:
            pass

        cv2_mod = _get_cv2()
        if cv2_mod is not None:
            # Pass 2: Full-frame CLAHE + gentle unsharp
            try:
                gray = cv2_mod.cvtColor(img_rgb, cv2_mod.COLOR_RGB2GRAY)
                enhanced = cv2_mod.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(gray)
                sharp = cv2_mod.addWeighted(enhanced, 1.35, cv2_mod.GaussianBlur(enhanced, (0, 0), 1.0), -0.35, 0)
                txt = _try_zxing(sharp)
                del gray, enhanced, sharp
                if txt:
                    return txt, "zxingcpp_clahe"
            except Exception:
                pass

            # Pass 3 & 4: Bottom half crop with bounded 2x & 3x Lanczos4 upscaling + binarization
            try:
                h, w = img_rgb.shape[:2]
                if h >= 120 and w >= 120:
                    bottom_gray = cv2_mod.cvtColor(img_rgb[int(h * 0.48) :, :], cv2_mod.COLOR_RGB2GRAY)
                    bh, bw = bottom_gray.shape[:2]
                    for scale in (2, 3):
                        if max(bw * scale, bh * scale) > 3000:
                            eff_scale = min(3000.0 / max(bw, bh), float(scale))
                            if eff_scale <= 1.05:
                                continue
                        else:
                            eff_scale = float(scale)
                        up = cv2_mod.resize(bottom_gray, None, fx=eff_scale, fy=eff_scale, interpolation=cv2_mod.INTER_LANCZOS4)
                        txt = _try_zxing(up)
                        if txt:
                            del up, bottom_gray
                            return txt, "zxingcpp_crop_up"
                        up_sharp = cv2_mod.addWeighted(up, 1.75, cv2_mod.GaussianBlur(up, (0, 0), 1.4), -0.75, 0)
                        txt = _try_zxing(up_sharp)
                        if txt:
                            del up, up_sharp, bottom_gray
                            return txt, "zxingcpp_crop_up"
                        if scale == 3:
                            _, otsu = cv2_mod.threshold(up_sharp, 0, 255, cv2_mod.THRESH_BINARY + cv2_mod.THRESH_OTSU)
                            txt = _try_zxing(otsu)
                            if txt:
                                del otsu, up, up_sharp, bottom_gray
                                return txt, "zxingcpp_thresh"
                            adap = cv2_mod.adaptiveThreshold(
                                up_sharp, 255, cv2_mod.ADAPTIVE_THRESH_GAUSSIAN_C, cv2_mod.THRESH_BINARY, 31, 6
                            )
                            txt = _try_zxing(adap)
                            del otsu, adap
                            if txt:
                                del up, up_sharp, bottom_gray
                                return txt, "zxingcpp_thresh"
                        del up, up_sharp
                    del bottom_gray
            except Exception:
                pass

    # Pass 5: OpenCV QRCodeDetector fallback
    cv2_mod = _get_cv2()
    if cv2_mod is not None:
        detector = cv2_mod.QRCodeDetector()
        candidates = [img_rgb]
        h = img_rgb.shape[0]
        if h >= 100:
            bottom = img_rgb[int(h * 0.48) :, :]
            candidates.append(bottom)
            try:
                gray = cv2_mod.cvtColor(bottom, cv2_mod.COLOR_RGB2GRAY)
                up = cv2_mod.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2_mod.INTER_CUBIC)
                _, otsu = cv2_mod.threshold(up, 0, 255, cv2_mod.THRESH_BINARY + cv2_mod.THRESH_OTSU)
                candidates.append(otsu)
            except Exception:
                pass
        for frame in candidates:
            try:
                decoded, _, _ = detector.detectAndDecode(frame)
                if decoded and decoded.strip():
                    return decoded.strip(), "opencv"
            except Exception:
                continue

    return "", "none"


def _parse_kpay_qr_payload(qr_data: str) -> dict:
    """
    Extracts structured KBZPay slip QR payload fields and validates KPRSC structural integrity:
    'KPRSC.<base64_json>.<64byte_sig>' -> tid, ts (server UTC -> MMT), exp, v, typ.
    """
    raw = (qr_data or "").strip()
    parsed = {
        "qr_txn_id": None,
        "qr_amount_mmk": None,
        "qr_time_str": None,
        "qr_time_iso": None,
        "qr_exp_iso": None,
        "qr_is_kpay_token": False,
        "qr_token_valid": True,
        "qr_meta": None,
    }
    if not raw:
        return parsed

    if raw.startswith("KPRSC."):
        parsed["qr_is_kpay_token"] = True
        parsed["qr_token_valid"] = False
        parts = raw.split(".")
        if len(parts) == 3:
            b64_part = parts[1].strip()
            sig_part = parts[2].strip()
            b64_part += "=" * (-len(b64_part) % 4)
            try:
                decoded_bytes = base64.urlsafe_b64decode(b64_part.encode("ascii"))
                obj = json.loads(decoded_bytes.decode("utf-8"))
                if isinstance(obj, dict):
                    parsed["qr_meta"] = obj
                    tid = re.sub(r"[^\d]", "", str(obj.get("tid") or ""))
                    if tid:
                        parsed["qr_txn_id"] = tid
                    ts_raw = str(obj.get("ts") or "").strip()
                    ts_sec: float | None = None
                    if ts_raw.isdigit():
                        ts_val = int(ts_raw)
                        ts_sec = ts_val / 1000.0 if ts_val > 10_000_000_000 else float(ts_val)
                        dt = datetime.datetime.fromtimestamp(ts_sec, tz=MMT_TZ)
                        parsed["qr_time_str"] = dt.strftime("%d/%m/%Y %H:%M:%S")
                        parsed["qr_time_iso"] = dt.isoformat()
                    exp_raw = str(obj.get("exp") or "").strip()
                    exp_sec: float | None = None
                    if exp_raw.isdigit():
                        exp_val = int(exp_raw)
                        exp_sec = exp_val / 1000.0 if exp_val > 10_000_000_000 else float(exp_val)
                        exp_dt = datetime.datetime.fromtimestamp(exp_sec, tz=MMT_TZ)
                        parsed["qr_exp_iso"] = exp_dt.isoformat()
                    amt_raw = obj.get("amt") or obj.get("amount") or obj.get("mmk")
                    if amt_raw is not None:
                        cand = _clean_int_amount(str(amt_raw).split(".", 1)[0])
                        if cand is not None:
                            parsed["qr_amount_mmk"] = cand

                    # Validate KPRSC structure: v=="1.0", typ=="D", ~30d expiry delta, 64-byte signature
                    sig_ok = False
                    if sig_part:
                        try:
                            sig_padded = sig_part + "=" * (-len(sig_part) % 4)
                            sig_bytes = base64.b64decode(sig_padded.encode("ascii"))
                            sig_ok = len(sig_bytes) == 64
                        except Exception:
                            try:
                                sig_padded = sig_part + "=" * (-len(sig_part) % 4)
                                sig_bytes = base64.urlsafe_b64decode(sig_padded.encode("ascii"))
                                sig_ok = len(sig_bytes) == 64
                            except Exception:
                                sig_ok = False
                    exp_delta_ok = (
                        ts_sec is not None
                        and exp_sec is not None
                        and (27 * 86400) <= (exp_sec - ts_sec) <= (33 * 86400)
                    )
                    if (
                        str(obj.get("v") or "") == "1.0"
                        and str(obj.get("typ") or "") == "D"
                        and bool(tid)
                        and exp_delta_ok
                        and sig_ok
                    ):
                        parsed["qr_token_valid"] = True
                    return parsed
            except Exception:
                return parsed
        return parsed

    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            parsed["qr_meta"] = obj
            for k, v in obj.items():
                kl = str(k).lower()
                sval = str(v or "").strip()
                if any(tok in kl for tok in ("txn", "trans", "ref", "order", "id", "tid")) and not parsed["qr_txn_id"]:
                    digits = re.sub(r"[^\d]", "", sval)
                    if 15 <= len(digits) <= 22:
                        parsed["qr_txn_id"] = digits
                if any(tok in kl for tok in ("amount", "amt", "mmk", "total")) and parsed["qr_amount_mmk"] is None:
                    cand = _clean_int_amount(sval.split(".", 1)[0])
                    if cand is not None:
                        parsed["qr_amount_mmk"] = cand
    except Exception:
        pass

    if not parsed["qr_txn_id"]:
        m_txn = re.findall(r"(?<!\d)(\d{15,22})(?!\d)", raw.replace(" ", ""))
        if m_txn:
            parsed["qr_txn_id"] = m_txn[0]

    if parsed["qr_amount_mmk"] is None:
        m_amt = re.search(
            r"(?:amount|amt|total|mmk)\s*[:=]\s*\"?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{3,7})(?:\.\d{1,2})?",
            raw,
            re.IGNORECASE,
        )
        if m_amt:
            parsed["qr_amount_mmk"] = _clean_int_amount(m_amt.group(1))

    return parsed


def detect_image_editor_software(raw_bytes: bytes | None) -> str | None:
    """Checks EXIF Software/Creator tags and PNG metadata chunks for known photo editors."""
    if not raw_bytes:
        return None
    try:
        with Image.open(io.BytesIO(raw_bytes)) as im:
            candidates: list[str] = []
            try:
                exif = im.getexif()
                if exif:
                    for tag_id in (305, 11, 271):  # Software, ProcessingSoftware, Make
                        val = exif.get(tag_id)
                        if val:
                            candidates.append(str(val))
            except Exception:
                pass
            for k, v in (im.info or {}).items():
                if isinstance(v, (str, bytes)) and str(k).lower() in (
                    "software", "creator", "creatortool", "comment", "description", "author", "xml:com.adobe.xmp"
                ):
                    candidates.append(v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else v)
            joined = " | ".join(candidates)
            low = joined.lower()
            for marker in _EDITOR_SIGNATURES:
                if marker.lower() in low:
                    for seg in candidates:
                        if marker.lower() in seg.lower():
                            return seg.strip()[:80]
                    return marker
    except Exception:
        pass
    return None


def _run_ocr_fast(img_rgb: np.ndarray) -> list[str]:
    """
    Runs RapidOCR on a downscaled (~960px max side) copy for speed (~2-3x faster),
    retrying once up to 1400px max side only if results look sparse on a high-res photo.
    """
    engine = _get_ocr_engine()
    if engine is None or img_rgb is None or img_rgb.size == 0:
        return []

    def _run_on_cap(max_dim: int) -> list[str]:
        h, w = img_rgb.shape[:2]
        top_dim = max(h, w)
        frame = img_rgb
        cv2_mod = _get_cv2()
        if top_dim > max_dim and cv2_mod is not None:
            scale = max_dim / float(top_dim)
            new_w = max(1, int(round(w * scale)))
            new_h = max(1, int(round(h * scale)))
            frame = cv2_mod.resize(img_rgb, (new_w, new_h), interpolation=cv2_mod.INTER_AREA)
        result, _ = engine(frame)
        if not result:
            return []
        return [str(item[1]).strip() for item in result if len(item) > 1 and str(item[1]).strip()]

    lines = _run_on_cap(960)
    h, w = img_rgb.shape[:2]
    if max(h, w) > 1050 and (len(lines) < 4 or (_extract_mmk_amount(lines) is None and _extract_txn_id(lines, "")[0] is None)):
        hi_lines = _run_on_cap(1400)
        if len(hi_lines) > len(lines):
            lines = hi_lines
    return lines


def _compute_receipt_score(
    full_text: str,
    ocr_txn_id: str | None,
    ocr_amount_mmk: int | None,
    txn_type: str | None,
    recipient_raw: str | None,
    txn_time_str: str | None,
    qr_info: dict,
) -> int:
    low = (full_text or "").lower()
    score = 0
    if any(k in low for k in ("kbz", "e-receipt", "ereceipt", "kbzpay", "transaction no", "thankyouforusingkbzpay")):
        score += 2
    if re.search(r"trans(?:action)?\s*no|txn", low):
        score += 2
    if txn_time_str or re.search(r"trans(?:action)?\s*time", low):
        score += 1
    if txn_type or re.search(r"trans(?:action)?\s*type", low):
        score += 1
    if recipient_raw or re.search(r"transfer\s*to|transferto", low):
        score += 1
    if ocr_amount_mmk is not None or re.search(r"\bks\b|\bmmk\b", low):
        score += 1
    if _is_valid_0100_txn(ocr_txn_id):
        score += 2
    if qr_info.get("qr_is_kpay_token") or qr_info.get("qr_txn_id"):
        score += 2
    return score


def verify_kpay_receipt_cross_check(
    image_bytes: bytes,
    *,
    my_names: list[str] | None = None,
    friend_names: list[str] | None = None,
    my_last4: str | None = "2010",
    friend_last4: str | None = "1232",
    expected_amount_mmk: int | None = None,
    reference_dt: datetime.datetime | None = None,
    raw_metadata_bytes: bytes | None = None,
) -> dict:
    """
    Runs SHA-256 hashing + 5-pass offline QR decode + optimized RapidOCR,
    cross-checks QR vs OCR (timezone-aware), verifies 0100DDDD embedded date,
    dual-amount consistency, name + last-4 phone matching, KPRSC structure,
    and EXIF editor metadata without blocking valid slips.
    """
    sha256_hex = hashlib.sha256(image_bytes).hexdigest() if image_bytes else ""
    base_res = {
        "ok": False,
        "image_sha256": sha256_hex,
        "qr_raw": "",
        "qr_cache_key": "",
        "qr_engine": "none",
        "qr_txn_id": None,
        "qr_amount_mmk": None,
        "qr_time_str": None,
        "qr_time_iso": None,
        "qr_is_kpay_token": False,
        "qr_token_valid": True,
        "ocr_txn_id": None,
        "ocr_amount_mmk": None,
        "all_detected_amounts": [],
        "resolved_txn_id": None,
        "resolved_amount_mmk": None,
        "txn_id_valid_format": False,
        "txn_embedded_date": None,
        "txn_type": None,
        "recipient_raw": None,
        "recipient_name": None,
        "recipient_last4": None,
        "recipient_phone_mismatch": False,
        "detected_collector": None,
        "txn_time_str": None,
        "txn_time_iso": None,
        "tz_offset_label": None,
        "drift_seconds": None,
        "drift_label": "Unknown",
        "drift_note": None,
        "editor_software": None,
        "receipt_score": 0,
        "is_valid_receipt": False,
        "verify_status": "UNREADABLE",
        "warnings": [],
        "soft_warnings": [],
        "raw_text": "",
        "error": None,
    }
    if not image_bytes:
        base_res["warnings"] = ["RECEIPT_UNREADABLE", "NOT_A_KPAY_RECEIPT"]
        base_res["soft_warnings"] = ["Image is empty or unreadable (not a valid KPay receipt)."]
        return base_res

    try:
        editor_sw = detect_image_editor_software(raw_metadata_bytes or image_bytes)

        with Image.open(io.BytesIO(image_bytes)) as pil_opened:
            img_rgb = np.array(ImageOps.exif_transpose(pil_opened).convert("RGB"))

        qr_raw, qr_engine = _decode_qr_multipass(img_rgb)
        qr_cache_key = cache_qr_payload(qr_raw)
        qr_info = _parse_kpay_qr_payload(qr_raw)
        qr_txn_id = qr_info["qr_txn_id"]
        qr_amount_mmk = qr_info["qr_amount_mmk"]
        qr_time_iso = qr_info["qr_time_iso"]

        lines = _run_ocr_fast(img_rgb)
        del img_rgb
        full_text = "\n".join(lines)

        ocr_txn_id, invalid_txn_cand = _extract_txn_id(lines, "")
        ocr_amount_mmk, all_amounts = _extract_all_mmk_amounts(lines)
        txn_type = _extract_txn_type(lines)
        recipient_raw, recipient_name, recipient_last4 = _extract_recipient(lines)
        ocr_time_str, ocr_time_iso = _extract_txn_time(lines)

        # Prefer authoritative KBZPay server UTC epoch (from QR) over buyer phone clock
        effective_time_str = qr_info["qr_time_str"] or ocr_time_str
        effective_time_iso = qr_time_iso or ocr_time_iso

        receipt_score = _compute_receipt_score(
            full_text, ocr_txn_id, ocr_amount_mmk, txn_type, recipient_raw, effective_time_str, qr_info
        )
        is_valid_receipt = receipt_score >= 4

        warnings: list[str] = []
        soft_warnings: list[str] = []

        if not is_valid_receipt:
            warnings.append("NOT_A_KPAY_RECEIPT")
            soft_warnings.append("Image does not look like a clear KBZPay E-Receipt (missing KPay markers).")

        txn_conflict = bool(qr_txn_id and ocr_txn_id and qr_txn_id != ocr_txn_id)
        amt_conflict = bool(qr_amount_mmk and ocr_amount_mmk and qr_amount_mmk != ocr_amount_mmk)
        time_conflict = False
        tz_offset_label: str | None = None
        if qr_time_iso and ocr_time_iso:
            try:
                t_qr = datetime.datetime.fromisoformat(qr_time_iso)
                t_ocr = datetime.datetime.fromisoformat(ocr_time_iso)
                diff_sec = (t_ocr - t_qr).total_seconds()
                if abs(diff_sec) > 120:
                    tz_lbl = _format_tz_offset(diff_sec)
                    if tz_lbl:
                        tz_offset_label = tz_lbl
                    else:
                        time_conflict = True
            except Exception:
                pass

        if qr_info["qr_is_kpay_token"] and not qr_info["qr_token_valid"]:
            warnings.append("QR_TOKEN_MALFORMED")
            soft_warnings.append("KBZPay QR payload structure/signature looks altered or incomplete.")
        if txn_conflict:
            warnings.append("QR_OCR_TXN_MISMATCH")
            soft_warnings.append(f"QR Txn ({qr_txn_id}) does not match screenshot OCR Txn ({ocr_txn_id}).")
        if amt_conflict:
            warnings.append("QR_OCR_AMOUNT_MISMATCH")
            soft_warnings.append(f"QR amount ({qr_amount_mmk:,} Ks) differs from OCR amount ({ocr_amount_mmk:,} Ks).")
        if time_conflict:
            warnings.append("QR_OCR_TIME_MISMATCH")
            soft_warnings.append("QR server timestamp differs unusually from printed Transaction Time.")

        if len(all_amounts) >= 2:
            warnings.append("AMOUNT_DUAL_MISMATCH")
            amt_list_str = ", ".join(f"{a:,} Ks" for a in all_amounts[:3])
            soft_warnings.append(f"Multiple differing amounts detected on slip ({amt_list_str}) — possible edit.")

        resolved_txn = ocr_txn_id if txn_conflict else (qr_txn_id or ocr_txn_id)
        resolved_amt = qr_amount_mmk or ocr_amount_mmk
        txn_valid_fmt = _is_valid_0100_txn(resolved_txn)
        embedded_date = _decode_kpay_txn_date(resolved_txn)
        embedded_date_str = embedded_date.isoformat() if embedded_date else None

        if resolved_txn and not txn_valid_fmt:
            warnings.append("INVALID_TXN_FORMAT")
            soft_warnings.append(
                f"Txn ID '{resolved_txn}' is not a standard 20-digit 0100... KBZPay Transaction No."
            )
        elif not resolved_txn and invalid_txn_cand:
            warnings.append("INVALID_TXN_FORMAT")
            soft_warnings.append(f"Transaction No. looks malformed ({invalid_txn_cand}).")
        elif is_valid_receipt and not resolved_txn:
            warnings.append("TXN_NOT_DETECTED")
            soft_warnings.append("Transaction No. could not be read clearly.")

        # 0100DDDD embedded date code consistency check
        if embedded_date is not None:
            compare_date: datetime.date | None = None
            compare_tol = 1
            if effective_time_iso:
                try:
                    compare_date = datetime.datetime.fromisoformat(effective_time_iso).astimezone(MMT_TZ).date()
                except Exception:
                    compare_date = None
            elif reference_dt is not None:
                compare_date = (
                    reference_dt.replace(tzinfo=MMT_TZ) if reference_dt.tzinfo is None else reference_dt.astimezone(MMT_TZ)
                ).date()
                compare_tol = 2
            if compare_date is not None and abs((embedded_date - compare_date).days) > compare_tol:
                warnings.append("TXN_DATE_CODE_MISMATCH")
                soft_warnings.append(
                    f"Txn ID date code ({embedded_date.strftime('%d/%m/%Y')}) conflicts with receipt date ({compare_date.strftime('%d/%m/%Y')})."
                )

        if expected_amount_mmk is not None and resolved_amt is not None and int(resolved_amt) != int(expected_amount_mmk):
            warnings.append("ORDER_AMOUNT_MISMATCH")
            soft_warnings.append(
                f"Slip amount ({int(resolved_amt):,} Ks) does not match order price ({int(expected_amount_mmk):,} Ks)."
            )

        if txn_type is not None:
            if txn_type.strip().lower() != "transfer":
                warnings.append("UNEXPECTED_TXN_TYPE")
                soft_warnings.append(f"Transaction Type is '{txn_type}' instead of 'Transfer'.")
        elif is_valid_receipt:
            warnings.append("TXN_TYPE_NOT_DETECTED")
            soft_warnings.append("Transaction Type ('Transfer') was not clearly visible.")

        detected_collector, phone_mismatch, canonical_name = match_kpay_collector(
            recipient_raw,
            recipient_last4=recipient_last4,
            my_names=my_names,
            friend_names=friend_names,
            my_last4=my_last4,
            friend_last4=friend_last4,
        )
        if canonical_name:
            recipient_name = canonical_name
            recipient_raw = f"{canonical_name} (******{recipient_last4})" if recipient_last4 else canonical_name

        if phone_mismatch:
            warnings.append("RECIPIENT_PHONE_MISMATCH")
            exp_l4 = (my_last4 if detected_collector == "ME" else friend_last4) or "?"
            soft_warnings.append(
                f"Name matched {canonical_name or recipient_name}, but masked phone ******{recipient_last4} != ******{exp_l4}."
            )
        elif detected_collector == "UNKNOWN":
            warnings.append("UNKNOWN_RECIPIENT")
            soft_warnings.append(
                f"Recipient '{recipient_name or recipient_raw}' does not match configured Mg Wai Yan Phyo / Sitt Nyein Aung accounts."
            )

        if editor_sw:
            warnings.append("EDITOR_METADATA_DETECTED")
            soft_warnings.append(f"Image metadata contains photo editor signature ({editor_sw}).")

        drift_sec, drift_label, drift_code, drift_note = evaluate_receipt_time_drift(
            effective_time_iso, reference_dt=reference_dt
        )
        if drift_code:
            warnings.append(drift_code)
            if drift_note:
                soft_warnings.append(drift_note)

        if txn_conflict or amt_conflict or time_conflict:
            verify_status = "CONFLICT"
        elif qr_raw and qr_txn_id and ocr_txn_id and qr_txn_id == ocr_txn_id:
            verify_status = "VERIFIED_BOTH"
        elif qr_txn_id and not ocr_txn_id:
            verify_status = "QR_ONLY"
            if resolved_amt is None:
                warnings.append("AMOUNT_NOT_DETECTED")
                soft_warnings.append("Payment amount could not be detected.")
        elif ocr_txn_id or ocr_amount_mmk:
            verify_status = "OCR_ONLY"
            if not qr_raw:
                warnings.append("QR_MISSING_OR_UNREADABLE")
            if ocr_amount_mmk is None:
                warnings.append("AMOUNT_NOT_DETECTED")
                soft_warnings.append("Payment amount could not be detected.")
        else:
            verify_status = "UNREADABLE"
            warnings.append("RECEIPT_UNREADABLE")
            if "NOT_A_KPAY_RECEIPT" not in warnings:
                soft_warnings.append("Could not read receipt amount or Txn ID.")

        return {
            "ok": bool(resolved_txn or resolved_amt),
            "image_sha256": sha256_hex,
            "qr_raw": qr_raw,
            "qr_cache_key": qr_cache_key,
            "qr_engine": qr_engine,
            "qr_txn_id": qr_txn_id,
            "qr_amount_mmk": qr_amount_mmk,
            "qr_time_str": qr_info["qr_time_str"],
            "qr_time_iso": qr_time_iso,
            "qr_is_kpay_token": qr_info["qr_is_kpay_token"],
            "qr_token_valid": qr_info["qr_token_valid"],
            "ocr_txn_id": ocr_txn_id,
            "ocr_amount_mmk": ocr_amount_mmk,
            "all_detected_amounts": all_amounts,
            "resolved_txn_id": resolved_txn,
            "resolved_amount_mmk": resolved_amt,
            "txn_id_valid_format": txn_valid_fmt,
            "txn_embedded_date": embedded_date_str,
            "txn_type": txn_type,
            "recipient_raw": recipient_raw,
            "recipient_name": recipient_name,
            "recipient_last4": recipient_last4,
            "recipient_phone_mismatch": phone_mismatch,
            "detected_collector": detected_collector,
            "txn_time_str": effective_time_str,
            "txn_time_iso": effective_time_iso,
            "tz_offset_label": tz_offset_label,
            "drift_seconds": drift_sec,
            "drift_label": drift_label,
            "drift_note": drift_note,
            "editor_software": editor_sw,
            "receipt_score": receipt_score,
            "is_valid_receipt": is_valid_receipt,
            "verify_status": verify_status,
            "warnings": warnings,
            "soft_warnings": soft_warnings,
            "raw_text": f"{full_text}\n{qr_raw}".strip(),
            "error": None,
        }
    except Exception as e:
        print(f"[KPAY VERIFY ERROR] {e}")
        base_res["error"] = str(e)
        base_res["warnings"] = ["RECEIPT_UNREADABLE", "NOT_A_KPAY_RECEIPT"]
        base_res["soft_warnings"] = [f"OCR exception: {e}"]
        return base_res


async def verify_kpay_receipt_cross_check_async(
    image_bytes: bytes,
    *,
    my_names: list[str] | None = None,
    friend_names: list[str] | None = None,
    my_last4: str | None = None,
    friend_last4: str | None = None,
    expected_amount_mmk: int | None = None,
    reference_dt: datetime.datetime | None = None,
    raw_metadata_bytes: bytes | None = None,
) -> dict:
    """Runs QR+OCR receipt verification off the asyncio event loop."""
    if my_names is None or friend_names is None:
        try:
            from config_db import get_kpay_collector_match_names
            cfg_my, cfg_friend = await get_kpay_collector_match_names()
            if my_names is None:
                my_names = cfg_my
            if friend_names is None:
                friend_names = cfg_friend
        except Exception:
            pass
    if my_last4 is None or friend_last4 is None:
        try:
            from config_db import get_kpay_collector_last4
            cfg_m4, cfg_f4 = await get_kpay_collector_last4()
            if my_last4 is None:
                my_last4 = cfg_m4
            if friend_last4 is None:
                friend_last4 = cfg_f4
        except Exception:
            my_last4 = my_last4 or "2010"
            friend_last4 = friend_last4 or "1232"
    async with OCR_SEMAPHORE:
        return await asyncio.to_thread(
            verify_kpay_receipt_cross_check,
            image_bytes,
            my_names=my_names,
            friend_names=friend_names,
            my_last4=my_last4,
            friend_last4=friend_last4,
            expected_amount_mmk=expected_amount_mmk,
            reference_dt=reference_dt,
            raw_metadata_bytes=raw_metadata_bytes,
        )


def scan_kpay_receipt_bytes(
    image_bytes: bytes,
    *,
    my_names: list[str] | None = None,
    friend_names: list[str] | None = None,
    my_last4: str | None = "2010",
    friend_last4: str | None = "1232",
    expected_amount_mmk: int | None = None,
    reference_dt: datetime.datetime | None = None,
    raw_metadata_bytes: bytes | None = None,
) -> dict:
    """Unified KPay OCR + QR scanner returning rich telemetry plus legacy amount_mmk/txn_id keys."""
    res = verify_kpay_receipt_cross_check(
        image_bytes,
        my_names=my_names,
        friend_names=friend_names,
        my_last4=my_last4,
        friend_last4=friend_last4,
        expected_amount_mmk=expected_amount_mmk,
        reference_dt=reference_dt,
        raw_metadata_bytes=raw_metadata_bytes,
    )
    res["amount_mmk"] = res["resolved_amount_mmk"]
    res["txn_id"] = res["resolved_txn_id"]
    return res


async def scan_kpay_receipt_bytes_async(
    image_bytes: bytes,
    *,
    my_names: list[str] | None = None,
    friend_names: list[str] | None = None,
    my_last4: str | None = None,
    friend_last4: str | None = None,
    expected_amount_mmk: int | None = None,
    reference_dt: datetime.datetime | None = None,
    raw_metadata_bytes: bytes | None = None,
) -> dict:
    """Non-blocking async wrapper returning rich OCR+QR fields off the event loop."""
    res = await verify_kpay_receipt_cross_check_async(
        image_bytes,
        my_names=my_names,
        friend_names=friend_names,
        my_last4=my_last4,
        friend_last4=friend_last4,
        expected_amount_mmk=expected_amount_mmk,
        reference_dt=reference_dt,
        raw_metadata_bytes=raw_metadata_bytes,
    )
    res["amount_mmk"] = res["resolved_amount_mmk"]
    res["txn_id"] = res["resolved_txn_id"]
    return res


def format_kpay_warnings_html(scan_res: dict) -> str:
    """Formats soft KPay receipt warnings (never hard-blocking) into a clean HTML block."""
    if not scan_res:
        return ""
    msgs = list(scan_res.get("soft_warnings") or [])
    drift_note = scan_res.get("drift_note")
    if drift_note and drift_note not in msgs and "TIME_DRIFT_OLD" not in (scan_res.get("warnings") or []):
        msgs.append(drift_note)
    if not msgs:
        return ""
    lines = "\n".join(f"⚠️ <i>{html.escape(str(m))}</i>" for m in msgs[:5])
    return f"\n{lines}"


def format_kpay_scan_summary_html(
    scan_res: dict,
    *,
    dup_status: str | None = None,
    est_line: str = "",
    compact: bool = False,
    include_warnings: bool = True,
) -> str:
    """Renders a clean HTML telemetry block for /scan, DM forward logs, and order verification."""
    amt = scan_res.get("resolved_amount_mmk") or scan_res.get("amount_mmk") or 0
    txn_val = scan_res.get("resolved_txn_id") or scan_res.get("txn_id")
    txn_fmt_ok = bool(scan_res.get("txn_id_valid_format"))
    v_status = scan_res.get("verify_status") or "UNREADABLE"
    txn_type = scan_res.get("txn_type") or "Not detected"
    rec_raw = scan_res.get("recipient_raw") or scan_res.get("recipient_name") or "Not detected"
    det_col = scan_res.get("detected_collector")
    phone_mismatch = bool(scan_res.get("recipient_phone_mismatch"))
    t_str = scan_res.get("txn_time_str") or "Not detected"
    drift_lbl = scan_res.get("drift_label") or ""
    tz_lbl = scan_res.get("tz_offset_label") or ""
    qr_ok = bool(scan_res.get("qr_raw"))
    qr_badge = (
        "✅ QR+OCR Match"
        if v_status == "VERIFIED_BOTH"
        else ("⚠️ QR/OCR Conflict" if v_status == "CONFLICT" else ("✅ QR Decoded" if qr_ok else "⚠️ No QR"))
    )

    col_tag = ""
    if phone_mismatch:
        col_tag = " [⚠️ Last-4 Mismatch]"
    elif det_col == "ME":
        col_tag = " [Auto: ME]"
    elif det_col == "FRIEND":
        col_tag = " [Auto: FRIEND]"
    elif det_col == "UNKNOWN":
        col_tag = " [⚠️ Unknown Receiver]"

    fmt_tag = "" if (not txn_val or txn_fmt_ok) else " [⚠️ Format != 0100×20d]"
    dup_part = f" ({dup_status})" if dup_status else ""
    time_part = f"{t_str} ({drift_lbl})" if (t_str != "Not detected" and drift_lbl and drift_lbl != "Unknown") else t_str
    if tz_lbl:
        time_part += f" | 🌐 Phone TZ {tz_lbl}"
    valid_badge = "✅ Receipt" if scan_res.get("is_valid_receipt") else "⚠️ Low Receipt Confidence"

    if compact:
        parts = [
            f"🧾 <b>KPay Check:</b> {valid_badge} | {qr_badge}",
            f"• To: <code>{html.escape(str(rec_raw))}</code>{html.escape(col_tag)}",
            f"• Type: <code>{html.escape(str(txn_type))}</code> | Time: <code>{html.escape(time_part)}</code>",
        ]
        if txn_val and not txn_fmt_ok:
            parts.append(f"• Txn Format: ⚠️ <code>{html.escape(str(txn_val))}</code> (expected 20-digit 0100...)")
        warn_blk = format_kpay_warnings_html(scan_res) if include_warnings else ""
        return "\n".join(parts) + warn_blk

    est_seg = f"{est_line}\n" if est_line else ""
    out = (
        f"• Check: <b>{valid_badge}</b> | {qr_badge}\n"
        f"• Paid: <code>{amt:,} Ks</code>\n"
        f"{est_seg}"
        f"• To: <code>{html.escape(str(rec_raw))}</code>{html.escape(col_tag)}\n"
        f"• Type: <code>{html.escape(str(txn_type))}</code>\n"
        f"• Time: <code>{html.escape(time_part)}</code>\n"
        f"• Txn: <code>{html.escape(str(txn_val or 'Not detected'))}</code>{html.escape(fmt_tag)}{dup_part}"
    )
    if include_warnings:
        out += format_kpay_warnings_html(scan_res)
    return out


_SENDER_LABEL_RE = re.compile(
    r"(?:transfer\s*from|paid\s*from|from\s*account|payment\s*account|payer|sender|ငွေလွှဲသူ|ပေးချေသူ)",
    re.IGNORECASE,
)
_RECIPIENT_LABEL_RE = re.compile(
    r"(?:transfer\s*to|paid\s*to|recipient|ငွေလွှဲမည်|လက်ခံသူ)",
    re.IGNORECASE,
)
_FULL_PHONE_RE = re.compile(r"\b(09\d{7,9}|\+?959\d{7,9})\b")


def extract_kpay_sender_key(
    ocr_raw: str | None,
    qr_raw: str | None = "",
    exclude_last4s: tuple[str, ...] = ("1232", "2010"),
) -> str:
    """
    Extracts a normalized KBZPay sender identifier for anti-self-referral matching.
    Checks QR JSON sender/payer fields first, then label-anchored sender lines in OCR text
    (strictly skipping recipient/Transfer To lines), then non-recipient masked phone lines.
    Returns '' when no reliable sender signal is present.
    """
    excl = {re.sub(r"[^\d]", "", x)[-4:] for x in (exclude_last4s or ()) if x}

    def _norm_phone(raw_phone: str) -> str:
        digs = re.sub(r"[^\d]", "", raw_phone or "")
        if digs.startswith("959") and len(digs) >= 10:
            digs = "0" + digs[2:]
        return digs if len(digs) >= 9 else ""

    def _build_key(val: str) -> str:
        cleaned = _normalize_parens(str(val or ""))
        if not cleaned:
            return ""
        m_ph = _FULL_PHONE_RE.search(cleaned)
        if m_ph:
            ph = _norm_phone(m_ph.group(1))
            if ph and ph[-4:] not in excl:
                return f"kpay:phone|{ph}"
        if _looks_non_recipient(cleaned):
            return ""
        last4 = _extract_last4_from_raw(cleaned) or ""
        if last4 and last4 in excl:
            return ""
        name_only = re.sub(r"\([^)]*\)", "", cleaned)
        name_only = re.sub(r"\b(?:09|\+?959)\d{7,9}\b", "", name_only)
        name_ns = _normalize_nospace(name_only)
        if name_ns and last4:
            return f"kpay:{name_ns[:32]}|{last4}"
        if last4:
            return f"kpay:last4|{last4}"
        if len(name_ns) >= 4:
            return f"kpay:{name_ns[:32]}"
        return ""

    # 1. JSON QR payload sender/payer keys
    qr_s = str(qr_raw or "").strip()
    if qr_s.startswith("{"):
        try:
            obj = json.loads(qr_s)
            if isinstance(obj, dict):
                sender_fields = ("sender_phone", "sender_name", "sender", "payer", "from_account", "from")
                for key in sender_fields:
                    for ok, ov in obj.items():
                        if str(ok).strip().lower() == key and ov:
                            built = _build_key(str(ov))
                            if built:
                                return built
        except Exception:
            pass

    # 2. OCR label-anchored sender rows (strictly skip Transfer To / recipient lines)
    lines = [ln.strip() for ln in str(ocr_raw or "").splitlines() if ln.strip()]
    recipient_indices: set[int] = set()
    for idx, ln in enumerate(lines):
        if _RECIPIENT_LABEL_RE.search(ln):
            recipient_indices.add(idx)
            if idx + 1 < len(lines):
                recipient_indices.add(idx + 1)

    for idx, ln in enumerate(lines):
        if _SENDER_LABEL_RE.search(ln):
            m_lbl = _SENDER_LABEL_RE.search(ln)
            tail = ln[m_lbl.end():].strip(" :-\t|") if m_lbl else ""
            if tail:
                built = _build_key(tail)
                if built:
                    return built
            if idx + 1 < len(lines) and (idx + 1) not in recipient_indices:
                built = _build_key(lines[idx + 1])
                if built:
                    return built

    # 3. Masked phone pattern "Name (******XXXX)" on non-recipient lines excluding our shop accounts
    for idx, ln in enumerate(lines):
        if idx in recipient_indices or _RECIPIENT_LABEL_RE.search(ln):
            continue
        norm_ln = _normalize_parens(ln)
        m = _MASKED_PHONE_REC_RE.search(norm_ln)
        if m:
            last4 = m.group(2)
            if last4 in excl:
                continue
            built = _build_key(norm_ln)
            if built:
                return built

    return ""
