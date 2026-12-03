-- M6-04 step 4, the known-payee list: privileges for the role the service connects as (run with
-- the other grant files by apply_app_role_grants).
--
--     psql -v app_role=guardrail_app -f 072_known_payee_grants.sql
--
-- The role must not own the tables and must not be a superuser. Safe to run again.
--
--   tenant_known_payees       SELECT, INSERT, DELETE (a removal), and UPDATE of the approval
--                             columns only (the trigger in 071 allows just pending -> active)
--   tenant_known_payee_audit  SELECT, INSERT (append-only; triggers refuse the rest)

REVOKE ALL ON tenant_known_payees, tenant_known_payee_audit FROM :"app_role";
REVOKE ALL ON SEQUENCE tenant_known_payee_audit_id_seq FROM :"app_role";
GRANT SELECT, INSERT, DELETE ON tenant_known_payees TO :"app_role";
GRANT UPDATE (status, expires_at, approved_by, approved_at) ON tenant_known_payees
    TO :"app_role";
GRANT SELECT, INSERT ON tenant_known_payee_audit TO :"app_role";
GRANT USAGE, SELECT ON SEQUENCE tenant_known_payee_audit_id_seq TO :"app_role";
