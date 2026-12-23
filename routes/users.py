import asyncpg
from fastapi import BackgroundTasks

from base import *
from typing import Tuple, Union

from botGuard import check_pow, make_challenge
from common.mailSender import send_alert_mail, send_welcome_mail
from gullakEngine import UNPAID_DIRECTS_MAX, UNPAID_DIRECTS_SQL, gullak_status, new_plan_on
import alarms

from models import responses as R
from models.model import (
    BankModel,
    ChangePasswordModel,
    ForgotOtpModel,
    LoginModel,
    LinkResetModel,
    LoginOtpModel,
    ProfileModel,
    RegisterModel,
    ResetPasswordModel,
    UpiModel,
)

userApi = APIRouter()

LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 15 * 60
BANK_HOLD_HOURS = 24
ROOT_SPONSOR_CODE = "TW1000000"
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")
NEW_DEVICE_MAILS_A_DAY = 3   # per admin / doctor: never floods one inbox


def _when() -> str:
    return f"{datetime.now(IST):%d %b %Y, %I:%M %p} IST"


def device_label(ua: str) -> str:
    """'Android · Chrome' from the User-Agent, for the member's mail (no exact model, no IP)."""
    os_name = next((n for k, n in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                   ("Windows", "Windows"), ("Macintosh", "Mac"), ("CrOS", "Chromebook"),
                                   ("Linux", "Linux")) if k in ua), "Unknown device")
    browser = next((n for k, n in (("SamsungBrowser", "Samsung Internet"), ("Edg", "Edge"), ("OPR", "Opera"),
                                   ("Firefox", "Firefox"), ("FxiOS", "Firefox"), ("CriOS", "Chrome"),
                                   ("Chrome", "Chrome"), ("Safari", "Safari")) if k in ua), "")
    return f"{os_name} · {browser}" if browser else os_name


async def note_device(request: Request, user: Dict) -> bool:
    """Records the phone / browser of an ADMIN / DOCTOR login (after the OTP). True = a NEW one for someone who had
    logged in before (bhaiya 7 Dec, security #4; Vinay 8 Dec: members get no new-phone mail and no OTP). The app sends a random X-Device-Id kept on the phone; an old app without it is
    known by its User-Agent."""
    raw = request.headers.get("X-Device-Id", "")
    ua = request.headers.get("User-Agent", "")[:300]
    if not DEVICE_ID_RE.match(raw):
        raw = f"ua:{ua}"
    device = hashlib.sha256(raw.encode()).hexdigest()[:32]
    row = await cpo.fetch_one(
        "WITH had AS (SELECT EXISTS (SELECT 1 FROM login_devices WHERE user_id = $1) AS v) "
        "INSERT INTO login_devices (user_id, device, label) VALUES ($1, $2, $3) "
        "ON CONFLICT (user_id, device) DO UPDATE SET last_seen = now(), label = EXCLUDED.label "
        "RETURNING (xmax = 0) AS inserted, (SELECT v FROM had) AS had_any",
        user["id"], device, device_label(ua))
    return bool(row["inserted"] and row["had_any"])


async def _login_alert(request: Request, user: Dict, tasks: BackgroundTasks):
    if not await note_device(request, user):
        return
    key = f"newdevice:{user['id']}:{today_ist()}"
    n = await redis_client.incr(key)
    await redis_client.expire(key, 2 * 86400)
    if n > NEW_DEVICE_MAILS_A_DAY:
        return
    tasks.add_task(send_alert_mail, user["email"], user["full_name"], "New login to your Treeway ID", [
        f"Your ID {user['user_code']} was just opened on a new phone or browser "
        f"({device_label(request.headers.get('User-Agent', ''))}) on {_when()}.",
        "If this was you, you do not need to do anything.",
        "If this was not you: change your password now (Profile → Change password) and tap \"Log out from all "
        "devices\". Then call Treeway support."])


async def _find_by_login(login_id: str) -> Optional[Dict]:
    login_id = login_id.strip().upper()
    if MOBILE_RE.match(login_id):
        return await cpo.fetch_one("SELECT * FROM users WHERE mobile = $1 AND status <> 'removed'", login_id)
    return await cpo.fetch_one("SELECT * FROM users WHERE user_code = $1", login_id)


def _can_sponsor(code: str, role: str) -> bool:
    # Members, and the root company ID. Other admins' IDs are not join links (their team would earn nothing).
    return role == "USER" or code == ROOT_SPONSOR_CODE


def _public_user(u: Dict) -> Dict:
    return {
        "id": u["id"], "user_code": u["user_code"], "full_name": u["full_name"], "mobile": u["mobile"],
        "email": u["email"], "role": u["role"], "status": u["status"], "activated_at": u["activated_at"],
        "direct_count": u["direct_count"], "state": u["state"], "district": u["district"],
        "created_at": u["created_at"], "must_change_password": u["must_change_password"],
    }


# ================================================================ sponsor + register
# ₹100 plan (bhaiya 22-23 Dec): a Gullak holder who is not ₹987-active may sponsor, but may have at most this many
# directs who have not paid (no Gullak, never ₹987-activated, not removed) at a time. A ₹987-active sponsor: no limit.
SPONSOR_FULL_MSG = ("This sponsor already has 2 joined members who have not paid. When one of them buys the ₹100 "
                    "Gullak or activates the ID, the sponsor can add more.")


async def _sponsor_check(code: str, conn=None, lock: bool = False) -> Tuple[Optional[Dict], str]:
    """(sponsor, problem). problem: '' (ok), 'missing', 'inactive', 'full'. sponsor['capped'] = True for a Gullak
    holder who is not ₹987-active (2 unpaid directs at most). lock=True (inside the sign-up transaction): the
    sponsor row is locked, so two sign-ups at the same moment are counted one after the other."""
    sponsor = await cpo.fetch_one("SELECT id, full_name, status, role FROM users WHERE user_code = $1"
                                  + (" FOR UPDATE" if lock else ""), code, conn=conn)
    if not sponsor or not _can_sponsor(code, sponsor["role"]):
        return None, "missing"
    sponsor = {**dict(sponsor), "capped": False}
    if sponsor["status"] == "active":
        return sponsor, ""
    if sponsor["status"] != "inactive" or sponsor["role"] != "USER" or not await new_plan_on(conn) or \
            not await cpo.fetch_val("SELECT 1 FROM gullak_accounts WHERE user_id = $1", sponsor["id"], conn=conn):
        return sponsor, "inactive"
    sponsor["capped"] = True
    if await cpo.fetch_val(UNPAID_DIRECTS_SQL, sponsor["id"], conn=conn) >= UNPAID_DIRECTS_MAX:
        return sponsor, "full"
    return sponsor, ""


async def _inactive_msg() -> str:
    return ("This sponsor ID is not active yet. Ask them to activate or buy the ₹100 Gullak first."
            if await new_plan_on() else "This sponsor ID is not active yet. Ask them to activate first.")


@userApi.get("/users/{sponsorCode}/validate-sponsor", response_model=R.Envelope[R.SponsorCheck])
async def validate_sponsor(sponsorCode: str):
    code = sponsorCode.strip().upper()
    sponsor, problem = await _sponsor_check(code)
    if problem == "missing":
        return respond({"msg": "Sponsor ID not found.", "status": 404,
                        "data": {"sponsor_code": code, "is_valid": False, "sponsor_name": ""}})
    if problem:
        return respond({"msg": SPONSOR_FULL_MSG if problem == "full" else await _inactive_msg(), "status": 400,
                        "data": {"sponsor_code": code, "is_valid": False, "sponsor_name": sponsor["full_name"]}})
    return respond({"msg": "", "status": 200,
                    "data": {"sponsor_code": code, "is_valid": True, "sponsor_name": sponsor["full_name"]}})


@userApi.get("/users/register/challenge", response_model=R.Envelope[R.PowChallenge])
async def register_challenge():
    """Bot protection: a fresh proof-of-work challenge for the sign-up form (botGuard.py)."""
    return respond({"msg": "", "status": 200, "data": make_challenge()})


# A lost answer: the same form sent again within this time gives the same ID back (never a 409 to its own owner).
SIGNUP_REPEAT_SECONDS = 30 * 60


async def _sponsor_ok(code: str, conn=None, lock: bool = False) -> Dict:
    sponsor, problem = await _sponsor_check(code, conn, lock)
    if problem == "full":
        fail(409, SPONSOR_FULL_MSG, "SponsorFull")
    if problem:
        fail(400, "Sponsor ID is not valid or not active.")
    return sponsor


async def _mobile_taken(mobile: str) -> bool:
    return bool(await cpo.fetch_val("SELECT 1 FROM users WHERE mobile = $1 AND status <> 'removed'", mobile))


async def _same_signup_again(body: RegisterModel) -> Optional[int]:
    """The ID this exact form already made a moment ago (double tap, or the answer was lost on a slow network):
    same mobile, email and sponsor, still inactive, made in the last 30 minutes, and the same password."""
    u = await cpo.fetch_one(
        "SELECT u.id, u.password_hash FROM users u JOIN users s ON s.id = u.sponsor_id "
        "WHERE u.mobile = $1 AND u.status = 'inactive' AND lower(u.email) = lower($2) AND s.user_code = $3 "
        "AND u.created_at > now() - make_interval(secs => $4)",
        body.mobile, body.email, body.sponsor_code, SIGNUP_REPEAT_SECONDS)
    if u and await verify_password_async(body.password, u["password_hash"]):
        return u["id"]
    return None


async def _signup_done(user_id: int) -> JSONResponse:
    u = await cpo.fetch_one("SELECT * FROM users WHERE id = $1", user_id)
    return respond({"msg": "Your ID is ready. Activate it to start.", "status": 201, "data": {
        "user_code": u["user_code"], "full_name": u["full_name"], "token": create_token(u), "user": _public_user(u)}})


@userApi.post("/users/register", response_model=R.Envelope[R.SignupDone], status_code=201)
async def register(body: RegisterModel, tasks: BackgroundTasks):
    """Free sign-up (SRS 2: the ID is made as soon as the form is sent; no email OTP, Vinay 20 Oct). Makes the
    inactive ID and logs the member in. The same form again (double tap, lost answer) gives the same ID back.
    Only a NEW ID gets the welcome mail (bhaiya 13 Dec), after the answer, so a slow or failed mail never stops it."""
    await hit_limit(f"register:{body.mobile}", 5, 600)   # per mobile: 5 tries in 10 minutes
    await check_pow(body.pow_challenge, body.pow_nonce, body.website)
    sponsor = await _sponsor_ok(body.sponsor_code)
    if await _mobile_taken(body.mobile):
        again = await _same_signup_again(body)
        if again:
            return await _signup_done(again)
        fail(409, "This mobile number is already registered.")
    data = body.model_dump(include={"full_name", "mobile", "email", "state", "district"})
    data["password_hash"] = await hash_password_async(body.password)
    try:
        user_id = await _create_member(data, sponsor["id"], body.sponsor_code if sponsor["capped"] else None)
    except HTTPException as e:
        again = await _same_signup_again(body) if e.status_code == 409 else None   # the other tap won a moment ago
        if not again:
            raise
        user_id = again
    else:
        code = await cpo.fetch_val("SELECT user_code FROM users WHERE id = $1", user_id)
        tasks.add_task(send_welcome_mail, body.email, body.full_name, code, body.mobile, body.password)
    return await _signup_done(user_id)


async def _create_member(data: Dict, sponsor_id: int, capped_code: Optional[str] = None) -> int:
    """The new inactive member + upline rows + wallets. 409 if the mobile was taken meanwhile (two sign-ups with
    the same mobile: the first verified wins). capped_code: the sponsor is a Gullak holder with the 2-unpaid limit;
    it is checked again here with the sponsor locked, so sign-ups at the same moment never pass it together."""
    for _ in range(5):  # retry if the random member ID already exists
        code = new_user_code()
        try:
            async with cpo.transaction() as conn:
                if capped_code:
                    sponsor_id = (await _sponsor_ok(capped_code, conn, lock=True))["id"]
                user_id = await cpo.insertion("users", {
                    "user_code": code, "sponsor_id": sponsor_id, "full_name": data["full_name"],
                    "mobile": data["mobile"], "email": data["email"], "password_hash": data["password_hash"],
                    "state": data["state"], "district": data["district"],
                }, conn=conn)
                await cpo.execute(
                    "INSERT INTO user_uplines (user_id, level, ancestor_id) "
                    "SELECT $1::bigint, 1, $2::bigint UNION ALL "
                    "SELECT $1, level + 1, ancestor_id FROM user_uplines WHERE user_id = $2 AND level < 25",
                    user_id, sponsor_id, conn=conn,
                )
                await cpo.insertion("wallets", {"user_id": user_id}, conn=conn, returning=None)
            return user_id
        except asyncpg.UniqueViolationError as e:
            if e.constraint_name == "users_mobile_uq":
                fail(409, "This mobile number is already registered.")
            if e.constraint_name != "users_user_code_key":
                raise
    fail(500, "Could not create your ID. Please try again.")


# ================================================================ login
@userApi.post("/users/login", response_model=R.Envelope[Union[R.LoginToken, R.LoginOtpNeeded]])
async def login(body: LoginModel):
    # Per account, not per IP: a hall of members on one IP can all log in (event day).
    await hit_limit(f"login:{body.login_id.upper()}", 20)
    lock_key = f"loginfail:{body.login_id.upper()}"
    fails = int(await redis_client.get(lock_key) or 0)
    if fails >= LOGIN_MAX_FAILS:
        fail(429, "Too many wrong tries. Please try again after 15 minutes.")

    user = await _find_by_login(body.login_id)
    if not await verify_password_async(body.password, user["password_hash"] if user else None):
        fails = await redis_client.incr(lock_key)
        await redis_client.expire(lock_key, LOGIN_LOCK_SECONDS)
        await alarms.login_failed(body.login_id, user, fails, LOGIN_MAX_FAILS)
        fail(401, "Wrong ID or password.")
    if user["status"] in ("blocked", "removed"):
        fail(403, "This ID is blocked. Please contact support.", "Blocked")

    await redis_client.delete(lock_key)
    await upgrade_password_hash(user["id"], body.password, user["password_hash"])
    if user["role"] in ("ADMIN", "DOCTOR"):
        # Admins and doctors need a second step: OTP to their email (a stolen password alone is not enough).
        purpose = "admin_login" if user["role"] == "ADMIN" else "doctor_login"
        await issue_otp(purpose, user, user["email"])
        ticket = secrets.token_urlsafe(32)
        await redis_client.setex(f"adminlogin:{ticket}", OTP_TTL, f"{user['id']}:{purpose}")
        return respond({"msg": "OTP sent to your email.", "status": 200,
                        "data": {"otp_required": True, "login_ticket": ticket, "email": mask_email(user["email"])}})
    return respond({"msg": "Logged in.", "status": 200,
                    "data": {"token": create_token(user), "user": _public_user(user)}})


@userApi.post("/users/login/otp", response_model=R.Envelope[R.LoginToken])
async def login_otp(body: LoginOtpModel, request: Request, tasks: BackgroundTasks):
    """Second step of the admin / doctor login."""
    ticket = await redis_client.get(f"adminlogin:{body.login_ticket}")
    if not ticket:
        fail(401, "Login has expired. Please log in again.")
    user_id, _, purpose = ticket.partition(":")
    await check_otp(purpose, int(user_id), body.otp)
    await redis_client.delete(f"adminlogin:{body.login_ticket}")
    user = await cpo.fetch_one("SELECT * FROM users WHERE id = $1", int(user_id))
    if user["status"] in ("blocked", "removed"):
        fail(403, "This ID is blocked. Please contact support.", "Blocked")
    await _login_alert(request, user, tasks)
    return respond({"msg": "Logged in.", "status": 200,
                    "data": {"token": create_token(user), "user": _public_user(user)}})


@userApi.post("/users/logout-all", response_model=R.Envelope[R.NoData])
async def logout_all(user=Depends(tokenRequired(allowDoctor=True, beforeNewPassword=True))):
    """Ends the session on every device."""
    await cpo.execute("UPDATE users SET token_version = token_version + 1 WHERE id = $1", user["id"])
    await forget_auth_user(user["id"])
    return respond({"msg": "Logged out from all devices.", "status": 200})


# ================================================================ passwords
@userApi.post("/users/forgot-password/otp", response_model=R.Envelope[R.MaskedEmail])
async def forgot_password_otp(body: ForgotOtpModel):
    """Member ID only (not mobile). Shows the masked email so the member knows where to look (Vinay, 14 Oct).
    Limits: 5 a member ID per 10 minutes, 60s resend gap, 5 min expiry, 5 wrong tries."""
    await hit_limit(f"forgot:{body.user_code}", 5, 600)
    user = await cpo.fetch_one("SELECT id, full_name, email, status FROM users WHERE user_code = $1", body.user_code)
    if not user or user["status"] == "removed":
        fail(404, "Member ID not found.")
    if user["status"] == "blocked":
        fail(403, "This ID is blocked. Please contact support.", "Blocked")
    await issue_otp("reset", user, user["email"])
    return respond({"msg": "OTP sent to your email.", "status": 200, "data": {"email": mask_email(user["email"])}})


@userApi.post("/users/forgot-password/reset", response_model=R.Envelope[R.NoData])
async def reset_password(body: ResetPasswordModel):
    user = await cpo.fetch_one("SELECT id, user_code, mobile FROM users WHERE user_code = $1", body.user_code)
    if not user:
        fail(400, "OTP has expired. Please ask for a new one.")
    await check_otp("reset", user["id"], body.otp)
    await cpo.execute("UPDATE users SET password_hash = $2, token_version = token_version + 1, must_change_password = FALSE WHERE id = $1",
                      user["id"], await hash_password_async(body.new_password))
    await forget_auth_user(user["id"])
    await redis_client.delete(f"loginfail:{user['user_code']}", f"loginfail:{user['mobile']}")
    return respond({"msg": "Password changed. Please log in.", "status": 200})


@userApi.post("/users/password-reset/link", response_model=R.Envelope[R.NoData])
async def reset_password_by_link(body: LinkResetModel):
    """The link the admin sent ('Send password reset'): works once, for 24 hours; ends every session."""
    uid = await take_once(f"pwreset:{body.token}")
    if not uid:
        fail(400, "This link has expired or was already used. Ask Treeway support for a new one.", "LinkExpired")
    user = await cpo.fetch_one("SELECT id, user_code, mobile, email, status FROM users WHERE id = $1", int(uid))
    if user["status"] in ("blocked", "removed"):
        fail(403, "This ID is blocked. Please contact support.", "Blocked")
    await cpo.execute("UPDATE users SET password_hash = $2, token_version = token_version + 1, must_change_password = FALSE WHERE id = $1",
                      user["id"], await hash_password_async(body.new_password))
    await forget_auth_user(user["id"])
    await redis_client.delete(f"pwreset:user:{user['id']}", f"loginfail:{user['user_code']}",
                              f"loginfail:{user['mobile']}", f"devotp:{user['email'].lower()}:reset_link")
    return respond({"msg": "Password changed. Please log in.", "status": 200})


@userApi.post("/users/change-password", response_model=R.Envelope[R.TokenOnly])
async def change_password(body: ChangePasswordModel, user=Depends(tokenRequired(allowDoctor=True, beforeNewPassword=True))):
    row = await cpo.fetch_one("SELECT * FROM users WHERE id = $1", user["id"])
    if not await verify_password_async(body.old_password, row["password_hash"]):
        fail(400, "Old password is wrong.")
    if body.old_password == body.new_password:
        fail(400, "New password must be different.")
    await cpo.execute("UPDATE users SET password_hash = $2, token_version = token_version + 1, "
                      "must_change_password = FALSE WHERE id = $1", user["id"], await hash_password_async(body.new_password))
    await forget_auth_user(user["id"])
    row["token_version"] += 1
    row["must_change_password"] = False
    return respond({"msg": "Password changed.", "status": 200, "data": {"token": create_token(row)}})


# ================================================================ profile + bank
@userApi.get("/users/me", response_model=R.Envelope[R.Me])
async def me(user=Depends(tokenRequired(allowDoctor=True, beforeNewPassword=True))):
    row = await cpo.fetch_one(
        "SELECT u.*, s.user_code AS sponsor_code, s.full_name AS sponsor_name "
        "FROM users u LEFT JOIN users s ON s.id = u.sponsor_id WHERE u.id = $1", user["id"])
    data = _public_user(row)
    data.update({
        "sponsor_code": row["sponsor_code"], "sponsor_name": row["sponsor_name"],
        "pan": row["pan"], "bank_holder": row["bank_holder"], "bank_account": mask_account(row["bank_account"]),
        "bank_ifsc": row["bank_ifsc"], "bank_branch": row["bank_branch"], "bank_updated_at": row["bank_updated_at"],
        "upi_id": row["upi_id"], "upi_qr": row["upi_qr"], "upi_updated_at": row["upi_updated_at"],
    })
    gk = await gullak_status(row)
    # The join link: ₹987-active, or (₹100 plan on) a Gullak holder (bhaiya 23 Dec: the Gullak opens the link).
    can_refer = row["role"] == "USER" and (row["status"] == "active" or gk["holder"])
    data["referral_link"] = f"{os.environ.get('FRONTEND_URL', '')}/join/{row['user_code']}" if can_refer else None
    data["gullak"] = gk
    return respond({"msg": "", "status": 200, "data": data})


async def _send_change_otp(purpose: str, user_id: int):
    """OTP for a sensitive change always goes to the CURRENT email (a stolen login cannot redirect it)."""
    u = await cpo.fetch_one("SELECT id, full_name, email FROM users WHERE id = $1", user_id)
    await issue_otp(purpose, u, u["email"])
    return respond({"msg": "OTP sent to your email.", "status": 200, "data": {"email": mask_email(u["email"])}})


@userApi.post("/users/email-change/otp", response_model=R.Envelope[R.MaskedEmail])
async def email_change_otp(user=Depends(tokenRequired(allowDoctor=True))):
    return await _send_change_otp("email_change", user["id"])


@userApi.patch("/users/me", response_model=R.Envelope[R.NoData])
async def update_profile(body: ProfileModel, user=Depends(tokenRequired(allowDoctor=True))):
    data = {k: v for k, v in body.model_dump(exclude={"otp"}).items() if v is not None}
    if not data:
        fail(400, "Nothing to update.")
    # bhaiya, 6 Dec: a member's name is changed only by the admin (Admin -> member -> Edit name).
    if "full_name" in data and user["role"] == "USER":
        current = await cpo.fetch_val("SELECT full_name FROM users WHERE id = $1", user["id"])
        if " ".join(data["full_name"].split()) != current:
            fail(403, "Your name can be changed only by Treeway support. Please contact them.", "Forbidden")
        data.pop("full_name")
        if not data:
            fail(400, "Nothing to update.")
    if "email" in data:
        data["email"] = data["email"].lower()
        current = await cpo.fetch_val("SELECT email FROM users WHERE id = $1", user["id"])
        if data["email"] != current:
            if not body.otp:
                fail(400, "Enter the OTP sent to your current email to change the email.")
            await check_otp("email_change", user["id"], body.otp)
    await cpo.updating("users", {"id": user["id"]}, data)
    await forget_auth_user(user["id"])
    return respond({"msg": "Profile updated.", "status": 200})


async def _change_alert(tasks: BackgroundTasks, user_id: int, subject: str, lines: list):
    u = await cpo.fetch_one("SELECT user_code, full_name, email FROM users WHERE id = $1", user_id)
    tasks.add_task(send_alert_mail, u["email"], u["full_name"], subject, [
        lines[0].replace("{code}", u["user_code"]), *lines[1:],
        f"Withdrawals stay paused for {BANK_HOLD_HOURS} hours, for your safety.",
        "If you did not do this, change your password now and call Treeway support at once."])


@userApi.post("/users/bank-detail/otp", response_model=R.Envelope[R.MaskedEmail])
async def bank_detail_otp(user=Depends(tokenRequired())):
    return await _send_change_otp("bank", user["id"])


@userApi.put("/users/bank-detail", response_model=R.Envelope[R.NoData])
async def bank_detail(body: BankModel, tasks: BackgroundTasks, user=Depends(tokenRequired())):
    """Needs an email OTP, and stops withdrawals for 24 hours (safety if a password is stolen). The member gets a
    mail (bhaiya 7 Dec, security #4)."""
    await check_otp("bank", user["id"], body.otp)
    await cpo.updating("users", {"id": user["id"]}, {**body.model_dump(exclude={"otp"}), "bank_updated_at": now_utc()})
    await _change_alert(tasks, user["id"], "Your Treeway bank details were changed", [
        "The bank account for withdrawals on your ID {code} was changed to account "
        f"{mask_account(body.bank_account)} "
        f"(IFSC {body.bank_ifsc}) on {_when()}."])
    return respond({"msg": f"Bank details saved. Withdrawals open after {BANK_HOLD_HOURS} hours.", "status": 200})


@userApi.post("/users/upi-detail/otp", response_model=R.Envelope[R.MaskedEmail])
async def upi_detail_otp(user=Depends(tokenRequired())):
    return await _send_change_otp("upi", user["id"])


@userApi.put("/users/upi-detail", response_model=R.Envelope[R.NoData])
async def upi_detail(request: Request, tasks: BackgroundTasks, user=Depends(tokenRequired())):
    """UPI ID and / or QR picture for withdrawals (Vinay, 4 Dec). Multipart: upi_id, pan (if none saved), otp, qr,
    qr_remove=1. Needs an email OTP; like the bank, withdrawals pause 24 hours after it (bhaiya 7 Dec). Both empty =
    UPI removed.
    An old QR file is kept: a withdrawal asked before the change still shows the QR it was asked with."""
    data, form = await read_form(request, UpiModel)
    qr_file = form.get("qr")
    if not data["pan"] and not await cpo.fetch_val("SELECT pan FROM users WHERE id = $1", user["id"]):
        fail(400, "Enter your PAN (needed for tax).")
    await check_otp("upi", user["id"], data["otp"])
    qr = await save_upload(qr_file if hasattr(qr_file, "filename") else None, "payout_qr", required=False,
                           images_only=True)
    async with cpo.transaction() as conn:
        current = await cpo.fetch_val("SELECT upi_qr FROM users WHERE id = $1 FOR UPDATE", user["id"], conn=conn)
        new_qr = qr or (None if data["qr_remove"] == "1" else current)
        await cpo.execute("UPDATE users SET upi_id = $2, upi_qr = $3, pan = coalesce($4, pan), upi_updated_at = now() "
                          "WHERE id = $1",
                          user["id"], data["upi_id"] or None, new_qr, data["pan"], conn=conn)
    msg = "UPI details saved." if data["upi_id"] or new_qr else "UPI details removed."
    what = (f"changed to UPI ID {data['upi_id']}" if data["upi_id"] else "changed") if data["upi_id"] or new_qr \
        else "removed"
    await _change_alert(tasks, user["id"], "Your Treeway UPI details were changed", [
        "The UPI details for withdrawals on your ID {code} were " + f"{what} on {_when()}."
        + (" A new QR picture was saved." if qr else "")])
    return respond({"msg": msg, "status": 200})


@userApi.get("/users/mobile-check/{mobile}", response_model=R.Envelope[R.MobileCheck])
async def mobile_check(mobile: str):
    """Sign-up form: 'This number is already used' while typing (rate limited in main.py)."""
    if not MOBILE_RE.match(mobile):
        fail(400, "Enter a valid 10 digit mobile number.")
    used = await cpo.fetch_val("SELECT EXISTS (SELECT 1 FROM users WHERE mobile = $1 AND status <> 'removed')", mobile)
    return respond({"msg": "This number is already used." if used else "", "status": 200, "data": {"available": not used}})


# ================================================================ team
PENDING_ACTIVATION = ("EXISTS (SELECT 1 FROM payment_requests p WHERE p.user_id = m.id AND p.purpose = 'activation' "
                      "AND p.status = 'pending')")


@userApi.get("/users/team-summary", response_model=R.Envelope[R.TeamSummary])
async def team_summary(user=Depends(tokenRequired())):
    """A member who is not ₹987-active sees only their directs and the counts (bhaiya 23 Dec, ₹100 plan)."""
    only = user["status"] != "active"
    deep = " AND u.level = 1" if only else ""
    row = await cpo.fetch_one(
        f"""
        SELECT count(*) FILTER (WHERE u.level = 1)                         AS directs,
               count(*) FILTER (WHERE u.level = 1 AND m.status = 'active') AS active_directs,
               count(*)                                                    AS team,
               count(*) FILTER (WHERE m.status = 'active')                 AS active_team,
               count(*) FILTER (WHERE m.status = 'inactive')               AS inactive_team,
               count(*) FILTER (WHERE m.status = 'inactive' AND {PENDING_ACTIVATION}) AS payment_waiting
        FROM user_uplines u JOIN users m ON m.id = u.user_id
        WHERE u.ancestor_id = $1 AND m.status <> 'removed'{deep}
        """, user["id"])
    levels = await cpo.fetch_all(
        "SELECT u.level, count(*) AS total, count(*) FILTER (WHERE m.status = 'active') AS active "
        "FROM user_uplines u JOIN users m ON m.id = u.user_id "
        f"WHERE u.ancestor_id = $1 AND m.status <> 'removed'{deep} GROUP BY u.level ORDER BY u.level", user["id"])
    return respond({"msg": "", "status": 200, "data": {**row, "levels": levels, "only_directs": only}})


@userApi.get("/users/team-members", response_model=R.Envelope[R.Page[R.TeamMember]])
async def team_members(level: Optional[int] = Query(None, ge=1, le=25),
                       status: Optional[str] = Query(None, pattern="^(active|inactive)$"),
                       search: Optional[str] = Query(None, max_length=40),
                       cursor: Optional[str] = Query(None, max_length=200), page: int = 1, limit: int = 20, user=Depends(tokenRequired())):
    """No level = all 25 levels (e.g. 'my inactive team' on the PIN screen).
    team_size = that member's active team at full depth, from last night's rank job (a live count per row was
    too slow for big teams: 2 s for a leader with 33,000 people)."""
    if user["status"] != "active":
        level = 1   # not ₹987-active: only my directs (bhaiya 23 Dec)
    data = await team_page(user["id"], level, status, search, cursor, page, limit)
    return respond({"msg": "", "status": 200, "data": data})


async def team_page(uid: int, level: Optional[int], status: Optional[str], search: Optional[str],
                    cursor: Optional[str], page: int, limit: int) -> Dict:
    """Also used by the admin's member page (Team tab)."""
    # Mobile only for a DIRECT (level 1), so the sponsor can call the person who joined by their link; never
    # for deeper levels (bhaiya 16 Dec).
    sql = ("SELECT m.user_code, m.full_name, m.status, m.direct_count, m.created_at, m.activated_at, u.level, "
           "CASE WHEN u.level = 1 THEN m.mobile END AS mobile, m.id AS _k, "
           "s.user_code AS sponsor_code, "
           "EXISTS (SELECT 1 FROM gullak_accounts g WHERE g.user_id = m.id) AS has_gullak, "
           "coalesce(rs.active_team, 0) AS team_size, "
           f"{PENDING_ACTIVATION} AS payment_pending "
           "FROM user_uplines u JOIN users m ON m.id = u.user_id LEFT JOIN users s ON s.id = m.sponsor_id "
           "LEFT JOIN user_rank_stats rs ON rs.user_id = m.id "
           "WHERE u.ancestor_id = $1 AND m.status <> 'removed'")
    args: List[Any] = [uid]
    if level:
        args.append(level)
        sql += f" AND u.level = ${len(args)}"
    if status:
        args.append(status)
        sql += f" AND m.status = ${len(args)}"
    if search:
        args.append(f"%{search.strip()}%")
        sql += f" AND (m.user_code ILIKE ${len(args)} OR m.full_name ILIKE ${len(args)})"
    return await cpo.paginate(sql, *args, page=page, limit=limit, cursor=cursor)  # newest first (id order = join order)


@userApi.get("/users/top-sponsors", response_model=R.Envelope[List[R.TopSponsor]])
async def top_sponsors(user=Depends(tokenRequired())):
    """Team screen 'Top sponsors · most joins this month' (Vinay, 15 Oct): only people in MY downline
    (25 levels), top 5 by IDs they got activated this month. Never a company-wide list. Not ₹987-active: none
    (only my directs are shown to me, bhaiya 23 Dec)."""
    if user["status"] != "active":
        return respond({"msg": "", "status": 200, "data": []})
    rows = await cpo.fetch_all(
        "SELECT s.user_code, s.full_name, count(*) AS joins FROM users j "
        "JOIN user_uplines d ON d.user_id = j.sponsor_id AND d.ancestor_id = $1 "
        "JOIN users s ON s.id = j.sponsor_id "
        "WHERE j.activated_at >= $2 AND j.role = 'USER' GROUP BY s.id, s.user_code, s.full_name "
        "ORDER BY joins DESC, s.id LIMIT 5", user["id"], period_start("month"))
    return respond({"msg": "", "status": 200, "data": rows})


@userApi.get("/users/member/{userCode}", response_model=R.Envelope[R.MemberLookup])
async def member_lookup(userCode: str, user=Depends(tokenRequired())):
    """Name check before sending P2P / PINs / PIN activation."""
    row = await cpo.fetch_one(
        "SELECT m.id, m.user_code, m.full_name, m.status, m.created_at FROM users m "
        "WHERE m.user_code = $1 AND m.status <> 'removed'", userCode.strip().upper())
    if not row:
        fail(404, "Member not found.")
    row["my_level"] = await downline_level(user["id"], row["id"])   # any depth (bhaiya, 16 Oct)
    row["my_upline_level"] = await downline_level(row["id"], user["id"])   # I am this many levels below them
    row["is_my_sponsor"] = row["id"] == user["sponsor_id"]
    row.pop("id")
    return respond({"msg": "", "status": 200, "data": row})
