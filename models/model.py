import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

MOBILE_RE = re.compile(r"^[6-9]\d{9}$")
IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
UPI_RE = re.compile(r"^[A-Za-z0-9.\-_]{2,64}@[A-Za-z][A-Za-z0-9]{1,30}$")   # name@bank (company and members)
UTR_RE = re.compile(r"^[A-Za-z0-9]{6,30}$")   # a bank UTR the admin types (NEFT / RTGS can be longer)
# A member's payment is a UPI payment to the company: its UTR (UPI Ref No) is always 12 digits (Vinay, 1 Nov).
UPI_UTR_RE = re.compile(r"^[0-9]{12}$")   # not \d: that also takes other scripts' digits (४१२…)
UPI_UTR_ERROR = "The UTR has 12 digits (like 412345678901). Find it in your UPI app's payment details."
CODE_RE = re.compile(r"^TW\d{7}$")


def _strip(v):
    return v.strip() if isinstance(v, str) else v


def _upi_utr(v: str) -> str:
    """12 digits; spaces (as some apps show it: 4123 4567 8901) are removed."""
    v = re.sub(r"\s+", "", v)
    if not UPI_UTR_RE.match(v):
        raise ValueError(UPI_UTR_ERROR)
    return v


class Clean(BaseModel):
    """Trims every text field."""

    @model_validator(mode="before")
    @classmethod
    def _trim(cls, data):
        if isinstance(data, dict):
            return {k: _strip(v) for k, v in data.items()}
        return data


def _password(v: str) -> str:
    if len(v) < 8 or not re.search(r"[A-Za-z]", v) or not re.search(r"\d", v):
        raise ValueError("Use at least 8 characters with letters and numbers.")
    if len(v) > 64:
        raise ValueError("Password is too long.")
    return v


def _member_code(v: str) -> str:
    v = v.upper()
    if not CODE_RE.match(v):
        raise ValueError("Enter a valid member ID like TW1234567.")
    return v


# ================================================================ users
class RegisterModel(Clean):
    sponsor_code: str
    full_name: str = Field(min_length=2, max_length=80)
    mobile: str
    email: EmailStr
    password: str
    confirm_password: str
    # No date of birth (bhaiya, 16 Oct): an old app that still sends `dob` is fine, it is ignored.
    # State and district are required (Q2, Vinay 16 Oct).
    state: str = Field(min_length=2, max_length=60)
    district: str = Field(min_length=2, max_length=60)
    # Bot protection (botGuard.py): the challenge from GET /users/register/challenge and the phone's answer.
    pow_challenge: Optional[str] = Field(None, max_length=120)
    pow_nonce: Optional[str] = Field(None, max_length=20)
    website: Optional[str] = Field(None, max_length=200, description="Must stay empty (spam trap)")

    _sp = field_validator("sponsor_code")(_member_code)
    _pw = field_validator("password")(_password)

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not MOBILE_RE.match(v):
            raise ValueError("Enter a valid 10 digit mobile number.")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return v.lower()

    @model_validator(mode="after")
    def _match(self):
        if self.password != self.confirm_password:
            raise ValueError("Passwords do not match.")
        return self


class LoginModel(Clean):
    login_id: str = Field(min_length=3, max_length=20, description="Member ID or mobile")
    password: str = Field(min_length=1, max_length=64)


class LoginOtpModel(Clean):
    login_ticket: str = Field(min_length=20, max_length=100)
    otp: str = Field(min_length=6, max_length=6)


class ForgotOtpModel(Clean):
    user_code: str  # Member ID only, not mobile

    _c = field_validator("user_code")(_member_code)


class ResetPasswordModel(Clean):
    user_code: str
    otp: str = Field(min_length=6, max_length=6)
    new_password: str

    _c = field_validator("user_code")(_member_code)
    _pw = field_validator("new_password")(_password)


class ChangePasswordModel(Clean):
    old_password: str
    new_password: str

    _pw = field_validator("new_password")(_password)


class BankModel(Clean):
    bank_holder: str = Field(min_length=2, max_length=80)
    bank_account: str
    bank_ifsc: str
    bank_branch: Optional[str] = Field(None, max_length=80)
    pan: str
    otp: str = Field(min_length=6, max_length=6)

    @field_validator("bank_account")
    @classmethod
    def _acc(cls, v):
        if not re.fullmatch(r"\d{9,18}", v):
            raise ValueError("Enter a valid account number.")
        return v

    @field_validator("bank_ifsc")
    @classmethod
    def _ifsc(cls, v):
        v = v.upper()
        if not IFSC_RE.match(v):
            raise ValueError("Enter a valid IFSC code.")
        return v

    @field_validator("pan")
    @classmethod
    def _pan(cls, v):
        v = v.upper()
        if not PAN_RE.match(v):
            raise ValueError("Enter a valid PAN like ABCDE1234F.")
        return v


class UpiModel(Clean):
    """Text part of PUT /users/upi-detail (multipart: the QR picture comes as `qr`)."""
    upi_id: str = Field("", max_length=100)
    pan: Optional[str] = None   # only needed when no PAN is saved yet (the form shows it then)
    qr_remove: Optional[str] = None
    otp: str = Field(min_length=6, max_length=6)

    @field_validator("upi_id")
    @classmethod
    def _upi(cls, v):
        v = "".join(v.split()).lower()
        if v and not UPI_RE.match(v):
            raise ValueError("UPI ID looks wrong (example: name@okaxis).")
        return v

    @field_validator("pan")
    @classmethod
    def _pan(cls, v):
        if not v:
            return None
        v = v.strip().upper()
        if not PAN_RE.match(v):
            raise ValueError("Enter a valid PAN like ABCDE1234F.")
        return v


class ProfileModel(Clean):
    full_name: Optional[str] = Field(None, min_length=2, max_length=80)
    email: Optional[EmailStr] = None
    state: Optional[str] = Field(None, max_length=60)
    district: Optional[str] = Field(None, max_length=60)
    otp: Optional[str] = Field(None, min_length=6, max_length=6)  # needed only to change the email


# ================================================================ money in
class PaymentRequestModel(Clean):
    """Form fields of a UTR request (receipt comes as a file)."""
    purpose: Literal["activation", "fund", "pins", "gullak"]
    amount: Optional[str] = None        # only for 'fund' (₹)
    pin_qty: int = Field(0, ge=0, le=500)
    utr: str
    note: Optional[str] = Field(None, max_length=300)

    @field_validator("utr")
    @classmethod
    def _utr(cls, v):
        return _upi_utr(v)

    @model_validator(mode="after")
    def _purpose(self):
        if self.purpose == "pins" and self.pin_qty < 1:
            raise ValueError("Choose how many PINs to buy.")
        if self.purpose == "fund" and not self.amount:
            raise ValueError("Enter the amount you paid.")
        return self


class ReviewModel(Clean):
    action: Literal["approve", "reject"]
    remark: Optional[str] = Field(None, max_length=300)

    @model_validator(mode="after")
    def _remark(self):
        if self.action == "reject" and not self.remark:
            raise ValueError("Write the reason for rejecting.")
        return self


# ================================================================ money out
class WithdrawModel(Clean):
    amount: float = Field(gt=0)
    otp: str = Field(min_length=6, max_length=6)


class WithdrawReviewModel(Clean):
    action: Literal["paid", "reject"]
    utr: Optional[str] = None
    remark: Optional[str] = Field(None, max_length=300)

    @model_validator(mode="after")
    def _check(self):
        if self.action == "paid":
            if not self.utr or not UTR_RE.match(self.utr.upper()):
                raise ValueError("Enter the bank UTR of the payment.")
            self.utr = self.utr.upper()
        if self.action == "reject" and not self.remark:
            raise ValueError("Write the reason for rejecting.")
        return self


class P2PModel(Clean):
    to_code: str
    amount: float = Field(gt=0)
    otp: str = Field(min_length=6, max_length=6)

    _c = field_validator("to_code")(_member_code)


class AdminDebitModel(Clean):
    user_code: str
    wallet: Literal["income", "fund", "product"]
    amount: float = Field(gt=0)
    comment: str = Field(min_length=3, max_length=300)

    _c = field_validator("user_code")(_member_code)


# ================================================================ PINs
class PinTransferModel(Clean):
    to_code: str
    qty: int = Field(ge=1, le=500)

    _c = field_validator("to_code")(_member_code)


class PinActivateModel(Clean):
    user_code: str

    _c = field_validator("user_code")(_member_code)


class PinBuyModel(Clean):
    qty: int = Field(ge=1, le=500)


class AdminPinIssueModel(Clean):
    user_code: str
    qty: int = Field(ge=1, le=500)
    remark: str = Field(min_length=3, max_length=300)

    _c = field_validator("user_code")(_member_code)


# ================================================================ complaints
class ComplaintModel(Clean):
    category_id: int
    incident: Dict[str, Any] = {}
    suspect: Dict[str, Any] = {}
    complainant: Dict[str, Any] = {}
    share_with_agencies: bool = False
    submit: bool = False

    @field_validator("incident", "suspect", "complainant")
    @classmethod
    def _small_flat(cls, v):
        """Form answers only: at most 30 fields of short text / number / yes-no (no huge or nested JSON)."""
        if len(v) > 30:
            raise ValueError("Too many fields.")
        for k, x in v.items():
            if len(str(k)) > 40 or not (x is None or isinstance(x, (str, int, float, bool))):
                raise ValueError("Each answer must be short text, a number or yes / no.")
            if isinstance(x, str) and len(x) > 2000:
                raise ValueError("An answer is too long (2,000 letters at most).")
        return v


class ComplaintStatusModel(Clean):
    status: Literal["Submitted", "In Process", "Resolved", "Closed", "Rejected"]
    remarks: Optional[str] = Field(None, max_length=1000)


class CategoryModel(Clean):
    name: str = Field(min_length=2, max_length=80)
    is_active: bool = True


# ================================================================ admin
class SettingModel(BaseModel):
    key: str = Field(min_length=2, max_length=60)
    value: Any


class VideoItemModel(Clean):
    slot: int = Field(ge=1, le=10)
    platform: Literal["youtube", "facebook", "instagram"]
    url: str = Field(min_length=10, max_length=500)
    title: str = Field(min_length=2, max_length=120)


class VideoLinkModel(Clean):
    """One video of a day; its number is its place in the list."""
    model_config = ConfigDict(extra="forbid")
    platform: Literal["youtube", "facebook", "instagram"]
    url: str = Field(min_length=10, max_length=500)
    title: str = Field(min_length=2, max_length=120)


class DayVideosModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    videos: Optional[List[VideoLinkModel]] = Field(
        None, max_length=10, description="The day's whole list, in order (empty = none; left out = unchanged)")
    start_time: Optional[time] = Field(None, description="IST, HH:MM; when the day's videos go live (none = 12:00 AM)")
    version: Optional[str] = Field(None, max_length=200,
                                   description="From GET /admin/videos: refused (409) if the day changed since")

    @field_validator("start_time")
    @classmethod
    def _minutes(cls, v):
        return v.replace(second=0, microsecond=0, tzinfo=None) if v else v


class GullakBuyModel(Clean):
    wallet: Literal["income", "fund"]


class GullakNewPlanModel(Clean):
    confirm: Literal["START"]   # the admin types START: the ₹100 plan switch is once, never back


class GullakDepositModel(Clean):
    amount: float = Field(gt=0, le=10_000_000)


class ReverseModel(Clean):
    ledger_id: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=300)


class AdminCreateModel(Clean):
    full_name: str = Field(min_length=2, max_length=80)
    mobile: str
    email: EmailStr
    password: str

    _pw = field_validator("password")(_password)

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not MOBILE_RE.match(v):
            raise ValueError("Enter a valid 10 digit mobile number.")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return v.lower()


class MemberStatusModel(Clean):
    action: Literal["block", "unblock"]
    remark: str = Field(min_length=3, max_length=300)


class AdminRemarkModel(Clean):
    remark: str = Field(min_length=3, max_length=300)


class AdminSetPasswordModel(AdminRemarkModel):
    """The admin types the new password (same rules as the member's own); the member must change it at login."""
    new_password: str

    _pw = field_validator("new_password")(_password)


class AdminNameModel(AdminRemarkModel):
    """bhaiya, 6 Dec: the admin can correct a member's name (the member can still change it in Profile)."""
    full_name: str = Field(min_length=2, max_length=80)

    @field_validator("full_name")
    @classmethod
    def _name(cls, v):
        v = " ".join(v.split())
        if len(v) < 2:
            raise ValueError("Enter the full name.")
        return v


class AdminMobileModel(AdminRemarkModel):
    mobile: str

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not MOBILE_RE.match(v):
            raise ValueError("Enter a valid 10 digit mobile number.")
        return v


class AdminEmailOtpModel(Clean):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        return v.lower()


class AdminEmailModel(AdminRemarkModel, AdminEmailOtpModel):
    otp: str = Field(min_length=6, max_length=6)


class LinkResetModel(Clean):
    token: str = Field(min_length=20, max_length=100)
    new_password: str

    _pw = field_validator("new_password")(_password)


class IdsModel(BaseModel):
    ids: List[int] = Field(min_length=1, max_length=200)


class DevOtpGapModel(Clean):
    # Plain text, not EmailStr: the e2e admin's own address (admin@e2e.local) is a "reserved" domain (FE #6).
    email: str = Field(min_length=3, max_length=120)
    purpose: str = Field(min_length=2, max_length=30)


class DevEmailModel(Clean):
    email: str = Field(min_length=3, max_length=120)


class DevCodeModel(Clean):
    user_code: str

    _c = field_validator("user_code")(_member_code)



# ================================================================ shop
class OrderItemModel(BaseModel):
    product_id: int = Field(gt=0)
    qty: int = Field(ge=1, le=50)


class OrderPreviewModel(BaseModel):
    """Checkout: which wallets will pay for these products (the order itself checks again)."""
    items: List[OrderItemModel] = Field(min_length=1, max_length=20)

    @field_validator("items")
    @classmethod
    def _once(cls, v):
        if len({i.product_id for i in v}) != len(v):
            raise ValueError("Each product once (use qty).")
        return v


class OrderUtrModel(Clean):
    courier_utr: str

    @field_validator("courier_utr")
    @classmethod
    def _utr(cls, v):
        return _upi_utr(v)


class CourierRefundModel(Clean):
    """The admin sent the delivery money back from the bank: a bank UTR, not a member's UPI one."""
    courier_utr: str

    @field_validator("courier_utr")
    @classmethod
    def _utr(cls, v):
        v = v.upper()
        if not UTR_RE.match(v):
            raise ValueError("Enter a valid UTR / transaction ID.")
        return v


class OrderFormModel(OrderUtrModel):
    items: List[OrderItemModel]
    prescription_id: Optional[int] = Field(None, gt=0, description="'Order this medicine': products must be on it")
    name: str = Field(min_length=2, max_length=80)
    mobile: str
    address: str = Field(min_length=10, max_length=300)
    pincode: str

    @field_validator("items", mode="before")
    @classmethod
    def _items(cls, v):
        import json
        items = json.loads(v) if isinstance(v, str) else v
        if not isinstance(items, list) or not 1 <= len(items) <= 20:
            raise ValueError("Add 1 to 20 products.")
        if len({i.get("product_id") for i in items}) != len(items):
            raise ValueError("Each product once (use qty).")
        return items

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not MOBILE_RE.match(v):
            raise ValueError("Enter a valid 10 digit mobile number.")
        return v

    @field_validator("pincode")
    @classmethod
    def _pin(cls, v):
        if not re.fullmatch(r"[1-9]\d{5}", v):
            raise ValueError("Enter a valid 6 digit PIN code.")
        return v


class OrderCancelModel(Clean):
    reason: Optional[str] = Field(None, max_length=300)


class OrderStatusModel(Clean):
    status: Literal["packed", "shipped", "delivered", "cancelled"]
    remark: Optional[str] = Field(None, max_length=300)
    courier_name: Optional[str] = Field(None, max_length=60)
    tracking_no: Optional[str] = Field(None, max_length=60)

    @model_validator(mode="after")
    def _remark(self):
        if self.status == "cancelled" and not self.remark:
            raise ValueError("Write the reason for cancelling.")
        return self


class CourierReviewModel(ReviewModel):
    pass


class CourierRateModel(BaseModel):
    rate: Optional[float] = Field(None, ge=0, le=5000, description="₹; null = use the state rate")


class ProductFormModel(Clean):
    name: str = Field(min_length=2, max_length=120)
    description: Optional[str] = Field(None, max_length=2000)
    category: Optional[str] = Field(None, max_length=60)
    mrp: str
    stock: int = Field(0, ge=0, le=1_000_000)
    is_active: bool = True


class ProductPatchModel(Clean):
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    description: Optional[str] = Field(None, max_length=2000)
    category: Optional[str] = Field(None, max_length=60)
    mrp: Optional[str] = None
    is_active: Optional[bool] = None
    stock_add: Optional[int] = Field(None, ge=-1_000_000, le=1_000_000)
    keep_images: Optional[List[str]] = None

    @field_validator("keep_images", mode="before")
    @classmethod
    def _keep(cls, v):
        import json
        return json.loads(v) if isinstance(v, str) else v



# ================================================================ doctor
class DoctorCreateModel(AdminCreateModel):
    bams_reg_no: Optional[str] = Field(None, min_length=3, max_length=40,
                                       description="Optional (Vinay 29 Oct); shown on prescriptions when given")

    @field_validator("bams_reg_no", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return v or None


class DoctorAssignModel(Clean):
    doctor_code: str
    remark: Optional[str] = Field(None, max_length=300)

    _c = field_validator("doctor_code")(_member_code)


class DoctorReassignModel(Clean):
    to_doctor: Optional[str] = Field(None, description="Doctor ID; empty = spread over active doctors")
    remark: str = Field(min_length=3, max_length=300)

    @field_validator("to_doctor")
    @classmethod
    def _to(cls, v):
        return _member_code(v) if v else None


class MedicineModel(Clean):
    product_id: Optional[int] = Field(None, gt=0, description="A shop product; empty = free text name")
    name: Optional[str] = Field(None, min_length=2, max_length=120)
    dosage: str = Field(min_length=2, max_length=200, description="e.g. morning and evening, after food")
    days: int = Field(ge=1, le=365)

    @model_validator(mode="after")
    def _one(self):
        if not self.product_id and not self.name:
            raise ValueError("Choose a shop medicine or write its name.")
        return self


class PrescriptionModel(Clean):
    advice: Optional[str] = Field(None, max_length=2000)
    medicines: List[MedicineModel] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _some(self):
        if not self.medicines and not self.advice:
            raise ValueError("Write a medicine or some advice.")
        return self



# ================================================================ content
class BannerFormModel(Clean):
    title: str = Field(min_length=2, max_length=120)
    audience: Literal["everyone", "login"] = "everyone"
    starts_at: Optional[datetime] = Field(None, description="IST date + time it starts showing ('' = now)")
    ends_at: Optional[datetime] = Field(None, description="IST date + time it stops showing ('' = no end)")
    is_active: bool = True
    sort_order: int = Field(0, ge=0, le=1000)
    link_url: Optional[str] = Field(None, max_length=300)

    @field_validator("starts_at", "ends_at", mode="before")
    @classmethod
    def _no_time(cls, v):
        return v or None              # an empty form field = no time (the edit form clears it this way)

    @field_validator("starts_at", "ends_at")
    @classmethod
    def _ist(cls, v):
        # The form sends "2026-10-22T18:00" (India time); to the minute.
        if v is None:
            return v
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        return v.replace(second=0, microsecond=0)

    @field_validator("link_url")
    @classmethod
    def _url(cls, v):
        if v and not re.match(r"^(https://|/)", v):
            raise ValueError("Use an https:// link or an app path like /shop.")
        return v or None


class BannerPatchModel(BannerFormModel):
    title: Optional[str] = Field(None, min_length=2, max_length=120)
    audience: Optional[Literal["everyone", "login"]] = None
    is_active: Optional[bool] = None
    sort_order: Optional[int] = Field(None, ge=0, le=1000)


class ContactModel(Clean):
    name: str = Field(min_length=2, max_length=80)
    mobile: str
    message: str = Field(min_length=5, max_length=1000)
    website: Optional[str] = Field(None, max_length=200, description="Leave empty (spam trap)")

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        if not MOBILE_RE.match(v):
            raise ValueError("Enter a valid 10 digit mobile number.")
        return v


class ContactRepliedModel(Clean):
    note: Optional[str] = Field(None, max_length=300)


# ================================================================ cash book
def cb_mobile(v) -> Optional[str]:
    """Any way a mobile is typed (+91 98765 43210, 09876543210, 9876543210) -> its 10 digits; None if invalid.
    Used on write AND on lookup, so a stored member number always matches the logged-in user's mobile."""
    digits = re.sub(r"[^0-9]", "", str(v or ""))
    if len(digits) == 11 and digits[0] == "0" or len(digits) == 12 and digits[:2] == "91" \
            or len(digits) == 13 and digits[:3] == "091":
        digits = digits[-10:]
    return digits if MOBILE_RE.match(digits) else None


class CashBookNameModel(Clean):
    name: str = Field(min_length=1, max_length=100)


class CashBookEntryModel(Clean):
    type: Literal["in", "out"]
    amount: float = Field(gt=0, le=1_000_000_000, description="Rupees, at most 2 decimals (max ₹100 crore)")
    entry_date: datetime = Field(description="Date + time of the entry; without a time zone it is IST")
    remark: Optional[str] = Field(None, max_length=300)

    @field_validator("entry_date")
    @classmethod
    def _ist(cls, v):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone(timedelta(hours=5, minutes=30)))
        if not 2000 <= v.year <= 2100:
            raise ValueError("Enter a valid date.")
        return v

    @field_validator("remark")
    @classmethod
    def _empty(cls, v):
        return v or None


class CashBookMemberModel(Clean):
    mobile: str = Field(max_length=20)

    @field_validator("mobile")
    @classmethod
    def _mobile(cls, v):
        m = cb_mobile(v)
        if not m:
            raise ValueError("Enter a valid 10 digit mobile number.")
        return m
