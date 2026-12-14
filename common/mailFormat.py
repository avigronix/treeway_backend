from html import escape

OTP_PURPOSE = {
    "reset": "reset your password",
    "withdraw": "confirm your withdrawal",
    "p2p": "confirm sending money",
    "bank": "change your bank details",
    "upi": "change your UPI for withdrawals",
    "signup": "create your Treeway ID",
    "admin_email": "confirm your new email (Treeway support is changing it for you)",
}

# Why the person got this mail: transactional mails that say so are trusted more by spam filters.
WHY_LINE = ("You get this mail because an OTP was asked for your Treeway ID. "
            "If it was not you, ignore this mail; your account stays safe.")

_BOX = ('<div style="font-family:Arial,sans-serif;max-width:480px;margin:auto;padding:24px;'
        'border:1px solid #e5e7eb;border-radius:12px">')


def otp_mail(name: str, code: str, purpose: str) -> tuple[str, str]:
    """(plain text, html). The name comes from the member, so it is escaped in the html."""
    action = OTP_PURPOSE.get(purpose, "continue")
    who = name or "Member"
    text = (f"Hello {who},\n\nYour OTP to {action} is: {code}\n\n"
            "This OTP works for 5 minutes. Do not share it with anyone, not even our team.\n\n"
            f"{WHY_LINE}\n\nTreeway")
    html = f"""
    {_BOX}
      <h2 style="color:#1E5E2A;margin:0 0 12px">Treeway</h2>
      <p>Hello {escape(who)},</p>
      <p>Your OTP to {action} is:</p>
      <p style="font-size:28px;font-weight:bold;letter-spacing:6px;color:#14361B">{code}</p>
      <p>This OTP works for 5 minutes. Do not share it with anyone, not even our team.</p>
      <p style="font-size:12px;color:#6b7280">{WHY_LINE}</p>
    </div>
    """
    return text, html


def otp_subject(code: str) -> str:
    """"123456 is your Treeway OTP": the code first (as banks and big apps do), and a different subject every time,
    so many OTP mails never look like one bulk mail (Vinay, 5 Dec: OTPs went to spam)."""
    return f"{code} is your Treeway OTP"


def notice_mail(name: str, lines: list[str], link: str = "") -> tuple[str, str]:
    who = name or "Member"
    text = f"Hello {who},\n\n" + "\n".join(lines) + (f"\n\n{link}" if link else "") + "\n\nTreeway"
    body = "".join(f"<p>{escape(line)}</p>" for line in lines)
    button = (f'<p><a href="{escape(link)}" style="display:inline-block;background:#1E5E2A;color:#fff;'
              f'padding:10px 18px;border-radius:8px;text-decoration:none">Set a new password</a></p>'
              f'<p style="font-size:12px;color:#6b7280">{escape(link)}</p>') if link else ""
    html = f"""
    {_BOX}
      <h2 style="color:#1E5E2A;margin:0 0 12px">Treeway</h2>
      <p>Hello {escape(who)},</p>
      {body}{button}
    </div>
    """
    return text, html


LOGO_CID = "treeway-logo"


def welcome_mail(name: str, user_code: str, password: str, mobile: str, email: str, login_url: str) -> tuple[str, str]:
    """The joining mail (bhaiya 13 + 14 Dec): logo, ID, password, mobile, email and a Log in button. Table layout and
    inline styles only, so Gmail / Outlook show it the same. The logo is inside the mail (cid:), never fetched."""
    who = name or "Member"
    rows = [("ID", user_code), ("Password", password), ("Mobile number", mobile), ("Email ID", email)]
    text = (f"Hello {who},\n\nWelcome to TREEWAY AYURVEDA. Your ID is ready.\n\n"
            + "\n".join(f"{k}: {v}" for k, v in rows)
            + (f"\n\nLog in here: {login_url}" if login_url else "")
            + "\n\nLog in with your ID or mobile number and this password. Activate your ID to start."
            + "\nKeep this mail safe. Never share your password with anyone, not even our team.\n\nTreeway")
    cell = "padding:11px 16px;border-bottom:1px solid #E8EEE5;font-size:14px"
    table = "".join(
        f'<tr><td style="{cell};color:#56645A;width:42%">{k}</td>'
        f'<td style="{cell};color:#16241B;font-weight:bold;'
        + ("font-family:Consolas,Menlo,monospace;letter-spacing:1px;" if k == "Password" else "")
        + f'">{escape(v)}</td></tr>' for k, v in rows)
    button = (f'<tr><td align="center" style="padding:6px 28px 8px">'
              f'<a href="{escape(login_url)}" style="display:inline-block;background:#1E5E2A;color:#ffffff;'
              f'font-size:16px;font-weight:bold;text-decoration:none;padding:14px 38px;border-radius:10px;'
              f'border-bottom:3px solid #B8901C">Log in to Treeway</a></td></tr>'
              f'<tr><td align="center" style="padding:0 28px 18px;font-size:12px;color:#56645A">'
              f'{escape(login_url)}</td></tr>') if login_url else ""
    html = f"""<!DOCTYPE html><html><body style="margin:0;padding:0;background:#F3F6F1">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F3F6F1;padding:24px 10px">
<tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#ffffff;
 border-radius:16px;overflow:hidden;border:1px solid #DCE4D8;font-family:Arial,Helvetica,sans-serif">
<tr><td align="center" style="background:#FBF8EE;padding:22px 20px 16px;border-bottom:3px solid #B8901C">
 <img src="cid:{LOGO_CID}" width="170" alt="Treeway" style="display:block;width:170px;height:auto;border:0"></td></tr>
<tr><td align="center" style="background:#14361B;padding:22px 24px">
 <div style="color:#F2C94C;font-size:21px;font-weight:bold;letter-spacing:1px">Welcome to TREEWAY AYURVEDA</div>
 <div style="color:#C9DCC5;font-size:14px;margin-top:6px">Hello {escape(who)}, your ID is ready.</div></td></tr>
<tr><td style="padding:24px 28px 8px;color:#16241B;font-size:14px">Here are your login details:</td></tr>
<tr><td style="padding:0 28px 22px">
 <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
  style="border:1px solid #DCE4D8;border-radius:12px;border-collapse:separate;overflow:hidden">{table}</table></td></tr>
{button}
<tr><td style="padding:0 28px 18px;color:#3E4C42;font-size:14px;line-height:21px">
 Log in with your ID or mobile number and this password. Activate your ID to start.</td></tr>
<tr><td style="padding:0 28px 24px">
 <div style="background:#F6EDCF;border-left:4px solid #B8901C;border-radius:8px;padding:12px 14px;color:#5E4708;
  font-size:13px;line-height:19px"><b>Keep this mail safe.</b> Never share your password with anyone, not even
  our team.</div></td></tr>
<tr><td align="center" style="background:#14361B;padding:14px 20px;color:#C9DCC5;font-size:12px">
 Treeway &middot; The Power of Nature</td></tr>
</table>
<div style="max-width:520px;color:#8A968D;font-size:11px;padding:12px 10px;font-family:Arial,sans-serif">
 You get this mail because a Treeway ID was made with this email.</div>
</td></tr></table></body></html>"""
    return text, html
