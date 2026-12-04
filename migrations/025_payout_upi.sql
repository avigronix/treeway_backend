-- Withdrawals to UPI too (Vinay, 4 Dec): a member gives a UPI ID and / or a QR picture as well as, or instead of,
-- bank details. Changing them needs an email OTP; unlike the bank there is no 24-hour pause.
ALTER TABLE users ADD COLUMN IF NOT EXISTS upi_id TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS upi_qr TEXT;           -- private file payout_qr/<random>.<ext>
ALTER TABLE users ADD COLUMN IF NOT EXISTS upi_updated_at TIMESTAMPTZ;
