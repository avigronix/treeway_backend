-- Phones / browsers a member has logged in from (bhaiya 7 Dec, security #4: mail the member on a login from a new
-- phone). `device` = sha256 of the app's random device id (never the id itself). One row per member + device.
-- Members with no row yet (everyone at deploy) get no mail on their first login: that login only records the device.
CREATE TABLE IF NOT EXISTS login_devices (
    user_id    BIGINT NOT NULL REFERENCES users(id),
    device     TEXT NOT NULL,
    label      TEXT NOT NULL,
    first_seen TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, device)
);
