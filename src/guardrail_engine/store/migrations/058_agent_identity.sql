-- M8-04 a check's agent: on its decision record and on its escalation item.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 057.
-- No new privilege: the service's role already has SELECT and INSERT on both tables.
--
-- The agent comes from the verified signed context only. NULL for a context that names none and
-- for every row written before this. The rows are deleted when their table's rows are (class B,
-- class D and offboarding), so nothing about an agent outlives its record.

ALTER TABLE decision_records ADD COLUMN IF NOT EXISTS agent_id text;
ALTER TABLE decision_records DROP CONSTRAINT IF EXISTS decision_records_agent_id_check;
ALTER TABLE decision_records ADD CONSTRAINT decision_records_agent_id_check
    CHECK (agent_id IS NULL OR (tenant_id IS NOT NULL AND agent_id ~ '^ag_[0-9a-z]{1,32}$'));
-- The audit query by agent: newest first within a tenant, like the other filters. Equality on
-- text is leakproof, so row-level security still lets the planner use it.
CREATE INDEX IF NOT EXISTS decision_records_tenant_agent
    ON decision_records (tenant_id, agent_id, ts DESC, id DESC) WHERE agent_id IS NOT NULL;

ALTER TABLE escalation_items ADD COLUMN IF NOT EXISTS agent_id text;
ALTER TABLE escalation_items DROP CONSTRAINT IF EXISTS escalation_items_agent_id_check;
ALTER TABLE escalation_items ADD CONSTRAINT escalation_items_agent_id_check
    CHECK (agent_id IS NULL OR agent_id ~ '^ag_[0-9a-z]{1,32}$');

-- The agent is part of what identifies an item: like the rest, it never changes once written.
CREATE OR REPLACE FUNCTION escalation_items_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'escalation_items: TRUNCATE is not allowed'
            USING ERRCODE = 'restrict_violation';
    END IF;
    -- Everything that identifies the item and holds its content never changes.
    IF (NEW.seq, NEW.tenant_id, NEW.id, NEW.request_id, NEW.guard_point, NEW.created_at,
        NEW.target, NEW.reason, NEW.bundle_version, NEW.rules, NEW.candidate_rules,
        NEW.content_sha256, NEW.store_content, NEW.retention_mode, NEW.content,
        NEW.content_truncated, NEW.triggered_by, NEW.agent_id)
       IS DISTINCT FROM
       (OLD.seq, OLD.tenant_id, OLD.id, OLD.request_id, OLD.guard_point, OLD.created_at,
        OLD.target, OLD.reason, OLD.bundle_version, OLD.rules, OLD.candidate_rules,
        OLD.content_sha256, OLD.store_content, OLD.retention_mode, OLD.content,
        OLD.content_truncated, OLD.triggered_by, OLD.agent_id) THEN
        RAISE EXCEPTION 'escalation_items: only the resolution and the label may change'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.status = 'open' AND NEW.status = 'resolved'
       AND NEW.label_set_id IS NULL THEN
        RETURN NEW;  -- the resolution, once
    END IF;
    IF OLD.status = 'resolved' AND NEW.status = 'resolved' AND OLD.label_set_id IS NULL
       AND NEW.label_set_id IS NOT NULL
       AND (NEW.decision, NEW.resolution_reason, NEW.resolved_by, NEW.resolved_at)
           IS NOT DISTINCT FROM
           (OLD.decision, OLD.resolution_reason, OLD.resolved_by, OLD.resolved_at) THEN
        RETURN NEW;  -- the label, once
    END IF;
    RAISE EXCEPTION 'escalation_items: that update is not allowed'
        USING ERRCODE = 'restrict_violation';
END;
$$;
