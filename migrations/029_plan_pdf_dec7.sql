-- Plan PDF answers (bhaiya, 7 Dec; HANDOFF §5). The defaults move in base.py. A saved setting that still has the
-- old default moves too; a value an admin chose on purpose is kept.
--   video.days 150 -> 120 · cut_percent.service 3 -> 4 (11% on every income) · gullak.min_months 6 -> 12
-- Gullak deposits keep their own interest date (gullak_deposits.interest_from), so no running deposit changes.
UPDATE app_settings SET value = jsonb_set(value, '{days}', '120')
 WHERE key = 'video' AND value->>'days' = '150';
UPDATE app_settings SET value = jsonb_set(value, '{service}', '4')
 WHERE key = 'cut_percent' AND value->>'service' = '3';
UPDATE app_settings SET value = jsonb_set(value, '{min_months}', '12')
 WHERE key = 'gullak' AND value->>'min_months' = '6';

-- Super 3 Board 8 needs 8 active directs (bhaiya, 7 Dec). Until then the company holds the Board 8 income here;
-- it is paid (normal cuts) the moment the member has 8 active directs. One hold per full spot, ever.
CREATE TABLE IF NOT EXISTS super3_holds (
    id           BIGSERIAL PRIMARY KEY,
    node_id      BIGINT NOT NULL UNIQUE REFERENCES super3_nodes(id),
    user_id      BIGINT NOT NULL REFERENCES users(id),
    gross        BIGINT NOT NULL CHECK (gross > 0),
    other_cut    BIGINT NOT NULL DEFAULT 0 CHECK (other_cut >= 0),     -- recycle IDs + the ₹100 below
    s3_level     BIGINT NOT NULL DEFAULT 0 CHECK (s3_level >= 0),      -- to the Super 3 Level pool when paid
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    released_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS super3_holds_waiting_idx ON super3_holds (user_id) WHERE released_at IS NULL;

-- Royalty 1% new joining (bhaiya, 7 Dec): active IDs in the full team that were activated in the month (so far,
-- as of the night count), kept with the month-end snapshot. Old snapshots have 0 (no rule then).
ALTER TABLE user_rank_stats ADD COLUMN IF NOT EXISTS new_team INT NOT NULL DEFAULT 0;
ALTER TABLE rank_snapshots ADD COLUMN IF NOT EXISTS new_team INT NOT NULL DEFAULT 0;
CREATE INDEX IF NOT EXISTS rank_snapshots_user_idx ON rank_snapshots (user_id, month);
