-- Scope uploads, calibrations and runs to an owner. Existing rows belong to the single local profile.
-- Runs with PRAGMA foreign_keys = OFF (set by the migration runner) because tables are rebuilt.
BEGIN IMMEDIATE;

ALTER TABLE sources ADD COLUMN owner TEXT NOT NULL DEFAULT 'local';
CREATE INDEX IF NOT EXISTS sources_owner ON sources (owner, is_upload, created_at DESC);

CREATE TABLE calibrations_v3 (
    owner TEXT NOT NULL,
    camera TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version BETWEEN 1 AND 256),
    spaces TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner, camera, version)
);
INSERT INTO calibrations_v3 SELECT 'local', camera, version, spaces, created_at FROM calibrations;

CREATE TABLE runs_v3 (
    run_id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    camera TEXT NOT NULL,
    version INTEGER NOT NULL,
    source TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT NOT NULL,
    as_of TEXT,
    final_spaces TEXT NOT NULL,
    evaluation TEXT NOT NULL,
    performance TEXT NOT NULL,
    frame_count INTEGER NOT NULL DEFAULT 45,
    fps REAL NOT NULL DEFAULT 5.0,
    width INTEGER NOT NULL DEFAULT 480,
    height INTEGER NOT NULL DEFAULT 280,
    UNIQUE (owner, source, source_hash, version, model),
    FOREIGN KEY (owner, camera, version) REFERENCES calibrations_v3 (owner, camera, version)
);
INSERT INTO runs_v3 (run_id, owner, camera, version, source, source_hash, model, started_at, completed_at, as_of,
                     final_spaces, evaluation, performance, frame_count, fps, width, height)
SELECT run_id, 'local', camera, version, source, source_hash, model, started_at, completed_at, as_of,
       final_spaces, evaluation, performance, frame_count, fps, width, height FROM runs;

DROP TABLE runs;
DROP TABLE calibrations;
ALTER TABLE calibrations_v3 RENAME TO calibrations;
ALTER TABLE runs_v3 RENAME TO runs;
CREATE INDEX runs_recent ON runs (owner, source, version, completed_at DESC, run_id DESC);

PRAGMA user_version = 3;
COMMIT;
