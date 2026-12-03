-- M8-06, extra rules per agent: a golden set may belong to an agent profile. Its examples are
-- evidence for that profile's own rules; a set with none, as every set before this, is evidence
-- for the tenant's.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after
-- 010, and before the code that reads or writes it. 011's grants cover the column, and 010's
-- trigger refuses any change to a set, so its profile never changes.

ALTER TABLE tenant_golden_sets
    ADD COLUMN IF NOT EXISTS profile text
        CHECK (profile ~ '^[a-z][a-z0-9_]{0,63}$');
