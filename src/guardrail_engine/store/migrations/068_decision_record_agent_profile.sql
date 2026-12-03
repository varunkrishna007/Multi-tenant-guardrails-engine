-- M8-06 a check's agent profile on its decision record, and the checks that named no agent.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 067.
-- No new privilege: the service's role already has SELECT and INSERT on decision_records.
--
-- agent_profile is the name of the profile that judged the check, from the policy version that
-- decided it. NULL for the tenant's policy alone and for every row written before this. The rows
-- are deleted when decision records are (class B and offboarding).

ALTER TABLE decision_records ADD COLUMN IF NOT EXISTS agent_profile text;
ALTER TABLE decision_records DROP CONSTRAINT IF EXISTS decision_records_agent_profile_check;
ALTER TABLE decision_records ADD CONSTRAINT decision_records_agent_profile_check
    CHECK (agent_profile IS NULL
           OR (agent_id IS NOT NULL AND agent_profile ~ '^[a-z][a-z0-9_]{0,63}$'));
-- The audit query by profile: newest first within a tenant, like the other filters.
CREATE INDEX IF NOT EXISTS decision_records_tenant_agent_profile
    ON decision_records (tenant_id, agent_profile, ts DESC, id DESC)
    WHERE agent_profile IS NOT NULL;
-- What a first publish with agent profiles counts: a tenant's recent checks that named no agent.
-- Without this, finding none would read every record of the window.
CREATE INDEX IF NOT EXISTS decision_records_tenant_no_agent
    ON decision_records (tenant_id, ts) WHERE agent_id IS NULL;
