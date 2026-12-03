-- M8-06, what a profile's ``loosens`` needs kept: the publish audit's flags for the agents whose
-- loosening a change touches, the agents an approval names, and an approval for a rollback that
-- gives an agent a loosening.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after
-- 012 (the publish audit) and 040 (approvals), and before the code that writes them. The grants
-- of 013 and 041 cover both columns: the service role inserts them and can change neither.
-- By hand, run it in one transaction (``psql -1``): it drops the approvals table's old checks and
-- adds new ones, and between the two they would be missing. ``apply_schema`` already does.

ALTER TABLE tenant_publish_audit
    ADD COLUMN IF NOT EXISTS loosening jsonb NOT NULL DEFAULT '[]'::jsonb;

-- For each agent the version to be approved gives a loosening: its caller setting and its keys.
ALTER TABLE tenant_approvals
    ADD COLUMN IF NOT EXISTS loosened_agents jsonb NOT NULL DEFAULT '[]'::jsonb
        CHECK (jsonb_typeof(loosened_agents) = 'array');

-- An approval may be for a rollback, which names the version rolled back to, as a promotion's
-- names the candidate. 040's two checks that say what an approval is for are replaced: they are
-- found by what they check, since 040 left their names to Postgres.
DO $$
DECLARE
    found record;
BEGIN
    FOR found IN
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'tenant_approvals'::regclass AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%promote%'
    LOOP
        EXECUTE format('ALTER TABLE tenant_approvals DROP CONSTRAINT %I', found.conname);
    END LOOP;
END;
$$;
ALTER TABLE tenant_approvals
    ADD CONSTRAINT tenant_approvals_action_known
        CHECK (action IN ('publish', 'promote', 'rollback')),
    ADD CONSTRAINT tenant_approvals_version_for_action
        CHECK ((action IN ('promote', 'rollback')) = (version IS NOT NULL));

-- 040's guard, with the new column among those that never change. What an approver read is
-- what is checked at use.
CREATE OR REPLACE FUNCTION tenant_approvals_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION 'tenant_approvals: % is not allowed', TG_OP
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- What identifies the approval and what it is for never changes.
    IF (NEW.tenant_id, NEW.id, NEW.action, NEW.draft_hash, NEW.version, NEW.requested_by,
        NEW.requested_at, NEW.loosened_agents)
       IS DISTINCT FROM
       (OLD.tenant_id, OLD.id, OLD.action, OLD.draft_hash, OLD.version, OLD.requested_by,
        OLD.requested_at, OLD.loosened_agents) THEN
        RAISE EXCEPTION 'tenant_approvals: only the status columns may change'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.status = 'pending' AND NEW.status = 'approved'
       AND NEW.approved_by IS NOT NULL AND NEW.approved_at IS NOT NULL
       AND NEW.consumed_by IS NULL AND NEW.closed_at IS NULL AND NEW.close_reason IS NULL THEN
        RETURN NEW;  -- approved, with its own expiry
    END IF;
    IF OLD.status = 'approved' AND NEW.status = 'consumed'
       AND (NEW.approved_by, NEW.approved_at, NEW.expires_at)
           IS NOT DISTINCT FROM (OLD.approved_by, OLD.approved_at, OLD.expires_at)
       AND NEW.consumed_by IS NOT NULL AND NEW.closed_at IS NULL THEN
        RETURN NEW;  -- used, once
    END IF;
    IF OLD.status IN ('pending', 'approved') AND NEW.status IN ('cancelled', 'expired')
       AND (NEW.approved_by, NEW.approved_at, NEW.expires_at)
           IS NOT DISTINCT FROM (OLD.approved_by, OLD.approved_at, OLD.expires_at)
       AND NEW.consumed_by IS NULL AND NEW.closed_at IS NOT NULL THEN
        RETURN NEW;  -- cancelled by a draft edit, or found expired when it was used
    END IF;
    RAISE EXCEPTION 'tenant_approvals: that status change is not allowed'
        USING ERRCODE = 'restrict_violation';
END;
$$;
