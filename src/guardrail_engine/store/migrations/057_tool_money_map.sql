-- M6-04 step 1: a tool's money map (which arguments of a call are its amount, currency and
-- payee), the map a held edit proposes, and the map each class A row carries. A change to an
-- accepted tool's map can be held for a second person (hold reason 'money_map'), which only a
-- pending edit is: an entry's own hold_reason keeps its two values.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after
-- 027. The service role's table-level grants (016) already cover the columns.

ALTER TABLE tenant_tools
    ADD COLUMN IF NOT EXISTS money jsonb CHECK (jsonb_typeof(money) = 'object'),
    ADD COLUMN IF NOT EXISTS pending_money jsonb CHECK (jsonb_typeof(pending_money) = 'object');

ALTER TABLE tenant_tools DROP CONSTRAINT IF EXISTS tenant_tools_money_not_read_only;
ALTER TABLE tenant_tools ADD CONSTRAINT tenant_tools_money_not_read_only CHECK (
    (money IS NULL OR NOT read_only)
    AND (pending_money IS NULL OR pending_read_only IS FALSE));

ALTER TABLE tenant_tools DROP CONSTRAINT IF EXISTS tenant_tools_pending_reason_check;
ALTER TABLE tenant_tools ADD CONSTRAINT tenant_tools_pending_reason_check CHECK (
    pending_reason IN ('screening', 'vocabulary', 'money_map'));

ALTER TABLE tenant_tool_audit
    ADD COLUMN IF NOT EXISTS money jsonb CHECK (jsonb_typeof(money) = 'object');

ALTER TABLE tenant_tool_audit DROP CONSTRAINT IF EXISTS tenant_tool_audit_reason_check;
ALTER TABLE tenant_tool_audit ADD CONSTRAINT tenant_tool_audit_reason_check CHECK (
    reason IN ('screening', 'vocabulary', 'money_map'));
