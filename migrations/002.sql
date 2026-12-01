BEGIN IMMEDIATE;

CREATE TABLE IF NOT EXISTS sources (
    source_id TEXT PRIMARY KEY,
    camera TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('image', 'video', 'timelapse')),
    width INTEGER NOT NULL CHECK (width > 0),
    height INTEGER NOT NULL CHECK (height > 0),
    fps REAL NOT NULL CHECK (fps > 0),
    frame_count INTEGER NOT NULL CHECK (frame_count >= 1),
    media_path TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    attribution TEXT,
    is_upload INTEGER NOT NULL DEFAULT 0 CHECK (is_upload IN (0, 1)),
    created_at TEXT NOT NULL,
    expires_at TEXT
);

ALTER TABLE runs ADD COLUMN frame_count INTEGER NOT NULL DEFAULT 45;
ALTER TABLE runs ADD COLUMN fps REAL NOT NULL DEFAULT 5.0;
ALTER TABLE runs ADD COLUMN width INTEGER NOT NULL DEFAULT 480;
ALTER TABLE runs ADD COLUMN height INTEGER NOT NULL DEFAULT 280;

CREATE TABLE state_events_v2 (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    frame INTEGER NOT NULL CHECK (frame >= 0),
    space_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('OCCUPIED', 'FREE', 'UNKNOWN')),
    confidence REAL CHECK (confidence BETWEEN 0 AND 1),
    reason TEXT NOT NULL,
    PRIMARY KEY (run_id, frame, space_id)
);
INSERT INTO state_events_v2 SELECT run_id, frame, space_id, state, confidence, reason FROM state_events;
DROP TABLE state_events;
ALTER TABLE state_events_v2 RENAME TO state_events;

CREATE TABLE corrections_v2 (
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    frame INTEGER NOT NULL CHECK (frame >= 0),
    space_id TEXT NOT NULL,
    label TEXT NOT NULL CHECK (label IN ('OCCUPIED', 'FREE', 'UNKNOWN')),
    at_utc TEXT NOT NULL,
    PRIMARY KEY (run_id, frame, space_id, label)
);
INSERT INTO corrections_v2 SELECT run_id, frame, space_id, label, at_utc FROM corrections;
DROP TABLE corrections;
ALTER TABLE corrections_v2 RENAME TO corrections;

PRAGMA user_version = 2;
COMMIT;
