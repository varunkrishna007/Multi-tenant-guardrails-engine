-- M8-04 the context issuer's own role: it reads the registry and changes nothing in it.
--
--     psql -v issuer_role=guardrail_issuer -f 061_issuer_role_grants.sql
--
-- Not the service's role. It must not own the tables and must not be a superuser. Safe to run
-- again. What it needs to read the tenant directory comes with the directory it is given.

REVOKE ALL ON agent_registrations, agent_registry_audit FROM :"issuer_role";
GRANT SELECT ON agent_registrations TO :"issuer_role";
