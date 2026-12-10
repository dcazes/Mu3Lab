-- Home follows the power (docs/multi-machine-plan.md, 16.4).
-- The usual home: the machine home goes back to after another stood in. One row at most.
ALTER TABLE machines ADD COLUMN preferred_home INTEGER NOT NULL DEFAULT 0;
-- Set up to stand in: it keeps a copy of the core in its standby folder.
ALTER TABLE machines ADD COLUMN can_stand_in INTEGER NOT NULL DEFAULT 0;
ALTER TABLE machines ADD COLUMN standby_copy_at TEXT;
ALTER TABLE machines ADD COLUMN standby_copy_fingerprint TEXT;
ALTER TABLE machines ADD COLUMN standby_copy_generation INTEGER;
-- Which machine serves the core, numbered: +1 at every move of the home.
CREATE TABLE home_epoch (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    generation INTEGER NOT NULL,
    machine_id TEXT NOT NULL,
    since TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('install', 'move', 'stand_in', 'hand_back'))
);
UPDATE machines SET preferred_home = 1 WHERE role = 'home';
INSERT INTO home_epoch (id, generation, machine_id, since, reason)
SELECT 1, 1, id, strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'), 'install' FROM machines WHERE role = 'home';
