-- Several machines (docs/multi-machine-plan.md, section 5.1): the computers Mu3Lab runs on,
-- where each app runs, the codes that let a computer join, and members asking to wake one.
-- The home machine's row is not inserted here: a migration can't read the hostname, so
-- ctl.machines.registry.ensure_home adds it when the API or the worker starts.
CREATE TABLE IF NOT EXISTS machines (
    -- A slug of the name, unique and never reused ("power-pc").
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    -- One of MACHINE_ICONS (ctl/store/control_state.py).
    icon TEXT NOT NULL DEFAULT 'server',
    role TEXT NOT NULL CHECK (role IN ('home', 'helper')),
    power TEXT NOT NULL DEFAULT 'always_on' CHECK (power IN ('always_on', 'sleeps')),
    idle_minutes INTEGER NOT NULL DEFAULT 60 CHECK (idle_minutes BETWEEN 10 AND 1440),
    wake_for_backups INTEGER NOT NULL DEFAULT 1 CHECK (wake_for_backups IN (0, 1)),
    -- An ISO time, 'always', or NULL.
    keep_awake_until TEXT,
    -- Tailscale's stable node ID: one computer, one row.
    node_id TEXT NOT NULL DEFAULT '',
    tailnet_ip TEXT NOT NULL DEFAULT '',
    dns_name TEXT NOT NULL DEFAULT '',
    ssh_user TEXT NOT NULL DEFAULT '',
    lan_ip TEXT NOT NULL DEFAULT '',
    lan_mac TEXT NOT NULL DEFAULT '',
    lan_iface TEXT NOT NULL DEFAULT '',
    -- "192.168.1.0/24"
    lan_cidr TEXT NOT NULL DEFAULT '',
    -- The machine's last report of its hardware (ctl.machines.registry.MachineFacts).
    facts_json TEXT NOT NULL DEFAULT '{}',
    agent_version TEXT NOT NULL DEFAULT '',
    -- Must match MACHINE_STATES (ctl/store/control_state.py).
    state TEXT NOT NULL DEFAULT 'joining'
        CHECK (state IN ('joining', 'on', 'going_to_sleep', 'asleep', 'waking', 'offline', 'updating', 'leaving')),
    state_since TEXT NOT NULL,
    last_seen TEXT,
    -- How long the last wake took, shown as "wakes in ~12 s".
    last_wake_seconds REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS machines_one_home ON machines(role) WHERE role = 'home';
CREATE UNIQUE INDEX IF NOT EXISTS machines_node ON machines(node_id) WHERE node_id != '';

-- Where each app runs. No row means the home machine, so today's installs need no data change.
CREATE TABLE IF NOT EXISTS app_machines (
    app_id TEXT PRIMARY KEY,
    machine_id TEXT NOT NULL REFERENCES machines(id),
    since TEXT NOT NULL,
    -- {"machine": "...", "paths": [...], "bytes": n, "moved_at": "..."} until the admin deletes it.
    old_copy_json TEXT
);

-- One-time codes that let a computer join; only the code's sha256 is kept.
CREATE TABLE IF NOT EXISTS machine_joins (
    id TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    machine_id TEXT
);

-- A member asking the administrators to wake a sleeping machine, one row per person and machine.
CREATE TABLE IF NOT EXISTS machine_wake_requests (
    machine_id TEXT NOT NULL REFERENCES machines(id),
    uid TEXT NOT NULL,
    app_id TEXT NOT NULL DEFAULT '',
    asked_at TEXT NOT NULL,
    answered_at TEXT,
    PRIMARY KEY (machine_id, uid)
);
