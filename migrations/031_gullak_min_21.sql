-- Gullak minimum deposit is ₹21 (Vinay, 7 Dec; was ₹100). The default moves to 2100 paise in base.py. A saved
-- `gullak` setting that still has the old 10000 moves to 2100 too; any other minimum an admin chose is kept.
-- Money already in the Gullak is not touched.
UPDATE app_settings SET value = jsonb_set(value, '{min_deposit}', '2100')
 WHERE key = 'gullak' AND value->>'min_deposit' = '10000';
