-- Cash Book notifications (Vinay, 4 Dec): when the owner adds an entry, every member of that book (by mobile, like
-- the rest of the Cash Book) gets an in-app notification. The row only points at the entry: the screen shows the
-- entry as it is now (an edit shows the new amount; a deleted entry or book takes its notifications with it).
-- A member removed from the book stops seeing them (checked when read). Read = read_at set; nothing else changes.
CREATE TABLE IF NOT EXISTS cb_notifications (
    id          BIGSERIAL PRIMARY KEY,
    mobile      VARCHAR(10) NOT NULL,
    entry_id    BIGINT NOT NULL REFERENCES cb_entries(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    read_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS cb_notifications_mobile_idx ON cb_notifications (mobile, id DESC);
CREATE INDEX IF NOT EXISTS cb_notifications_unread_idx ON cb_notifications (mobile) WHERE read_at IS NULL;
CREATE INDEX IF NOT EXISTS cb_notifications_entry_idx ON cb_notifications (entry_id);
