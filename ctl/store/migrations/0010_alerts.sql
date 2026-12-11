-- Alerts: what Mu3Lab tells people without being asked (ctl/alerts/).
-- One row per thing that is wrong or ready, kept while it lasts and for a while after it clears.
CREATE TABLE IF NOT EXISTS alerts (
    key TEXT PRIMARY KEY,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    -- "admins", or "person:<Authentik subject>" for something only that person needs to know.
    audience TEXT NOT NULL,
    raised_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    resolved_at TEXT,
    pushed_at TEXT
);
CREATE INDEX IF NOT EXISTS alerts_open ON alerts(resolved_at, raised_at);

-- Which alerts each person has seen, by the time the alert was (last) raised.
CREATE TABLE IF NOT EXISTS alert_reads (
    person TEXT NOT NULL,
    key TEXT NOT NULL,
    raised_at TEXT NOT NULL,
    PRIMARY KEY (person, key)
);

-- Phones and computers that asked for notifications (Web Push), one row per browser.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    endpoint TEXT PRIMARY KEY,
    person TEXT NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    device TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_sent_at TEXT,
    failures INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS push_subscriptions_person ON push_subscriptions(person);
