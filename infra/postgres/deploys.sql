-- Deploy log in the faultline database: one row per deploy, written by
-- scripts/deploy.sh, read by the agent's get_recent_deploys tool (Phase 4) to
-- correlate an incident with recent changes. Idempotent: deploy.sh applies it
-- before every insert, so the table exists without a separate migration step.
CREATE TABLE IF NOT EXISTS deploys (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service       TEXT        NOT NULL,
    version       TEXT        NOT NULL,
    git_sha       TEXT        NOT NULL,
    -- When the new container was healthy, i.e. when the version began serving.
    deployed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Feature flags the deploy turned on or off ({"flag": true}); Phase 3's
    -- bad-deploy scenario fills it, a plain rebuild leaves it empty.
    changed_flags JSONB       NOT NULL DEFAULT '{}'
        CHECK (jsonb_typeof(changed_flags) = 'object')
);

-- get_recent_deploys asks "what changed since <time>", optionally per service.
CREATE INDEX IF NOT EXISTS deploys_deployed_at ON deploys (deployed_at);
