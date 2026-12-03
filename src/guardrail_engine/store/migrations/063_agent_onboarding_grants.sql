-- M8-04 step 5: privileges for the role the Admin API's registrar connects as (run with the
-- other grant files by apply_app_role_grants, after 060, whose revoke this builds on).
--
--     psql -v app_role=guardrail_app -f 063_agent_onboarding_grants.sql
--
-- The role must not own the tables and must not be a superuser. Safe to run again.
--
--   agent_registrations    also UPDATE of caller, enabling, version, applied_version; no DELETE
--   agent_keys             SELECT, INSERT, DELETE: the list is rewritten with its agent
--   tenant_agent_names     SELECT, INSERT
--   tenant_agent_changes   SELECT, INSERT, UPDATE of status and approved_by
--
-- The context issuer's role (061) gets nothing new: it reads agent_registrations only.

REVOKE ALL ON agent_keys, tenant_agent_names, tenant_agent_changes FROM :"app_role";
GRANT UPDATE (caller, enabling, version, applied_version) ON agent_registrations
    TO :"app_role";
GRANT SELECT, INSERT, DELETE ON agent_keys TO :"app_role";
GRANT SELECT, INSERT ON tenant_agent_names TO :"app_role";
GRANT SELECT, INSERT ON tenant_agent_changes TO :"app_role";
GRANT UPDATE (status, approved_by) ON tenant_agent_changes TO :"app_role";
