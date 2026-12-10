-- MigrateOS engine state. Written for SQLite now; kept to portable SQL so it
-- can move to PostgreSQL later. Every table is keyed by migration_id.

CREATE TABLE IF NOT EXISTS migrations (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    source_kind     TEXT NOT NULL,          -- 'local-json' now, 'jira-cloud' later
    source_ref      TEXT NOT NULL,          -- folder path or site + project key
    notion_parent   TEXT,
    state           TEXT NOT NULL DEFAULT 'draft',
    plan_version    INTEGER,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    kind            TEXT NOT NULL,          -- extract, profile, plan, run, verify
    state           TEXT NOT NULL,          -- queued, running, done, failed, interrupted
    progress_done   INTEGER NOT NULL DEFAULT 0,
    progress_total  INTEGER,
    claimed_by      TEXT,
    heartbeat_at    TEXT,
    error           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshot_fields (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    field_id        TEXT NOT NULL,
    name            TEXT NOT NULL,
    custom          INTEGER NOT NULL,
    schema_json     TEXT NOT NULL,
    PRIMARY KEY (migration_id, field_id)
);

CREATE TABLE IF NOT EXISTS snapshot_issues (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    issue_key       TEXT NOT NULL,
    issue_id        TEXT NOT NULL,
    raw_json        TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    scanned_at      TEXT NOT NULL,
    PRIMARY KEY (migration_id, issue_key)
);

CREATE TABLE IF NOT EXISTS snapshot_files (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    attachment_id   TEXT NOT NULL,
    issue_key       TEXT NOT NULL,
    filename        TEXT NOT NULL,
    size_bytes      INTEGER NOT NULL,
    mime_type       TEXT,
    content_hash    TEXT,                   -- NULL until the bytes are stored
    PRIMARY KEY (migration_id, attachment_id)
);

CREATE TABLE IF NOT EXISTS field_cards (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    field_id        TEXT NOT NULL,
    card_json       TEXT NOT NULL,
    PRIMARY KEY (migration_id, field_id)
);

CREATE TABLE IF NOT EXISTS plans (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    version         INTEGER NOT NULL,
    status          TEXT NOT NULL,          -- draft, approved
    plan_json       TEXT NOT NULL,
    plan_hash       TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    approved_at     TEXT,
    PRIMARY KEY (migration_id, version)
);

CREATE TABLE IF NOT EXISTS ai_calls (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    agent           TEXT NOT NULL,
    model           TEXT,                   -- e.g. openai:<model>; NULL when AI is off
    level           INTEGER NOT NULL,       -- 0 first try, 1+ escalations
    item_ids        TEXT NOT NULL,          -- JSON list of the items in this call
    system_prompt   TEXT NOT NULL,
    user_prompt     TEXT NOT NULL,
    answer_text     TEXT,
    check_json      TEXT,                   -- per-item check errors
    error           TEXT,                   -- transport or parse failure
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS writes (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    item_kind       TEXT NOT NULL,          -- page, chunk, relation, comment, file
    item_key        TEXT NOT NULL,          -- e.g. DEMO-12 or DEMO-12#chunk3
    payload_hash    TEXT NOT NULL,
    state           TEXT NOT NULL,          -- intended, sent, done, failed
    notion_id       TEXT,
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (migration_id, item_kind, item_key)
);

CREATE TABLE IF NOT EXISTS ledger (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    issue_key       TEXT NOT NULL,          -- '*' for project-wide items such as history
    field_id        TEXT NOT NULL,          -- field id, 'page', 'comment:<id>', 'attachment:<id>'
    item_type       TEXT NOT NULL DEFAULT 'property', -- page, property, body, relation, comment, file, history
    status          TEXT NOT NULL,          -- preserved, changed, lost, unverified
    severity        TEXT,                   -- critical, high, medium, low (NULL when preserved)
    expected        INTEGER NOT NULL DEFAULT 0, -- 1 = an approved rule predicted this
    needs_review    INTEGER NOT NULL DEFAULT 0,
    source_summary  TEXT,
    notion_summary  TEXT,
    reason          TEXT,
    meaning_verdict TEXT,                   -- A11 JSON: verdict, quotes, reason, source
    user_review     TEXT,                   -- person's resolution; kept across re-verifies
    verified_at     TEXT,
    PRIMARY KEY (migration_id, issue_key, field_id)
);

CREATE TABLE IF NOT EXISTS examples (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    agent           TEXT NOT NULL,
    item_json       TEXT NOT NULL,          -- what the agent was shown
    suggested_json  TEXT,                   -- what it proposed
    chosen_json     TEXT NOT NULL,          -- what the person chose
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS people_map (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    jira_account_id TEXT NOT NULL,
    jira_name       TEXT NOT NULL,
    jira_email      TEXT,                   -- often hidden by Jira privacy settings
    issues          INTEGER NOT NULL,       -- how many issues mention this person
    notion_user_id  TEXT,
    notion_name     TEXT,
    method          TEXT NOT NULL,          -- email (exact), name (suggestion only), person, none
    confirmed       INTEGER NOT NULL DEFAULT 0, -- 1 = a person decided; kept across re-matching
    PRIMARY KEY (migration_id, jira_account_id)
);

CREATE TABLE IF NOT EXISTS reports (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    version         INTEGER NOT NULL,
    ledger_hash     TEXT NOT NULL,          -- fingerprint of the exact ledger that was signed
    summary_json    TEXT NOT NULL,
    signer          TEXT NOT NULL,
    role            TEXT NOT NULL,
    signed_at       TEXT NOT NULL,
    html            TEXT NOT NULL,
    PRIMARY KEY (migration_id, version)
);

CREATE TABLE IF NOT EXISTS scan_findings (
    migration_id    TEXT PRIMARY KEY REFERENCES migrations(id),
    findings_json   TEXT NOT NULL,          -- hidden or missing issues, found by the last scan
    updated_at      TEXT NOT NULL
);

-- Pre-flight: what will happen to every item before anything is written, with options and decisions.
CREATE TABLE IF NOT EXISTS preflight (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    version         INTEGER NOT NULL,
    status          TEXT NOT NULL,          -- draft, approved
    basis_hash      TEXT NOT NULL,          -- snapshot + plan + policy it was computed from
    report_json     TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    approved_at     TEXT,
    approved_by     TEXT,
    PRIMARY KEY (migration_id, version)
);

-- A person's choice for one pre-flight finding. Kept across pre-flight versions (same finding id).
CREATE TABLE IF NOT EXISTS decisions (
    migration_id    TEXT NOT NULL REFERENCES migrations(id),
    finding_id      TEXT NOT NULL,
    choice          TEXT NOT NULL,
    note            TEXT,
    decided_by      TEXT NOT NULL,
    decided_at      TEXT NOT NULL,
    PRIMARY KEY (migration_id, finding_id)
);
