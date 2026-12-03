-- M8-04 step 6, run start: the runs an agent's host code has started with the context issuer.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 059.
--
-- A run is found by the SHA-256 of its handle: the handle itself is never kept. Ids and times
-- only, no content. Offboarding DELETES them (R3).

CREATE TABLE IF NOT EXISTS agent_runs (
    tenant_id    text   NOT NULL CHECK (tenant_id ~ '^t_[0-9a-z]{1,32}$'),
    handle_hash  text   NOT NULL CHECK (handle_hash ~ '^[0-9a-f]{64}$'),
    agent_id     text   NOT NULL,
    run_id       text   NOT NULL CHECK (run_id ~ '^[A-Za-z0-9_-]{1,64}$'),
    started_at   bigint NOT NULL CHECK (started_at > 0),
    expires_at   bigint NOT NULL CHECK (expires_at > started_at),
    PRIMARY KEY (tenant_id, handle_hash),
    UNIQUE (tenant_id, run_id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agent_registrations (tenant_id, agent_id)
);
CREATE INDEX IF NOT EXISTS agent_runs_live ON agent_runs (tenant_id, expires_at, agent_id);

-- A run's tenant, agent, id and start never change: its handle can't be moved to another agent,
-- and its start can't be put later. Rows are only added and, once expired or at offboarding,
-- removed.
CREATE OR REPLACE FUNCTION agent_runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'agent_runs: a run is never edited' USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE OR REPLACE TRIGGER agent_runs_no_edit
    BEFORE UPDATE ON agent_runs
    FOR EACH ROW EXECUTE FUNCTION agent_runs_guard();

ALTER TABLE agent_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_runs FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_scope ON agent_runs;
CREATE POLICY tenant_scope ON agent_runs
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
