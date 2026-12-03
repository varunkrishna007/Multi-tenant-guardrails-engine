-- M6-04 step 5: the service's role may READ the end-user key's row, for the route that tells a
-- tenant when its windows are whole (run with the other grant files by apply_app_role_grants).
--
--     psql -v app_role=guardrail_app -f 076_end_user_key_read_grants.sql
--
-- Safe to run again. SELECT only: the row is the context issuer's to write. It names no person,
-- tenant or key (a short check of the key, and a time).

REVOKE ALL ON end_user_key_epoch FROM :"app_role";
GRANT SELECT ON end_user_key_epoch TO :"app_role";
