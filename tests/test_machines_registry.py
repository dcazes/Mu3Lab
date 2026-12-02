from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.machines import HOME_CONTEXT, STATES, registry
from ctl.manifest.catalog import cached
from ctl.store import db
from ctl.store.control_state import ControlState

NOW = "2026-12-02T10:00:00+00:00"


class MachineRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir()
        self.state = ControlState(db.database(self.paths))
        self.state.machines()  # applies the migrations

    def ensure_home(self, hostname: str = "Dak_Desktop.local", ip: str = "100.64.0.1", dns: str = "dak.ts.net") -> None:
        with patch("ctl.machines.registry.socket.gethostname", return_value=hostname):
            registry.ensure_home(self.paths, tailnet_ip=ip, dns_name=dns)

    def add_other_machine(self, machine_id: str = "power-pc") -> None:
        with db.connect(self.state.database) as conn:
            conn.execute(
                "INSERT INTO machines (id, name, role, state, state_since, created_at, updated_at)"
                " VALUES (?, 'Power PC', 'helper', 'on', ?, ?, ?)",
                (machine_id, NOW, NOW, NOW),
            )

    def test_migration_adds_the_machine_tables_without_a_home_row(self):
        self.assertEqual(self.state.machines(), [])
        with db.connect(self.state.database) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO machines (id, name, role, state, state_since, created_at, updated_at)"
                    " VALUES ('x', 'X', 'helper', 'dozing', ?, ?, ?)",
                    (NOW, NOW, NOW),
                )
        self.assertLessEqual({"machines", "app_machines", "machine_joins", "machine_wake_requests"}, tables)

    def test_ensure_home_is_idempotent_and_keeps_tailnet_values_tailscale_cannot_give(self):
        self.ensure_home()
        self.ensure_home(hostname="renamed", ip="", dns="")
        machines = registry.all_machines(self.paths)
        self.assertEqual(len(machines), 1)
        home = machines[0]
        self.assertEqual(
            (home.id, home.name, home.role, home.power, home.state),
            ("dak-desktop-local", "Dak Desktop Local", "home", "always_on", "on"),
        )
        self.assertEqual((home.tailnet_ip, home.dns_name), ("100.64.0.1", "dak.ts.net"))
        self.assertTrue(home.is_home)
        self.assertEqual(home.context, HOME_CONTEXT)
        self.ensure_home(ip="100.64.0.9")
        self.assertEqual(registry.home(self.paths).tailnet_ip, "100.64.0.9")

    def test_a_column_added_by_a_later_migration_is_ignored(self):
        self.ensure_home()
        row = self.state.home_machine() | {"can_be_home": 1}
        self.assertTrue(registry.Machine.from_row(row).is_home)

    def test_ensure_home_without_a_state_folder_does_nothing(self):
        registry.ensure_home(RuntimePaths(self.paths.root / "missing"))
        self.assertFalse((self.paths.root / "missing").exists())

    def test_slug_and_name_from_unusual_hostnames(self):
        self.assertEqual(registry._slug("--Big__Box--"), "big-box")
        self.assertEqual(registry._slug("..."), "home")
        self.assertEqual(len(registry._slug("a" * 80)), 40)
        self.assertEqual(registry._readable("power-pc"), "Power Pc")
        self.assertEqual(registry._readable("Dak-ROG-Strix-G10DK"), "Dak ROG Strix G10DK")

    def test_apps_run_on_home_until_placed(self):
        self.ensure_home()
        self.assertEqual(self.state.app_machine("ollama"), "dak-desktop-local")
        self.assertTrue(registry.machine_of("ollama", self.paths).is_home)
        self.add_other_machine()
        self.state.place_app("ollama", "power-pc", None)
        self.assertEqual(self.state.app_machine("ollama"), "power-pc")
        self.assertEqual(registry.machine_of("ollama", self.paths).context, "mu3lab-power-pc")

    def test_home_machine_is_missing_until_ensured(self):
        with self.assertRaises(LookupError):
            self.state.app_machine("ollama")
        with self.assertRaises(LookupError):
            registry.get("power-pc", self.paths)

    def test_set_machine_refuses_unknown_fields_and_values(self):
        self.ensure_home()
        with self.assertRaises(ValueError):
            self.state.set_machine("dak-desktop-local", role="helper")
        with self.assertRaises(ValueError):
            self.state.set_machine("dak-desktop-local", **{"name = 'x', role": "helper"})
        with self.assertRaises(ValueError):
            self.state.set_machine("dak-desktop-local", icon="rocket")
        with self.assertRaises(LookupError):
            self.state.set_machine("nobody", name="Nobody")
        changed = self.state.set_machine("dak-desktop-local", name="Small box", icon="box")
        self.assertEqual((changed["name"], changed["icon"], changed["role"]), ("Small box", "box", "home"))

    def test_set_machine_state_keeps_state_since_when_unchanged(self):
        self.add_other_machine()
        self.state.set_machine_state("power-pc", "asleep", now="2026-12-02T11:00:00+00:00")
        again = self.state.set_machine_state("power-pc", "asleep", now="2026-12-02T12:00:00+00:00")
        self.assertEqual(again["state_since"], "2026-12-02T11:00:00+00:00")
        self.assertTrue(registry.get("power-pc", self.paths).asleep)
        woke = self.state.set_machine_state("power-pc", "on", now="2026-12-02T13:00:00+00:00")
        self.assertEqual(woke["state_since"], "2026-12-02T13:00:00+00:00")
        with self.assertRaises(ValueError):
            self.state.set_machine_state("power-pc", "dozing", now=NOW)
        for state in STATES:  # the code's states and the table's CHECK agree
            self.assertEqual(self.state.set_machine_state("power-pc", state, now=NOW)["state"], state)

    def test_delete_machine_keeps_home_and_placed_machines(self):
        self.ensure_home()
        self.add_other_machine()
        self.state.ask_to_wake("power-pc", "uid-1", "", NOW)
        self.state.place_app("ollama", "power-pc", None)
        with self.assertRaises(ValueError):
            self.state.delete_machine("dak-desktop-local")
        with self.assertRaises(sqlite3.IntegrityError):
            self.state.delete_machine("power-pc")
        self.state.place_app("ollama", "dak-desktop-local", {"machine": "power-pc", "paths": [], "bytes": 0})
        self.assertEqual(self.state.old_copies(), {"ollama": {"machine": "power-pc", "paths": [], "bytes": 0}})
        self.state.clear_old_copy("ollama")
        self.assertEqual(self.state.old_copies(), {})
        self.state.delete_machine("power-pc")
        self.assertIsNone(self.state.machine("power-pc"))

    def test_a_join_code_works_once_and_only_before_it_expires(self):
        self.state.create_join("j1", "hash-1", "uid-1", now=NOW, expires_at="2026-12-02T10:30:00+00:00")
        self.state.create_join("j2", "hash-2", "uid-1", now=NOW, expires_at="2026-12-02T10:30:00+00:00")
        self.assertIsNone(self.state.use_join("hash-2", "2026-12-02T10:30:00+00:00"))
        self.assertIsNone(self.state.use_join("unknown", "2026-12-02T10:05:00+00:00"))
        used = self.state.use_join("hash-1", "2026-12-02T10:05:00+00:00")
        self.assertEqual((used or {}).get("id"), "j1")
        self.assertIsNone(self.state.use_join("hash-1", "2026-12-02T10:06:00+00:00"))
        self.assertEqual((self.state.join("j1") or {}).get("used_at"), "2026-12-02T10:05:00+00:00")
        self.assertIsNone((self.state.join("j2") or {}).get("used_at"))

    def test_asking_to_wake_again_counts_only_after_15_minutes_or_an_answer(self):
        self.add_other_machine()
        self.assertTrue(self.state.ask_to_wake("power-pc", "uid-1", "ollama", "2026-12-02T10:00:00+00:00"))
        self.assertFalse(self.state.ask_to_wake("power-pc", "uid-1", "ollama", "2026-12-02T10:14:59+00:00"))
        self.assertTrue(self.state.ask_to_wake("power-pc", "uid-2", "ollama", "2026-12-02T10:05:00+00:00"))
        self.assertTrue(self.state.ask_to_wake("power-pc", "uid-1", "ollama", "2026-12-02T10:15:00+00:00"))
        self.assertEqual([item["uid"] for item in self.state.wake_requests("power-pc")], ["uid-2", "uid-1"])
        self.state.answer_wake_requests("power-pc", "2026-12-02T10:16:00+00:00")
        self.assertEqual(self.state.wake_requests("power-pc"), [])
        self.assertTrue(self.state.ask_to_wake("power-pc", "uid-1", "ollama", "2026-12-02T10:17:00+00:00"))

    def test_context_for_project_follows_the_app_and_its_connectors(self):
        app = next(app for app in cached().apps if app.connectors)
        connector = app.connectors[0].id
        projects = self.paths.projects
        self.assertEqual(registry.context_for_project(projects / app.id, self.paths), HOME_CONTEXT)
        self.add_other_machine()
        self.state.place_app(app.id, "power-pc", None)
        self.assertEqual(registry.context_for_project(projects / app.id, self.paths), "mu3lab-power-pc")
        self.assertEqual(registry.context_for_project(projects / f"mcp-{connector}", self.paths), "mu3lab-power-pc")
        self.assertEqual(
            registry.context_for_project(projects / f"mcp-{connector}--p0123456789", self.paths), "mu3lab-power-pc"
        )
        self.assertEqual(registry.context_for_project(projects / "mcp-no-such-connector", self.paths), HOME_CONTEXT)
        self.assertEqual(registry.context_for_project(projects / "tailnet-relay", self.paths), HOME_CONTEXT)

    def test_context_for_project_without_a_state_database_is_home(self):
        missing = RuntimePaths(self.paths.root / "missing")
        self.assertEqual(registry.context_for_project(missing.projects / "ollama", missing), HOME_CONTEXT)

    def test_facts_tolerate_missing_and_garbled_reports(self):
        self.assertEqual(registry.MachineFacts.parse("not json"), registry.MachineFacts())
        self.assertEqual(registry.MachineFacts.parse("[1, 2]"), registry.MachineFacts())
        facts = registry.MachineFacts.parse(
            '{"cores": 16, "memory_bytes": true, "gpu_kind": "nvidia", "wol": "magic", "drives": [{"name": "sda"}, 3]}'
        )
        self.assertEqual((facts.cores, facts.memory_bytes, facts.gpu_kind, facts.wol), (16, 0, "nvidia", "none"))
        self.assertEqual(facts.drives, ({"name": "sda"},))


if __name__ == "__main__":
    unittest.main()
