CREATE TABLE IF NOT EXISTS curation_batches (
 id TEXT PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id), source_sha256 TEXT NOT NULL,
 start_ordinal INTEGER NOT NULL, end_ordinal INTEGER NOT NULL, revision TEXT NOT NULL,
 label TEXT NOT NULL, legacy INTEGER NOT NULL DEFAULT 0, manifest_json TEXT NOT NULL,
 published_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS curation_batch_members (
 batch_id TEXT NOT NULL REFERENCES curation_batches(id), biography_id INTEGER NOT NULL UNIQUE REFERENCES biographies(id),
 source_ordinal INTEGER NOT NULL, PRIMARY KEY(batch_id,biography_id)
);
CREATE TABLE IF NOT EXISTS curation_footnote_links (
 biography_id INTEGER NOT NULL REFERENCES biographies(id), source_sha256 TEXT NOT NULL, revision TEXT NOT NULL,
 marker_start INTEGER NOT NULL, marker_end INTEGER NOT NULL, body_start INTEGER NOT NULL, body_end INTEGER NOT NULL,
 reason TEXT NOT NULL, PRIMARY KEY(biography_id,marker_start),
 CHECK(marker_start<marker_end), CHECK(body_start<body_end)
);
