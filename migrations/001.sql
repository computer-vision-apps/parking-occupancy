BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS calibrations (
    camera TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version BETWEEN 1 AND 256),
    spaces TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (camera, version)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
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
    UNIQUE (source, source_hash, version, model),
    FOREIGN KEY (camera, version) REFERENCES calibrations (camera, version)
);
CREATE INDEX IF NOT EXISTS runs_recent ON runs (source, version, completed_at DESC, run_id DESC);

CREATE TABLE IF NOT EXISTS state_events (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    frame INTEGER NOT NULL CHECK (frame BETWEEN 0 AND 44),
    space_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('OCCUPIED', 'FREE', 'UNKNOWN')),
    confidence REAL CHECK (confidence BETWEEN 0 AND 1),
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, frame, space_id)
);

CREATE TABLE IF NOT EXISTS corrections (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    frame INTEGER NOT NULL CHECK (frame BETWEEN 0 AND 44),
    space_id TEXT NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('OCCUPIED', 'FREE', 'UNKNOWN')),
    at_utc TEXT NOT NULL,
    PRIMARY KEY (run_id, frame, space_id, label)
);

PRAGMA user_version = 1;
COMMIT;
