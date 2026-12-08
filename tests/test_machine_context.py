"""Every Docker command and observation knows its machine (docs/multi-machine-plan.md, 7.2 and 7.3).

Docker is never run: commands are captured where they would be executed, and the reconciler's
Docker calls go to an injected ``run`` or a recorded stand-in for ``compose_snapshot``.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl.engine import service_state
from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.machines import registry
from ctl.status import reconciler, snapshots
from ctl.store import db
from ctl.store.control_state import ControlState

NOW = "2026-12-02T10:00:00+00:00"
OLLAMA = Path("/x/projects/ollama")
RELAY = Path("/x/projects/tailnet-relay")


def _power_pc(projdir: Path) -> str:
    return "mu3lab-power" if projdir == OLLAMA else "default"


class CommandContextTests(unittest.TestCase):
    """Which machine's Docker a command goes to."""

    def setUp(self) -> None:
        self.seen: list[list[str]] = []
        self.logged: list[str] = []
        # Direct access to Docker (no ``sg`` wrapping) unless a test says otherwise.
        patcher = patch("ctl.host.preflight._live_group_names", return_value=["docker"])
        patcher.start()
        self.addCleanup(patcher.stop)

    def resolver(self, resolve) -> None:
        patcher = patch.object(actions, "context_resolver", resolve)
        patcher.start()
        self.addCleanup(patcher.stop)

    def exec(self, argv, timeout=None, env=None):
        self.seen.append(argv)
        return 0, ""

    def compose_commands(self) -> list[list[str]]:
        """The Compose commands for OLLAMA: built, logs, and the down fallback after an unreadable file."""
        outputs = iter([(0, ""), (1, "required variable OLLAMA_KEY is missing"), (0, "")])

        def exec_then_fail(argv, timeout=None, env=None):
            self.seen.append(argv)
            return next(outputs)

        with patch.object(actions.privilege, "_exec", side_effect=exec_then_fail):
            actions.compose_logs(OLLAMA, self.logged.append)
            actions.compose_down(OLLAMA, self.logged.append)
        return [actions.compose_argv(OLLAMA, None, "up", "-d"), *self.seen]

    def test_without_a_resolver_every_command_is_unchanged(self):
        self.resolver(None)
        built, logs, down, fallback = self.compose_commands()
        self.assertEqual(built[:4], ["docker", "compose", "-f", str(OLLAMA / "docker-compose.yml")])
        self.assertEqual(logs[:3], ["docker", "compose", "-f"])
        self.assertEqual(down[:3], ["docker", "compose", "-f"])
        self.assertEqual(fallback, ["docker", "compose", "-p", "ollama", "down", "--remove-orphans"])
        self.assertIsNone(actions.project_context(OLLAMA))
        self.assertEqual(actions.docker_argv(["docker", "info"]), ["docker", "info"])

    def test_a_project_on_another_machine_runs_there(self):
        self.resolver(_power_pc)
        built, logs, down, fallback = self.compose_commands()
        for command in (built, logs, down):
            self.assertEqual(command[:5], ["docker", "--context", "mu3lab-power", "compose", "-f"])
        self.assertEqual(
            fallback, ["docker", "--context", "mu3lab-power", "compose", "-p", "ollama", "down", "--remove-orphans"]
        )
        self.assertTrue(self.logged[0].startswith("$ docker --context mu3lab-power compose -f"))
        self.assertEqual(actions.project_context(OLLAMA), "mu3lab-power")

    def test_a_setup_script_runs_inside_the_app_on_its_machine(self):
        # Beaver Habits' household accounts are made by a script inside its container (per_person_accounts).
        from ctl.engine.compose import Compose

        self.resolver(_power_pc)
        ran = SimpleNamespace(status="ok", returncode=0, output="")
        with patch.object(actions.process, "run", return_value=ran) as run:
            Compose(OLLAMA).run_script("ollama", ["sh"], "echo hi", self.logged.append)
        self.assertEqual(run.call_args.args[0][:3], ["docker", "--context", "mu3lab-power"])
        self.assertIn("exec", run.call_args.args[0])

    def test_a_platform_project_stays_on_home(self):
        self.resolver(_power_pc)
        self.assertEqual(actions.compose_argv(RELAY, None, "ps")[:3], ["docker", "compose", "-f"])

    def test_the_home_context_adds_no_flag(self):
        self.assertEqual(actions.docker_argv(["docker", "ps"], context="default"), ["docker", "ps"])
        with patch.object(actions.privilege, "_exec", side_effect=self.exec):
            actions.docker_network_create("mu3lab_backend", self.logged.append, context="default")
        self.assertEqual(self.seen, [["docker", "network", "create", "mu3lab_backend"]])

    def test_a_host_wide_command_names_its_machine(self):
        with patch.object(actions.privilege, "_exec", side_effect=self.exec):
            actions.docker_image_remove("busybox:1", self.logged.append, context="mu3lab-power")
        self.assertEqual(self.seen, [["docker", "--context", "mu3lab-power", "image", "rm", "--force", "busybox:1"]])
        self.assertEqual(self.logged, ["$ docker --context mu3lab-power image rm --force busybox:1"])

    def test_sg_wrapping_keeps_the_context_after_docker(self):
        with (
            patch("ctl.host.preflight._live_group_names", return_value=[]),
            patch("shutil.which", return_value="/usr/bin/sg"),
            patch("ctl.host.preflight._db_has_group", return_value=True),
        ):
            self.assertEqual(
                actions.docker_argv(["docker", "ps"], context="mu3lab-power"),
                ["sg", "docker", "-c", "docker --context mu3lab-power ps"],
            )

    def test_a_project_observation_asks_the_projects_machine(self):
        self.resolver(_power_pc)
        seen: list[list[str]] = []

        def run(argv, **_kwargs):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        service_state._compose_state(OLLAMA / "docker-compose.yml", run)
        self.assertEqual(seen[0][:4], ["docker", "--context", "mu3lab-power", "ps"])


class ReconcilerMachineTests(unittest.TestCase):
    """The reconciler reads each app's containers from the machine the app runs on."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir()
        self.state = ControlState(db.database(self.paths))
        with patch("ctl.machines.registry.socket.gethostname", return_value="home-box"):
            registry.ensure_home(self.paths)
        self.services = [SimpleNamespace(id="ollama"), SimpleNamespace(id="immich")]
        self.contexts: list[str | None] = []
        self.observed: list[str] = []
        stubs = {
            "load": lambda: SimpleNamespace(services=self.services),
            "project_path": lambda service, _root: Path(f"/x/projects/{service.id}"),
            "status": self.status,
            "tailnet_dns_name": lambda: "home.ts.net",
            "tailnet_serve_status": lambda: {"state": "available", "ports": []},
        }
        for name, stub in stubs.items():
            patcher = patch.object(reconciler, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_apps_a_move_names_get_quick_checks_while_it_runs(self) -> None:
        # Without them a moved app keeps the "not installed" it showed mid-move for up to five minutes.
        from ctl.tasks.jobs import JobStore

        JobStore.runtime(self.paths).create(
            kind="lifecycle",
            service_id="system:machines",
            action="move-app",
            actor="test",
            params={"app": "audiobookshelf", "apps": "audiobookshelf,navidrome"},
        )
        self.assertTrue({"audiobookshelf", "navidrome"} <= reconciler.busy_apps(self.paths))

    def add_power_pc(self, state: str) -> None:
        with db.connect(self.state.database) as conn:
            conn.execute(
                "INSERT INTO machines (id, name, role, state, state_since, created_at, updated_at)"
                " VALUES ('power', 'Power PC', 'helper', ?, ?, ?, ?)",
                (state, NOW, NOW, NOW),
            )
        self.state.place_app("ollama", "power", None)

    def status(self, service, _dns, _root, _ports, states, **_kwargs) -> dict:
        self.observed.append(service.id)
        state = states.get(f"/x/projects/{service.id}", "absent")
        return {"id": service.id, "health_state": state, "detail": "", "route_ready": False}

    def snapshot(self, context: str | None = None):
        """Each machine holds a stopped old copy of the other's app beside its own running one."""
        self.contexts.append(context)
        if context == "mu3lab-power":
            return (
                {str(OLLAMA): "running", "/x/projects/immich": "stopped"},
                {str(OLLAMA): [{"name": "ollama-new"}], "/x/projects/immich": [{"name": "immich-old"}]},
            )
        return (
            {str(OLLAMA): "stopped", "/x/projects/immich": "running"},
            {str(OLLAMA): [{"name": "ollama-old"}], "/x/projects/immich": [{"name": "immich"}]},
        )

    def reconcile(self, snapshot) -> dict[str, dict]:
        with patch.object(reconciler, "compose_snapshot", snapshot):
            reconciler.reconcile(self.paths, only={"ollama", "immich"})
        return snapshots.read(self.paths)

    def test_each_app_is_read_from_its_own_machine(self):
        self.add_power_pc("on")
        seen = self.reconcile(self.snapshot)
        self.assertEqual(self.contexts, ["default", "mu3lab-power"])
        self.assertEqual(seen["ollama"]["health_state"], "running")
        self.assertEqual(seen["ollama"]["containers"], [{"name": "ollama-new"}])
        self.assertEqual(seen["immich"]["health_state"], "running")
        self.assertEqual(seen["immich"]["containers"], [{"name": "immich"}])

    def test_an_asleep_machine_is_not_asked_and_its_apps_keep_their_last_observation(self):
        self.add_power_pc("asleep")
        before = {"id": "ollama", "health_state": "running", "detail": "", "route_ready": False, "containers": []}
        snapshots.write([before], NOW, self.paths)
        seen = self.reconcile(self.snapshot)
        self.assertEqual(self.contexts, ["default"])
        self.assertEqual(self.observed, ["immich"])
        self.assertEqual(seen["ollama"], before | {"observed_at": NOW})
        self.assertEqual(seen["immich"]["health_state"], "running")

    def test_a_machine_that_is_not_answering_is_left_alone_too(self):
        for state in ("offline", "joining", "updating", "leaving"):
            with self.subTest(state):
                self.contexts.clear()
                self.observed.clear()
                with db.connect(self.state.database) as conn:
                    conn.execute("DELETE FROM app_machines")
                    conn.execute("DELETE FROM machines WHERE role = 'helper'")
                self.add_power_pc(state)
                self.reconcile(self.snapshot)
                self.assertEqual(self.contexts, ["default"])
                self.assertEqual(self.observed, ["immich"])

    def test_home_is_always_asked_whatever_its_recorded_state(self):
        self.add_power_pc("on")
        self.state.set_machine_state(registry.home(self.paths).id, "updating", now=NOW)
        self.reconcile(self.snapshot)
        self.assertEqual(self.contexts, ["default", "mu3lab-power"])
        self.assertEqual(sorted(self.observed), ["immich", "ollama"])

    def test_one_machine_makes_the_same_single_docker_call_as_before(self):
        calls: list[list[str]] = []
        line = f"{OLLAMA}\tollama\tollama-1\trunning\tUp 2 hours\tollama/ollama:1"

        def run(argv, **_kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=line, stderr="")

        def snapshot(context=None):
            return service_state.compose_snapshot(run=run, context=context)

        with patch("ctl.host.preflight._live_group_names", return_value=["docker"]):
            seen = self.reconcile(snapshot)
        format_ = (
            '{{.Label "com.docker.compose.project.working_dir"}}\t'
            '{{.Label "com.docker.compose.service"}}\t{{.Names}}\t{{.State}}\t{{.Status}}\t{{.Image}}'
        )
        self.assertEqual(calls, [["docker", "ps", "--all", "--format", format_]])
        self.assertEqual(seen["ollama"]["health_state"], "running")


if __name__ == "__main__":
    unittest.main()
