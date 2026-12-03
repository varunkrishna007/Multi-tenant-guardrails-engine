-- M8-04 step 5, agent registration by a tenant's administrators: the agent's keys, its readable
-- name, and the changes waiting for a second person.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 059.
--
-- What offboarding does with each (R3):
--   agent_registrations, agent_registry_audit, agent_keys   KEPT: ids, settings, public keys
--   tenant_agent_names, tenant_agent_changes                DELETED: they hold the agent's
--                                                           readable name, which the tenant wrote
-- No event holds a name.

ALTER TABLE agent_registrations
    ADD COLUMN IF NOT EXISTS enabling boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS version integer NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS applied_version integer NOT NULL DEFAULT 0;

-- Replaces 059's: the caller setting and the registrar's state may change too; an agent's ids
-- never do, its version never goes back, and a row is never removed.
CREATE OR REPLACE FUNCTION agent_registrations_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'UPDATE' THEN
        IF (NEW.tenant_id, NEW.agent_id, NEW.client_id)
           IS DISTINCT FROM (OLD.tenant_id, OLD.agent_id, OLD.client_id) THEN
            RAISE EXCEPTION 'agent_registrations: an agent''s ids never change'
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF NEW.version < OLD.version OR (NEW.caller IS DISTINCT FROM OLD.caller
                                         AND NEW.version = OLD.version) THEN
            RAISE EXCEPTION 'agent_registrations: a change raises the version'
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'agent_registrations: a registration is never removed'
        USING ERRCODE = 'restrict_violation';
END;
$$;

-- Every key that may work at the authorization server. Public keys only.
CREATE TABLE IF NOT EXISTS agent_keys (
    tenant_id   text    NOT NULL,
    agent_id    text    NOT NULL,
    thumbprint  text    NOT NULL CHECK (thumbprint ~ '^[A-Za-z0-9_-]{43}$'),
    jwk         text    NOT NULL CHECK (char_length(jwk) <= 2048),
    removing    boolean NOT NULL DEFAULT false,
    PRIMARY KEY (tenant_id, agent_id, thumbprint),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agent_registrations (tenant_id, agent_id)
);

CREATE TABLE IF NOT EXISTS tenant_agent_names (
    tenant_id  text NOT NULL,
    agent_id   text NOT NULL,
    name       text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    PRIMARY KEY (tenant_id, agent_id)
);

CREATE TABLE IF NOT EXISTS tenant_agent_changes (
    tenant_id    text        NOT NULL CHECK (tenant_id ~ '^t_[0-9a-z]{1,32}$'),
    change_id    text        NOT NULL CHECK (change_id ~ '^agc_[0-9a-f]{24}$'),
    kind         text        NOT NULL
                             CHECK (kind IN ('register', 'enable', 'set_caller', 'add_key')),
    agent_id     text        NOT NULL CHECK (agent_id ~ '^ag_[0-9a-z]{1,32}$'),
    caller       text        NOT NULL CHECK (caller IN ('host-only', 'model')),
    thumbprints  text[]      NOT NULL,
    base_version integer     NOT NULL CHECK (base_version >= 0),
    requested_by text        NOT NULL CHECK (char_length(requested_by) BETWEEN 1 AND 1024),
    requested_at timestamptz NOT NULL,
    expires_at   timestamptz NOT NULL,
    status       text        NOT NULL
                             CHECK (status IN ('pending', 'approved', 'cancelled', 'expired')),
    approved_by  text        CHECK (char_length(approved_by) BETWEEN 1 AND 1024),
    name         text        CHECK (char_length(name) BETWEEN 1 AND 80),
    new_key      text        CHECK (char_length(new_key) <= 2048),
    PRIMARY KEY (tenant_id, change_id),
    -- Two people, whatever the service or the role does.
    CHECK (approved_by IS DISTINCT FROM requested_by),
    CHECK ((status = 'approved') = (approved_by IS NOT NULL))
);

-- A request is what its approver reads: only whether it is still open may change, once.
CREATE OR REPLACE FUNCTION tenant_agent_changes_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.status <> 'pending'
       OR (to_jsonb(NEW) - 'status' - 'approved_by')
          IS DISTINCT FROM (to_jsonb(OLD) - 'status' - 'approved_by') THEN
        RAISE EXCEPTION 'tenant_agent_changes: a request is never edited'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER tenant_agent_changes_no_edit
    BEFORE UPDATE ON tenant_agent_changes
    FOR EACH ROW EXECUTE FUNCTION tenant_agent_changes_guard();

ALTER TABLE agent_registry_audit
    ADD COLUMN IF NOT EXISTS thumbprints text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS change_id text,
    ADD COLUMN IF NOT EXISTS cross_tenant boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS platform_operator boolean NOT NULL DEFAULT false;
ALTER TABLE agent_registry_audit DROP CONSTRAINT IF EXISTS agent_registry_audit_action_check;
ALTER TABLE agent_registry_audit ADD CONSTRAINT agent_registry_audit_action_check CHECK (
    action IN ('registered', 'enable_started', 'enabled', 'disabled', 'caller_changed',
               'key_added', 'key_removed', 'change_requested', 'change_approved',
               'change_cancelled', 'change_expired'));

DO $rls$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['agent_keys', 'tenant_agent_names', 'tenant_agent_changes'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_scope ON %I', t);
        EXECUTE format(
            'CREATE POLICY tenant_scope ON %I '
            'USING (tenant_id = current_setting(''app.tenant_id'', true)) '
            'WITH CHECK (tenant_id = current_setting(''app.tenant_id'', true))', t);
    END LOOP;
END
$rls$;
