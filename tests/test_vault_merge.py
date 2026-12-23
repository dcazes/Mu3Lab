"""Two vaults that changed apart become one: nothing is lost, and what can't be guessed is asked (plan 16.16)."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ctl.machines import vault_merge

# The parts of the vault's own tables that matter here; the rest are read by their column names all the same.
SCHEMA = """
CREATE TABLE users (uuid TEXT PRIMARY KEY, updated_at TEXT, email TEXT UNIQUE, password_hash BLOB, salt BLOB,
  password_iterations INTEGER, akey TEXT, private_key TEXT, security_stamp TEXT, client_kdf_type INTEGER,
  client_kdf_iter INTEGER);
CREATE TABLE folders (uuid TEXT PRIMARY KEY, updated_at TEXT, user_uuid TEXT REFERENCES users (uuid), name TEXT);
CREATE TABLE ciphers (uuid TEXT PRIMARY KEY, updated_at TEXT, user_uuid TEXT REFERENCES users (uuid), name TEXT);
CREATE TABLE folders_ciphers (cipher_uuid TEXT REFERENCES ciphers (uuid), folder_uuid TEXT REFERENCES folders (uuid),
  PRIMARY KEY (cipher_uuid, folder_uuid));
CREATE TABLE devices (uuid TEXT, updated_at TEXT, user_uuid TEXT REFERENCES users (uuid), name TEXT,
  PRIMARY KEY (uuid, user_uuid));
"""
START, EARLY, LATE = "2026-12-01 10:00:00", "2026-12-02 10:00:00", "2026-12-03 10:00:00"


class VaultMergeTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.base = self.folder / "base"
        with closing(sqlite3.connect(self.base)) as db, db:
            db.executescript(SCHEMA)
            db.execute(
                "INSERT INTO users VALUES ('u1', ?, 'ana@example.test', 'hash', 'salt', 1, 'key', 'private', 's', 0, 1)",
                (START,),
            )
            for name in ("bank", "mail", "shop"):
                db.execute("INSERT INTO ciphers VALUES (?, ?, 'u1', ?)", (name, START, name))
            db.execute("INSERT INTO folders VALUES ('f1', ?, 'u1', 'Work')", (START,))
            db.execute("INSERT INTO devices VALUES ('phone', ?, 'u1', 'Phone')", (START,))
        self.ours, self.theirs = self.folder / "ours", self.folder / "theirs"
        shutil.copy(self.base, self.ours)
        shutil.copy(self.base, self.theirs)

    def run_sql(self, path: Path, *statements: str) -> None:
        with closing(sqlite3.connect(path)) as db, db:
            for statement in statements:
                db.execute(statement)

    def merge(self, base: bool = True, **options) -> dict:
        return vault_merge.merge(str(self.ours), str(self.theirs), str(self.base) if base else "", **options)

    def ciphers(self) -> dict[str, str]:
        with closing(sqlite3.connect(self.ours)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            return dict(db.execute("SELECT uuid, name FROM ciphers"))

    def user(self, column: str) -> str:
        with closing(sqlite3.connect(self.ours)) as db:
            return db.execute(f"SELECT {column} FROM users").fetchone()[0]

    def test_what_each_side_added_is_kept(self) -> None:
        self.run_sql(self.ours, f"INSERT INTO ciphers VALUES ('here', '{EARLY}', 'u1', 'here')")
        self.run_sql(
            self.theirs,
            f"INSERT INTO ciphers VALUES ('there', '{EARLY}', 'u1', 'there')",
            "INSERT INTO folders_ciphers VALUES ('there', 'f1')",
        )
        for base in (True, False):
            with self.subTest(base=base):
                self.merge(base)
                self.assertEqual(set(self.ciphers()), {"bank", "mail", "shop", "here", "there"})

    def test_an_item_changed_on_both_keeps_the_newer_and_one_changed_once_keeps_that(self) -> None:
        self.run_sql(
            self.ours,
            f"UPDATE ciphers SET name = 'bank ours', updated_at = '{LATE}' WHERE uuid = 'bank'",
            f"UPDATE ciphers SET name = 'mail ours', updated_at = '{EARLY}' WHERE uuid = 'mail'",
        )
        self.run_sql(
            self.theirs,
            f"UPDATE ciphers SET name = 'bank theirs', updated_at = '{EARLY}' WHERE uuid = 'bank'",
            f"UPDATE ciphers SET name = 'mail theirs', updated_at = '{LATE}' WHERE uuid = 'mail'",
            f"UPDATE ciphers SET name = 'shop theirs', updated_at = '{EARLY}' WHERE uuid = 'shop'",
        )
        self.assertEqual(self.merge()["updated"], 2)
        self.assertEqual(self.ciphers(), {"bank": "bank ours", "mail": "mail theirs", "shop": "shop theirs"})

    def test_a_deletion_counts_only_when_the_start_is_known_and_never_against_a_change(self) -> None:
        self.run_sql(self.theirs, "DELETE FROM ciphers WHERE uuid IN ('bank', 'mail')")
        self.run_sql(self.ours, f"UPDATE ciphers SET name = 'changed', updated_at = '{EARLY}' WHERE uuid = 'mail'")
        self.merge(base=False)
        self.assertEqual(set(self.ciphers()), {"bank", "mail", "shop"})
        self.assertEqual(self.merge()["deleted"], 1)
        self.assertEqual(set(self.ciphers()), {"mail", "shop"})

    def test_a_deleted_folder_leaves_no_link_to_it(self) -> None:
        self.run_sql(self.ours, "INSERT INTO folders_ciphers VALUES ('bank', 'f1')")
        self.run_sql(self.theirs, "DELETE FROM folders WHERE uuid = 'f1'")
        self.merge()
        self.assertEqual(set(self.ciphers()), {"bank", "mail", "shop"})  # also checks every link

    def test_an_item_is_in_one_folder_when_each_side_moved_it(self) -> None:
        for path, folder in ((self.ours, "a"), (self.theirs, "b")):
            self.run_sql(
                path,
                f"INSERT INTO folders VALUES ('{folder}', '{EARLY}', 'u1', '{folder}')",
                f"INSERT INTO folders_ciphers VALUES ('bank', '{folder}')",
            )
        self.merge()
        with closing(sqlite3.connect(self.ours)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM folders_ciphers").fetchone()[0], 1)

    def test_a_signed_in_device_is_never_signed_out(self) -> None:
        self.run_sql(self.theirs, "DELETE FROM devices")
        self.merge()
        with closing(sqlite3.connect(self.ours)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM devices").fetchone()[0], 1)

    def test_a_password_changed_on_one_side_is_taken_with_the_items_of_both(self) -> None:
        self.run_sql(self.theirs, f"UPDATE users SET password_hash = 'new', akey = 'new', updated_at = '{EARLY}'")
        self.run_sql(
            self.ours,
            f"UPDATE users SET updated_at = '{LATE}'",
            f"INSERT INTO ciphers VALUES ('here', '{LATE}', 'u1', 'here')",
        )
        self.assertEqual(self.merge()["ask"], [])
        self.assertEqual((self.user("password_hash"), self.user("akey")), ("new", "new"))
        self.assertIn("here", self.ciphers())

    def test_a_password_changed_on_both_is_asked_and_changes_nothing_until_then(self) -> None:
        self.run_sql(self.ours, f"UPDATE users SET password_hash = 'ours', updated_at = '{LATE}'")
        self.run_sql(
            self.theirs,
            f"UPDATE users SET password_hash = 'theirs', updated_at = '{EARLY}'",
            f"INSERT INTO ciphers VALUES ('there', '{EARLY}', 'u1', 'there')",
        )
        before = self.ours.read_bytes()
        self.assertEqual(self.merge(), {"ask": [{"email": "ana@example.test", "reason": "password"}]})
        self.assertEqual(self.ours.read_bytes(), before)
        self.merge(answers={"ana@example.test": "theirs"})
        self.assertEqual(self.user("password_hash"), "theirs")
        self.assertIn("there", self.ciphers())

    def test_a_password_that_differs_without_a_known_start_is_asked(self) -> None:
        self.run_sql(self.theirs, "UPDATE users SET password_hash = 'theirs'")
        self.assertEqual(self.merge(base=False)["ask"][0]["reason"], "password")

    def test_new_encryption_keys_ask_when_the_other_side_has_items_only_the_old_ones_open(self) -> None:
        self.run_sql(self.theirs, "UPDATE users SET private_key = 'new', akey = 'new'", "UPDATE ciphers SET name = 'x'")
        self.assertEqual(self.merge(dry=True)["ask"], [])
        self.run_sql(self.ours, f"INSERT INTO ciphers VALUES ('here', '{LATE}', 'u1', 'here')")
        self.assertEqual(self.merge()["ask"][0]["reason"], "password")
        self.merge(answers={"ana@example.test": "theirs"})
        self.assertEqual(self.ciphers(), {"bank": "x", "mail": "x", "shop": "x"})  # only what can be read

    def test_one_person_with_two_accounts_is_asked_and_the_chosen_one_stays_whole(self) -> None:
        for path, uuid in ((self.ours, "b1"), (self.theirs, "b2")):
            self.run_sql(
                path,
                f"INSERT INTO users VALUES ('{uuid}', '{EARLY}', 'ben@example.test', 'h', 's', 1, 'k', '{uuid}', 's', 0, 1)",
                f"INSERT INTO ciphers VALUES ('{uuid}-item', '{EARLY}', '{uuid}', 'item')",
            )
        self.assertEqual(self.merge()["ask"], [{"email": "ben@example.test", "reason": "accounts"}])
        self.merge(answers={"ben@example.test": "theirs"})
        self.assertEqual({name for name in self.ciphers() if name.startswith("b")}, {"bank", "b2-item"})

    def test_combining_twice_changes_nothing_more(self) -> None:
        self.run_sql(self.theirs, f"INSERT INTO ciphers VALUES ('there', '{EARLY}', 'u1', 'there')")
        self.assertEqual(self.merge()["added"], 1)
        again = self.merge()
        self.assertEqual((again["added"], again["updated"], again["deleted"]), (0, 0, 0))

    def test_a_dry_run_changes_nothing(self) -> None:
        self.run_sql(self.theirs, f"INSERT INTO ciphers VALUES ('there', '{EARLY}', 'u1', 'there')")
        self.assertEqual(self.merge(dry=True)["added"], 1)
        self.assertNotIn("there", self.ciphers())


if __name__ == "__main__":
    unittest.main()
