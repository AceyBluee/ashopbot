"""
Regression & anti-fraud test suite for KBZPay receipt OCR, offline QR enhancement,
masked phone last-4 verification, timezone-aware KPRSC epoch checks, and tamper alerts.
"""

from __future__ import annotations

import base64
import datetime
import io
import json
import os
import sys
import unittest

import zxingcpp
from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import config_db
import kpay_ocr

SAMPLES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kpay_samples")


def _sample_bytes(filename: str) -> bytes:
    path = os.path.join(SAMPLES_DIR, filename)
    with open(path, "rb") as fh:
        return fh.read()


class TestKPayRealSamples(unittest.TestCase):
    def test_01_burmese_giftcard_62k(self):
        ref_dt = datetime.datetime(2026, 12, 14, 21, 56, 0, tzinfo=config_db.MMT_TZ)
        res = kpay_ocr.scan_kpay_receipt_bytes(_sample_bytes("01_burmese_gc_62k.jpg"), reference_dt=ref_dt)
        self.assertTrue(res["is_valid_receipt"])
        self.assertEqual(res["verify_status"], "VERIFIED_BOTH")
        self.assertEqual(res["resolved_amount_mmk"], 62000)
        self.assertEqual(res["resolved_txn_id"], "01004365001656122580")
        self.assertEqual(res["recipient_name"], "Sitt Nyein Aung")
        self.assertEqual(res["recipient_last4"], "1232")
        self.assertEqual(res["detected_collector"], "FRIEND")
        self.assertFalse(res["recipient_phone_mismatch"])
        self.assertEqual(res["txn_embedded_date"], "2026-12-14")
        self.assertNotIn("TXN_DATE_CODE_MISMATCH", res["warnings"])
        self.assertNotIn("AMOUNT_DUAL_MISMATCH", res["warnings"])
        self.assertNotIn("QR_TOKEN_MALFORMED", res["warnings"])
        self.assertTrue(res["qr_cache_key"])

    def test_02_phone_photo_32k(self):
        ref_dt = datetime.datetime(2026, 12, 14, 18, 34, 0, tzinfo=config_db.MMT_TZ)
        res = kpay_ocr.scan_kpay_receipt_bytes(_sample_bytes("02_phone_photo_32k.jpg"), reference_dt=ref_dt)
        self.assertTrue(res["is_valid_receipt"])
        self.assertEqual(res["verify_status"], "OCR_ONLY")
        self.assertEqual(res["resolved_amount_mmk"], 32000)
        self.assertEqual(res["resolved_txn_id"], "01004365001645105370")
        self.assertEqual(res["recipient_name"], "Sitt Nyein Aung")
        self.assertEqual(res["recipient_last4"], "1232")
        self.assertEqual(res["detected_collector"], "FRIEND")
        self.assertFalse(res["recipient_phone_mismatch"])
        self.assertEqual(res["txn_embedded_date"], "2026-12-14")
        self.assertNotIn("TXN_DATE_CODE_MISMATCH", res["warnings"])

    def test_03_english_screen_6400(self):
        ref_dt = datetime.datetime(2026, 12, 14, 16, 54, 0, tzinfo=config_db.MMT_TZ)
        res = kpay_ocr.scan_kpay_receipt_bytes(_sample_bytes("03_english_screen_6400.jpg"), reference_dt=ref_dt)
        self.assertTrue(res["is_valid_receipt"])
        self.assertEqual(res["verify_status"], "VERIFIED_BOTH")
        self.assertEqual(res["resolved_amount_mmk"], 6400)
        self.assertEqual(res["resolved_txn_id"], "01004365021638783392")
        self.assertEqual(res["recipient_name"], "Sitt Nyein Aung")
        self.assertEqual(res["recipient_last4"], "1232")
        self.assertEqual(res["detected_collector"], "FRIEND")
        self.assertFalse(res["recipient_phone_mismatch"])

    def test_04_burmese_tz_saved_64k(self):
        ref_dt = datetime.datetime(2026, 12, 13, 15, 28, 0, tzinfo=config_db.MMT_TZ)
        res = kpay_ocr.scan_kpay_receipt_bytes(_sample_bytes("04_burmese_tz_64k.jpg"), reference_dt=ref_dt)
        self.assertTrue(res["is_valid_receipt"])
        self.assertEqual(res["verify_status"], "VERIFIED_BOTH")
        self.assertIn(res["qr_engine"], ("zxingcpp_crop_up", "zxingcpp_thresh", "zxingcpp"))
        self.assertEqual(res["resolved_amount_mmk"], 64000)
        self.assertEqual(res["resolved_txn_id"], "01004364061580739886")
        self.assertEqual(res["recipient_name"], "Sitt Nyein Aung")
        self.assertEqual(res["recipient_last4"], "1232")
        self.assertEqual(res["detected_collector"], "FRIEND")
        self.assertEqual(res["tz_offset_label"], "+2h30m")
        self.assertEqual(res["txn_time_str"], "13/12/2026 15:25:02")
        self.assertNotIn("QR_OCR_TIME_MISMATCH", res["warnings"])
        self.assertNotIn("TIME_DRIFT_FUTURE", res["warnings"])
        html_summary = kpay_ocr.format_kpay_scan_summary_html(res, compact=True)
        self.assertIn("Auto: FRIEND", html_summary)
        self.assertIn("Phone TZ +2h30m", html_summary)

    def test_05_english_ref_64k(self):
        ref_dt = datetime.datetime(2026, 12, 10, 17, 52, 0, tzinfo=config_db.MMT_TZ)
        res = kpay_ocr.scan_kpay_receipt_bytes(_sample_bytes("05_english_ref_64k.jpg"), reference_dt=ref_dt)
        self.assertTrue(res["is_valid_receipt"])
        self.assertEqual(res["verify_status"], "VERIFIED_BOTH")
        self.assertEqual(res["resolved_amount_mmk"], 64000)
        self.assertEqual(res["resolved_txn_id"], "01004361041429997214")
        self.assertEqual(res["recipient_name"], "Sitt Nyein Aung")
        self.assertEqual(res["recipient_last4"], "1232")
        self.assertEqual(res["detected_collector"], "FRIEND")
        self.assertEqual(res["txn_embedded_date"], "2026-12-10")

    def test_clean_qr_png_roundtrip(self):
        res = kpay_ocr.scan_kpay_receipt_bytes(_sample_bytes("01_burmese_gc_62k.jpg"))
        qr_raw = res["qr_raw"]
        self.assertTrue(qr_raw.startswith("KPRSC."))
        cached = kpay_ocr.get_cached_qr_payload(res["qr_cache_key"])
        self.assertEqual(cached, qr_raw)
        png_bytes = kpay_ocr.render_clean_qr_png(qr_raw)
        self.assertIsNotNone(png_bytes)
        im = Image.open(io.BytesIO(png_bytes))
        decoded = zxingcpp.read_barcodes(im)
        self.assertTrue(decoded)
        self.assertEqual(decoded[0].text, qr_raw)

    def test_06_phone_photo_tilted_8k(self):
        ref_dt = datetime.datetime(2026, 12, 15, 21, 55, 0, tzinfo=config_db.MMT_TZ)
        raw = _sample_bytes("06_phone_photo_tilted_8k.jpg")
        res = kpay_ocr.scan_kpay_receipt_bytes(raw, reference_dt=ref_dt)
        self.assertTrue(res["is_valid_receipt"])
        self.assertEqual(res["resolved_amount_mmk"], 8000)
        self.assertEqual(res["resolved_txn_id"], "01004366031709751023")
        self.assertEqual(res["txn_type"], "Transfer")
        self.assertEqual(res["recipient_name"], "Sitt Nyein Aung")
        self.assertEqual(res["recipient_last4"], "1232")
        self.assertEqual(res["detected_collector"], "FRIEND")
        self.assertFalse(res["recipient_phone_mismatch"])
        self.assertIsNotNone(res["txn_time_str"])
        self.assertTrue(res["txn_time_str"].startswith("15/12/2026 21:50:3"))
        self.assertEqual(res["txn_embedded_date"], "2026-12-15")
        self.assertNotIn("TXN_DATE_CODE_MISMATCH", res["warnings"])
        self.assertNotIn("UNEXPECTED_TXN_TYPE", res["warnings"])
        self.assertNotIn("UNKNOWN_RECIPIENT", res["warnings"])

    def test_enhance_whole_receipt_and_qr_unlock(self):
        enh_phone = kpay_ocr.enhance_kpay_receipt_photo(_sample_bytes("06_phone_photo_tilted_8k.jpg"))
        self.assertTrue(enh_phone["ok"])
        self.assertGreaterEqual(enh_phone["width"], 1400)
        self.assertGreater(len(enh_phone["enhanced_bytes"]), 50_000)

        enh_narrow = kpay_ocr.enhance_kpay_receipt_photo(_sample_bytes("04_burmese_tz_64k.jpg"))
        self.assertTrue(enh_narrow["ok"])
        self.assertTrue(enh_narrow["qr_raw"].startswith("KPRSC."))
        self.assertIsNotNone(enh_narrow["clean_qr_bytes"])


class TestKPayAntiFraudAndTampering(unittest.TestCase):
    def test_collector_last4_matching(self):
        role, mm, canon = kpay_ocr.match_kpay_collector("Mg Wai Yan Phyo (******2010)", recipient_last4="2010")
        self.assertEqual(role, "ME")
        self.assertFalse(mm)
        self.assertEqual(canon, "Mg Wai Yan Phyo")

        role2, mm2, _ = kpay_ocr.match_kpay_collector("Mg Wai Yan Phyo (******9999)", recipient_last4="9999")
        self.assertEqual(role2, "ME")
        self.assertTrue(mm2)

        role3, mm3, _ = kpay_ocr.match_kpay_collector("Sitt Nyein Aung (******9999)", recipient_last4="9999")
        self.assertEqual(role3, "FRIEND")
        self.assertTrue(mm3)

    def test_dual_amount_mismatch_detection(self):
        lines = [
            "KBZ BANK",
            "E-Receipt",
            "-64,000.00 Ks",
            "Transaction Time",
            "14/12/2026 21:54:08",
            "Transaction No.",
            "01004365001656122580",
            "Transaction Type",
            "Transfer",
            "Transfer To",
            "Sitt Nyein Aung (******1232)",
            "Amount",
            "-1,000.00 Ks",
        ]
        primary, all_amts = kpay_ocr._extract_all_mmk_amounts(lines)
        self.assertEqual(primary, 64000)
        self.assertEqual(all_amts, [64000, 1000])

    def test_forged_kprsc_payload_flagged(self):
        bad_payload = base64.urlsafe_b64encode(json.dumps({
            "v": "1.0",
            "typ": "X",
            "tid": "01004365001656122580",
            "ts": "1797261849000",
            "exp": "1797261899000",
        }).encode()).decode().rstrip("=")
        parsed = kpay_ocr._parse_kpay_qr_payload(f"KPRSC.{bad_payload}.short")
        self.assertTrue(parsed["qr_is_kpay_token"])
        self.assertFalse(parsed["qr_token_valid"])

    def test_exif_editor_software_detection(self):
        img = Image.new("RGB", (600, 900), "white")
        draw = ImageDraw.Draw(img)
        draw.text((40, 40), "KBZ BANK\nE-Receipt\n-10,000.00 Ks\nTransfer\nSitt Nyein Aung (******1232)\n14/12/2026 20:00:00\n01004365001656122580", fill="black")
        exif = img.getexif()
        exif[305] = "Adobe Photoshop 26.0 (Windows)"
        buf = io.BytesIO()
        img.save(buf, format="JPEG", exif=exif)
        sw = kpay_ocr.detect_image_editor_software(buf.getvalue())
        self.assertIsNotNone(sw)
        self.assertIn("Photoshop", sw)

    def test_synthetic_date_code_and_irregular_time_and_amount_mismatch(self):
        # Construct synthetic slip image carrying mismatched date vs 01004361... (Dec 10) & expected amount mismatch
        img = Image.new("RGB", (650, 950), "white")
        draw = ImageDraw.Draw(img)
        lines = [
            "KBZ BANK",
            "E-Receipt",
            "-10,000.00 Ks",
            "Transaction Time: 14/12/2026 20:17:00",
            "Transaction No.: 01004361041429997214",
            "Transaction Type: Transfer",
            "Transfer To: Mg Wai Yan Phyo (******9999)",
            "Amount: -10,000.00 Ks",
        ]
        y = 40
        for ln in lines:
            draw.text((40, y), ln, fill="black")
            y += 45

        # Embed real 01004361... Dec 10 17:49:53 QR from ref sample? Build synthetic valid-shape KPRSC with 17m diff from 20:00 -> Wait use same Dec 14 ts so time diff is 17m!
        ts_ms = int(datetime.datetime(2026, 12, 14, 20, 0, 0, tzinfo=config_db.MMT_TZ).timestamp() * 1000)
        exp_ms = ts_ms + 30 * 86400 * 1000
        payload_b64 = base64.urlsafe_b64encode(json.dumps({
            "v": "1.0",
            "exp": str(exp_ms),
            "tid": "01004361041429997214",
            "ts": str(ts_ms),
            "typ": "D",
        }).encode()).decode().rstrip("=")
        sig_b64 = base64.b64encode(b"\x11" * 64).decode()
        qr_str = f"KPRSC.{payload_b64}.{sig_b64}"
        qr_png = kpay_ocr.render_clean_qr_png(qr_str, size=240)
        qr_pil = Image.open(io.BytesIO(qr_png))
        img.paste(qr_pil, (180, 520))

        exif = img.getexif()
        exif[305] = "PicsArt"
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=95, exif=exif)

        res = kpay_ocr.scan_kpay_receipt_bytes(
            buf.getvalue(),
            expected_amount_mmk=64000,
            reference_dt=datetime.datetime(2026, 12, 14, 20, 20, 0, tzinfo=config_db.MMT_TZ),
        )
        self.assertEqual(res["verify_status"], "CONFLICT")
        self.assertIn("QR_OCR_TIME_MISMATCH", res["warnings"])
        self.assertIn("TXN_DATE_CODE_MISMATCH", res["warnings"])
        self.assertIn("ORDER_AMOUNT_MISMATCH", res["warnings"])
        self.assertIn("RECIPIENT_PHONE_MISMATCH", res["warnings"])
        self.assertIn("EDITOR_METADATA_DETECTED", res["warnings"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
