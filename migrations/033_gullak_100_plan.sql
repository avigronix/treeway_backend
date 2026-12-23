-- ₹100 Gullak plan (bhaiya 22-23 Dec, HANDOFF §5): ₹70 to 15 levels + ₹30 autopool, switched on ONCE by an admin
-- (only after the lawyer's written opinion). Until then the old split (₹40 sponsor + ₹50 autopool + ₹10 company)
-- runs. The state lives here, read under the autopool lock, so two servers never run different rules
-- (the settings cache could be 30 seconds old).
--   pool_share  : what one autopool spot is worth (₹50 old, ₹30 new). A full spot pays this and makes a new spot of it.
--   new_plan_at : when the admin switched the new plan on (NULL = old plan). It is never switched back.
ALTER TABLE autopool_counter ADD COLUMN IF NOT EXISTS pool_share BIGINT NOT NULL DEFAULT 5000
    CHECK (pool_share IN (5000, 3000));
ALTER TABLE autopool_counter ADD COLUMN IF NOT EXISTS new_plan_at TIMESTAMPTZ;
ALTER TABLE autopool_counter DROP CONSTRAINT IF EXISTS autopool_counter_plan_ck;
ALTER TABLE autopool_counter ADD CONSTRAINT autopool_counter_plan_ck
    CHECK ((new_plan_at IS NULL) = (pool_share = 5000));
