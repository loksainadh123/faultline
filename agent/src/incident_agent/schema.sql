-- The agent's tables, in its own database (agent, owned by agent_svc). Applied at
-- startup; every statement is idempotent.

CREATE TABLE IF NOT EXISTS incidents (
    id            uuid PRIMARY KEY,
    title         text NOT NULL,
    status        text NOT NULL
                  CHECK (status IN ('pending', 'investigating', 'diagnosed', 'needs_human', 'failed')),
    created_at    timestamptz NOT NULL,
    -- When the incident last took a new alert: grouping's time window starts here.
    last_alert_at timestamptz NOT NULL,
    -- Set when every alert in the incident has resolved.
    resolved_at   timestamptz
);
CREATE INDEX IF NOT EXISTS incidents_open ON incidents (last_alert_at) WHERE resolved_at IS NULL;
CREATE INDEX IF NOT EXISTS incidents_recent ON incidents (created_at DESC);

CREATE TABLE IF NOT EXISTS alerts (
    incident_id  uuid NOT NULL REFERENCES incidents ON DELETE CASCADE,
    fingerprint  text NOT NULL,
    name         text NOT NULL,
    service      text NOT NULL,
    status       text NOT NULL CHECK (status IN ('firing', 'resolved')),
    labels       jsonb NOT NULL,
    annotations  jsonb NOT NULL,
    starts_at    timestamptz NOT NULL,
    ends_at      timestamptz,
    received_at  timestamptz NOT NULL,
    updated_at   timestamptz NOT NULL,
    PRIMARY KEY (incident_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS alerts_fingerprint ON alerts (fingerprint);

CREATE TABLE IF NOT EXISTS investigations (
    id               uuid PRIMARY KEY,
    incident_id      uuid NOT NULL REFERENCES incidents ON DELETE CASCADE,
    provider         text NOT NULL,
    model            text NOT NULL,
    outcome          text NOT NULL CHECK (outcome IN ('diagnosed', 'failed')),
    error            text,
    budget_exhausted text,
    repairs          integer NOT NULL,
    -- Why the model was asked to repair its answer.
    repair_problems  text[] NOT NULL,
    input_tokens     integer NOT NULL,
    output_tokens    integer NOT NULL,
    started_at       timestamptz NOT NULL,
    duration_s       double precision NOT NULL
);
CREATE INDEX IF NOT EXISTS investigations_incident ON investigations (incident_id);

CREATE TABLE IF NOT EXISTS steps (
    investigation_id uuid NOT NULL REFERENCES investigations ON DELETE CASCADE,
    step             integer NOT NULL,
    stop             text NOT NULL,
    input_tokens     integer NOT NULL,
    output_tokens    integer NOT NULL,
    text             text NOT NULL,
    tool_calls       text[] NOT NULL,
    duration_ms      double precision NOT NULL,
    final_turn       boolean NOT NULL,
    PRIMARY KEY (investigation_id, step)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    investigation_id    uuid NOT NULL REFERENCES investigations ON DELETE CASCADE,
    seq                 integer NOT NULL,
    step                integer NOT NULL,
    name                text NOT NULL,
    arguments           jsonb NOT NULL,
    -- Empty when the call never reached a tool.
    tool_call_id        text NOT NULL,
    is_error            boolean NOT NULL,
    -- What the model saw: redacted and cut to size.
    content             text NOT NULL,
    duration_ms         double precision NOT NULL,
    injection_suspected boolean NOT NULL,
    PRIMARY KEY (investigation_id, seq)
);

CREATE TABLE IF NOT EXISTS diagnoses (
    investigation_id     uuid PRIMARY KEY REFERENCES investigations ON DELETE CASCADE,
    root_cause_service   text NOT NULL,
    category             text NOT NULL,
    -- After the evidence check; submitted_confidence is the model's own figure.
    confidence           double precision NOT NULL,
    submitted_confidence double precision NOT NULL,
    summary              text NOT NULL,
    suggested_action     text NOT NULL,
    needs_human          boolean NOT NULL,
    alternative          jsonb,
    -- Each item with its check: {tool_call_id, observation, quotes, verified, problem}.
    evidence             jsonb NOT NULL,
    verified_fraction    double precision NOT NULL
);

-- Remediation proposals and their approval (ADR 0017). Code builds them from a
-- diagnosis; a human approves or rejects each one; the executor, a separate process
-- with its own role, runs approved ones. Nothing here runs by itself.
CREATE TABLE IF NOT EXISTS actions (
    id               uuid PRIMARY KEY,
    incident_id      uuid NOT NULL REFERENCES incidents ON DELETE CASCADE,
    investigation_id uuid NOT NULL REFERENCES investigations ON DELETE CASCADE,
    -- Order within the investigation: flags are turned off before a restart.
    seq              integer NOT NULL,
    kind             text NOT NULL CHECK (kind IN ('unset_flags', 'restart_service')),
    service          text NOT NULL,
    -- unset_flags: each flag and the value it had when proposed, as the human saw it.
    flags            jsonb NOT NULL,
    reason           text NOT NULL,
    status           text NOT NULL CHECK (status IN
                     ('proposed', 'approved', 'rejected', 'expired', 'running', 'succeeded', 'failed')),
    proposed_at      timestamptz NOT NULL,
    -- A proposal is decided on before this, and while its incident is open, or never.
    expires_at       timestamptz NOT NULL,
    decided_at       timestamptz,
    decided_by       text,
    decision_note    text,
    started_at       timestamptz,
    finished_at      timestamptz,
    -- What the executor did or why it refused, in a sentence.
    result           text,
    UNIQUE (investigation_id, seq)
);
CREATE INDEX IF NOT EXISTS actions_incident ON actions (incident_id);
CREATE INDEX IF NOT EXISTS actions_open ON actions (status) WHERE status IN ('proposed', 'approved');

-- Every change of an action's status, written in the same transaction as the change.
-- No foreign key: the record of what was done outlives the incident it was about.
CREATE TABLE IF NOT EXISTS audit_log (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at          timestamptz NOT NULL,
    action_id   uuid NOT NULL,
    incident_id uuid NOT NULL,
    event       text NOT NULL CHECK (event IN
                ('proposed', 'approved', 'rejected', 'expired', 'started', 'succeeded', 'failed')),
    actor_kind  text NOT NULL CHECK (actor_kind IN ('agent', 'operator', 'executor')),
    -- The name the operator typed, or the process's own name. Not authenticated.
    actor       text NOT NULL,
    detail      jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_log_incident ON audit_log (incident_id, id);

-- Append-only. The table's owner could drop this trigger, so it guards against
-- mistakes in code, not against the owner; the executor's role gets INSERT only.
CREATE OR REPLACE FUNCTION audit_log_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_log is append-only: % refused', TG_OP;
END;
$$;
CREATE OR REPLACE TRIGGER audit_log_append_only
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_append_only();

-- The executor's role (infra/postgres/agent-db.sql) reads actions and records how
-- they ended, and appends to the audit log; it cannot propose, decide or delete.
-- Granted here, after the tables exist; the role is absent when the agent runs alone.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'executor_svc') THEN
        GRANT SELECT (id, resolved_at) ON incidents TO executor_svc;
        GRANT SELECT, UPDATE (status, started_at, finished_at, result) ON actions TO executor_svc;
        GRANT INSERT ON audit_log TO executor_svc;
    END IF;
END $$;
