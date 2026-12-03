-- Several machines (docs/multi-machine-plan.md, 9.5): the machine each app of an install batch goes to.
-- The download manager pulls its images on that machine before the app's install job starts.
-- '' means the home machine (a batch made before machines were recorded).
ALTER TABLE install_batch_items ADD COLUMN machine TEXT NOT NULL DEFAULT '';
