-- M8-04: the database holds the registrar's rules for who is let in. And an index for reading a
-- tenant's agent requests a page at a time.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 062.
--
-- The issuer signs for an agent that is `enabled`, and one version of an agent is one state at
-- the authorization server. So:
--   1. an agent is inserted not enabled;
--   2. `enabled` goes from false to true only in the confirming update: the row was `enabling`,
--      is no longer, and `applied_version` is now its version, which doesn't change;
--   3. any other change of `enabled`, or of whether the agent is let in at all (`enabled` or
--      `enabling`, which is what the server is told), raises the version.
-- These hold for every role. They can't say who may let an agent in: that is the registrar's.

CREATE OR REPLACE FUNCTION agent_registrations_enabled_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.enabled THEN
            RAISE EXCEPTION 'agent_registrations: a new agent is not enabled'
                USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF NEW.enabled AND NOT OLD.enabled THEN
        IF NOT (OLD.enabling AND NOT NEW.enabling AND NEW.version = OLD.version
                AND NEW.applied_version = NEW.version) THEN
            RAISE EXCEPTION 'agent_registrations: only a confirmation enables an agent'
                USING ERRCODE = 'restrict_violation';
        END IF;
    ELSIF (NEW.enabled IS DISTINCT FROM OLD.enabled
           OR (NEW.enabled OR NEW.enabling) IS DISTINCT FROM (OLD.enabled OR OLD.enabling))
          AND NEW.version <= OLD.version THEN
        RAISE EXCEPTION 'agent_registrations: letting in or cutting off raises the version'
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER agent_registrations_enabled_rule
    BEFORE INSERT OR UPDATE ON agent_registrations
    FOR EACH ROW EXECUTE FUNCTION agent_registrations_enabled_guard();

CREATE INDEX IF NOT EXISTS tenant_agent_changes_newest
    ON tenant_agent_changes (tenant_id, requested_at DESC, change_id DESC);
