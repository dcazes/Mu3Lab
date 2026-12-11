// One person's Actual budgets for leaving for good (apps/actual-budget/hooks.py), Node on stdin in
// the Actual server container: node - <step> <who>. Each budget is a row in
// server-files/account.sqlite (with its owner) and two files in user-files: file-<id>.blob (the
// budget) and group-<group id>.sqlite (its sync history). They pass through /data/mu3lab-exports.
//   exists <who>           exists=yes|no
//   export <who>           copies the budgets they own to mu3lab-exports/<folder>/ with files.json
//   import <who> <folder>  puts them back, owned by their new account (one already there stays)
//   delete <who>           deletes their budgets and their account
//   clean <folder>         removes mu3lab-exports/<folder>
// <who> is their email or username, as Actual's sign-in recorded it.
"use strict";
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const Database = require("/app/node_modules/better-sqlite3");

const DATA = "/data";
const ACCOUNT = path.join(DATA, "server-files", "account.sqlite");
const FILES = path.join(DATA, "user-files");
const PASSING = path.join(DATA, "mu3lab-exports");
const [step, who = "", name = ""] = process.argv.slice(2);

function out(key, value) {
  console.log(`MU3LAB_OUTPUT ${key}=${value}`);
}
function safe(folder) {
  if (!/^[a-z0-9-]+$/.test(folder || "")) throw new Error("unexpected folder");
  return path.join(PASSING, folder);
}
function copy(from, to) {
  if (fs.existsSync(from)) fs.copyFileSync(from, to);
}

const db = new Database(ACCOUNT);
const wanted = who.trim().toLowerCase();
const user = db
  .prepare("SELECT * FROM users WHERE lower(user_name) = ? OR lower(display_name) = ?")
  .get(wanted, wanted);

try {
  if (step === "exists") {
    out("exists", user ? "yes" : "no");
  } else if (step === "export") {
    if (!user) {
      out("none", "yes");
    } else {
      const rows = db.prepare("SELECT * FROM files WHERE owner = ? AND NOT deleted").all(user.id);
      const folder = crypto.randomBytes(8).toString("hex");
      fs.mkdirSync(safe(folder), { recursive: true });
      for (const row of rows) {
        copy(path.join(FILES, `file-${row.id}.blob`), path.join(safe(folder), `file-${row.id}.blob`));
        if (row.group_id) copy(path.join(FILES, `group-${row.group_id}.sqlite`), path.join(safe(folder), `group-${row.group_id}.sqlite`));
      }
      fs.writeFileSync(path.join(safe(folder), "files.json"), JSON.stringify(rows));
      out("folder", folder);
      out("count", rows.length);
    }
  } else if (step === "import") {
    if (!user) throw new Error("NOT_YET they haven't opened Actual yet");
    const rows = JSON.parse(fs.readFileSync(path.join(safe(name), "files.json"), "utf8"));
    const insert = db.prepare(
      "INSERT INTO files (id, group_id, sync_version, encrypt_meta, encrypt_keyid, encrypt_salt, encrypt_test, deleted, name, owner) VALUES (@id, @group_id, @sync_version, @encrypt_meta, @encrypt_keyid, @encrypt_salt, @encrypt_test, 0, @name, @owner)",
    );
    let back = 0;
    for (const row of rows) {
      if (db.prepare("SELECT 1 FROM files WHERE id = ?").get(row.id)) continue; // put back by an earlier try
      copy(path.join(safe(name), `file-${row.id}.blob`), path.join(FILES, `file-${row.id}.blob`));
      if (row.group_id) copy(path.join(safe(name), `group-${row.group_id}.sqlite`), path.join(FILES, `group-${row.group_id}.sqlite`));
      insert.run({ ...row, owner: user.id });
      back++;
    }
    fs.rmSync(safe(name), { recursive: true, force: true });
    out("count", db.prepare("SELECT count(*) AS n FROM files WHERE owner = ? AND NOT deleted").get(user.id).n);
  } else if (step === "delete") {
    if (!user) {
      out("none", "yes");
    } else {
      const rows = db.prepare("SELECT * FROM files WHERE owner = ?").all(user.id);
      for (const row of rows) {
        db.prepare("DELETE FROM user_access WHERE file_id = ?").run(row.id);
        db.prepare("DELETE FROM files WHERE id = ?").run(row.id);
        fs.rmSync(path.join(FILES, `file-${row.id}.blob`), { force: true });
        if (row.group_id) fs.rmSync(path.join(FILES, `group-${row.group_id}.sqlite`), { force: true });
      }
      db.prepare("DELETE FROM user_access WHERE user_id = ?").run(user.id);
      const columns = db.prepare("PRAGMA table_info(sessions)").all().map((column) => column.name);
      if (columns.includes("user_id")) db.prepare("DELETE FROM sessions WHERE user_id = ?").run(user.id);
      db.prepare("DELETE FROM users WHERE id = ?").run(user.id);
      out("deleted", rows.length);
    }
  } else if (step === "clean") {
    fs.rmSync(safe(who), { recursive: true, force: true });
    out("cleaned", "yes");
  } else {
    throw new Error("unknown step");
  }
} catch (error) {
  console.log("MU3LAB_ERROR " + String((error && error.message) || error).replace(/\n/g, " "));
  process.exitCode = 1;
} finally {
  db.close();
}
