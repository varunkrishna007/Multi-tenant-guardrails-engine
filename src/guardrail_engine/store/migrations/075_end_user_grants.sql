-- M6-04 step 5: what the context issuer's role may do with the end-user key's row (run with 061
-- and 065 by apply_issuer_role_grants, after them).
--
--     psql -v issuer_role=guardrail_issuer -f 075_end_user_grants.sql
--
-- Safe to run again. The row is the platform's: no tenant sees it, and it has no row-level
-- policy. The issuer reads it, makes it and changes it, and removes nothing. The service's role
-- gets only SELECT on it, for the route that tells a tenant when its windows are whole: that is
-- 076's, not this file's.

REVOKE ALL ON end_user_key_epoch FROM :"issuer_role";
GRANT SELECT, INSERT, UPDATE ON end_user_key_epoch TO :"issuer_role";
-- agent_runs gains a column the insert writes: the grant of 065 already covers the table
