-- Admin → Cash Book → Users (Vinay 23 Dec): "used today" counts entries written since IST midnight.
CREATE INDEX IF NOT EXISTS cb_entries_created_idx ON cb_entries (created_at);
