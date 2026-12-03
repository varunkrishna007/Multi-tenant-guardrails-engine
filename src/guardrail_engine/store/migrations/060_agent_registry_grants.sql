-- M8-04 the agent registry: privileges for the role the service connects as (run with the other
-- grant files by apply_app_role_grants). Its changes are the registrar's.
--
--     psql -v app_role=guardrail_app -f 060_agent_registry_grants.sql
--
-- The role must not own the tables and must not be a superuser. Safe to run again.
--
--   agent_registrations    SELECT, INSERT, and UPDATE of enabled only; no DELETE
--   agent_registry_audit   SELECT, INSERT (append-only)

REVOKE ALL ON agent_registrations, agent_registry_audit FROM :"app_role";
REVOKE ALL ON SEQUENCE agent_registry_audit_id_seq FROM :"app_role";
GRANT SELECT, INSERT ON agent_registrations, agent_registry_audit TO :"app_role";
GRANT UPDATE (enabled) ON agent_registrations TO :"app_role";
GRANT USAGE, SELECT ON SEQUENCE agent_registry_audit_id_seq TO :"app_role";
