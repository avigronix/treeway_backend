"""Alarm mails to the team (ALERT_EMAIL) the moment something looks wrong (bhaiya 7 Dec, security #8; mail only):
- an admin / doctor account locked by wrong passwords,
- many wrong logins on the whole site (someone trying passwords),
- many withdrawals, or a big total, in one hour.
Each kind of alarm goes at most once an hour. The limits are in the server .env. "Site down" is watched from
outside (docs/UPTIME_MONITOR.md): a dead server cannot send mail.
"""
import logging
import os
import time
from html import escape

from config.redisClient import redis_client

logger = logging.getLogger("treeway.alarm")

ALARM_GAP = 3600


def _limit(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


async def mail_team(subject: str, body: str) -> int:
    """Mails ALERT_EMAIL (comma separated). Never raises. Returns how many mails went."""
    to = [x.strip() for x in os.environ.get("ALERT_EMAIL", "").split(",") if x.strip()]
    if not to or not os.environ.get("SMTP_HOST"):
        return 0
    from common.mailSender import send_mail
    sent = 0
    for addr in to:
        try:
            await send_mail(addr, f"[Treeway] {subject}", body, f"<pre>{escape(body)}</pre>")
            sent += 1
        except Exception:  # noqa: BLE001
            logger.exception("alarm mail failed")
    return sent


async def raise_alarm(kind: str, subject: str, body: str) -> bool:
    """At most one mail per kind per hour. True = this call sent it."""
    if not await redis_client.set(f"alarm:sent:{kind}", "1", nx=True, ex=ALARM_GAP):
        return False
    logger.error("ALARM %s: %s", subject, body)       # once an hour, also when no mail is set up
    if not await mail_team(subject, body):
        if os.environ.get("ALERT_EMAIL", "").strip() and os.environ.get("SMTP_HOST"):
            await redis_client.delete(f"alarm:sent:{kind}")   # mail failed: the next one may try again
        return False
    return True


async def _bump(name: str, window: int, by: int = 1) -> int:
    key = f"alarm:n:{name}:{int(time.time() // window)}"
    n = await redis_client.incrby(key, by)
    await redis_client.expire(key, 2 * window)
    return n


async def login_failed(login_id: str, user, fails: int, max_fails: int):
    """After each wrong password. `user` is the account row (None = no such ID). Never stops the login answer."""
    try:
        await _login_failed(login_id, user, fails, max_fails)
    except Exception:  # noqa: BLE001
        logger.exception("login alarm check failed")


async def _login_failed(login_id: str, user, fails: int, max_fails: int):
    limit = _limit("ALARM_WRONG_LOGINS", 100)
    n = await _bump("wrong_login", 600)
    if n >= limit:
        await raise_alarm("wrong_login", f"{n} wrong logins in 10 minutes",
                          f"{n} wrong passwords on the site in the last 10 minutes (limit {limit}).\n"
                          "Someone may be trying passwords. Each ID locks for 15 minutes after 5 wrong tries.\n"
                          "If it goes on, turn on the Cloudflare rule 'Attack: only India' (deploy/CLOUDFLARE.md).\n"
                          "Do not use 'Under Attack' mode: it stops the installed app from working.")
    if user and user["role"] in ("ADMIN", "DOCTOR") and fails == max_fails:
        await raise_alarm(f"staff_locked:{user['id']}", f"{user['role'].title()} login locked: {user['user_code']}",
                          f"{user['full_name']} ({user['user_code']}, {user['role'].lower()}): {max_fails} wrong "
                          f"passwords with '{login_id}'. The login is locked for 15 minutes.\n"
                          "If this was not them, change their password and check Admin -> Audit.")


async def withdrawal_asked(amount: int):
    """After each withdrawal request (amount in paise). Never stops the request."""
    try:
        await _withdrawal_asked(amount)
    except Exception:  # noqa: BLE001
        logger.exception("withdrawal alarm check failed")


async def _withdrawal_asked(amount: int):
    max_n = _limit("ALARM_WITHDRAWALS_AN_HOUR", 30)
    max_amount = _limit("ALARM_WITHDRAWAL_RUPEES_AN_HOUR", 100000) * 100
    n = await _bump("wd_count", 3600)
    total = await _bump("wd_amount", 3600, amount)
    if n >= max_n or total >= max_amount:
        from dailyReport import inr
        await raise_alarm("withdrawals", f"Many withdrawals: {n} in this hour, {inr(total)}",
                          f"{n} withdrawals asked in this clock hour, total {inr(total)} "
                          f"(alarm at {max_n} or {inr(max_amount)}).\n"
                          "Check them in Admin -> Withdrawals before paying.")


def _ping(url: str):
    import urllib.request
    with urllib.request.urlopen(url, timeout=10) as r:   # noqa: S310 (our own HEARTBEAT_URL from .env)
        r.read(100)


async def heartbeat() -> bool:
    """Every 5 minutes from the scheduler: 'I am alive' to HEARTBEAT_URL (e.g. a free healthchecks.io check). When
    the pings stop (scheduler or server dead), that service mails you. Never raises (a failed ping would otherwise
    mail a 'job failed' alert every 5 minutes)."""
    import asyncio
    url = os.environ.get("HEARTBEAT_URL", "").strip()
    if not url.startswith("https://"):
        return False
    try:
        await asyncio.to_thread(_ping, url)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("heartbeat ping failed: %s", type(e).__name__)
        return False
