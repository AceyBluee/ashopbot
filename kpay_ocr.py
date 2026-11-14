import io
import re
import aiosqlite
import numpy as np
from PIL import Image
from config_db import DB_PATH, get_config, is_feature_enabled

try:
    import cv2
except ImportError:
    cv2 = None

try:
    from rapidocr_onnxruntime import RapidOCR
    _ocr_engine = RapidOCR()
except ImportError:
    _ocr_engine = None
    print("[KPAY OCR] rapidocr-onnxruntime not installed.")

async def ensure_kpay_column():
    """Ensures the kpay_txn_id column exists in the orders table."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("PRAGMA table_info(orders)")
        cols = [r[1] for r in await cursor.fetchall()]
        if "kpay_txn_id" not in cols:
            await db.execute("ALTER TABLE orders ADD COLUMN kpay_txn_id TEXT")
            await db.commit()

async def check_duplicate_txn_id(txn_id: str) -> tuple[bool, str | None, str | None]:
    """Checks if a KPay Transaction ID was already used in a previous order."""
    if not txn_id:
        return False, None, None
    await ensure_kpay_column()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "SELECT ref_id, customer FROM orders WHERE kpay_txn_id = ? LIMIT 1",
            (txn_id,)
        )
        row = await cursor.fetchone()
        if row:
            return True, row[0], row[1]
    return False, None, None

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

def scan_kpay_receipt_bytes(image_bytes: bytes) -> dict:
    """
    Runs offline OCR + QR decoding on a KPay screenshot and extracts:
    - amount_mmk (int or None)
    - txn_id (str or None)
    - raw_text (str)
    """
    if not image_bytes:
        return {"ok": False, "amount_mmk": None, "txn_id": None, "raw_text": ""}

    try:
        pil_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        img_np = np.array(pil_img)

        qr_data = ""
        if cv2 is not None:
            try:
                detector = cv2.QRCodeDetector()
                decoded_str, _, _ = detector.detectAndDecode(img_np)
                if decoded_str:
                    qr_data = decoded_str.strip()
            except Exception:
                pass

        lines = []
        if _ocr_engine is not None:
            result, _ = _ocr_engine(img_np)
            if result:
                lines = [str(item[1]).strip() for item in result if len(item) > 1]

        full_text = "\n".join(lines)
        combined_source = f"{full_text}\n{qr_data}".strip()

        # 1. Extract KPay Transaction ID (14 to 22 digits, tolerating spaces OCR might insert)
        txn_id = None
        # First look for 15-22 contiguous digits anywhere (no \b restriction so "No.0100..." still matches)
        compact_lines = [re.sub(r"[^\d]", "", ln) for ln in lines]
        for d_str in compact_lines:
            if 15 <= len(d_str) <= 22:
                txn_id = d_str
                break

        if not txn_id:
            m_any_txn = re.findall(r"(?<!\d)(\d{15,22})(?!\d)", combined_source.replace(" ", ""))
            if m_any_txn:
                txn_id = m_any_txn[0]

        # 2. Extract MMK Amount (handles "-5,600.00 Ks", "26,000.00", "5,600 Ks", etc.)
        amount_mmk = None
        # Priority A: Negative transfer amount at top of KPay slip (e.g. -5,600.00 or - 26,000.00)
        m_neg = re.search(r"[-−–]\s*([0-9]{1,3}(?:[,.\s][0-9]{3})+|[0-9]{3,})(?:\.\d{2})?", full_text)
        if m_neg:
            clean_amt = re.sub(r"[^\d]", "", m_neg.group(1))
            if clean_amt.isdigit() and int(clean_amt) >= 500:
                amount_mmk = int(clean_amt)

        # Priority B: Any number with .00 (e.g. 5,600.00 or 26000.00)
        if not amount_mmk:
            m_dec = re.findall(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{3,})\.00", full_text)
            if m_dec:
                candidates = [int(x.replace(",", "")) for x in m_dec if 500 <= int(x.replace(",", "")) <= 5000000]
                if candidates:
                    amount_mmk = max(candidates)

        # Priority C: Any number followed by Ks / MMK / Kyat
        if not amount_mmk:
            m_ks = re.findall(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{3,})\s*(?:Ks|MMK|ks|ကျပ်)", full_text)
            if m_ks:
                candidates = [int(x.replace(",", "")) for x in m_ks if 500 <= int(x.replace(",", "")) <= 5000000]
                if candidates:
                    amount_mmk = max(candidates)

        return {
            "ok": bool(amount_mmk or txn_id),
            "amount_mmk": amount_mmk,
            "txn_id": txn_id,
            "raw_text": combined_source
        }
    except Exception as e:
        print(f"[KPAY OCR ERROR] {e}")
        return {"ok": False, "amount_mmk": None, "txn_id": None, "raw_text": ""}