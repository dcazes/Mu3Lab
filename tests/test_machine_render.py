"""Rendering for a machine, probing through the link and the relay on another machine (plan 9.2 to 9.4).

Nothing here runs Docker, Tailscale or the agent: the lookups Facts makes are patched, and the
agent's and Docker's answers are plain values.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

from ctl.catalog.registry import Service
from ctl.catalog.registry import load as load_registry
from ctl.engine import project, service_state
from ctl.engine.project import Facts
from ctl.engine.service_state import HomeAddress
from ctl.host import compute
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, registry
from ctl.manifest.catalog import App, Catalog, load
from ctl.manifest.models import AppManifest
from ctl.sharing import tailnet_relay
from ctl.store.control_state import ControlState
from tests.test_machine_placement import machine, manifest

LAN = {"lan_ip": "192.168.1.50", "lan_cidr": "192.168.1.0/24", "lan_iface": "enp5s0"}


class FactsCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = RuntimePaths(self.root / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.home = machine("home", "Home", role="home", tailnet_ip="100.64.0.1", dns_name="home.tail1234.ts.net")
        self.power = machine(
            "power-pc",
            "Power PC",
            tailnet_ip="100.64.0.7",
            dns_name="power-pc.tail1234.ts.net",
            **LAN,
            facts={"gpu_kind": "nvidia", "media": ["Movies", "Shows"]},
        )
        folder = self.root / "apps" / "notes"
        folder.mkdir(parents=True)
        (folder / "docker-compose.nvidia.yml").write_text("services: {}\n")
        self.app = App(
            AppManifest.model_validate(
                manifest(
                    "notes",
                    service={"local_port": 10001, "uses_gpu": True},
                    env={"MU3LAB_TAILNET_IP": "{{tailnet_ip}}", "FOLDERS": "{{media_folders}}"},
                )
            ),
            folder,
        )
        self.catalog = Catalog(apps=(self.app,))

    def facts(self, machine: registry.Machine | None = None) -> Facts:
        return Facts("home.tail1234.ts.net", self.paths, self.catalog, machine)


class FactsPerMachineTests(FactsCase):
    def test_without_a_machine_everything_is_homes_as_before(self) -> None:
        facts = self.facts()
        with (
            patch("ctl.engine.service_state.tailnet_ip", return_value="100.64.0.1"),
            patch("ctl.engine.service_state.home_address", return_value=HomeAddress("192.168.1.20", "192.168.1.0/24")),
        ):
            self.assertEqual(facts.tailnet_ip, "100.64.0.1")
            self.assertEqual(facts.home_address, HomeAddress("192.168.1.20", "192.168.1.0/24"))
        self.assertIsNone(facts.elsewhere)
        self.assertIsNone(self.facts(self.home).elsewhere)

    def test_another_machine_answers_with_its_own_addresses(self) -> None:
        facts = self.facts(self.power)
        with (
            patch("ctl.engine.service_state.tailnet_ip", side_effect=AssertionError("home's Tailscale")),
            patch("ctl.engine.service_state.home_address", side_effect=AssertionError("home's network")),
        ):
            self.assertEqual(facts.tailnet_ip, "100.64.0.7")
            self.assertEqual(facts.home_address, HomeAddress("192.168.1.50", "192.168.1.0/24", "enp5s0"))

    def test_a_machine_that_reported_no_home_address_has_none(self) -> None:
        self.assertIsNone(self.facts(machine("box", "Box", lan_ip="")).home_address)

    def test_an_app_on_the_home_network_opens_at_its_own_machines_address(self) -> None:
        jellyfin = load_registry().get("jellyfin")
        port = jellyfin.manifest.service.home_port
        with patch("ctl.engine.service_state.home_address", return_value=HomeAddress("192.168.1.20", "")):
            self.assertEqual(
                service_state.home_url(jellyfin, service_state.machine_address(self.power)),
                f"http://192.168.1.50:{port}",
            )
            self.assertEqual(
                service_state.home_url(jellyfin, service_state.machine_address(self.home)),
                f"http://192.168.1.20:{port}",
            )

    def test_the_dns_name_stays_homes_whatever_the_machine(self) -> None:
        facts = self.facts(self.power)
        self.assertEqual(facts.dns_name, "home.tail1234.ts.net")
        immich = load().get("immich")
        self.assertEqual(facts.public_url(immich), f"https://home.tail1234.ts.net:{immich.manifest.route.https_port}")

    def test_connector_networks_are_asked_of_the_machines_own_docker(self) -> None:
        with patch("ctl.engine.service_state.connector_networks", return_value="[]") as asked:
            self.facts(self.power).connector_networks  # noqa: B018 - the property is the call
            asked.assert_called_once_with(context="mu3lab-power-pc")
        with patch("ctl.engine.service_state.connector_networks", return_value="[]") as asked:
            self.facts().connector_networks  # noqa: B018
            asked.assert_called_once_with(context=None)

    def test_the_networks_command_carries_the_context(self) -> None:
        seen: list[list[str]] = []

        def run(argv, **options):
            seen.append(argv)
            return MagicMock(returncode=1, stdout="")

        service_state.connector_networks(run, context="mu3lab-power-pc")
        self.assertEqual(seen[0][:3], ["docker", "--context", "mu3lab-power-pc"])

    def test_media_folders_come_from_the_machines_agent_and_fall_back_to_what_it_said_at_joining(self) -> None:
        with patch.object(agent_client.AgentClient, "facts", return_value={"media": ["Audiobooks", "Movies"]}):
            self.assertEqual(self.facts(self.power).media_folders, "Audiobooks,Movies")
        down = agent_client.MachineUnreachable("Power PC", "timed out")
        with patch.object(agent_client.AgentClient, "facts", side_effect=down):
            self.assertEqual(self.facts(self.power).media_folders, "Movies,Shows")
        with patch.object(agent_client.AgentClient, "facts", return_value={}):
            self.assertEqual(self.facts(self.power).media_folders, "Movies,Shows")
        with patch.object(agent_client.AgentClient, "facts", return_value={"media": []}):
            self.assertEqual(self.facts(self.power).media_folders, "none")

    def test_home_lists_its_own_media_folder_not_an_agents(self) -> None:
        (self.paths.media / "Films").mkdir(parents=True)
        with patch.object(agent_client.AgentClient, "facts", side_effect=AssertionError("no agent for home")):
            self.assertEqual(self.facts().media_folders, "Films")


class FactsForAnAppTests(FactsCase):
    def setUp(self) -> None:
        super().setUp()
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.add_machine("power-pc", "Power PC", registry.now(), node_id="n1", tailnet_ip="100.64.0.7", **LAN)

    def test_facts_follow_the_machine_the_app_is_placed_on(self) -> None:
        facts = self.facts()
        self.assertTrue(facts.for_app(self.app).machine.is_home)
        self.state.place_app("notes", "power-pc", None)
        placed = facts.for_app(self.app)
        self.assertEqual(placed.machine.id, "power-pc")
        self.assertEqual(placed.tailnet_ip, "100.64.0.7")
        self.assertEqual((placed.dns_name, placed.paths, placed.catalog), (facts.dns_name, facts.paths, facts.catalog))

    def test_with_no_state_yet_the_facts_stay_as_they_are(self) -> None:
        facts = Facts("home.ts.net", RuntimePaths(self.root / "nowhere"), self.catalog)
        self.assertIs(facts.for_app(self.app), facts)

    def test_the_environment_of_an_app_on_another_machine_uses_that_machines_address(self) -> None:
        self.state.place_app("notes", "power-pc", None)
        facts = self.facts().for_app(self.app)
        with patch.object(agent_client.AgentClient, "facts", return_value={"media": ["Movies"]}):
            env = project.build_env(self.app, facts, {}, [])
        self.assertEqual((env["MU3LAB_TAILNET_IP"], env["FOLDERS"]), ("100.64.0.7", "Movies"))
        self.assertEqual(env["MU3LAB_TAILNET_HOST"], "home.tail1234.ts.net")  # containers resolve home's name


class StagedRenderTests(FactsForAnAppTests):
    """A move renders the app for its new machine next to the live project (plan 10.2, step 4)."""

    def test_the_staged_project_is_for_the_target_and_nothing_is_sent_or_touched(self) -> None:
        live = self.paths.projects / "notes"
        live.mkdir(parents=True)
        (live / "marker").write_text("live")
        (self.app.folder / "docker-compose.yml").write_text("services: {}\n")
        staged = self.paths.projects / "notes.next"
        shutil.copytree(live, staged)
        power = registry.get("power-pc", self.paths)
        with (
            patch.object(agent_client.AgentClient, "facts", return_value={"media": []}),
            patch("ctl.engine.project.agent_client.sync_project") as sync,
            patch("ctl.engine.project.libraries.write_override"),
        ):
            result = project.render(
                self.app, Facts("home.tail1234.ts.net", self.paths, self.catalog, power), stage=True
            )
        self.assertEqual(result, staged)
        self.assertEqual(project.read_runtime_env(staged / ".env")["MU3LAB_TAILNET_IP"], "100.64.0.7")
        self.assertEqual((live / "marker").read_text(), "live")
        self.assertFalse((live / ".env").exists())
        sync.assert_not_called()  # the app isn't placed there yet
        # The machine's agent counts connections to these ports to tell whether anyone uses the app.
        self.assertEqual(json.loads((staged / ".placed.json").read_text()), {"name": "Notes", "ports": [10001]})


class ComputeModeTests(FactsCase):
    def test_a_machine_uses_its_own_graphics_card_and_home_keeps_the_host_wide_choice(self) -> None:
        radeon = machine("radeon", "Radeon", facts={"gpu_kind": "amd"})
        self.assertEqual(compute.resolved_mode(self.power.facts.gpu_kind), "nvidia")
        self.assertEqual(compute.resolved_mode(radeon.facts.gpu_kind), "amd")
        self.assertEqual(compute.resolved_mode(machine("small", "Small").facts.gpu_kind), "cpu")
        with patch("ctl.host.compute.detect", return_value="cpu"):
            self.assertEqual(compute.resolved_mode(), "cpu")
            self.assertEqual(compute.resolved_mode(None), "cpu")

    def test_the_build_follows_the_machine_that_runs_the_app(self) -> None:
        project_dir = self.root / "projects" / "notes"
        project_dir.mkdir(parents=True)
        folder = self.app.folder
        with patch("ctl.host.compute.detect", return_value="cpu"):
            self.assertEqual(compute.build(folder, project_dir, True), "cpu")
            self.assertEqual(compute.build(folder, project_dir, True, self.power.facts.gpu_kind), "nvidia")
            self.assertTrue(compute.gpu_build(folder, project_dir, True, self.power.facts.gpu_kind))
            # An installed app keeps the build it was installed with, wherever it is.
            (project_dir / "docker-compose.digest.yml").write_text("x-mu3lab-release:\n  variant: cpu\n")
            self.assertEqual(compute.build(folder, project_dir, True, self.power.facts.gpu_kind), "cpu")

    def test_an_app_without_gpu_use_is_always_cpu(self) -> None:
        self.assertEqual(compute.build(self.app.folder, self.root, False, self.power.facts.gpu_kind), "cpu")

    def test_a_build_the_app_does_not_ship_falls_back_to_cpu(self) -> None:
        radeon = machine("radeon", "Radeon", facts={"gpu_kind": "amd"})
        self.assertEqual(compute.build(self.app.folder, self.root / "none", True, radeon.facts.gpu_kind), "cpu")


class ProbeThroughTheLinkTests(unittest.TestCase):
    """The loopback listener of a link accepts a connection whether or not the other machine is there."""

    def service(self, health: dict) -> Service:
        return MagicMock(health=health)

    def error(self, code: int, **headers: str) -> urllib.error.HTTPError:
        message = Message()
        for name, value in headers.items():
            message[name.replace("_", "-")] = value
        return urllib.error.HTTPError("http://127.0.0.1:2283/", code, "Bad Gateway", message, None)

    HTTP: ClassVar[dict] = {"kind": "http", "url": "http://127.0.0.1:2283/", "headers": {}}
    TCP: ClassVar[dict] = {"kind": "tcp", "port": 2283}
    POWER = machine("power-pc", "Power PC")
    HOME = machine("home", "Home", role="home")

    def test_a_machine_that_cannot_be_reached_is_named_in_plain_words(self) -> None:
        down = self.error(502, X_Mu3Lab_Link_Unreachable="power-pc")
        with patch("urllib.request.urlopen", side_effect=down):
            self.assertEqual(
                service_state._healthy(self.service(self.HTTP), self.POWER), (False, "Power PC isn't reachable")
            )

    def test_the_probe_says_who_it_is_so_it_never_keeps_a_machine_awake(self) -> None:
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        with patch("urllib.request.urlopen", return_value=response) as opened:
            service_state._healthy(self.service(self.HTTP | {"headers": {"X-Key": "k"}}), self.POWER)
        request = opened.call_args.args[0]
        self.assertEqual((request.get_header("User-agent"), request.get_header("X-key")), ("Mu3Lab-Probe", "k"))

    def test_an_app_that_answers_502_itself_is_just_down(self) -> None:
        with patch("urllib.request.urlopen", side_effect=self.error(502)):
            ok, detail = service_state._healthy(self.service(self.HTTP), self.POWER)
        self.assertFalse(ok)
        self.assertNotIn("reachable", detail.replace("unreachable", ""))

    def test_an_app_on_another_machine_is_never_probed_by_tcp(self) -> None:
        with (
            patch.object(service_state, "_tcp_open", side_effect=AssertionError("always open through the link")),
            patch("urllib.request.urlopen", side_effect=self.error(502, X_Mu3Lab_Link_Unreachable="power-pc")),
        ):
            self.assertEqual(
                service_state._healthy(self.service(self.TCP), self.POWER), (False, "Power PC isn't reachable")
            )

    def test_a_tcp_app_through_the_link_is_up_when_anything_but_a_server_error_answers(self) -> None:
        with patch("urllib.request.urlopen", side_effect=self.error(404)):
            self.assertTrue(service_state._healthy(self.service(self.TCP), self.POWER)[0])
        with patch("urllib.request.urlopen", side_effect=self.error(502)):
            self.assertFalse(service_state._healthy(self.service(self.TCP), self.POWER)[0])

    def test_home_and_unplaced_apps_are_probed_exactly_as_before(self) -> None:
        with patch.object(service_state, "_tcp_open", return_value=True) as tcp:
            self.assertEqual(service_state._healthy(self.service(self.TCP), self.HOME), (True, "TCP port 2283"))
            self.assertEqual(service_state._healthy(self.service(self.TCP)), (True, "TCP port 2283"))
        self.assertEqual(tcp.call_count, 2)
        response = MagicMock(status=200)
        response.__enter__.return_value = response
        with patch("urllib.request.urlopen", return_value=response):
            self.assertEqual(service_state._healthy(self.service(self.HTTP), self.POWER), (True, "HTTP 200"))
        with patch("urllib.request.urlopen", side_effect=self.error(502, X_Mu3Lab_Link_Unreachable="power-pc")):
            ok, detail = service_state._healthy(self.service(self.HTTP), self.HOME)
        self.assertFalse(ok)
        self.assertNotIn("Power PC", detail)

    def test_the_reconciler_hands_each_service_its_machine(self) -> None:
        source = Path(service_state.__file__).parent.parent / "status" / "reconciler.py"
        self.assertIn("machine=by_id.get(", source.read_text(encoding="utf-8"))


class RelayOnAnotherMachineTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        state = ControlState(self.paths.state / "mu3lab.db")
        state.ensure_home_machine("Home", "home")
        state.set_machine("home", tailnet_ip="100.64.0.1", dns_name="home.tail1234.ts.net")
        state.add_machine("power-pc", "Power PC", registry.now(), node_id="n1", tailnet_ip="100.64.0.7")
        state.set_machine_state("power-pc", "on", now=registry.now())
        self.power = registry.get("power-pc", self.paths)
        self.sent: list[tuple[str, str]] = []
        self.up: list[dict] = []
        self.listed = (0, "mu3lab-tailnet-relay-relay-1\tUp 2 seconds")
        self.bridge = "172.17.0.1"
        for target, value in (
            ("ctl.sharing.tailnet_relay.agent_client.sync_folder", self.sync),
            ("ctl.sharing.tailnet_relay.actions.compose_up", self.compose_up),
            ("ctl.sharing.tailnet_relay.actions.docker_container_statuses", lambda *a, **k: self.listed),
            ("ctl.sharing.tailnet_relay.host_address", self.host_address),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def host_address(self, log, *, context=None):
        self.context = context
        return self.bridge

    def sync(self, machine, name, paths, **options):
        self.sent.append((machine.id, name))

    def compose_up(self, projdir, log, **options):
        self.up.append({"projdir": projdir, **options})
        return 0, ""

    def ensure(self) -> dict:
        return tailnet_relay.ensure(self.power, lambda _line: None, self.paths)

    def test_the_relay_forwards_to_homes_address_not_its_name_from_the_machines_own_docker_address(self) -> None:
        self.assertEqual(self.ensure(), {"ok": True})
        folder = self.paths.projects / "tailnet-relay-power-pc"
        text = (folder / "nginx.conf").read_text()
        self.assertIn("listen 172.17.0.1:443;", text)
        self.assertIn("proxy_pass 100.64.0.1:443;", text)  # the name moves when home does
        self.assertEqual(self.context, "mu3lab-power-pc")
        self.assertEqual(
            (folder / "docker-compose.yml").read_text(), (tailnet_relay.SOURCE / "docker-compose.yml").read_text()
        )
        self.assertEqual(self.sent, [("power-pc", "tailnet-relay-power-pc")])

    def test_it_is_started_from_the_machines_folder_so_its_context_is_the_machines(self) -> None:
        self.ensure()
        folder = self.paths.projects / "tailnet-relay-power-pc"
        (call,) = self.up
        self.assertEqual(call["projdir"], folder)
        self.assertEqual(call["env"], {"MU3LAB_RELAY_CONFIG": str(folder / "nginx.conf")})
        self.assertTrue(call["recreate"])
        self.assertEqual(registry.context_for_project(folder, self.paths), "mu3lab-power-pc")
        # Home's own relay folder has no suffix and stays on home.
        self.assertEqual(registry.context_for_project(self.paths.projects / "tailnet-relay", self.paths), "default")

    def test_asking_again_restarts_nothing(self) -> None:
        self.ensure()
        self.ensure()
        self.assertEqual([call["recreate"] for call in self.up], [True, False])

    def test_the_machines_config_is_not_homes(self) -> None:
        self.ensure()
        self.assertFalse(tailnet_relay.config_path(self.paths).exists())  # home's file
        self.bridge = "172.18.0.1"
        self.ensure()
        self.assertIn("172.18.0.1:443", (self.paths.projects / "tailnet-relay-power-pc" / "nginx.conf").read_text())
        self.assertTrue(self.up[-1]["recreate"])

    def test_home_is_set_up_the_way_it_always_was(self) -> None:
        home = registry.home(self.paths)
        with patch.object(tailnet_relay, "apply", return_value={"ok": True}) as apply:
            self.assertEqual(tailnet_relay.ensure(home, lambda _line: None, self.paths), {"ok": True})
        apply.assert_called_once_with("100.64.0.1", unittest.mock.ANY, self.paths)

    def test_problems_are_said_in_words(self) -> None:
        self.bridge = ""
        with self.assertRaisesRegex(tailnet_relay.RelayError, "host address on Power PC"):
            self.ensure()
        self.bridge = "172.17.0.1"
        self.listed = (0, "")
        with self.assertRaisesRegex(tailnet_relay.RelayError, "isn't running"):
            self.ensure()
        asleep = patch(
            "ctl.sharing.tailnet_relay.agent_client.sync_folder", side_effect=agent_client.MachineAsleep("Power PC")
        )
        with asleep, self.assertRaisesRegex(tailnet_relay.RelayError, "asleep"):
            self.ensure()
        refused = patch("ctl.sharing.tailnet_relay.actions.compose_up", lambda *a, **k: (1, "no image"))
        with refused, self.assertRaisesRegex(tailnet_relay.RelayError, "could not start"):
            self.ensure()

    def test_the_host_address_is_read_from_the_machines_docker(self) -> None:
        patch.stopall()
        with patch.object(tailnet_relay.actions, "docker_cmd", return_value=(0, '[{"Gateway":"172.17.0.1"}]\n')) as cmd:
            self.assertEqual(tailnet_relay.host_address(lambda _line: None, context="mu3lab-power-pc"), "172.17.0.1")
        self.assertEqual(cmd.call_args.kwargs["context"], "mu3lab-power-pc")
