-- Autopool new spots wait for the next row (Vinay, 4 Dec: "chart jaisa"). A spot that gets its 2 pays its owner at
-- once, but the owner's new spot waits here and is placed at the start of the next new row of the line, before
-- the next bought spot. This is what bhaiya's chart shows: row 3 = 3 bought + 1 new, row 4 = 6 + 2, row 10 = 384 + 128.
CREATE TABLE IF NOT EXISTS autopool_waiting (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT REFERENCES users(id),           -- NULL = the company's
    kind        TEXT NOT NULL CHECK (kind IN ('regen', 'company')),
    from_node   BIGINT NOT NULL UNIQUE REFERENCES autopool_nodes(id),   -- one new spot per full spot, ever
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
