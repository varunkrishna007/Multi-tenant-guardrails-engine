-- M6-04 step 4, the tenant's list of known payees (docs/m6-04-payee-named-design.md): payees that
-- count as named by the user in every run of the tenant. 072 gives the service role its
-- privileges, 073 the operator role's policies.
--
-- Plain SQL, safe to run more than once, PostgreSQL 14 or later. Run as the owner role, after 006
-- (row-level security).
--
-- tenant_known_payees: one row per entry. **No payee in the clear and no hash ever leaves the
-- service**: the entry keeps the keyed hash (the one a run keeps for a payee), the last four
-- characters as a hint, and a label for people. ``key_check`` is a short check of the key the hash
-- was made under: an engine that holds another key ignores the entry. An entry is ``pending`` until
-- a second person approves it, where the tenant needs two, and ``active`` after. The only change
-- to a row is that move (the trigger allows nothing else); a row can be deleted (a removal), and
-- the audit below keeps what was done.
--
-- tenant_known_payee_audit (class A): every add, approval, refused approval (the payee the approver
-- typed wasn't the entry's) and removal, with the actor, the entry and its hint. Append-only.

CREATE TABLE IF NOT EXISTS tenant_known_payees (
    tenant_id    text        NOT NULL CHECK (tenant_id ~ '^t_[0-9a-z]{1,32}$'),
    id           text        NOT NULL CHECK (id ~ '^kp_[0-9a-f]{24}$'),
    payee_hash   text        NOT NULL CHECK (payee_hash ~ '^[0-9a-f]{64}$'),
    key_check    text        NOT NULL CHECK (key_check ~ '^[0-9a-f]{8}$'),
    hint         text        NOT NULL CHECK (char_length(hint) BETWEEN 1 AND 4),
    label        text        NOT NULL DEFAULT '' CHECK (char_length(label) <= 64),
    status       text        NOT NULL CHECK (status IN ('pending', 'active')),
    added_by     text        NOT NULL CHECK (added_by <> '' AND char_length(added_by) <= 1024),
    added_at     timestamptz NOT NULL,
    expires_at   timestamptz,
    approved_by  text        CHECK (approved_by <> '' AND char_length(approved_by) <= 1024),
    approved_at  timestamptz,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, key_check, payee_hash),
    -- a pending entry lapses; an active one does not
    CHECK ((status = 'pending') = (expires_at IS NOT NULL)),
    CHECK ((status = 'active') OR (approved_by IS NULL AND approved_at IS NULL)),
    CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
    -- Never by the one who added it: the database refuses it too.
    CHECK (approved_by IS NULL OR approved_by <> added_by)
);

CREATE INDEX IF NOT EXISTS tenant_known_payees_by_tenant
    ON tenant_known_payees (tenant_id, added_at, id);

CREATE OR REPLACE FUNCTION tenant_known_payees_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RETURN OLD;  -- a removal
    END IF;
    IF TG_OP <> 'UPDATE' THEN
        RAISE EXCEPTION 'tenant_known_payees: % is not allowed', TG_OP
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF (NEW.tenant_id, NEW.id, NEW.payee_hash, NEW.key_check, NEW.hint, NEW.label, NEW.added_by,
        NEW.added_at)
       IS DISTINCT FROM
       (OLD.tenant_id, OLD.id, OLD.payee_hash, OLD.key_check, OLD.hint, OLD.label, OLD.added_by,
        OLD.added_at) THEN
        RAISE EXCEPTION 'tenant_known_payees: only the approval may change'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.status = 'pending' AND NEW.status = 'active'
       AND NEW.approved_by IS NOT NULL AND NEW.approved_at IS NOT NULL
       AND NEW.expires_at IS NULL THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'tenant_known_payees: that change is not allowed'
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE OR REPLACE TRIGGER tenant_known_payees_no_other_change
    BEFORE UPDATE OR DELETE ON tenant_known_payees
    FOR EACH ROW EXECUTE FUNCTION tenant_known_payees_guard();
CREATE OR REPLACE TRIGGER tenant_known_payees_no_truncate
    BEFORE TRUNCATE ON tenant_known_payees
    FOR EACH STATEMENT EXECUTE FUNCTION tenant_known_payees_guard();

ALTER TABLE tenant_known_payees ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_known_payees FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_scope ON tenant_known_payees;
CREATE POLICY tenant_scope ON tenant_known_payees
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));

CREATE TABLE IF NOT EXISTS tenant_known_payee_audit (
    id           bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id    text        NOT NULL CHECK (tenant_id ~ '^t_[0-9a-z]{1,32}$'),
    at           timestamptz NOT NULL,
    action       text        NOT NULL CHECK (action IN ('added', 'approved', 'refused', 'removed')),
    actor        text        NOT NULL CHECK (actor <> '' AND char_length(actor) <= 1024),
    entry_id     text        NOT NULL CHECK (entry_id ~ '^kp_[0-9a-f]{24}$'),
    hint         text        NOT NULL CHECK (char_length(hint) BETWEEN 1 AND 4),
    detail       text        NOT NULL DEFAULT '' CHECK (char_length(detail) <= 200),
    cross_tenant boolean     NOT NULL,
    operator     boolean     NOT NULL
);

CREATE INDEX IF NOT EXISTS tenant_known_payee_audit_by_tenant
    ON tenant_known_payee_audit (tenant_id, id);

CREATE OR REPLACE FUNCTION tenant_known_payee_audit_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'tenant_known_payee_audit is append-only: % is not allowed', TG_OP
        USING ERRCODE = 'restrict_violation';
END;
$$;

CREATE OR REPLACE TRIGGER tenant_known_payee_audit_no_update_or_delete
    BEFORE UPDATE OR DELETE ON tenant_known_payee_audit
    FOR EACH ROW EXECUTE FUNCTION tenant_known_payee_audit_immutable();
CREATE OR REPLACE TRIGGER tenant_known_payee_audit_no_truncate
    BEFORE TRUNCATE ON tenant_known_payee_audit
    FOR EACH STATEMENT EXECUTE FUNCTION tenant_known_payee_audit_immutable();

ALTER TABLE tenant_known_payee_audit ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_known_payee_audit FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_scope ON tenant_known_payee_audit;
CREATE POLICY tenant_scope ON tenant_known_payee_audit
    USING (tenant_id = current_setting('app.tenant_id', true))
    WITH CHECK (tenant_id = current_setting('app.tenant_id', true));
