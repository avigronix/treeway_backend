-- 2-admin approval for withdrawals (bhaiya, 7 Dec): when `two_admin_threshold` is on, a withdrawal of that amount
-- or more is "cleared" by a second admin (admin_approvals action 'withdrawal_clear') BEFORE anyone pays it.
-- Only then can it be marked paid. Rejecting needs one admin (the money goes back to the member's wallet).
ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS cleared_by BIGINT REFERENCES users(id);
ALTER TABLE withdrawals ADD COLUMN IF NOT EXISTS cleared_at TIMESTAMPTZ;
