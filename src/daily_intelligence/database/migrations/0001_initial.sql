-- Initial schema for Daily Intelligence 0.1.0.
-- All timestamps are UTC ISO-8601 text ending in 'Z'. The local edition date is
-- stored separately so that it stays stable across timezone/DST changes.

CREATE TABLE sources (
    id              TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    url             TEXT NOT NULL,
    homepage        TEXT,
    language        TEXT NOT NULL,
    source_type     TEXT NOT NULL,
    weight          REAL NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    categories_json TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE source_health (
    source_id           TEXT PRIMARY KEY REFERENCES sources(id) ON DELETE CASCADE,
    etag                TEXT,
    last_modified       TEXT,
    last_attempt_at     TEXT,
    last_success_at     TEXT,
    last_status_code    INTEGER,
    last_error          TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    total_failures      INTEGER NOT NULL DEFAULT 0,
    total_successes     INTEGER NOT NULL DEFAULT 0,
    last_entry_count    INTEGER,
    updated_at          TEXT NOT NULL
);

CREATE TABLE articles (
    id                 TEXT PRIMARY KEY,
    canonical_url      TEXT NOT NULL,
    canonical_url_hash TEXT NOT NULL UNIQUE,
    original_url       TEXT NOT NULL,
    title              TEXT NOT NULL,
    normalized_title   TEXT NOT NULL,
    title_hash         TEXT NOT NULL,
    description        TEXT,
    description_text   TEXT,
    authors            TEXT,
    tags               TEXT,
    language           TEXT,
    published_at       TEXT,
    published_at_source TEXT NOT NULL,
    updated_at_feed    TEXT,
    first_seen_at      TEXT NOT NULL,
    last_seen_at       TEXT NOT NULL,
    collected_at       TEXT NOT NULL,
    image_url          TEXT,
    doi                TEXT,
    arxiv_id           TEXT,
    is_preprint        INTEGER NOT NULL DEFAULT 0,
    source_type        TEXT,
    created_at         TEXT NOT NULL
);

CREATE INDEX idx_articles_first_seen ON articles(first_seen_at);
CREATE INDEX idx_articles_published ON articles(published_at);
CREATE INDEX idx_articles_title_hash ON articles(title_hash);
CREATE INDEX idx_articles_canonical_url ON articles(canonical_url);

CREATE TABLE article_occurrences (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id    TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    source_id     TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    guid          TEXT,
    guid_hash     TEXT,
    link          TEXT,
    title         TEXT NOT NULL,
    summary       TEXT,
    authors       TEXT,
    tags          TEXT,
    language      TEXT,
    published_at  TEXT,
    updated_at    TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    collected_at  TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    is_update     INTEGER NOT NULL DEFAULT 0,
    UNIQUE (article_id, source_id)
);

CREATE UNIQUE INDEX idx_occurrences_guid ON article_occurrences(source_id, guid_hash)
    WHERE guid_hash IS NOT NULL;
CREATE INDEX idx_occurrences_article ON article_occurrences(article_id);

CREATE TABLE article_categories (
    article_id     TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    category_id    TEXT NOT NULL,
    relevance      REAL NOT NULL,
    decision       TEXT NOT NULL,
    reason         TEXT,
    matched_terms  TEXT,
    config_version TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (article_id, category_id)
);

CREATE INDEX idx_article_categories_category ON article_categories(category_id, decision);

CREATE TABLE article_scores (
    article_id     TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    category_id    TEXT NOT NULL,
    relevance      REAL NOT NULL,
    freshness      REAL NOT NULL,
    source_quality REAL NOT NULL,
    interest       REAL NOT NULL,
    novelty        REAL NOT NULL,
    score          REAL NOT NULL,
    components_json TEXT NOT NULL,
    reasons_json   TEXT NOT NULL,
    config_version TEXT NOT NULL,
    computed_at    TEXT NOT NULL,
    PRIMARY KEY (article_id, category_id)
);

CREATE INDEX idx_article_scores_score ON article_scores(category_id, score DESC);

CREATE TABLE story_clusters (
    id                      TEXT PRIMARY KEY,
    category_id             TEXT NOT NULL,
    representative_article_id TEXT NOT NULL,
    member_count            INTEGER NOT NULL,
    evidence_json           TEXT NOT NULL,
    created_at              TEXT NOT NULL
);

CREATE TABLE cluster_members (
    cluster_id        TEXT NOT NULL REFERENCES story_clusters(id) ON DELETE CASCADE,
    article_id        TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    similarity        REAL NOT NULL,
    is_representative INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (cluster_id, article_id)
);

CREATE INDEX idx_cluster_members_article ON cluster_members(article_id);

CREATE TABLE story_history (
    fingerprint   TEXT PRIMARY KEY,
    article_id    TEXT NOT NULL,
    edition_date  TEXT NOT NULL,
    category_id   TEXT NOT NULL,
    title         TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE INDEX idx_story_history_date ON story_history(edition_date);

CREATE TABLE collection_runs (
    id                TEXT PRIMARY KEY,
    slot              TEXT NOT NULL,
    trigger           TEXT NOT NULL,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    outcome           TEXT NOT NULL,
    sources_attempted INTEGER NOT NULL DEFAULT 0,
    sources_succeeded INTEGER NOT NULL DEFAULT 0,
    sources_failed    INTEGER NOT NULL DEFAULT 0,
    sources_unchanged INTEGER NOT NULL DEFAULT 0,
    entries_seen      INTEGER NOT NULL DEFAULT 0,
    articles_new      INTEGER NOT NULL DEFAULT 0,
    articles_updated  INTEGER NOT NULL DEFAULT 0,
    error_summary     TEXT
);

CREATE INDEX idx_collection_runs_started ON collection_runs(started_at DESC);

CREATE TABLE editions (
    id                  TEXT PRIMARY KEY,
    edition_date        TEXT NOT NULL,
    destination         TEXT NOT NULL,
    destination_alias   TEXT NOT NULL,
    cutoff_at           TEXT NOT NULL,
    prepared_at         TEXT NOT NULL,
    scheduled_publish_at TEXT NOT NULL,
    published_at        TEXT,
    state               TEXT NOT NULL,
    story_count         INTEGER NOT NULL DEFAULT 0,
    article_count       INTEGER NOT NULL DEFAULT 0,
    source_healthy_count INTEGER NOT NULL DEFAULT 0,
    source_failed_count INTEGER NOT NULL DEFAULT 0,
    degraded            INTEGER NOT NULL DEFAULT 0,
    config_version      TEXT NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    UNIQUE (destination_alias, edition_date)
);

CREATE INDEX idx_editions_state ON editions(state);

CREATE TABLE edition_articles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    edition_id          TEXT NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
    article_id          TEXT REFERENCES articles(id) ON DELETE SET NULL,
    category_id         TEXT NOT NULL,
    rank                INTEGER NOT NULL,
    score               REAL NOT NULL,
    title_snapshot      TEXT NOT NULL,
    url_snapshot        TEXT NOT NULL,
    source_name_snapshot TEXT NOT NULL,
    published_at_snapshot TEXT,
    excerpt_snapshot    TEXT,
    language            TEXT,
    is_preprint         INTEGER NOT NULL DEFAULT 0,
    alternate_links_json TEXT,
    UNIQUE (edition_id, article_id)
);

CREATE INDEX idx_edition_articles_edition ON edition_articles(edition_id, category_id, rank);

CREATE TABLE delivery_messages (
    id                TEXT PRIMARY KEY,
    edition_id        TEXT NOT NULL REFERENCES editions(id) ON DELETE CASCADE,
    message_index     INTEGER NOT NULL,
    kind              TEXT NOT NULL,
    category_id       TEXT,
    payload_json      TEXT NOT NULL,
    payload_hash      TEXT NOT NULL,
    state             TEXT NOT NULL,
    discord_message_id TEXT,
    attempt_count     INTEGER NOT NULL DEFAULT 0,
    next_attempt_at   TEXT,
    last_error        TEXT,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL,
    sent_at           TEXT,
    UNIQUE (edition_id, message_index)
);

CREATE INDEX idx_delivery_messages_state ON delivery_messages(state);

CREATE TABLE delivery_attempts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id      TEXT NOT NULL REFERENCES delivery_messages(id) ON DELETE CASCADE,
    attempt_number  INTEGER NOT NULL,
    attempted_at    TEXT NOT NULL,
    finished_at     TEXT,
    outcome         TEXT NOT NULL,
    status_code     INTEGER,
    error_class     TEXT,
    error_message   TEXT,
    retry_after_seconds REAL
);

CREATE INDEX idx_delivery_attempts_message ON delivery_attempts(message_id);

CREATE TABLE operational_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
