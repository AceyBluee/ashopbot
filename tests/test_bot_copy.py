import re
import unittest

import bf_delivery
import bot_copy

# Matches common Unicode emoji ranges / variation selectors
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\u200d]+"
)


class BotCopyAuditTests(unittest.TestCase):
    def _assert_clean(self, txt: str, label: str):
        self.assertTrue(txt.strip(), f"{label} should not be empty")
        self.assertNotIn("aceyredd", txt.lower(), f"{label} leaked @aceyredd")
        self.assertIsNone(_EMOJI_RE.search(txt), f"{label} contains emoji in body: {txt!r}")

    def test_all_customer_messages_en_and_mm_clean(self):
        for lang in ("en", "mm"):
            cases = {
                f"start_{lang}": bot_copy.msg_start_welcome(lang),
                f"fallback_{lang}": bot_copy.msg_unrecognized_dm(lang),
                f"order_rcv_{lang}": bot_copy.msg_order_received(lang, "CHK-20270101-1111", 32000, 0),
                f"topup_rcv_{lang}": bot_copy.msg_topup_received(lang, "TOP-20270101-2222", 10000),
                f"pay_ok_kpay_{lang}": bot_copy.msg_payment_approved(lang, "CHK-1", ["#ORD-1"], 32000, 0, False, 500),
                f"pay_ok_wallet_{lang}": bot_copy.msg_payment_approved(lang, "CHK-2", ["#ORD-2"], 0, 6400, True),
                f"reupload_{lang}": bot_copy.msg_reupload_requested(lang, "CHK-1", False),
                f"rejected_{lang}": bot_copy.msg_checkout_rejected(lang, "CHK-1", "Slip unclear"),
                f"partial_{lang}": bot_copy.msg_partial_delivery(lang, "#ORD-1", 500, 525, 25),
                f"partial_closed_{lang}": bot_copy.msg_partial_closed(lang, "#ORD-1", 500, 25, 1600, True, 1600),
                f"partial_unlock_{lang}": bot_copy.msg_partial_refund_unlocked(lang, "#ORD-1", 25, 1600),
                f"done_app_{lang}": bot_copy.msg_order_completed_app(lang, "#ORD-1", "500 Robux"),
                f"topup_ok_{lang}": bot_copy.msg_topup_approved(lang, "TOP-1", 5000, 5000, requested_mmk=10000),
                f"topup_rej_{lang}": bot_copy.msg_topup_rejected(lang, "TOP-1", "Unreceived"),
                f"gc_cap_{lang}": bot_copy.msg_giftcard_delivered_caption(lang, "#ORD-1", "500 Robux Gift Card"),
                f"gc_pin_{lang}": bot_copy.msg_giftcard_pin_reminder(lang, 500),
                f"bf_cred_{lang}": bf_delivery.build_bf_credentials_dm_html(
                    {"ref_id": "#ORD-BF-1", "bf_title": "Lv.2800 Portal", "bf_account_code": "BF-303", "warranty_tier": "basic_24h"},
                    {"username": "u<1>", "password": "p&2", "email": "a@b.com"},
                    lang=lang,
                ),
            }
            for lbl, body in cases.items():
                self._assert_clean(body, lbl)
            # Check spoiler + HTML escaping on BF creds
            bf_body = cases[f"bf_cred_{lang}"]
            self.assertIn("<tg-spoiler><code>u&lt;1&gt;</code></tg-spoiler>", bf_body)
            self.assertIn("<tg-spoiler><code>p&amp;2</code></tg-spoiler>", bf_body)

    def test_burmese_modern_standard_no_slang(self):
        for fn_out in (
            bot_copy.msg_start_welcome("mm"),
            bot_copy.msg_unrecognized_dm("mm"),
            bot_copy.msg_order_received("mm", "CHK-1", 10000),
            bot_copy.msg_partial_delivery("mm", "#ORD-1", 500, 1000, 500),
            bot_copy.msg_checkout_rejected("mm", "CHK-1", "Test"),
        ):
            self.assertNotIn("ဗျ", fn_out)
            self.assertNotIn("နော်", fn_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
