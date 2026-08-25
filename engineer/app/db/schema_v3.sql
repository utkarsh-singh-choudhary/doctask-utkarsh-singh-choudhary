-- doctask schema v3 -- RBAC role distinctions (#5), closing the gap
-- flagged after the engineering-hardening round: auth was ownership-only
-- ("owns this pile or doesn't"), with no distinction between what
-- different callers holding a valid key for the SAME tenant are allowed
-- to do. Run after schema.sql + schema_v2.sql.

ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'admin';
-- 'admin'    -- full access: ingest, create piles, upload rulesets, resolve
--               conflicts, manage jobs, AND everything 'reviewer'/'viewer' can do
-- 'reviewer' -- read everything the key owns, resolve conflicts/pending
--               updates, cancel jobs -- cannot ingest new documents, create
--               piles, or upload rulesets (the "someone who reviews the
--               machine's output but doesn't feed it new input" role)
-- 'viewer'   -- read-only: GET endpoints only
--
-- Existing keys default to 'admin' on migration so nothing that already
-- worked stops working -- this is an additive capability, not a
-- retroactive lockdown. New keys should be minted with an explicit role
-- going forward (see create_api_key.py / scripts/create_api_key.py).

CREATE INDEX IF NOT EXISTS api_keys_role_idx ON api_keys (role);
