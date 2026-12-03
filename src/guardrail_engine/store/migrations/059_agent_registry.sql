-- M8-04 the context issuer's agent registry: one row per agent's OAuth client, and the class A
-- trail of who registered, enabled or disabled it.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 058.
--
-- Identifiers and settings only, no tenant-written text. Offboarding KEEPS both tables (class A,
-- like the directory's own row of a terminated tenant): the issuer signs nothing for a tenant
-- that isn't active. A row is never deleted, and only whether it is enabled may change, so a
-- client or agent id is never handed to anyone else.

CREATE TABLE IF NOT EXISTS agent_registrations (
    tenant_id   text        NOT NULL CHECK (tenant_id ~ '^t_[0-9a-z]{1,32}$'),
    agent_id    text        NOT NULL CHECK (agent_id ~ '^ag_[0-9a-z]{1,32}$'),
    client_id   text        NOT NULL CHECK (char_length(client_id) <= 256 AND client_id ~ '^[!-~]+$'),
    caller      text        NOT NULL CHECK (caller IN ('host-only', 'model')),
    enabled     boolean     NOT NULL,
    PRIMARY KEY (tenant_id, agent_id),
    -- One client belongs to one agent of one tenant, across all tenants.
    UNIQUE (client_id)
);

CREATE TABLE IF NOT EXISTS agent_registry_audit (
    id         bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id  text        NOT NULL,
    agent_id   text        NOT NULL,
    client_id  text        NOT NULL,
    action     text        NOT NULL CHECK (action IN ('registered', 'enabled', 'disabled')),
    actor      text        NOT NULL CHECK (char_length(actor) BETWEEN 1 AND 1024),
    caller     text        NOT NULL CHECK (caller IN ('host-only', 'model')),
    enabled    boolean     NOT NULL,
    at         timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS agent_registry_audit_tenant ON agent_registry_audit (tenant_id, id);

CREATE OR REPLACE FUNCTION agent_registrations_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.tenant_id, NEW.agent_id, NEW.client_id, NEW.caller)
           IS NOT DISTINCT FROM (OLD.tenant_id, OLD.agent_id, OLD.client_id, OLD.caller) THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'agent_registrations: only enabled may change'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RAISE EXCEPTION 'agent_registrations: a registration is never removed'
        USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE OR REPLACE TRIGGER agent_registrations_no_other_change
    BEFORE UPDATE OR DELETE ON agent_registrations
    FOR EACH ROW EXECUTE FUNCTION agent_registrations_guard();
CREATE OR REPLACE TRIGGER agent_registrations_no_truncate
    BEFORE TRUNCATE ON agent_registrations
    FOR EACH STATEMENT EXECUTE FUNCTION agent_registrations_guard();

CREATE OR REPLACE FUNCTION agent_registry_audit_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'agent_registry_audit is append-only' USING ERRCODE = 'restrict_violation';
END;
$$;
CREATE OR REPLACE TRIGGER agent_registry_audit_no_update_or_delete
    BEFORE UPDATE OR DELETE ON agent_registry_audit
    FOR EACH ROW EXECUTE FUNCTION agent_registry_audit_immutable();
CREATE OR REPLACE TRIGGER agent_registry_audit_no_truncate
    BEFORE TRUNCATE ON agent_registry_audit
    FOR EACH STATEMENT EXECUTE FUNCTION agent_registry_audit_immutable();

ALTER TABLE agent_registrations ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_registrations FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_scope ON agent_registrations;
CREATE POLICY tenant_scope ON agent_registrations
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

ALTER TABLE agent_registry_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_registry_audit FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_scope ON agent_registry_audit;
CREATE POLICY tenant_scope ON agent_registry_audit
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
