-- Gullak ₹100 + autopool (Vinay + bhaiya, 4 Dec). See HANDOFF §5 "Gullak ₹100 + autopool".
-- 1. The ₹100 comes in by UTR like an activation: payment_requests purpose 'gullak' (one waiting per member).
ALTER TABLE payment_requests DROP CONSTRAINT IF EXISTS payment_requests_purpose_check;
ALTER TABLE payment_requests ADD CONSTRAINT payment_requests_purpose_check
    CHECK (purpose IN ('activation', 'fund', 'pins', 'gullak'));
CREATE UNIQUE INDEX IF NOT EXISTS payment_requests_one_gullak_uq ON payment_requests (user_id)
    WHERE purpose = 'gullak' AND status = 'pending';

-- 2. Autopool: one company-wide binary line. Spot p has children 2p and 2p+1 (parent = p / 2); spots are given in
--    order from a counter, so the line fills level by level, left first. Spot 1 is the company's (user_id NULL).
CREATE TABLE IF NOT EXISTS autopool_counter (
    id             INT PRIMARY KEY CHECK (id = 1),
    next_position  BIGINT NOT NULL
);
INSERT INTO autopool_counter (id, next_position) VALUES (1, 2) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS autopool_nodes (
    id          BIGSERIAL PRIMARY KEY,
    position    BIGINT NOT NULL UNIQUE,
    user_id     BIGINT REFERENCES users(id),          -- NULL = the company's spot
    kind        TEXT NOT NULL CHECK (kind IN ('bought', 'regen', 'company')),
    from_node   BIGINT REFERENCES autopool_nodes(id), -- the full spot that made this one (regen)
    children    INT NOT NULL DEFAULT 0 CHECK (children BETWEEN 0 AND 2),
    full_at     TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO autopool_nodes (position, user_id, kind) VALUES (1, NULL, 'company') ON CONFLICT (position) DO NOTHING;
CREATE INDEX IF NOT EXISTS autopool_nodes_user_idx ON autopool_nodes (user_id, position);

-- 3. The sponsor's ₹50 while the sponsor is inactive: held, paid once when the sponsor is activated.
CREATE TABLE IF NOT EXISTS gullak_holds (
    id           BIGSERIAL PRIMARY KEY,
    sponsor_id   BIGINT NOT NULL REFERENCES users(id),
    buyer_id     BIGINT NOT NULL UNIQUE REFERENCES users(id),
    gross        BIGINT NOT NULL CHECK (gross > 0),
    status       TEXT NOT NULL DEFAULT 'held' CHECK (status IN ('held', 'paid')),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    paid_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS gullak_holds_sponsor_idx ON gullak_holds (sponsor_id) WHERE status = 'held';

-- 4. Where the Gullak came from (old ones were opened from the Income Wallet).
ALTER TABLE gullak_accounts ADD COLUMN IF NOT EXISTS payment_request_id BIGINT REFERENCES payment_requests(id);

-- 5. Settings: ON, no deposit charge (a saved row keeps any other value an admin chose).
UPDATE app_settings SET value = value || '{"enabled": true}'::jsonb WHERE key = 'gullak';
UPDATE app_settings SET value = jsonb_set(value, '{deposit_charge_percent}', '0')
 WHERE key = 'gullak' AND value->>'deposit_charge_percent' = '3';
