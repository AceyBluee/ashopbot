"""
Lightweight transactional email sender for AShop Myanmar Web App.
ONLY sends two email types:
  1. Email Verification (6-digit OTP + clickable link)
  2. Password Reset (6-digit OTP + clickable link)

Uses Resend REST API via httpx (zero heavy SDKs). When RESEND_API_KEY is unset,
logs a dry-run line for staging/local development without crashing.
"""

from __future__ import annotations

import html
import os
from typing import Any

import httpx

RESEND_ENDPOINT = "https://api.resend.com/emails"


def _get_resend_api_key() -> str:
    return os.getenv("RESEND_API_KEY", "").strip()


def _get_email_from() -> str:
    return os.getenv("EMAIL_FROM", "AShop Myanmar <noreply@ashopmyanmar.com>").strip()


def _build_branded_html(
    *,
    heading_en: str,
    heading_my: str,
    greeting: str,
    body_en: str,
    body_my: str,
    otp_code: str,
    cta_label: str,
    cta_url: str,
    expiry_note_en: str,
    expiry_note_my: str,
) -> str:
    safe_url = html.escape(cta_url, quote=True)
    safe_otp = html.escape(otp_code)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>{html.escape(heading_en)}</title>
</head>
<body style="margin:0;padding:0;background-color:#F4F5F7;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111111;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F4F5F7;padding:32px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:480px;background-color:#FFFFFF;border-radius:20px;border:1px solid #E5E7EB;overflow:hidden;">
          <tr>
            <td style="padding:26px 28px 18px 28px;border-bottom:1px solid #F1F5F9;">
              <table role="presentation" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td style="padding-right:12px;vertical-align:middle;">
                    <img src="https://ashopmyanmar.com/android-chrome-192x192.png" width="40" height="40" alt="AShop Myanmar" style="display:block;border-radius:10px;border:1px solid #E5E7EB;" />
                  </td>
                  <td style="vertical-align:middle;">
                    <div style="font-size:18px;font-weight:800;letter-spacing:-0.02em;color:#111111;line-height:1.15;">
                      AShop <span style="color:#0284C7;">Myanmar</span>
                    </div>
                    <div style="font-size:11.5px;font-weight:600;color:#64748B;margin-top:2px;">
                      Trusted Roblox Store &bull; MMK
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <tr>
            <td style="padding:26px 28px 28px 28px;">
              <h1 style="margin:0 0 4px 0;font-size:21px;font-weight:800;color:#111111;line-height:1.25;">
                {html.escape(heading_en)}
              </h1>
              <p style="margin:0 0 18px 0;font-size:14px;font-weight:600;color:#64748B;line-height:1.5;">
                {html.escape(heading_my)}
              </p>

              <p style="margin:0 0 12px 0;font-size:14.5px;line-height:1.6;color:#1F2937;">
                {html.escape(greeting)}
              </p>
              <p style="margin:0 0 6px 0;font-size:14px;line-height:1.6;color:#374151;">
                {html.escape(body_en)}
              </p>
              <p style="margin:0 0 22px 0;font-size:13px;line-height:1.65;color:#64748B;">
                {html.escape(body_my)}
              </p>

              <div style="background-color:#F0F7FF;border:1px solid #BAE6FD;border-radius:16px;padding:18px 16px;text-align:center;margin:0 0 20px 0;">
                <div style="font-size:11px;font-weight:700;letter-spacing:0.12em;text-transform:uppercase;color:#0369A1;margin-bottom:8px;">
                  VERIFICATION CODE
                </div>
                <div style="font-family:ui-monospace,SFMono-Regular,Menlo,Monaco,Consolas,monospace;font-size:34px;font-weight:800;letter-spacing:0.22em;color:#0284C7;line-height:1.2;user-select:all;-webkit-user-select:all;-moz-user-select:all;cursor:pointer;">
                  {safe_otp}
                </div>
                <div style="font-size:11.5px;color:#475569;margin-top:8px;line-height:1.45;">
                  Tap the code above to select &amp; copy, or use the 1-tap button below.<br/>
                  ကုဒ်ကိုနှိပ်၍ Copy ကူးနိုင်သည် သို့မဟုတ် အောက်ပါခလုတ်ဖြင့် တိုက်ရိုက်အတည်ပြုပါ။
                </div>
              </div>

              <div style="text-align:center;margin:0 0 22px 0;">
                <a href="{safe_url}" target="_blank" rel="noopener noreferrer"
                   style="display:inline-block;background-color:#0284C7;color:#FFFFFF;text-decoration:none;font-size:14.5px;font-weight:700;padding:13px 28px;border-radius:999px;">
                  {html.escape(cta_label)}
                </a>
              </div>

              <p style="margin:0 0 4px 0;font-size:12px;color:#64748B;line-height:1.5;">
                {html.escape(expiry_note_en)}
              </p>
              <p style="margin:0 0 18px 0;font-size:11.5px;color:#94A3B8;line-height:1.5;">
                {html.escape(expiry_note_my)}
              </p>

              <div style="border-top:1px solid #F1F5F9;padding-top:14px;font-size:11.5px;color:#94A3B8;line-height:1.5;">
                If you didn't request this, you can safely ignore this email.<br/>
                AShop Myanmar &bull; ashopmyanmar.com
              </div>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""


async def _send_resend_email(
    *,
    purpose: str,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    otp_code: str,
    cta_url: str,
) -> dict[str, Any]:
    api_key = _get_resend_api_key()
    if not api_key:
        # Staging / local dev fallback when Resend API key is not configured yet
        print(f"[EMAIL DRY-RUN] purpose={purpose} to={to_email} otp={otp_code} url={cta_url}")
        return {"sent": False, "dry_run": True}

    payload = {
        "from": _get_email_from(),
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
    }
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                RESEND_ENDPOINT,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        if 200 <= resp.status_code < 300:
            data = resp.json() if resp.content else {}
            return {"sent": True, "dry_run": False, "id": data.get("id", "")}
        print(f"[EMAIL RESEND ERR] purpose={purpose} status={resp.status_code} body={resp.text[:250]}")
        return {"sent": False, "dry_run": False, "error": f"HTTP {resp.status_code}"}
    except Exception as exc:
        print(f"[EMAIL RESEND EXC] purpose={purpose} err={exc}")
        return {"sent": False, "dry_run": False, "error": str(exc)}


async def send_verification_email(
    to_email: str,
    display_name: str,
    otp_code: str,
    verify_url: str,
) -> dict[str, Any]:
    name = (display_name or "there").strip()[:40]
    html_body = _build_branded_html(
        heading_en="Verify your email",
        heading_my="အီးမေးလ် အတည်ပြုပေးပါ",
        greeting=f"Hi {name},",
        body_en="Enter the 6-digit code below in AShop Myanmar to verify your email address, or tap the button.",
        body_my="AShop Myanmar တွင် အီးမေးလ်အတည်ပြုရန် အောက်ပါ ဂဏန်း ၆ လုံးကုဒ်ကို ရိုက်ထည့်ပါ သို့မဟုတ် ခလုတ်ကိုနှိပ်ပါ။",
        otp_code=otp_code,
        cta_label="Verify Email",
        cta_url=verify_url,
        expiry_note_en="This code expires in 15 minutes.",
        expiry_note_my="ဤကုဒ်သည် ၁၅ မိနစ်အတွင်း သက်တမ်းကုန်ပါမည်။",
    )
    text_body = (
        f"Hi {name},\n\n"
        f"Your AShop Myanmar email verification code is: {otp_code}\n\n"
        f"Or open this link: {verify_url}\n\n"
        "This code expires in 15 minutes.\n"
        "AShop Myanmar (ashopmyanmar.com)"
    )
    return await _send_resend_email(
        purpose="verify",
        to_email=to_email,
        subject=f"{otp_code} is your AShop Myanmar verification code",
        html_body=html_body,
        text_body=text_body,
        otp_code=otp_code,
        cta_url=verify_url,
    )


async def send_password_reset_email(
    to_email: str,
    display_name: str,
    otp_code: str,
    reset_url: str,
) -> dict[str, Any]:
    name = (display_name or "there").strip()[:40]
    html_body = _build_branded_html(
        heading_en="Reset your password",
        heading_my="စကားဝှက် အသစ်ပြန်လည်သတ်မှတ်ရန်",
        greeting=f"Hi {name},",
        body_en="We received a request to reset your AShop Myanmar password. Use the 6-digit code below or tap the button.",
        body_my="သင့် AShop Myanmar စကားဝှက်ကို ပြန်လည်သတ်မှတ်ရန် အောက်ပါ ဂဏန်း ၆ လုံးကုဒ်ကို ရိုက်ထည့်ပါ သို့မဟုတ် ခလုတ်ကိုနှိပ်ပါ။",
        otp_code=otp_code,
        cta_label="Reset Password",
        cta_url=reset_url,
        expiry_note_en="This code expires in 30 minutes. All other signed-in devices will be logged out after resetting.",
        expiry_note_my="ဤကုဒ်သည် မိနစ် ၃၀ အတွင်း သက်တမ်းကုန်ပါမည်။ ပြောင်းပြီးပါက အခြားစက်များအားလုံး Logout ဖြစ်ပါမည်။",
    )
    text_body = (
        f"Hi {name},\n\n"
        f"Your AShop Myanmar password reset code is: {otp_code}\n\n"
        f"Or open this link: {reset_url}\n\n"
        "This code expires in 30 minutes.\n"
        "If you did not request this, ignore this email.\n"
        "AShop Myanmar (ashopmyanmar.com)"
    )
    return await _send_resend_email(
        purpose="reset",
        to_email=to_email,
        subject=f"{otp_code} — Reset your AShop Myanmar password",
        html_body=html_body,
        text_body=text_body,
        otp_code=otp_code,
        cta_url=reset_url,
    )


async def send_order_notification_email(
    to_email: str,
    display_name: str,
    title_en: str,
    title_my: str,
    body_en: str,
    body_my: str,
    action_url: str = "https://app.ashopmyanmar.com/orders",
) -> dict[str, Any]:
    """Sends a clean order/wallet/support alert email to web-only users (ZERO credentials or PINs)."""
    name = (display_name or "there").strip()[:40]
    safe_url = html.escape(action_url or "https://app.ashopmyanmar.com/orders", quote=True)
    html_body = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1.0" />
  <title>{html.escape(title_en)}</title>
</head>
<body style="margin:0;padding:0;background-color:#F4F5F7;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111111;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background-color:#F4F5F7;padding:32px 16px;">
    <tr>
      <td align="center">
        <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:480px;background-color:#FFFFFF;border-radius:20px;border:1px solid #E5E7EB;overflow:hidden;">
          <tr>
            <td style="padding:24px 28px 18px 28px;border-bottom:1px solid #F1F5F9;">
              <table role="presentation" cellspacing="0" cellpadding="0" border="0">
                <tr>
                  <td style="padding-right:12px;vertical-align:middle;">
                    <img src="https://ashopmyanmar.com/android-chrome-192x192.png" width="38" height="38" alt="AShop Myanmar" style="display:block;border-radius:10px;border:1px solid #E5E7EB;" />
                  </td>
                  <td style="vertical-align:middle;">
                    <div style="font-size:18px;font-weight:800;letter-spacing:-0.02em;color:#111111;line-height:1.15;">
                      AShop <span style="color:#0284C7;">Myanmar</span>
                    </div>
                    <div style="font-size:11.5px;font-weight:600;color:#64748B;margin-top:2px;">
                      Trusted Roblox Store &bull; MMK
                    </div>
                  </td>
                </tr>
              </table>
            </td>
          </tr>
          <tr>
            <td style="padding:24px 28px 28px 28px;">
              <h1 style="margin:0 0 4px 0;font-size:20px;font-weight:800;color:#111111;line-height:1.3;">
                {html.escape(title_en)}
              </h1>
              <p style="margin:0 0 18px 0;font-size:13.5px;font-weight:600;color:#64748B;line-height:1.5;">
                {html.escape(title_my)}
              </p>
              <p style="margin:0 0 10px 0;font-size:14.5px;line-height:1.6;color:#1F2937;">
                Hi {html.escape(name)},
              </p>
              <p style="margin:0 0 6px 0;font-size:14px;line-height:1.6;color:#374151;">
                {html.escape(body_en)}
              </p>
              <p style="margin:0 0 22px 0;font-size:13px;line-height:1.65;color:#64748B;">
                {html.escape(body_my)}
              </p>
              <div style="text-align:center;margin:0 0 18px 0;">
                <a href="{safe_url}" target="_blank" rel="noopener noreferrer"
                   style="display:inline-block;background-color:#0284C7;color:#FFFFFF;text-decoration:none;font-size:14.5px;font-weight:700;padding:13px 28px;border-radius:999px;">
                  Open AShop
                </a>
              </div>
              <p style="margin:0;font-size:11.5px;color:#94A3B8;line-height:1.5;text-align:center;">
                Connect Telegram in Profile for instant Telegram updates.
              </p>
            </td>
          </tr>
        </table>
      </td>
    </tr>
  </table>
</body>
</html>"""
    text_body = (
        f"Hi {name},\n\n"
        f"{title_en}\n{body_en}\n\n"
        f"{title_my}\n{body_my}\n\n"
        f"Open AShop: {action_url}\n"
        "AShop Myanmar (ashopmyanmar.com)"
    )
    return await _send_resend_email(
        purpose="order_notify",
        to_email=to_email,
        subject=title_en[:120],
        html_body=html_body,
        text_body=text_body,
        otp_code="",
        cta_url=action_url,
    )
