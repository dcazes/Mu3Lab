"""Apps with more than one port or private address (``service.extra_ports``, ``extra_routes``).

LiveKit is the first: a voice page, a signalling server browsers connect to,
an admin dashboard, and WebRTC media that only the tailnet may reach.
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pydantic import ValidationError

from ctl.catalog.registry import load as load_registry
from ctl.engine import routes
from ctl.engine.project import Facts, lookup_for
from ctl.engine.routes import _block, render, upstream_auth_name
from ctl.engine.service_state import tailnet_ip, tailnet_online
from ctl.host.runtime import RuntimePaths
from ctl.household.identity import gate_blueprint
from ctl.manifest import catalog
from ctl.manifest.models import AppManifest
from ctl.store.control_state import ControlState

ROOT = Path(__file__).resolve().parents[1]


def manifest(**changes) -> dict:
    base = {
        "id": "demo",
        "name": "Demo",
        "tier": "optional",
        "group": "apps",
        "category": "home",
        "tagline": "t",
        "summary": "s",
        "version": "v1",
        "upstream": "o/r",
        "service": {"local_port": 9100, "extra_ports": [{"port": 9101, "purpose": "admin"}]},
        "route": {"https_port": 8490, "caddy_port": 19497, "access": "open"},
        "extra_routes": [
            {
                "name": "admin",
                "label": "Admin",
                "local_port": 9101,
                "https_port": 8491,
                "caddy_port": 19498,
                "access": "gate",
            }
        ],
        "sign_in": {"method": "none"},
    }
    base.update(changes)
    return base


class ManifestTests(unittest.TestCase):
    def test_a_valid_extra_route_loads(self):
        self.assertEqual(AppManifest.model_validate(manifest()).extra_routes[0].name, "admin")

    def test_an_extra_route_needs_its_port_declared_on_loopback(self):
        data = manifest(service={"local_port": 9100})
        with self.assertRaisesRegex(ValidationError, "service.extra_ports"):
            AppManifest.model_validate(data)

    def test_two_routes_cannot_share_a_tailnet_port(self):
        data = manifest()
        data["extra_routes"][0]["https_port"] = 8490
        with self.assertRaisesRegex(ValidationError, "own https_port"):
            AppManifest.model_validate(data)

    def test_extra_routes_need_a_main_route(self):
        with self.assertRaisesRegex(ValidationError, "main route"):
            AppManifest.model_validate(manifest(route=None))

    def test_an_open_extra_route_cannot_hand_out_a_login(self):
        data = manifest()
        data["extra_routes"][0]["access"] = "open"
        data["extra_routes"][0]["upstream_basic_auth"] = {"user_env": "U", "password_env": "P"}
        with self.assertRaisesRegex(ValidationError, "Authentik guards"):
            AppManifest.model_validate(data)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / "apps", self.root / "apps", ignore=shutil.ignore_patterns("node_modules", ".env"))
        shutil.copytree(ROOT / "platform", self.root / "platform")

    def edit(self, old: str, new: str) -> None:
        path = self.root / "apps/livekit/docker-compose.yml"
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_the_livekit_ports_are_declared(self):
        catalog.load(self.root / "apps")

    def test_an_undeclared_extra_port_is_refused(self):
        self.edit('"127.0.0.1:7880:7880"', '"127.0.0.1:7883:7880"')
        with self.assertRaisesRegex(catalog.CatalogError, "publishes port 7883"):
            catalog.load(self.root / "apps")

    def test_a_tailnet_port_without_a_required_address_is_refused(self):
        # An empty ${MU3LAB_TAILNET_IP} would publish the media port on every network.
        self.edit('"${MU3LAB_TAILNET_IP:?MU3LAB_TAILNET_IP is required}:7881:7881"', '"${MU3LAB_TAILNET_IP}:7881:7881"')
        with self.assertRaisesRegex(catalog.CatalogError, "127.0.0.1 only"):
            catalog.load(self.root / "apps")

    def test_a_tailnet_port_published_on_loopback_does_not_match_its_declaration(self):
        self.edit('"${MU3LAB_TAILNET_IP:?MU3LAB_TAILNET_IP is required}:7882:7882/udp"', '"127.0.0.1:7882:7882/udp"')
        with self.assertRaisesRegex(catalog.CatalogError, "udp on loopback"):
            catalog.load(self.root / "apps")


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.service = load_registry().get("livekit")

    def test_each_address_gets_its_own_caddy_listener(self):
        targets = self.service.route_targets
        self.assertEqual(
            [(t.name, t.proxy_port, t.upstream_port) for t in targets],
            [
                ("", 19493, 8093),
                ("signal", 19494, 7880),
                ("admin", 19495, 8094),
            ],
        )
        text = render("", [self.service])
        for target in targets:
            self.assertIn(f":{target.proxy_port} {{", text)

    def test_the_signal_route_is_not_gated_and_the_admin_route_signs_in_for_you(self):
        signal, admin = self.service.route_targets[1:]
        self.assertNotIn("forward_auth", _block(self.service, signal))
        block = _block(self.service, admin)
        self.assertIn("forward_auth", block)
        self.assertIn("{env.MU3LAB_UPSTREAM_AUTH_LIVEKIT_ADMIN}", block)
        self.assertEqual(upstream_auth_name("livekit", "admin"), "MU3LAB_UPSTREAM_AUTH_LIVEKIT_ADMIN")
        self.assertEqual(upstream_auth_name("kopia-ui"), "MU3LAB_UPSTREAM_AUTH_KOPIA_UI")

    def test_the_main_route_block_is_unchanged_by_default(self):
        self.assertEqual(_block(self.service), _block(self.service, self.service.route_targets[0]))

    def test_every_route_of_an_app_on_another_machine_shows_the_asleep_page_when_it_fails(self):
        text = render("", [self.service], frozenset({"livekit"}))
        self.assertEqual(text.count("handle_errors 502 503 504 {"), len(self.service.route_targets))
        self.assertIn("rewrite * /machine-asleep?app=livekit", text)
        # Only page loads: an app's own POST keeps its 502, as the page refuses POSTs (an app's own sign-in).
        self.assertIn("@page method GET HEAD\n\t\thandle @page {\n\t\t\trewrite * /machine-asleep", text)
        self.assertIn("header_up X-Mu3Lab-Proxy-Token {env.MU3LAB_INGRESS_TOKEN}", text)
        self.assertIn("header_up X-Mu3Lab-Return https://{http.request.hostport}{http.request.orig_uri}", text)
        self.assertNotIn("handle_errors", render("", [self.service]))
        self.assertNotIn("handle_errors", render("", [self.service], frozenset({"other"})))

    def test_the_dashboard_lists_only_linked_extra_addresses(self):
        public = self.service.public()["extra_routes"]
        self.assertEqual([item["name"] for item in public], ["signal", "admin"])
        self.assertFalse(self.service.manifest.extra_routes[0].link)

    def test_each_gated_extra_address_is_its_own_authentik_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            paths = RuntimePaths(Path(temp))
            (paths.projects / "livekit").mkdir(parents=True)
            (paths.projects / "livekit" / "docker-compose.yml").write_text("services: {}\n")
            blueprint = gate_blueprint(catalog.cached(), "box.tail1234.ts.net", paths)
        self.assertIn("slug: mu3lab-livekit-admin", blueprint)
        self.assertIn("box.tail1234.ts.net:8478", blueprint)
        self.assertNotIn("mu3lab-livekit-signal", blueprint)


class FactTests(unittest.TestCase):
    def test_route_url_and_tailnet_ip_are_template_facts(self):
        cat = catalog.cached()
        with tempfile.TemporaryDirectory() as temp:
            facts = Facts("box.tail1234.ts.net", RuntimePaths(Path(temp)), cat)
            with mock.patch("ctl.engine.service_state.tailnet_ip", return_value="100.64.1.2"):
                lookup = lookup_for(cat.get("livekit"), facts, {})
                self.assertEqual(lookup("tailnet_ip"), "100.64.1.2")
            self.assertEqual(lookup("route_url:signal"), "https://box.tail1234.ts.net:8477")
            self.assertIsNone(lookup("route_url:missing"))

    def test_tailnet_ip_accepts_only_a_tailscale_address(self):
        def run(output: str, code: int = 0):
            return lambda *_args, **_kwargs: subprocess.CompletedProcess([], code, output, "")

        self.assertEqual(tailnet_ip(run("100.100.101.115\n")), "100.100.101.115")
        self.assertEqual(tailnet_ip(run("192.168.1.4\n")), "")
        self.assertEqual(tailnet_ip(run("", 1)), "")

    def test_who_tailscale_says_is_online_and_that_it_may_not_know(self):
        def run(output: str, code: int = 0):
            return lambda *_args, **_kwargs: subprocess.CompletedProcess([], code, output, "")

        status = run('{"Self": {"ID": "n1", "Online": true}, "Peer": {"k": {"ID": "n2", "Online": false}}}')
        self.assertIs(tailnet_online(run=status), True)
        self.assertIs(tailnet_online("n2", run=status), False)
        self.assertIsNone(tailnet_online("n3", run=status))  # gone from the tailnet is not the same as off
        for broken in (run("", 1), run("nonsense"), run("[]"), run('{"Self": null, "Peer": null}')):
            self.assertIsNone(tailnet_online(run=broken))
            self.assertIsNone(tailnet_online("n2", run=broken))


class InstalledApps(unittest.TestCase):
    def test_an_app_recorded_as_installed_is_not_asked_for_again(self) -> None:
        """Asking takes seconds for each app on a machine that is off: a takeover lost six minutes to it (2026-12-24)."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        paths.state.mkdir(parents=True)
        state = ControlState(paths.state / "mu3lab.db")
        state.set_installation("immich", "running", manifest_version="1")
        asked: list[str] = []

        def look(service, _dns_name: str, _root: Path) -> dict[str, str]:
            asked.append(service.id)
            return {"state": "running" if service.id == "mealie" else "planned"}

        with (
            mock.patch.object(ControlState, "runtime", return_value=state),
            mock.patch.object(routes, "service_status", look),
            mock.patch.object(routes, "tailnet_dns_name", return_value="y"),
        ):
            found = {service.id for service in routes._generated_services(load_registry(), ROOT)}
        self.assertEqual(found, {"immich", "mealie"})  # one that only runs, without a record, still counts
        self.assertNotIn("immich", asked)


if __name__ == "__main__":
    unittest.main()
