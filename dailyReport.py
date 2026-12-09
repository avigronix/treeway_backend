"""Daily report mail at 21:00 IST to ALERT_EMAIL (bhaiya 7 Dec, security #7): what each admin did and the
withdrawals, for the 24 hours up to 21:00 today. Sent once a day (a second run or a restart sends nothing).

Print today's report without sending:  venv/bin/python dailyReport.py
"""
import asyncio
import html
import json
import logging
import os
from datetime import date, datetime, time, timedelta
from typing import Dict, List, Optional, Tuple

from base import IST, cpo, redis_client, today_ist

logger = logging.getLogger("treeway.report")

REPORT_AT = time(21, 0)
BIG_WITHDRAWAL = 1_000_000          # ₹10,000: listed one by one
MAX_LINES = 300                     # one-by-one lines; the rest are in Admin -> Audit
# Many a day on an event day: only counted, not listed one by one.
ROUTINE = ("payment_approve", "payment_reject", "withdrawal_paid", "withdrawal_reject", "complaint_status",
           "contact_replied", "doctor_request_assign", "videos_set")
ROUTINE_PREFIX = ("order_", "courier_")
# Settings kept in paise: shown in rupees (0 -> 1000000 reads like ₹10 lakh, it is ₹10,000).
PAISE_SETTINGS = ("activation_amount", "product_wallet_on_activation", "min_withdraw", "withdraw_multiple",
                  "two_admin_threshold")

LABEL = {
    "payment_approve": "Approved a payment", "payment_reject": "Rejected a payment",
    "withdrawal_paid": "Paid a withdrawal", "withdrawal_reject": "Rejected a withdrawal",
    "wallet_debit": "Deducted from a wallet (hidden)", "reverse_entry": "Reverse entry",
    "pins_issue": "Gave PINs", "setting_update": "Changed a setting", "videos_set": "Saved daily videos",
    "videos_delete": "Deleted videos", "member_block": "Blocked a member", "member_unblock": "Unblocked a member",
    "member_name_change": "Changed a member's name", "member_mobile_change": "Changed a member's mobile",
    "member_email_change": "Changed a member's email", "member_password_set": "Set a member's password",
    "member_password_reset_sent": "Sent a password link to a member", "admin_create": "Added an admin",
    "admin_block": "Blocked an admin", "admin_unblock": "Unblocked an admin", "doctor_add": "Added a doctor",
    "export": "Downloaded a report (export)", "monthly_payout": "Paid the monthly payouts",
    "approval_approve": "Second admin said yes", "approval_reject": "Second admin said no",
    "approval_cancelled": "Waiting approval cancelled", "withdrawal_cleared": "Big withdrawal cleared (second admin)",
    "withdrawal_clear_requested": "Asked a second admin to clear a withdrawal",
    "payment_approve_requested": "Asked a second admin to approve a payment",
    "wallet_debit_requested": "Asked a second admin for a debit",
    "pins_issue_requested": "Asked a second admin to give PINs",
    "reverse_entry_requested": "Asked a second admin for a reverse entry",
    "complaint_status": "Updated a complaint", "contact_replied": "Replied to a message",
    "doctor_request_assign": "Gave a doctor request to a doctor",
    "banner_add": "Added a banner", "banner_edit": "Changed a banner", "banner_delete": "Deleted a banner",
    "product_add": "Added a product", "product_edit": "Changed a product",
    "courier_approve": "Approved a courier payment", "courier_reject": "Rejected a courier payment",
    "courier_refunded": "Refunded a courier charge", "courier_rate": "Changed a courier charge",
    "order_packed": "Order packed", "order_shipped": "Order shipped", "order_delivered": "Order delivered",
    "order_cancelled": "Order cancelled",
}


def label(action: str) -> str:
    return LABEL.get(action) or action.replace("_", " ").capitalize()


def inr(paise: Optional[int]) -> str:
    """₹1,23,456.50 (Indian grouping; paise shown only when not zero)."""
    paise = int(paise or 0)
    sign, paise = ("-", -paise) if paise < 0 else ("", paise)
    r, p = divmod(paise, 100)
    s = str(r)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        s = ",".join(([head] if head else []) + groups) + "," + tail
    return f"{sign}₹{s}" + (f".{p:02d}" if p else "")


def _t(ts: datetime) -> str:
    return f"{ts.astimezone(IST):%d %b %I:%M %p}"


def _detail(action: str, d: Dict, target: Optional[str] = None) -> str:
    parts: List[str] = []
    if action == "setting_update":
        old, new = d.get("old"), d.get("new")
        if target in PAISE_SETTINGS and isinstance(new, int) and isinstance(old, (int, type(None))):
            old, new = inr(old), inr(new)
        if not isinstance(new, (dict, list)):
            parts.append(f"{old} -> {new}")
    if isinstance(d.get("amount"), int) and action != "approval_cancelled":
        parts.append(inr(abs(d["amount"])))
    for k in ("qty", "wallet", "type", "utr"):
        if d.get(k) not in (None, ""):
            parts.append(f"{k} {d[k]}" if k != "wallet" else f"{d[k]} wallet")
    if isinstance(d.get("from"), str) and isinstance(d.get("to"), str):
        parts.append(f"{d['from']} -> {d['to']}")
    for k in ("remark", "comment", "reason"):
        if isinstance(d.get(k), str) and d[k].strip():
            parts.append(f'"{d[k].strip()}"')
    return " · ".join(parts)[:200]


def window(day: date) -> Tuple[datetime, datetime]:
    """21:00 IST the day before -> 21:00 IST on `day`: the same 24 hours even if the job runs late."""
    end = datetime.combine(day, REPORT_AT, IST)
    return end - timedelta(days=1), end


async def build_report(day: Optional[date] = None) -> Tuple[str, str]:
    day = day or today_ist()
    start, end = window(day)
    lines: List[str] = [f"Treeway daily report: {_t(start)} to {_t(end)} (IST)", ""]

    # ---------------------------------------------------------------- withdrawals
    w = await cpo.fetch_one(
        "SELECT count(*) FILTER (WHERE created_at >= $1 AND created_at < $2) AS asked_n, "
        "coalesce(sum(amount) FILTER (WHERE created_at >= $1 AND created_at < $2), 0) AS asked, "
        "count(*) FILTER (WHERE status = 'paid' AND reviewed_at >= $1 AND reviewed_at < $2) AS paid_n, "
        "coalesce(sum(amount) FILTER (WHERE status = 'paid' AND reviewed_at >= $1 AND reviewed_at < $2), 0) AS paid, "
        "count(*) FILTER (WHERE status = 'rejected' AND reviewed_at >= $1 AND reviewed_at < $2) AS rej_n, "
        "coalesce(sum(amount) FILTER (WHERE status = 'rejected' AND reviewed_at >= $1 AND reviewed_at < $2), 0) AS rej, "
        "count(*) FILTER (WHERE status = 'pending') AS wait_n, "
        "coalesce(sum(amount) FILTER (WHERE status = 'pending'), 0) AS wait, "
        "min(created_at) FILTER (WHERE status = 'pending') AS oldest "
        "FROM withdrawals WHERE status = 'pending' OR created_at >= $1 OR reviewed_at >= $1", start, end)
    lines += ["WITHDRAWALS",
              f"  Asked:    {w['asked_n']} · {inr(w['asked'])}",
              f"  Paid:     {w['paid_n']} · {inr(w['paid'])}",
              f"  Rejected: {w['rej_n']} · {inr(w['rej'])} (money back in the wallets)",
              f"  Waiting now: {w['wait_n']} · {inr(w['wait'])}"
              + (f" · oldest asked {_t(w['oldest'])}" if w["oldest"] else "")]
    big = await cpo.fetch_all(
        "SELECT w.amount, w.utr, w.reviewed_at, u.user_code, u.full_name, a.full_name AS paid_by, "
        "c.full_name AS cleared_by FROM withdrawals w JOIN users u ON u.id = w.user_id "
        "LEFT JOIN users a ON a.id = w.reviewed_by LEFT JOIN users c ON c.id = w.cleared_by "
        "WHERE w.status = 'paid' AND w.reviewed_at >= $1 AND w.reviewed_at < $2 AND w.amount >= $3 "
        "ORDER BY w.amount DESC, w.id LIMIT 50", start, end, BIG_WITHDRAWAL)
    if big:
        lines += ["", f"  Paid {inr(BIG_WITHDRAWAL)} or more:"]
        lines += [f"  - {inr(b['amount'])} to {b['full_name']} ({b['user_code']}) · paid by {b['paid_by'] or '-'}"
                  + (f" · cleared by {b['cleared_by']}" if b["cleared_by"] else "") + f" · UTR {b['utr'] or '-'}"
                  for b in big]

    # ---------------------------------------------------------------- admins
    counts = await cpo.fetch_all(
        "SELECT u.full_name, u.user_code, a.action, count(*) AS n FROM admin_audit a JOIN users u ON u.id = a.admin_id "
        "WHERE a.created_at >= $1 AND a.created_at < $2 GROUP BY 1, 2, 3 ORDER BY 1, 2, n DESC, 3", start, end)
    lines += ["", "WHAT EACH ADMIN DID"]
    if not counts:
        lines.append("  Nothing.")
    who = None
    for c in counts:
        if (c["full_name"], c["user_code"]) != who:
            who = (c["full_name"], c["user_code"])
            lines.append(f"  {c['full_name']} ({c['user_code']}):")
        lines.append(f"    {c['n']} × {label(c['action'])}")

    rows = await cpo.fetch_all(
        "SELECT a.created_at, a.action, a.target, a.detail, u.full_name FROM admin_audit a "
        "JOIN users u ON u.id = a.admin_id WHERE a.created_at >= $1 AND a.created_at < $2 "
        "AND NOT (a.action = ANY($3::text[])) AND a.action NOT LIKE 'order\\_%' AND a.action NOT LIKE 'courier\\_%' "
        "ORDER BY a.created_at, a.id LIMIT $4", start, end, list(ROUTINE), MAX_LINES + 1)
    if rows:
        lines += ["", "IMPORTANT CHANGES, ONE BY ONE"]
        for r in rows[:MAX_LINES]:
            d = r["detail"] if isinstance(r["detail"], dict) else json.loads(r["detail"] or "{}")
            extra = _detail(r["action"], d, r["target"])
            lines.append(f"  {_t(r['created_at'])} · {r['full_name']} · {label(r['action'])}"
                         + (f" · {r['target']}" if r["target"] else "") + (f" · {extra}" if extra else ""))
        if len(rows) > MAX_LINES:
            lines.append("  ... and more: see Admin -> Audit.")
    lines += ["", "Full list: Admin -> Audit. This mail is sent every day at 9 PM."]

    subject = (f"[Treeway] Daily report {day:%d %b}: {sum(c['n'] for c in counts)} admin actions, "
               f"{w['paid_n']} withdrawals paid {inr(w['paid'])}, {w['wait_n']} waiting")
    return subject, "\n".join(lines)


async def send_daily_report(day: Optional[date] = None) -> bool:
    """Once per day: a second run (restart, two schedulers) sends nothing. True = sent."""
    from common.mailSender import send_mail
    day = day or today_ist()
    to = [x.strip() for x in os.environ.get("ALERT_EMAIL", "").split(",") if x.strip()]
    if not to or not os.environ.get("SMTP_HOST"):
        logger.warning("Daily report not sent: ALERT_EMAIL or SMTP_HOST is not set")
        return False
    key = f"report:sent:{day}"
    if not await redis_client.set(key, "1", nx=True, ex=3 * 86400):
        return False
    try:
        subject, text = await build_report(day)
    except Exception:
        await redis_client.delete(key)       # not made (e.g. DB error): a rerun may try again
        raise
    sent = 0
    for addr in to:
        try:
            await send_mail(addr, subject, text, f"<pre style=\"font-size:13px\">{html.escape(text)}</pre>")
            sent += 1
        except Exception:  # noqa: BLE001
            logger.exception("daily report mail to %s failed", addr)
    if not sent:
        await redis_client.delete(key)       # nothing went: a rerun may try again
        raise RuntimeError("Daily report: no mail could be sent")
    return True


async def catch_up_report(now: Optional[datetime] = None) -> bool:
    """On scheduler start: jobs live in memory, so a restart at 20:59 would skip today's 21:00 run. After 21:00 IST
    the report is sent now if it was not sent yet today."""
    now = (now or datetime.now(IST)).astimezone(IST)
    if now.time() < REPORT_AT:
        return False
    try:
        return await send_daily_report(now.date())
    except Exception:  # noqa: BLE001
        logger.exception("daily report catch-up failed")
        return False


if __name__ == "__main__":
    async def _show():
        print("\n\n".join(await build_report()))
        await cpo.close()
    asyncio.run(_show())
