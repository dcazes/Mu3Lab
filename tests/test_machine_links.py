"""The app links of machine-link (docs/multi-machine-plan.md, 9.1): what each machine's Caddyfiles say.

Docker and the agent are never run: ``compose_up`` and the project upload are patched, and the
Caddyfiles are checked as text (the real Caddy validated one by hand, see the plan's Phase 3 notes).
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml

from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, link, registry
from ctl.manifest import catalog as manifests
from ctl.manifest.catalog import App, Catalog
from ctl.manifest.models import AppManifest
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore
from tests.test_machine_placement import manifest

HOME_TOKEN_NAME = "link_token"
POWER_TOKEN = "b" * 64


class LinkCase(unittest.TestCase):
    """Home (100.64.0.1) and "Power PC" (100.64.0.7), with apps placed on each."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = RuntimePaths(self.root / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.set_machine("home", tailnet_ip="100.64.0.1")
        self.state.add_machine("power-pc", 'Power "PC"', registry.now(), node_id="n1", tailnet_ip="100.64.0.7")
        self.state.set_machine_state("power-pc", "on", now=registry.now())
        SecretStore(self.paths).put("machine:power-pc", HOME_TOKEN_NAME, POWER_TOKEN)
        self.apps: list[App] = []
        self.sent: list[tuple[str, str]] = []
        self.replaced = False  # whether the other machine replaces the folder it is sent
        self.up: list[dict[str, Any]] = []
        for target, value in (
            ("ctl.machines.link.join_token", lambda paths=None: "i" * 64),
            ("ctl.machines.link.actions.compose_up", self.compose_up),
            ("ctl.machines.link.actions.compose_down", lambda *a, **k: (0, "")),
            ("ctl.machines.link.agent_client.sync_folder", self.sync),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def compose_up(self, projdir, log, **options):
        self.up.append({"projdir": projdir, **options})
        return 0, ""

    def sync(self, machine, name, paths, **options):
        self.sent.append((machine.id, name))
        return self.replaced

    def add(
        self, app_id: str, *, port: int, services: dict[str, dict] | None = None, where: str = "home", **fields: Any
    ) -> None:
        """An installed optional app whose compose file has ``services`` (default: one, on the frontend); ``fields`` go in its app.yaml."""
        folder = self.root / "apps" / app_id
        folder.mkdir(parents=True)
        services = services or {
            app_id: {"networks": ["mu3lab_frontend"], "ports": [f"127.0.0.1:{port}:{port}"]},
        }
        (folder / "docker-compose.yml").write_text(
            yaml.safe_dump(
                {
                    "name": f"mu3lab-{app_id}",
                    "services": services,
                    "networks": {name: {"external": True} for name in link_networks()},
                }
            )
        )
        runtime = self.paths.projects / app_id
        runtime.mkdir(parents=True)
        (runtime / "docker-compose.yml").write_text("services: {}\n")
        self.apps.append(App(AppManifest.model_validate(manifest(app_id, port=port, **fields)), folder))
        if where != "home":
            self.state.place_app(app_id, where, None)

    @property
    def catalog(self) -> Catalog:
        return Catalog(apps=tuple(self.apps))

    def plan(self, machine_id: str) -> link.Plan:
        return link.build(registry.get(machine_id, self.paths), self.paths, self.catalog)

    def populate(self) -> None:
        """Ollama and Speaches on Power PC (Speaches publishes 8092 for container port 8000); LiteLLM on home."""
        self.add(
            "ollama",
            port=11434,
            services={"ollama": _service("11434:11434", "mu3lab_frontend", "mu3lab_backend")},
            where="power-pc",
        )
        self.add(
            "speaches",
            port=8092,
            services={"speaches": _service("8092:8000", "mu3lab_frontend")},
            where="power-pc",
            capabilities=["speech"],
        )
        self.add("litellm", port=4000, services={"litellm": _service("4000:4000", "mu3lab_frontend", "mu3lab_backend")})


def link_networks() -> tuple[str, ...]:
    return manifests.SHARED_NETWORKS


def _service(ports: str, *networks: str) -> dict[str, Any]:
    return {"networks": list(networks), "ports": [f"127.0.0.1:{ports}"]}


class InboundOutboundTests(LinkCase):
    def test_a_machine_with_no_other_machine_has_only_the_control_port(self) -> None:
        self.state.delete_machine("power-pc")
        self.add("litellm", port=4000)
        self.assertEqual(self.plan("home").caddyfile, link.render("100.64.0.1"))
        self.assertEqual(self.plan("home").env["MU3LAB_LINK_TOKEN"], "unused")

    def test_a_machine_with_apps_reaches_homes_backup_hooks_by_name_on_the_backend_network(self) -> None:
        self.populate()
        plan = self.plan("power-pc")
        self.assertIn("http://mu3lab-hooks:7732 {", plan.aliases)
        self.assertIn("reverse_proxy http://100.64.0.1:7732", plan.aliases)
        override = yaml.safe_load(plan.override)
        self.assertIn("mu3lab-hooks", override["services"]["aliases"]["networks"]["mu3lab_backend"]["aliases"])
        self.assertIn(link.Peer("home", "Home", "100.64.0.1").env, plan.env)
        self.assertNotIn("mu3lab-hooks", self.plan("home").aliases)  # home's own Kopia calls its API directly

    def test_a_machine_with_no_apps_has_no_hooks_alias(self) -> None:
        self.add("litellm", port=4000)
        self.assertNotIn("mu3lab-hooks", self.plan("power-pc").aliases)

    def test_each_app_here_is_an_inbound_listener_that_checks_the_machines_token(self) -> None:
        self.populate()
        text = self.plan("power-pc").caddyfile
        self.assertIn(
            ":11434 {\n\tbind 100.64.0.7\n\t@link {\n\t\tremote_ip 100.64.0.1\n"
            "\t\theader X-Mu3Lab-Link {env.MU3LAB_LINK_TOKEN}\n\t}\n\thandle @link {",
            text,
        )
        self.assertIn("request_header -X-Mu3Lab-Link\n\t\treverse_proxy 127.0.0.1:11434", text)
        self.assertIn("respond 403", text)
        # No Host match: callers pass the private name through, which a ``http://<address>:<port>`` site would refuse.
        self.assertNotIn("http://100.64.0.7", text)
        self.assertNotIn("100.64.0.7:4000", text)  # LiteLLM runs on home
        self.assertNotIn("7732", text)  # only home takes joining computers

    def test_an_inbound_listener_takes_only_the_other_machines_addresses_and_the_token(self) -> None:
        self.populate()
        self.state.add_machine("laptop", "Laptop", registry.now(), node_id="n2", tailnet_ip="100.64.0.12")
        SecretStore(self.paths).put("machine:laptop", HOME_TOKEN_NAME, "c" * 64)
        for machine_id, others in (
            ("home", "100.64.0.12 100.64.0.7"),
            ("power-pc", "100.64.0.1 100.64.0.12"),
        ):
            with self.subTest(machine_id):
                text = self.plan(machine_id).caddyfile
                self.assertIn(f"\t@link {{\n\t\tremote_ip {others}\n\t\theader X-Mu3Lab-Link ", text)
                # Never its own address: nothing else on the machine needs to come through the tailnet side.
                own = registry.get(machine_id, self.paths).tailnet_ip
                for line in text.splitlines():
                    if line.strip().startswith("remote_ip "):
                        self.assertNotIn(own, line.split()[1:])  # whole addresses: .1 is not .12

    def test_every_inbound_listener_checks_the_address_not_only_the_token(self) -> None:
        self.populate()
        text = self.plan("power-pc").caddyfile
        self.assertEqual(text.count("\t@link {\n"), text.count("remote_ip "))
        self.assertGreaterEqual(text.count("remote_ip "), 2)  # Ollama's and Speaches' ports

    def test_without_any_other_machine_known_an_inbound_listener_falls_back_to_the_token(self) -> None:
        text = link._inbound("100.64.0.7", 4000)
        self.assertNotIn("remote_ip", text)
        self.assertIn("@link {\n\t\theader X-Mu3Lab-Link {env.MU3LAB_LINK_TOKEN}\n\t}", text)

    def test_the_addresses_are_sorted_and_listed_once(self) -> None:
        text = link._inbound("100.64.0.7", 4000, ["100.64.0.9", "100.64.0.1", "100.64.0.9"])
        self.assertIn("remote_ip 100.64.0.1 100.64.0.9\n", text)

    def test_each_app_on_another_machine_is_a_loopback_listener_that_adds_that_machines_token(self) -> None:
        self.populate()
        text = self.plan("home").caddyfile
        self.assertIn(":11434 {\n\tbind 127.0.0.1\n\treverse_proxy http://100.64.0.7:11434 {", text)
        self.assertIn("header_up X-Mu3Lab-Link {env.MU3LAB_LINK_PEER_POWER_PC}", text)
        self.assertIn("dial_timeout 2s", text)
        self.assertIn(":8092 {\n\tbind 127.0.0.1", text)
        self.assertNotIn(":4000 {\n\tbind 127.0.0.1", text)  # its own apps are reached directly
        self.assertIn("http://100.64.0.1:7732 {", text)  # the control port is still there

    def test_requests_to_another_machines_apps_are_logged_without_probes_and_without_the_request(self) -> None:
        self.populate()
        text = self.plan("home").caddyfile
        self.assertEqual(text.count("log_skip @probe"), 2)  # one per outbound app
        self.assertIn("@probe header User-Agent Mu3Lab-Probe", text)
        self.assertIn("output file /var/log/mu3lab-link/power-pc.log", text)
        self.assertIn("fields {\n\t\t\t\trequest delete", text)
        self.assertEqual(self.plan("home").env["MU3LAB_LINK_LOGS"], str(self.paths.projects / "mu3lab-link" / "logs"))
        self.assertNotIn("log_skip", self.plan("power-pc").caddyfile.split(":4000")[0])  # its own apps aren't logged

    def test_a_link_that_cannot_reach_the_machine_says_so_with_the_header_and_a_sentence(self) -> None:
        self.populate()
        text = self.plan("home").caddyfile
        self.assertIn("handle_errors {\n\t\theader X-Mu3Lab-Link-Unreachable power-pc\n", text)
        # Quotes in a name never end the string early.
        self.assertIn('respond "Power PC isn\'t reachable" 502', text)

    def test_home_apps_are_inbound_on_home_and_outbound_on_the_other_machine(self) -> None:
        self.populate()
        self.assertIn(":4000 {\n\tbind 100.64.0.1", self.plan("home").caddyfile)
        text = self.plan("power-pc").caddyfile
        self.assertIn(":4000 {\n\tbind 127.0.0.1\n\treverse_proxy http://100.64.0.1:4000", text)
        self.assertIn("header_up X-Mu3Lab-Link {env.MU3LAB_LINK_PEER_HOME}", text)

    def test_the_extra_routes_of_an_app_are_linked_but_tailnet_and_home_ports_are_not(self) -> None:
        catalog = manifests.load()
        livekit = catalog.get("livekit")
        ports = link.linked_ports(livekit)
        self.assertIn(livekit.manifest.service.local_port, ports)
        self.assertTrue({route.local_port for route in livekit.manifest.extra_routes} <= set(ports))
        tailnet = {extra.port for extra in livekit.manifest.service.extra_ports if extra.listen != "loopback"}
        self.assertTrue(tailnet)
        self.assertFalse(tailnet & set(ports))

    def test_the_real_catalog_renders_a_link_for_every_app_on_another_machine(self) -> None:
        catalog = manifests.load()
        placed = []
        for app in catalog.apps:
            if app.manifest.tier != "optional":
                continue
            runtime = self.paths.projects / app.id
            runtime.mkdir(parents=True)
            (runtime / "docker-compose.yml").write_text("services: {}\n")
            if not app.manifest.home_only and catalog.group(app.id) == {app.id}:
                self.state.place_app(app.id, "power-pc", None)
                placed.append(app)
        self.assertGreater(len(placed), 10)
        home = link.build(registry.get("home", self.paths), self.paths, catalog)
        other = link.build(registry.get("power-pc", self.paths), self.paths, catalog)
        for app in placed:
            self.assertIn(f":{app.manifest.service.local_port} {{\n\tbind 127.0.0.1", home.caddyfile, app.id)
            self.assertIn(f":{app.manifest.service.local_port} {{\n\tbind 100.64.0.7", other.caddyfile, app.id)
        # Speaches publishes 8092 for container port 8000; LiteLLM stays on home, called as litellm:4000.
        self.assertTrue("http://speaches:8000 {" in home.aliases and ":8092" in home.aliases)
        self.assertTrue("http://litellm:4000 {" in other.aliases)
        yaml.safe_load(home.override)
        yaml.safe_load(other.override)


class AliasTests(LinkCase):
    def test_chat_reaching_a_speech_or_model_app_counts_as_use_and_other_container_calls_do_not(self) -> None:
        self.populate()
        self.add("searxng", port=8095, services={"searxng": _service("8095:8080", "mu3lab_backend")}, where="power-pc")
        sites = {site.split(" {", 1)[0]: site for site in self.plan("home").aliases.split("\nhttp://")[1:]}
        self.assertIn("output file /var/log/mu3lab-link/power-pc.aliases.log", sites["speaches:8000"])
        self.assertIn("log_skip @probe", sites["speaches:8000"])
        self.assertNotIn("log", sites["searxng:8080"])  # some apps poll on a timer, which would keep it awake

    def test_a_service_is_answered_on_its_container_port_and_forwarded_to_its_published_host_port(self) -> None:
        self.populate()
        text = self.plan("home").aliases
        # Speaches publishes 127.0.0.1:8092:8000: callers use 8000, the other machine listens on 8092.
        self.assertIn("http://speaches:8000 {\n\treverse_proxy http://100.64.0.7:8092 {", text)
        self.assertNotIn("speaches:8092", text)
        self.assertIn("http://ollama:11434 {\n\treverse_proxy http://100.64.0.7:11434 {", text)
        self.assertNotIn("litellm", text)  # home's own services are local there
        self.assertIn("header_up X-Mu3Lab-Link {env.MU3LAB_LINK_PEER_POWER_PC}", text)

    def test_the_machines_inbound_listeners_include_the_host_ports_aliases_forward_to(self) -> None:
        self.add(
            "adventure",
            port=8015,
            services={"app": _service("8015:80", "mu3lab_frontend"), "db": {"networks": ["mu3lab_backend"]}},
        )
        self.assertIn(":8015 {\n\tbind 100.64.0.1", self.plan("home").caddyfile)
        self.state.place_app("adventure", "power-pc", None)
        self.assertIn("http://app:80 {\n\treverse_proxy http://100.64.0.7:8015", self.plan("home").aliases)

    def test_a_service_that_publishes_no_port_gets_no_alias_and_does_not_break_the_file(self) -> None:
        self.add(
            "lobe",
            port=3211,
            services={"app": {"networks": ["mu3lab_frontend"]}, "edge": _service("3211:3211", "mu3lab_frontend")},
            where="power-pc",
        )
        text = self.plan("home").aliases
        self.assertIn("http://edge:3211 {", text)
        self.assertNotIn("http://app:", text)

    def test_each_name_is_added_to_the_networks_its_service_sits_on(self) -> None:
        self.populate()
        override = yaml.safe_load(self.plan("home").override)
        networks = override["services"]["aliases"]["networks"]
        self.assertEqual(networks["mu3lab_frontend"]["aliases"], ["ollama", "speaches"])
        self.assertEqual(networks["mu3lab_backend"]["aliases"], ["ollama"])
        self.assertNotIn("mu3lab_mcp", networks)

    def test_names_set_in_a_networks_aliases_list_count_too(self) -> None:
        self.add(
            "search",
            port=8095,
            services={
                "searxng": {"networks": {"mu3lab_backend": {"aliases": ["search"]}}, "ports": ["127.0.0.1:8095:8080"]}
            },
            where="power-pc",
        )
        names = yaml.safe_load(self.plan("home").override)["services"]["aliases"]["networks"]["mu3lab_backend"][
            "aliases"
        ]
        self.assertEqual(names, ["search", "searxng"])
        self.assertIn("http://search:8080 {", self.plan("home").aliases)

    def test_two_apps_that_use_the_same_name_and_port_keep_the_first_and_leave_a_valid_file(self) -> None:
        self.add("alpha", port=9001, services={"app": _service("9001:80", "mu3lab_frontend")}, where="power-pc")
        self.add("beta", port=9002, services={"app": _service("9002:80", "mu3lab_frontend")}, where="power-pc")
        text = self.plan("home").aliases
        self.assertEqual(text.count("http://app:80 {"), 1)
        self.assertIn(":9001", text)

    def test_a_name_one_of_this_machines_own_apps_uses_is_never_an_alias(self) -> None:
        # An app on Power PC once called its own "app"; an alias "app" for home's AdventureLog took some calls.
        self.add("adventure", port=8015, services={"app": _service("8015:80", "mu3lab_frontend")})
        self.add(
            "lobe",
            port=3211,
            services={"app": {"networks": ["mu3lab_frontend"]}, "edge": _service("3211:3211", "mu3lab_frontend")},
            where="power-pc",
        )
        self.assertNotIn("http://app:80 {", self.plan("power-pc").aliases)
        self.assertIn("http://edge:3211 {", self.plan("home").aliases)  # home has no "edge" of its own

    def test_services_on_media_or_private_networks_are_not_aliased(self) -> None:
        self.add("sonarr", port=8989, services={"sonarr": _service("8989:8989", "mu3lab_media")}, where="power-pc")
        self.assertNotIn("http://sonarr:", self.plan("home").aliases)


class TokenTests(LinkCase):
    def test_tokens_reach_compose_in_the_environment_and_are_in_no_file(self) -> None:
        self.populate()
        plan = self.plan("home")
        home_token = SecretStore(self.paths).get("machine:home", HOME_TOKEN_NAME)
        self.assertRegex(home_token, r"^[0-9a-f]{64}$")  # made the first time home needed one
        self.assertEqual(plan.env["MU3LAB_LINK_TOKEN"], home_token)
        self.assertEqual(plan.env["MU3LAB_LINK_PEER_POWER_PC"], POWER_TOKEN)
        self.assertEqual(plan.env["MU3LAB_JOIN_TOKEN"], "i" * 64)
        for text in plan.files().values():
            for secret in (home_token, POWER_TOKEN, "i" * 64):
                self.assertNotIn(secret, text)
        # The override names the variables, and Compose fills them in.
        document = yaml.safe_load(plan.override)
        self.assertEqual(
            document["services"]["link"]["environment"],
            {"MU3LAB_LINK_PEER_POWER_PC": "${MU3LAB_LINK_PEER_POWER_PC:?link key missing}"},
        )

    def test_the_home_token_is_made_once_and_kept(self) -> None:
        self.populate()
        first = self.plan("home").env["MU3LAB_LINK_TOKEN"]
        self.assertEqual(self.plan("home").env["MU3LAB_LINK_TOKEN"], first)
        self.assertEqual(self.plan("power-pc").env["MU3LAB_LINK_PEER_HOME"], first)
        self.assertEqual(self.plan("power-pc").env["MU3LAB_LINK_TOKEN"], POWER_TOKEN)

    def test_another_machines_ingress_key_is_never_the_real_one(self) -> None:
        self.populate()
        self.assertEqual(self.plan("power-pc").env["MU3LAB_JOIN_TOKEN"], "unused")

    def test_a_machine_without_a_link_key_is_reported_instead_of_guessed(self) -> None:
        self.populate()
        SecretStore(self.paths).delete("machine:power-pc", HOME_TOKEN_NAME)
        with self.assertRaises(link.LinkError):
            self.plan("home")

    def test_a_machine_without_a_private_address_is_reported(self) -> None:
        self.populate()
        self.state.set_machine("power-pc", tailnet_ip="")
        with self.assertRaisesRegex(link.LinkError, "Power"):
            self.plan("home")


class RefreshAllTests(LinkCase):
    def test_it_starts_every_link_once_and_then_changes_nothing(self) -> None:
        self.populate()
        self.assertEqual(
            link.refresh_all(paths=self.paths, catalog=self.catalog), {"home": "opened", "power-pc": "updated"}
        )
        self.assertEqual([call["recreate"] for call in self.up], [True, True])
        self.assertEqual(self.sent, [("power-pc", "mu3lab-link-power-pc")])
        self.up.clear()
        self.sent.clear()
        self.assertEqual(
            link.refresh_all(paths=self.paths, catalog=self.catalog), {"home": "unchanged", "power-pc": "unchanged"}
        )
        self.assertEqual((self.up, self.sent), ([], []))

    def test_resending_starts_every_link_again_without_recreating_what_is_right(self) -> None:
        # Another machine was home meanwhile: the files here say "current", the containers are not.
        self.populate()
        link.refresh_all(paths=self.paths, catalog=self.catalog)
        self.up.clear()
        self.sent.clear()
        self.assertEqual(
            link.refresh_all(paths=self.paths, catalog=self.catalog, resend=True),
            {"home": "opened", "power-pc": "updated"},
        )
        self.assertEqual([call["recreate"] for call in self.up], [False, False])
        self.assertEqual(self.sent, [("power-pc", "mu3lab-link-power-pc")])

    def test_a_folder_replaced_on_the_other_machine_takes_its_containers_with_it(self) -> None:
        # Their mounts are the old folder's: after the next resend it is deleted, and the logs can't be opened.
        self.populate()
        link.refresh_all(paths=self.paths, catalog=self.catalog)
        self.up.clear()
        self.replaced = True
        link.refresh_all(paths=self.paths, catalog=self.catalog, resend=True)
        self.assertEqual([call["recreate"] for call in self.up], [False, True])

    def test_a_machine_becoming_home_stops_its_own_link_and_can_start_it_again(self) -> None:
        ran: list[list[str]] = []

        def docker(argv, log, timeout=300, env=None, **_options):
            ran.append(argv)
            return 0, "abcdef123456\n123456abcdef\n" if argv[1] == "ps" else ""

        with patch("ctl.machines.link.actions.docker_cmd", docker):
            link.release(lambda _line: None)
            link.resume(lambda _line: None)
        self.assertIn("label=com.docker.compose.project=mu3lab-link", ran[0])
        self.assertEqual(ran[1], ["docker", "stop", "--time", "3", "abcdef123456", "123456abcdef"])
        self.assertEqual(ran[3], ["docker", "start", "abcdef123456", "123456abcdef"])
        with (
            patch("ctl.machines.link.actions.docker_cmd", lambda *_a, **_k: (1, "no docker")),
            self.assertRaises(link.LinkError),
        ):
            link.release(lambda _line: None)

    def test_a_new_app_restarts_the_links_that_change_and_only_those(self) -> None:
        self.populate()
        link.refresh_all(paths=self.paths, catalog=self.catalog)
        self.up.clear()
        self.add("grocy", port=8003, services={"grocy": _service("8003:80", "mu3lab_frontend")}, where="power-pc")
        self.assertEqual(
            link.refresh_all(paths=self.paths, catalog=self.catalog), {"home": "opened", "power-pc": "updated"}
        )
        self.assertEqual(len(self.up), 2)
        self.assertIn(":8003 {\n\tbind 127.0.0.1", link.caddyfile_path(self.paths).read_text())

    def test_another_machines_folder_holds_its_files_and_the_compose_file_and_is_started_in_its_context(self) -> None:
        self.populate()
        link.refresh_all(paths=self.paths, catalog=self.catalog)
        folder = self.paths.projects / "mu3lab-link-power-pc"
        self.assertEqual(
            sorted(path.name for path in folder.iterdir()),
            ["Caddyfile", "aliases.Caddyfile", "docker-compose.peers.yml", "docker-compose.yml", "logs"],
        )
        remote = next(call for call in self.up if call["projdir"] == folder)
        self.assertEqual(remote["extra_files"], [folder / "docker-compose.peers.yml"])
        self.assertEqual(remote["env"]["MU3LAB_LINK_CADDYFILE"], str(folder / "Caddyfile"))
        self.assertEqual(remote["env"]["MU3LAB_ALIASES_CADDYFILE"], str(folder / "aliases.Caddyfile"))
        self.assertEqual(registry.context_for_project(folder, self.paths), "mu3lab-power-pc")
        home = next(call for call in self.up if call["projdir"] == link.SOURCE)
        self.assertEqual(home["extra_files"], [self.paths.projects / "mu3lab-link" / "docker-compose.peers.yml"])
        self.assertEqual(home["env"]["MU3LAB_JOIN_TOKEN"], "i" * 64)

    def test_a_machine_that_is_asleep_is_skipped_and_the_rest_is_still_done(self) -> None:
        self.populate()
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        self.assertEqual(
            link.refresh_all(paths=self.paths, catalog=self.catalog), {"home": "opened", "power-pc": "skipped"}
        )
        self.assertEqual(self.sent, [])

    def test_a_machine_that_cannot_take_the_files_is_reported_and_tried_again_next_time(self) -> None:
        self.populate()
        calls = iter([agent_client.MachineUnreachable("Power PC", "timed out"), None])

        def sync(machine, name, paths, **options):
            outcome = next(calls)
            if outcome:
                raise outcome

        with patch("ctl.machines.link.agent_client.sync_folder", sync):
            with self.assertRaisesRegex(link.LinkError, "Power PC didn't answer"):
                link.refresh_all(paths=self.paths, catalog=self.catalog)
            self.assertEqual([call["projdir"] for call in self.up], [link.SOURCE])  # home was still done
            self.assertEqual(
                link.refresh_all(paths=self.paths, catalog=self.catalog), {"home": "unchanged", "power-pc": "updated"}
            )

    def test_a_link_that_docker_cannot_start_is_reported_and_tried_again_next_time(self) -> None:
        self.populate()
        with (
            patch("ctl.machines.link.actions.compose_up", lambda *a, **k: (1, "no docker")),
            self.assertRaises(link.LinkError),
        ):
            link.refresh_all(paths=self.paths, catalog=self.catalog)
        self.assertEqual(link.refresh_all(paths=self.paths, catalog=self.catalog)["power-pc"], "updated")

    def test_the_control_port_keeps_its_rules_when_links_are_there(self) -> None:
        self.state.delete_machine("power-pc")
        self.assertFalse(link.wanted(self.paths))
        self.assertEqual(link.refresh_all(paths=self.paths, catalog=self.catalog), {"home": "unchanged"})
        self.assertEqual(self.up, [])


class ContextTests(LinkCase):
    def test_per_machine_folders_run_in_their_machines_docker_and_home_s_own_on_home(self) -> None:
        for folder, expected in (
            ("mu3lab-link-power-pc", "mu3lab-power-pc"),
            ("tailnet-relay-power-pc", "mu3lab-power-pc"),
            ("mu3lab-link", "default"),
            ("tailnet-relay", "default"),
        ):
            self.assertEqual(registry.context_for_project(self.paths.projects / folder, self.paths), expected)

    def test_a_folder_of_a_machine_that_does_not_exist_is_refused_not_sent_to_home(self) -> None:
        with self.assertRaises(LookupError):
            registry.context_for_project(self.paths.projects / "mu3lab-link-gone", self.paths)
        with self.assertRaises(LookupError):
            registry.context_for_project(self.paths.projects / "tailnet-relay-gone", self.paths)

    def test_the_agent_accepts_these_folder_names(self) -> None:
        from ctl.machines import agent

        for name in ("mu3lab-link-power-pc", "tailnet-relay-a" + "b" * 39):
            agent._check_project(name)
        for name in ("tailnet-relay-../x", "mu3lab-link-" + "a" * 41):
            with self.assertRaises(agent.BadRequest):
                agent._check_project(name)
