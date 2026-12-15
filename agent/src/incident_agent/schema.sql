-- The agent's tables, in its own database (agent, owned by agent_svc). Applied at
-- startup; every statement is idempotent. Remediation is not stored here yet: the
-- approval queue and its executor arrive in Phase 7.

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
