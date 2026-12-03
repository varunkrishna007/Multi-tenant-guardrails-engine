-- M6-04 step 5, limits for each end user: what the context issuer keeps (docs/m6-04-end-user.md).
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 064.
--
-- 1. A run begun for an end user keeps the person's PSEUDONYM: 32 hex characters, a keyed hash
--    the issuer makes of the host's id and the tenant. The id itself is never kept. Offboarding
--    deletes the run's row as before.
-- 2. One row for the platform, not a tenant: a short check of the end-user key in use and the
--    time since which it has been in use. It names no person, tenant or key. The issuer signs
--    that time beside every pseudonym, so that the guard knows when the pseudonyms began: after a
--    change of key, or a rollback to an older one, every person looks new.

-- It keeps with the pseudonym the check of the key it was made under (8 hex characters, both or
-- neither), so that a context can say which key a pseudonym is of.
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS end_user text
    CHECK (end_user IS NULL OR end_user ~ '^[0-9a-f]{32}$');
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS end_user_key text
    CHECK (end_user_key IS NULL OR end_user_key ~ '^[0-9a-f]{8}$');
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agent_runs_end_user_with_key') THEN
        ALTER TABLE agent_runs ADD CONSTRAINT agent_runs_end_user_with_key
            CHECK ((end_user IS NULL) = (end_user_key IS NULL));
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS end_user_key_epoch (
    only_row   boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    key_check  text    NOT NULL CHECK (key_check ~ '^[0-9a-f]{8}$'),
    since      bigint  NOT NULL CHECK (since >= 0)
);
