-- M8-04 step 6: what the context issuer's role may do with runs (run with 061 by
-- apply_issuer_role_grants, after it).
--
--     psql -v issuer_role=guardrail_issuer -f 065_agent_run_grants.sql
--
-- Safe to run again. It adds, removes expired rows and reads: no UPDATE. It is the one table the
-- issuer's role writes. The service's role gets nothing: offboarding deletes through its own
-- function.

REVOKE ALL ON agent_runs FROM :"issuer_role";
GRANT SELECT, INSERT, DELETE ON agent_runs TO :"issuer_role";
