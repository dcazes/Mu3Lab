"""Two machines that are rarely on together: each keeps its own version, and they are combined when they meet.

(docs/multi-machine-plan.md, 16.16.) Databases are real files; Docker, sign-in, the vault and the other
machine are fakes. The vault's and sign-in's own rules are in test_vault_merge and test_people_merge.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import patch

from cryptography.fernet import Fernet

from ctl.host.runtime import RuntimePaths
from ctl.machines import (
    home_guard,
    make_home,
    own_version,
    passphrase,
    registry,
    settings_merge,
    stand_in,
    standby,
    sync,
    turn_off,
)
from ctl.machines.agent import Agent, _PathsWithState
from ctl.sharing import tailscale_share
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

NOW, EARLY, LATE = "2026-12-01T10:00:00+00:00", "2026-12-02T10:00:00+00:00", "2026-12-03T10:00:00+00:00"
VERSION = "2026-12-20T20:45:00+00:00"


def served_by(folder: Path, home: str = "big") -> RuntimePaths:
    """A home's runtime folder that knows both machines."""
    paths = RuntimePaths(folder / "mu3lab")
    paths.state.mkdir(parents=True)
    paths.projects.mkdir()
    (paths.state / "secrets.key").write_bytes(Fernet.generate_key())
    state = ControlState(paths.state / "mu3lab.db")
    other = "small" if home == "big" else "big"
    state.ensure_home_machine(home.title(), home)
    address = {"big": "100.64.0.1", "small": "100.64.0.2"}
    state.set_machine(home, tailnet_ip=address[home])
    state.add_machine(other, other.title(), NOW, node_id=f"n-{other}", tailnet_ip=address[other])
    state.set_machine_state(other, "on", now=NOW)
    return paths


def installed(paths: RuntimePaths, app: str, at: str = NOW, version: str = "1") -> None:
    ControlState(paths.state / "mu3lab.db").set_installation(app, "running", manifest_version=version)
    with closing(sqlite3.connect(paths.state / "mu3lab.db")) as db, db:
        db.execute("UPDATE service_installations SET updated_at = ? WHERE service_id = ?", (at, app))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)


class StepDown(Case):
    def setUp(self) -> None:
        super().setUp()
        self.paths = served_by(self.folder)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        kit = self.paths.state / standby.KIT
        kit.mkdir()
        (kit / "agent.json").write_text(json.dumps({"home_tailnet_ip": "100.64.0.2", "machine_id": "big"}))
        (kit / "agent.token").write_text("k" * 64)
        store = SecretStore(self.paths)
        store.put("machine:small", "agent_token", "s" * 64)
        store.put("machine:small", "ssh_host_key", "ssh-ed25519 " + "A" * 60)
        store.put(standby.SECRET_SCOPE, standby.SECRET_NAME, {"passphrase": "correct horse"})

    def step_down(self, save: Any = None, names: dict[str, str] | None = None) -> str:
        def fake(paths: RuntimePaths, _log: Any) -> None:
            folder = paths.state / own_version.FOLDER
            folder.mkdir()
            (folder / own_version.ABOUT).write_text(json.dumps({"id": VERSION, "matched_at": NOW}))

        with (
            patch("ctl.machines.core_move.stop_core"),
            patch("ctl.machines.home_address._status", return_value=""),
            patch("ctl.machines.home_address.seen_labels", return_value=names or {}),
        ):
            return home_guard.step_down(
                self.paths, 5, lambda _line: None, finish=lambda _p, _log: None, save=save or fake
            )

    def test_the_machine_that_steps_down_can_take_over_again_from_what_it_had(self) -> None:
        """The whole point: without this the usual home never took over once another machine had stood in."""
        installed(self.paths, "immich")
        self.state.place_app("jellyfin", "small", None)
        self.assertEqual(self.step_down(), "state.incoming")
        copy = ControlState(self.paths.root / "state.incoming" / "mu3lab.db")
        self.assertEqual(copy.home_machine()["id"], "small")
        self.assertEqual(copy.placements(), {"immich": "big", "jellyfin": "small"})
        data = stand_in.build_input(self.paths)
        self.assertEqual((data["old_home"]["id"], data["old_home"]["agent_token"]), ("small", "s" * 64))
        self.assertEqual((data["generation"], data["old_stands_in"], data["matched_at"]), (6, True, NOW))
        self.assertEqual(own_version.waiting(self.paths), VERSION)
        self.assertTrue((self.paths.state / passphrase.FILE).read_text().startswith("scrypt$"))
        self.assertEqual(home_guard.diverged(self.paths.root), "")

    def test_the_usual_address_is_taken_from_the_machine_that_has_it_now(self) -> None:
        self.state.set_machine("big", node_id="n-big", dns_name="mu3lab.t.ts.net")
        self.state.set_machine("small", dns_name="small.t.ts.net")
        self.step_down(names={"n-big": "mu3lab-1", "n-small": "mu3lab"})  # they swapped when "small" took over
        names = {
            row["id"]: row["dns_name"]
            for row in ControlState(self.paths.root / "state.incoming" / "mu3lab.db").machines()
        }
        self.assertEqual(names, {"big": "mu3lab-1.t.ts.net", "small": "mu3lab.t.ts.net"})

    def test_when_its_version_can_not_be_saved_it_still_steps_down(self) -> None:
        def fails(_paths: Any, _log: Any) -> None:
            raise RuntimeError("no space")

        kept = self.step_down(fails)
        self.assertTrue(kept.startswith(home_guard.DIVERGED))
        self.assertFalse((self.paths.root / "state.incoming").exists())
        self.assertEqual(home_guard.read(self.paths.state), 5)

    def test_an_unknown_newer_home_leaves_the_state_whole_and_aside(self) -> None:
        kit = self.paths.state / standby.KIT / "agent.json"
        kit.write_text(json.dumps({"home_tailnet_ip": "100.64.0.9", "machine_id": "big"}))
        kept = self.step_down()
        self.assertTrue(kept.startswith(home_guard.DIVERGED))
        self.assertEqual(ControlState(self.paths.root / kept / "mu3lab.db").home_machine()["id"], "big")


class HandedOver(Case):
    """Home moved on purpose, and this computer was turned off before the new home sent it a copy."""

    def test_without_its_databases_saved_it_waits_for_a_copy(self) -> None:
        paths = served_by(self.folder)
        paths.state.rename(paths.root / make_home.PREVIOUS)
        paths.state.mkdir()
        (paths.state / "agent.json").write_text(json.dumps({"machine_id": "big"}))
        make_home._keep_copy(paths, "", 2, lambda _line: None)
        self.assertEqual(Agent(paths)._stand_in_facts()[0], {})

    def test_the_old_home_can_take_over_again_by_itself(self) -> None:
        paths = served_by(self.folder)
        store = SecretStore(paths)
        store.put("machine:small", "agent_token", "s" * 64)
        store.put("machine:small", "ssh_host_key", "ssh-ed25519 " + "A" * 60)
        store.put(tailscale_share.SCOPE, tailscale_share.NAME, {"renames": True})
        # The turn-off home moved for: the new home carries it out, this one never must.
        records.put(*turn_off.PENDING, {"choices": {"big": "shutdown"}, "after_home": "small"}, paths)
        paths.state.rename(paths.root / make_home.PREVIOUS)
        paths.state.mkdir()
        (paths.state / "agent.json").write_text(json.dumps({"machine_id": "big", "home_tailnet_ip": "100.64.0.2"}))
        (paths.state / passphrase.FILE).write_text(passphrase.hash_text("correct horse"))
        swapped = {"n-big": "mu3lab-1", "n-small": "mu3lab"}
        with (
            patch("ctl.machines.home_address._status", return_value=""),
            patch("ctl.machines.home_address.seen_labels", return_value=swapped),
        ):
            make_home._keep_copy(paths, "100.64.0.2", 2, lambda _line: None)
        facts, ready = Agent(paths)._stand_in_facts()
        self.assertEqual(
            (facts["home_id"], facts["automatic"], facts["can_rename"], ready), ("small", True, True, True)
        )
        self.assertEqual(stand_in.build_input(paths)["generation"], 3)
        copy = _PathsWithState(paths.root, paths.root / "state.incoming")
        self.assertEqual(records.get(*turn_off.PENDING, copy), {})
        self.assertEqual(own_version.waiting(paths), "")  # the two hold the same: nothing to combine


class SettingsMerge(Case):
    """``ours`` is the home "big", ``theirs`` what "small" served meanwhile, ``base`` what both started from."""

    def setUp(self) -> None:
        super().setUp()
        self.ours = served_by(self.folder)
        records.put("home_board", "ana", {"v": "start"}, self.ours)
        installed(self.ours, "immich")
        self.base = self.folder / "base.db"
        self.theirs = RuntimePaths(self.folder / "other")
        self.theirs.state.mkdir(parents=True)
        shutil.copy(self.ours.state / "secrets.key", self.theirs.state)
        for target in (self.base, self.theirs.state / "mu3lab.db"):
            with closing(sqlite3.connect(self.ours.state / "mu3lab.db")) as a, closing(sqlite3.connect(target)) as b:
                a.backup(b)
        state = ControlState(self.theirs.state / "mu3lab.db")
        state.swap_home_machine("big", "small", {}, now=NOW)
        state.place_app("immich", "big", None)

    def merge(self, base: bool = True) -> settings_merge.Merged:
        return settings_merge.merge(
            self.ours.state / "mu3lab.db",
            self.theirs.state / "mu3lab.db",
            self.base if base else None,
            ["authentik"],
            other_name="Small",
        )

    def stamp(self, paths: RuntimePaths, table: str, at: str | float) -> None:
        with closing(sqlite3.connect(paths.state / "mu3lab.db")) as db, db:
            db.execute(f"UPDATE {table} SET updated_at = ?", (at,))

    def test_taking_over_by_itself_is_no_change(self) -> None:
        found = self.merge()
        self.assertEqual((found.changed, found.apps, found.removed, found.told), (0, [], [], []))

    def test_a_board_changed_there_comes_and_one_changed_on_both_keeps_the_newer(self) -> None:
        records.put("home_board", "ana", {"v": "theirs"}, self.theirs)
        self.merge()
        self.assertEqual(records.get("home_board", "ana", self.ours), {"v": "theirs"})
        records.put("home_board", "ana", {"v": "ours"}, self.ours)
        self.stamp(self.ours, "records", LATE)
        self.stamp(self.theirs, "records", EARLY)
        self.merge()
        self.assertEqual(records.get("home_board", "ana", self.ours), {"v": "ours"})

    def test_what_a_machine_saw_and_its_own_secrets_stay_its_own(self) -> None:
        records.put("status", "system", {"v": "theirs"}, self.theirs)
        store = SecretStore(self.theirs)
        store.put("machine:big", "agent_token", "x")
        store.put("app:authentik", "env:KEY", "x")
        store.put("provider", "openai", "x")
        self.merge()
        self.assertEqual(records.get("status", "system", self.ours), {})
        ours = SecretStore(self.ours)
        self.assertIsNone(ours.get("machine:big", "agent_token"))
        self.assertIsNone(ours.get("app:authentik", "env:KEY"))
        self.assertEqual(ours.get("provider", "openai"), "x")

    def test_an_app_set_up_there_comes_with_its_secrets_and_stays_where_it_runs(self) -> None:
        installed(self.theirs, "mealie")
        SecretStore(self.theirs).put("app:mealie", "env:DB", "theirs")
        self.assertEqual(self.merge().apps, ["mealie"])
        state = ControlState(self.ours.state / "mu3lab.db")
        self.assertEqual(state.placements(), {"mealie": "small"})
        self.assertEqual(SecretStore(self.ours).get("app:mealie", "env:DB"), "theirs")

    def test_an_app_set_up_on_both_keeps_the_one_here_with_its_own_secrets(self) -> None:
        installed(self.ours, "mealie", EARLY)
        SecretStore(self.ours).put("app:mealie", "env:DB", "ours")
        installed(self.theirs, "mealie", LATE)
        SecretStore(self.theirs).put("app:mealie", "env:DB", "theirs")
        SecretStore(self.theirs).put("connector", "mealie--ana", "theirs")
        for base in (True, False):
            with self.subTest(base=base):
                found = self.merge(base)
                self.assertEqual(found.apps, [])
                self.assertIn("Small", found.told[0])
                self.assertEqual(ControlState(self.ours.state / "mu3lab.db").placements(), {})
                self.assertEqual(SecretStore(self.ours).get("app:mealie", "env:DB"), "ours")
                self.assertIsNone(SecretStore(self.ours).get("connector", "mealie--ana"))

    def test_an_app_removed_there_is_let_go_only_when_it_ran_there(self) -> None:
        for paths in (self.ours, self.theirs):
            installed(paths, "jellyfin")
        ControlState(self.ours.state / "mu3lab.db").place_app("jellyfin", "small", None)
        with closing(sqlite3.connect(self.ours.state / "mu3lab.db")) as a, closing(sqlite3.connect(self.base)) as b:
            a.backup(b)
        with closing(sqlite3.connect(self.theirs.state / "mu3lab.db")) as db, db:
            db.execute("DELETE FROM service_installations")
        self.assertEqual(self.merge(base=False).removed, [])
        self.assertEqual(self.merge().removed, ["jellyfin"])  # immich runs here: its data is still here

    def test_different_releases_are_not_combined(self) -> None:
        with closing(sqlite3.connect(self.theirs.state / "mu3lab.db")) as db, db:
            db.execute("INSERT INTO schema_version SELECT max(version) + 1 FROM schema_version")
        with self.assertRaises(ValueError):
            self.merge()


class Combine(Case):
    def setUp(self) -> None:
        super().setUp()
        self.paths = served_by(self.folder)
        self.calls: list[str] = []
        self.ask: list[dict[str, str]] = []
        self.answers: list[dict[str, str]] = []
        for name in ("ctl.alerts.push.deliver",):
            started = patch(name)
            started.start()
            self.addCleanup(started.stop)

    def fx(self, **changes: Any) -> sync.Effects:
        people = {
            "users": [],
            "groups": [],
            "members": [],
            "codes": [],
            **{table: [] for table in sync.people_merge.DEVICES},
        }

        def fetch(_machine: Any, folder: Path, _paths: Any, _log: Any) -> None:
            self.calls.append("fetch")
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
            (folder / own_version.ABOUT).write_text(json.dumps({"key": own_version.key_mark(self.paths.state)}))
            (folder / own_version.PEOPLE).write_text(json.dumps(people))
            shutil.copy(self.paths.state / "mu3lab.db", folder / own_version.DATABASE)

        def vault(_theirs: Any, _base: bool, answers: dict, dry: bool, *_a: Any) -> dict[str, Any]:
            self.calls.append("ask" if dry else "vault")
            self.answers.append(answers)
            return {"ask": [] if answers else self.ask, "added": 1, "updated": 0, "deleted": 0}

        def save(folder: Path, *_a: Any) -> None:
            self.calls.append("save")
            folder.mkdir()

        values: dict[str, Any] = {
            "version": lambda *_a: VERSION,
            "ready": lambda *_a: None,
            "fetch": fetch,
            "save_ours": save,
            "vault": vault,
            "vault_files": lambda *_a: None,
            "read_people": lambda *_a: people,
            "people": lambda *_a: self.calls.append("people"),
            "apps": lambda *_a: self.calls.append("apps"),
            "passphrase": lambda *_a: None,
        }
        return sync.Effects(**(values | changes))

    def combine(self, **changes: Any) -> bool:
        return sync.combine(registry.get("small", self.paths), self.paths, lambda _line: None, self.fx(**changes))

    def test_a_machine_without_a_version_of_its_own_is_left_alone(self) -> None:
        self.assertFalse(self.combine(version=lambda *_a: ""))
        self.assertEqual((self.calls, sync.status("small", self.paths)), ([], {}))

    def test_both_versions_are_saved_before_anything_changes_and_it_happens_once(self) -> None:
        self.assertTrue(self.combine())
        self.assertEqual(self.calls, ["fetch", "ask", "save", "vault"])
        self.assertEqual(sync.status("small", self.paths)["state"], "done")
        self.assertFalse(self.combine())
        self.assertEqual(len(self.calls), 4)

    def test_a_question_changes_nothing_and_is_not_asked_again_until_it_is_answered(self) -> None:
        self.ask = [{"email": "ana@example.test", "reason": "password"}]
        with self.assertRaises(sync.SyncError):
            self.combine()
        self.assertEqual(self.calls, ["fetch", "ask"])
        self.assertTrue(sync.unanswered(registry.get("small", self.paths), self.paths))
        with self.assertRaises(ValueError):
            sync.answer("small", {"someone@example.test": "ours"}, self.paths)
        sync.answer("small", {"ana@example.test": "theirs"}, self.paths)
        self.assertFalse(sync.unanswered(registry.get("small", self.paths), self.paths))
        self.assertTrue(self.combine())
        self.assertEqual(self.answers[-1], {"ana@example.test": "theirs"})

    def test_a_failure_is_recorded_stops_the_copy_and_keeps_the_first_saved_version(self) -> None:
        def fails(*_a: Any) -> None:
            raise OSError("no space")

        with self.assertRaises(sync.SyncError):
            self.combine(vault_files=fails)
        self.assertEqual(sync.status("small", self.paths)["state"], "failed")
        self.assertTrue(self.combine())
        self.assertEqual(self.calls.count("save"), 1)

    def test_another_secrets_key_is_refused_before_anything_changes(self) -> None:
        def fetch(_machine: Any, folder: Path, *_a: Any) -> None:
            folder.mkdir()
            (folder / own_version.ABOUT).write_text(json.dumps({"key": "other"}))

        with self.assertRaisesRegex(sync.SyncError, "another key"):
            self.combine(fetch=fetch)
        self.assertEqual(self.calls, [])

    def test_only_what_these_two_started_from_counts_as_the_start(self) -> None:
        seen: list[bool] = []

        def vault(_theirs: Any, base: bool, *_a: Any) -> dict[str, Any]:
            seen.append(base)
            return {"ask": [], "added": 0, "updated": 0, "deleted": 0}

        start = self.paths.state / own_version.BASE
        start.mkdir()
        (start / own_version.PAIR).write_text(json.dumps(["big", "third"]))
        self.combine(vault=vault)
        self.assertEqual(seen, [False, False])

    def test_a_new_copy_makes_the_old_start_meaningless(self) -> None:
        start = self.paths.state / own_version.BASE
        start.mkdir()
        (start / own_version.PAIR).write_text(json.dumps(["big", "small"]))
        own_version.forget_base(self.paths, "big", "third")
        self.assertTrue(start.is_dir())
        own_version.forget_base(self.paths, "big", "small")
        self.assertFalse(start.is_dir())


if __name__ == "__main__":
    unittest.main()
