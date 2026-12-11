-- Several machines (docs/multi-machine-plan.md, 15.4): a machine that was removed or forgotten keeps its row,
-- because app_machines.machine_id is a foreign key and the apps that ran there stay recorded as lost.
-- The time it left; NULL for a machine that is part of Mu3Lab.
ALTER TABLE machines ADD COLUMN forgotten_at TEXT;
