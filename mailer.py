"""Outgoing email over SMTP (Brevo, Mailjet, Resend, Gmail, ... — any SMTP relay).

Configured with SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, MAIL_FROM and
optionally MAIL_FROM_NAME. Port 465 uses implicit TLS; any other port uses STARTTLS.
"""
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
import html
import logging
import os
import smtplib
import ssl

logger = logging.getLogger(__name__)


class MailError(RuntimeError):
    """Raised when an email could not be sent."""


def _setting(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def is_mail_configured() -> bool:
    return bool(_setting("SMTP_HOST") and _setting("MAIL_FROM"))


def send_email(to_address: str, subject: str, text_body: str, html_body: str | None = None) -> None:
    """Send one email. Raises MailError on any failure."""
    if not is_mail_configured():
        raise MailError("Email is not configured (SMTP_HOST / MAIL_FROM).")

    host = _setting("SMTP_HOST")
    raw_port = _setting("SMTP_PORT", "587") or "587"
    try:
        port = int(raw_port)
    except ValueError as e:
        raise MailError(f"Invalid SMTP_PORT configuration: {raw_port!r}") from e
    username = _setting("SMTP_USERNAME")
    password = _setting("SMTP_PASSWORD")
    sender = _setting("MAIL_FROM")
    sender_name = _setting("MAIL_FROM_NAME", "Talk to PDF")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((sender_name, sender))
    msg["To"] = to_address
    msg["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")

    context = ssl.create_default_context()
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
        with server:
            if port != 465:
                server.starttls(context=context)
            if username:
                server.login(username, password)
            server.send_message(msg)
    except (smtplib.SMTPException, OSError) as e:
        logger.exception("Failed to send email to %s via %s:%s", to_address, host, port)
        raise MailError("Could not send email right now.") from e


def send_verification_code_email(to_address: str, username: str, code: str, ttl_minutes: int) -> None:
    subject = f"{code} is your Talk to PDF verification code"
    text = (
        f"Hi {username},\n\n"
        f"Your Talk to PDF verification code is: {code}\n\n"
        f"Enter it on the sign-up page to finish creating your account. It expires in {ttl_minutes} minutes.\n\n"
        "If you didn't sign up, you can ignore this email.\n"
    )
    safe_name = html.escape(username)
    spaced = html.escape(f"{code[:3]} {code[3:]}")
    html_body = f"""\
<!DOCTYPE html>
<html>
<body style="margin:0;padding:24px;background:#f4f4f5;font-family:-apple-system,Segoe UI,Roboto,sans-serif;color:#09090b;">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0">
    <tr><td align="center">
      <table role="presentation" width="100%" style="max-width:480px;background:#ffffff;border:1px solid #e4e4e7;border-radius:16px;padding:32px;">
        <tr><td>
          <p style="margin:0 0 8px;font-size:15px;font-weight:700;">Talk to PDF</p>
          <h1 style="margin:0 0 12px;font-size:22px;">Your verification code</h1>
          <p style="margin:0 0 20px;font-size:14px;line-height:1.5;color:#52525b;">
            Hi {safe_name}, enter this code on the sign-up page to finish creating your account.
          </p>
          <p style="margin:0 0 20px;padding:16px;text-align:center;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:32px;font-weight:700;letter-spacing:6px;background:#f4f4f5;border-radius:12px;">{spaced}</p>
          <p style="margin:0;font-size:12px;line-height:1.5;color:#71717a;">
            This code expires in {ttl_minutes} minutes. If you didn't sign up, you can ignore this email.
          </p>
        </td></tr>
      </table>
    </td></tr>
  </table>
</body>
</html>
"""
    send_email(to_address, subject, text, html_body)
