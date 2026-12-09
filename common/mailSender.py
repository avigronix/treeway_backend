import asyncio
import logging
import os
import re
import smtplib
from email.message import EmailMessage
from datetime import datetime, timedelta, timezone
from email.utils import formataddr, formatdate, make_msgid

from fastapi import HTTPException

from common.mailFormat import notice_mail, otp_mail, otp_subject
from config.redisClient import redis_client

logger = logging.getLogger("treeway.mail")

DEV_ENVS = ("local", "e2e", "demo")
MAIL_FAIL_MSG = "Could not send the OTP. Please try again."
# Gmail shows an App Password as 4 groups of 4 letters; the spaces are not part of it.
_GMAIL_APP_PW = re.compile(r"^[a-z]{4}( [a-z]{4}){3}$")


def _smtp_password() -> str:
    pw = os.environ.get("SMTP_PASSWORD") or os.environ.get("SMTP_PASS") or ""
    return pw.replace(" ", "") if _GMAIL_APP_PW.match(pw) else pw


def _is_dev() -> bool:
    return os.environ.get("APP_ENV", "local") in DEV_ENVS


def real_mail_allowed(to: str) -> bool:
    """Production: every address. Dev / e2e / demo: only MAIL_ALLOWLIST (Vinay's own inbox), so the seed, test and
    @t.in / .local addresses never get real mail; those are printed to the console instead."""
    if not os.environ.get("SMTP_HOST"):
        return False
    if not _is_dev():
        return True
    allow = {a.strip().lower() for a in os.environ.get("MAIL_ALLOWLIST", "").split(",") if a.strip()}
    return to.strip().lower() in allow


def _safe(err: Exception) -> str:
    """The error text for the log, never with the SMTP password in it."""
    text = f"{type(err).__name__}: {err}"
    for secret in {os.environ.get("SMTP_PASSWORD"), os.environ.get("SMTP_PASS"), _smtp_password()}:
        if secret:
            text = text.replace(secret, "***")
    return text


def _send(to: str, subject: str, text: str, html: str):
    host, user = os.environ.get("SMTP_HOST"), os.environ.get("SMTP_USER", "")
    sender = os.environ.get("MAIL_FROM") or user
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((os.environ.get("MAIL_FROM_NAME", "Treeway"), sender))
    msg["To"] = to
    # Date + Message-ID + a plain-text part: mails without them are more likely to land in spam.
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=sender.partition("@")[2] or None)
    # An automatic, transactional mail (RFC 3834): not marketing, and no out-of-office replies come back.
    msg["Auto-Submitted"] = "auto-generated"
    if os.environ.get("MAIL_REPLY_TO"):
        msg["Reply-To"] = os.environ["MAIL_REPLY_TO"]
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    port = int(os.environ.get("SMTP_PORT", 587))
    # 465 = SSL from the first byte (e.g. Hostinger); 587 / 25 = plain, then STARTTLS. Using STARTTLS on 465 makes
    # the server close the connection ("Connection unexpectedly closed", 4 Dec).
    if port == 465:
        server = smtplib.SMTP_SSL(host, port, timeout=15)
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    with server:
        if port != 465:
            server.starttls()
        server.login(user, _smtp_password())
        server.send_message(msg)


def _count_key() -> str:
    """Mails sent today (IST day; Gmail's own limit resets once a day)."""
    return f"mail:sent:{datetime.now(timezone(timedelta(hours=5, minutes=30))):%Y-%m-%d}"


async def sent_today() -> int:
    return int(await redis_client.get(_count_key()) or 0)


async def send_mail(to: str, subject: str, text: str, html: str):
    """SMTP is slow and blocking, so it runs in a thread and never stops other requests. Every real mail is
    counted for the day (OTPs too), so alert mails can stop before Gmail's daily limit."""
    await asyncio.to_thread(_send, to, subject, text, html)
    try:
        key = _count_key()
        await redis_client.incr(key)
        await redis_client.expire(key, 2 * 86400)
    except Exception:  # noqa: BLE001  (the mail itself went; a count error must not fail the action)
        logger.exception("mail count failed")


def alert_mail_cap() -> int:
    """Alert mails (new login, bank / UPI change) stop for the day once this many mails of ANY kind were sent,
    so OTP mails always have room in the Gmail daily limit (about 500; bhaiya 7 Dec: same Gmail, with a cap)."""
    return int(os.environ.get("ALERT_MAIL_DAILY_CAP", 300))


def _console(to: str, what: str):
    logger.warning("Mail to %s not sent (dev, not in MAIL_ALLOWLIST): %s", to, what)
    print(f"[DEV MAIL] {to} {what}", flush=True)


async def send_otp_mail(to: str, name: str, code: str, purpose: str):
    if not real_mail_allowed(to):
        if not _is_dev():
            # Never print OTPs into server logs: anyone reading logs could take over accounts.
            logger.error("SMTP_HOST is not set in production, OTP mail not sent")
            raise HTTPException(503, {"error": "Mail", "msg": MAIL_FAIL_MSG})
        _console(to, f"OTP {purpose}: {code}")
        print(f"[DEV OTP] {to} {purpose}: {code}", flush=True)
        return
    text, html = otp_mail(name, code, purpose)
    try:
        await send_mail(to, otp_subject(code), text, html)
    except Exception as e:  # noqa: BLE001
        logger.error("OTP mail to %s failed: %s", to, _safe(e))
        raise HTTPException(503, {"error": "Mail", "msg": MAIL_FAIL_MSG})


async def send_mail_or_fail(to: str, name: str, subject: str, lines: list[str], link: str = "") -> None:
    """A mail the action depends on (e.g. a password reset link): a failure stops the action with a clear 503."""
    if not real_mail_allowed(to):
        if _is_dev():
            _console(to, f"{subject}: {' '.join(lines)} {link}".strip())
            return
        logger.error("SMTP_HOST is not set in production, mail not sent")
        raise HTTPException(503, {"error": "Mail", "msg": "Could not send the email. Please try again."})
    text, html = notice_mail(name, lines, link)
    try:
        await send_mail(to, subject, text, html)
    except Exception as e:  # noqa: BLE001
        logger.error("Mail to %s failed: %s", to, _safe(e))
        raise HTTPException(503, {"error": "Mail", "msg": "Could not send the email. Please try again."})


async def send_alert_mail(to: str, name: str, subject: str, lines: list[str]) -> bool:
    """A security alert to the member. Skipped (logged) after the daily cap; never stops the action."""
    if to and real_mail_allowed(to) and await sent_today() >= alert_mail_cap():
        logger.warning("Alert mail to %s skipped: daily mail cap %s reached (%s)", to, alert_mail_cap(), subject)
        return False
    return await send_notice_mail(to, name, subject, lines)


async def send_notice_mail(to: str, name: str, subject: str, lines: list[str], link: str = "") -> bool:
    """A notice (e.g. "your email was changed"). A failure is logged and never stops the action."""
    if not to:
        return False
    if not real_mail_allowed(to):
        if _is_dev():
            _console(to, f"{subject}: {' '.join(lines)} {link}".strip())
        else:
            logger.error("SMTP_HOST is not set in production, notice mail not sent")
        return False
    text, html = notice_mail(name, lines, link)
    try:
        await send_mail(to, subject, text, html)
        return True
    except Exception as e:  # noqa: BLE001
        logger.error("Notice mail to %s failed: %s", to, _safe(e))
        return False
