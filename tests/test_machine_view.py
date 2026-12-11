from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from typing import get_args
from unittest.mock import patch

from ctl.api import machine_view, models, service_view
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry
from ctl.store import db
from ctl.store.control_state import MACHINE_ICONS, MACHINE_POWER, MACHINE_STATES, ControlState

NOW = "2026-12-02T10:00:00+00:00"
MIGRATION = Path(__file__).resolve().parents[1] / "ctl/store/migrations/0011_machines.sql"
# The registry reads the live state folder by default; these tests point it at a temporary one.
ALL_MACHINES = registry.all_machines


def app(app_id: str, machine: str, *, installed: bool = True) -> models.Service:
    """Just the fields the machine list reads; the rest of an app doesn't matter here."""
    return models.Service.model_construct(id=app_id, machine=machine, installed=installed)


class MachineViewTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir()
        self.state = ControlState(db.database(self.paths))
        self.state.machines()  # applies the migrations
        patcher = patch.object(
            machine_view.registry, "all_machines", lambda paths=None, **kw: ALL_MACHINES(self.paths, **kw)
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def add_machine(self, machine_id: str, name: str, role: str = "helper", state: str = "on") -> None:
        with db.connect(self.state.database) as conn:
            conn.execute(
                "INSERT INTO machines (id, name, role, state, state_since, last_wake_seconds, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (machine_id, name, role, state, NOW, None if role == "home" else 12.5, NOW, NOW),
            )

    def add_three_machines(self) -> None:
        self.add_machine("home-server", "Home server", role="home")
        self.add_machine("power-pc", "Power PC", state="asleep")
        self.add_machine("laptop", "Laptop")

    def test_placements_lists_every_placed_app_at_once(self):
        self.add_three_machines()
        self.assertEqual(self.state.placements(), {})
        self.state.place_app("ollama", "power-pc", None)
        self.state.place_app("speaches", "laptop", None)
        self.state.place_app("speaches", "power-pc", None)
        self.assertEqual(self.state.placements(), {"ollama": "power-pc", "speaches": "power-pc"})

    def test_no_placements_without_a_state_database_or_a_home_machine(self):
        self.assertIsNone(machine_view.placements(None))
        self.assertIsNone(machine_view.placements(self.state))

    def test_an_app_runs_on_home_until_placed(self):
        self.add_three_machines()
        self.state.place_app("ollama", "power-pc", None)
        placements = machine_view.placements(self.state)
        assert placements is not None
        self.assertEqual(placements.machine_of("paperless-ngx").id, "home-server")
        self.assertEqual(
            (placements.machine_of("ollama").id, placements.machine_of("ollama").state), ("power-pc", "asleep")
        )

    def test_the_app_list_names_each_apps_machine_and_shows_an_asleep_one_as_asleep(self):
        self.add_three_machines()
        self.state.place_app("mealie", "power-pc", None)
        with patch.object(service_view, "ControlState") as control_state:
            control_state.runtime.return_value = self.state
            services = {service.id: service for service in service_view.service_snapshot().services}
        mealie, immich = services["mealie"], services["immich"]
        self.assertEqual(
            (mealie.machine, mealie.machine_state, mealie.display_state, mealie.reason),
            ("power-pc", "asleep", "asleep", "Power PC is asleep."),
        )
        self.assertEqual((immich.machine, immich.machine_state), ("home-server", "on"))
        self.assertNotEqual(immich.display_state, "asleep")

    def test_administrators_get_every_machine_with_its_installed_apps_counted(self):
        self.add_three_machines()
        services = [
            app("immich", "home-server"),
            app("ollama", "power-pc"),
            app("speaches", "power-pc"),
            app("comfyui", "power-pc", installed=False),
        ]
        machines = machine_view.summaries(ALL_MACHINES(self.paths), services, is_admin=True)
        self.assertEqual(
            [(machine.id, machine.apps, machine.is_home) for machine in machines],
            [("home-server", 1, True), ("laptop", 0, False), ("power-pc", 2, False)],
        )
        power = machines[2]
        self.assertEqual(
            (power.name, power.icon, power.role, power.power, power.state, power.state_since, power.wake_seconds),
            ("Power PC", "server", "helper", "always_on", "asleep", NOW, 12.5),
        )
        self.assertIsNone(machines[0].wake_seconds)

    def test_members_get_home_and_the_machines_holding_an_installed_app_of_theirs(self):
        self.add_three_machines()
        services = [app("ollama", "power-pc"), app("comfyui", "laptop", installed=False)]
        machines = machine_view.summaries(ALL_MACHINES(self.paths), services, is_admin=False)
        self.assertEqual([(machine.id, machine.apps) for machine in machines], [("home-server", 0), ("power-pc", 1)])

    def test_no_machines_without_a_state_database(self):
        with patch.object(machine_view.registry, "all_machines", side_effect=LookupError("not set up")):
            self.assertEqual(machine_view.for_person({"is_admin": True}, []), [])

    def test_machine_choices_match_the_store(self):
        role_check = re.search(r"CHECK \(role IN \(([^)]*)\)\)", MIGRATION.read_text())
        assert role_check is not None
        self.assertEqual(get_args(models.MachineIcon), MACHINE_ICONS)
        self.assertEqual(get_args(models.MachinePower), MACHINE_POWER)
        self.assertEqual(get_args(models.MachineState), MACHINE_STATES)
        self.assertEqual(get_args(models.MachineRole), tuple(re.findall(r"'([^']+)'", role_check.group(1))))


if __name__ == "__main__":
    unittest.main()
