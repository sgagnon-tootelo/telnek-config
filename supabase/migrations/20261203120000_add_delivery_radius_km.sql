-- Straight-line pizza delivery limit. Null means no limit.
ALTER TABLE clients
ADD COLUMN IF NOT EXISTS delivery_radius_km NUMERIC;

COMMENT ON COLUMN clients.delivery_radius_km IS
'Maximum straight-line delivery distance in kilometers. Used by the pizza client. Null or 0 disables the check.';
