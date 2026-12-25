CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

CREATE TABLE IF NOT EXISTS ti_events (
    event_id           TEXT NOT NULL,
    dedup_key          TEXT NOT NULL,
    event_month        DATE NOT NULL DEFAULT date_trunc('month', now())::date,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    raw_timestamp      TIMESTAMPTZ,
    source             TEXT NOT NULL DEFAULT '',
    ioc_type           TEXT NOT NULL DEFAULT '',
    ioc_value          TEXT NOT NULL DEFAULT '',
    category           TEXT NOT NULL DEFAULT '',
    severity           TEXT NOT NULL DEFAULT '',
    confidence         INT,
    description        TEXT NOT NULL DEFAULT '',
    raw_payload        JSONB NOT NULL,
    l1_score           DOUBLE PRECISION,
    l1_decision        TEXT NOT NULL DEFAULT 'ingested',
    verdict            TEXT,
    verdict_confidence INT,
    verdict_json       JSONB,
    rex_review_json    JSONB,
    notified           BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (event_id, event_month),
    UNIQUE (dedup_key, event_month)
) PARTITION BY RANGE (event_month);

CREATE TABLE IF NOT EXISTS ti_events_2026_12
    PARTITION OF ti_events FOR VALUES FROM ('2026-12-01') TO ('2027-01-01');

CREATE TABLE IF NOT EXISTS ti_events_2027_01
    PARTITION OF ti_events FOR VALUES FROM ('2027-01-01') TO ('2027-02-01');

CREATE TABLE IF NOT EXISTS ti_events_default
    PARTITION OF ti_events DEFAULT;

CREATE INDEX IF NOT EXISTS idx_ti_events_created_at
    ON ti_events (created_at DESC);

CREATE INDEX IF NOT EXISTS idx_ti_events_ioc_trgm
    ON ti_events USING gin (ioc_value gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_ti_events_desc_trgm
    ON ti_events USING gin (description gin_trgm_ops);

CREATE INDEX IF NOT EXISTS idx_ti_events_source_cat
    ON ti_events (source, ioc_type, category);

CREATE TABLE IF NOT EXISTS ti_feedback (
    feedback_id   BIGSERIAL PRIMARY KEY,
    event_id      TEXT NOT NULL,
    operator_id   TEXT NOT NULL,
    label         TEXT NOT NULL CHECK (label IN ('TP', 'FP', 'UNCERTAIN')),
    reason        TEXT NOT NULL DEFAULT '',
    add_whitelist BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ti_feedback_event_created
    ON ti_feedback (event_id, created_at DESC);

CREATE TABLE IF NOT EXISTS ti_source_weights (
    source          TEXT NOT NULL,
    ioc_type        TEXT NOT NULL,
    category        TEXT NOT NULL,
    tp_count        INT NOT NULL DEFAULT 0,
    fp_count        INT NOT NULL DEFAULT 0,
    prior_precision DOUBLE PRECISION NOT NULL DEFAULT 0.5,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source, ioc_type, category)
);

CREATE TABLE IF NOT EXISTS ti_whitelist (
    whitelist_id    BIGSERIAL PRIMARY KEY,
    match_type      TEXT NOT NULL,
    match_value     TEXT NOT NULL,
    source_event_id TEXT,
    operator_id     TEXT NOT NULL DEFAULT '',
    reason          TEXT NOT NULL DEFAULT '',
    expires_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (match_type, match_value)
);

CREATE INDEX IF NOT EXISTS idx_ti_whitelist_lookup
    ON ti_whitelist (match_type, match_value, expires_at);

CREATE TABLE IF NOT EXISTS ti_prompt_proposals (
    proposal_id   TEXT PRIMARY KEY,
    agent_name    TEXT NOT NULL DEFAULT 'threat-triage-agent',
    diff_text     TEXT NOT NULL,
    metrics_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'rolled_back')),
    snapshot_path TEXT,
    reviewed_by   TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    reviewed_at   TIMESTAMPTZ
);
