-- M8-04: cutting an agent off ends its runs (M6-04's totals for a new run start from nothing).
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 064.
--
-- Whenever an update takes an agent from let in (enabled, or on its way in) to not, its runs are
-- deleted in the same transaction, whoever made the update. A handle that is gone gets no context.
--
-- The function runs as the owner: the role that disables agents has no privilege on agent_runs.
-- It takes the lock a run start takes, so a start that is under way is waited for and then
-- deleted, and one that comes after reads the agent as cut off.

DO $do$
BEGIN
    EXECUTE format($fn$
CREATE OR REPLACE FUNCTION agent_runs_end_with_cut_off() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, %1$I, pg_temp AS $body$
DECLARE
    v_prev text := current_setting('app.tenant_id', true);
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('agent_runs:' || NEW.tenant_id, 0));
    PERFORM set_config('app.tenant_id', NEW.tenant_id, true);
    DELETE FROM %1$I.agent_runs WHERE tenant_id = NEW.tenant_id AND agent_id = NEW.agent_id;
    PERFORM set_config('app.tenant_id', coalesce(v_prev, ''), true);
    RETURN NULL;
END;
$body$
$fn$, current_schema());
END
$do$;

CREATE OR REPLACE TRIGGER agent_registrations_end_runs
    AFTER UPDATE ON agent_registrations
    FOR EACH ROW
    WHEN ((OLD.enabled OR OLD.enabling) AND NOT (NEW.enabled OR NEW.enabling))
    EXECUTE FUNCTION agent_runs_end_with_cut_off();
