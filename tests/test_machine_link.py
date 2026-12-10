"""The link control port on home: what its Caddyfile says, when it is open, and that it matches the ingress image."""

from __future__ import annotations

import re
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.machines import link, registry
from ctl.store.control_state import ControlState

ROOT = Path(__file__).resolve().parents[1]
IMAGE = re.compile(r"image:\s*(caddy:\S+)")


JOIN_TOKEN = link.join_token  # the real one; the tests below patch it


class CaddyfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = link.render("100.64.0.1")

    def test_it_listens_on_the_home_tailnet_address_only_and_nowhere_else(self) -> None:
        self.assertIn("http://100.64.0.1:7732 {", self.text)
        self.assertIn("bind 100.64.0.1", self.text)
        self.assertEqual(self.text.count("bind "), 1)
        self.assertNotIn("0.0.0.0", self.text)

    def test_the_scheme_people_used_survives_each_hop(self) -> None:
        # Without it every hop says http, and apps such as HomeBox send Authentik an http return address.
        self.assertIn("trusted_proxies static private_ranges 100.64.0.0/10", self.text)
        self.assertIn("trusted_proxies", link.render_aliases([]))

    def test_only_the_join_post_the_backup_hooks_and_the_generation_reach_the_api_and_everything_else_is_404(
        self,
    ) -> None:
        self.assertEqual(self.text.count("reverse_proxy"), 3)
        self.assertIn("reverse_proxy 127.0.0.1:8787", self.text)
        self.assertEqual(self.text.count("method POST"), 2)
        self.assertEqual(self.text.count("method GET"), 1)
        self.assertIn("path /api/v1/machines/join", self.text)
        self.assertIn("path /api/v1/backup-hooks/*", self.text)
        self.assertIn("path /api/v1/machines/generation", self.text)
        self.assertEqual(self.text.count("path "), 3)
        # The join key is added to the join request only: the hooks carry their own bearer token.
        hooks = self.text[self.text.index("@hooks") : self.text.rindex("handle {")]
        self.assertNotIn("MU3LAB_JOIN_TOKEN", hooks)
        fallback = self.text[self.text.rindex("handle {") :]
        self.assertIn("respond 404", fallback)
        self.assertNotIn("reverse_proxy", fallback)

    def test_it_adds_the_trusted_proxy_key_from_the_environment_and_holds_no_secret(self) -> None:
        self.assertIn("header_up X-Mu3Lab-Join-Token {env.MU3LAB_JOIN_TOKEN}", self.text)
        # A caller can't smuggle in its own key or an identity: both are dropped before the hop.
        self.assertLess(self.text.index("request_header -X-Mu3Lab-Proxy-Token"), self.text.index("reverse_proxy"))
        self.assertLess(self.text.index("request_header -X-Authentik-*"), self.text.index("reverse_proxy"))
        self.assertIn("header_up X-Forwarded-For {http.request.remote.host}", self.text)
        self.assertNotRegex(self.text, r"[0-9a-f]{32}")

    def test_the_api_trusts_the_same_header_name(self) -> None:
        from ctl.api import security

        source = Path(security.__file__).read_text(encoding="utf-8")
        self.assertIn('"x-mu3lab-proxy-token"', source)
        self.assertIn("X-Mu3Lab-Proxy-Token", self.text)


class ComposeTests(unittest.TestCase):
    def test_the_link_uses_the_ingress_caddy_image_and_digest(self) -> None:
        ingress = IMAGE.search((ROOT / "apps" / "ingress" / "docker-compose.yml").read_text(encoding="utf-8"))
        machine_link = IMAGE.search(
            (ROOT / "platform" / "machine-link" / "docker-compose.yml").read_text(encoding="utf-8")
        )
        self.assertIsNotNone(ingress)
        self.assertIsNotNone(machine_link)
        self.assertEqual(machine_link.group(1), ingress.group(1))
        self.assertIn("@sha256:", machine_link.group(1))

    def test_it_is_the_mu3lab_link_project_with_host_networking_and_no_token_in_the_file(self) -> None:
        text = (ROOT / "platform" / "machine-link" / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^name: mu3lab-link$")
        self.assertIn("network_mode: host", text)
        self.assertEqual(re.findall(r"(?m)^  (\w+):\n    image:", text), ["link", "aliases"])
        self.assertIn("MU3LAB_JOIN_TOKEN: ${MU3LAB_JOIN_TOKEN:?", text)  # from the environment, not written here


class RefreshTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.set_machine("home", tailnet_ip="100.64.0.1")
        self.calls: list[tuple[str, dict]] = []
        for item in (
            patch("ctl.machines.link.actions.compose_up", self.up),
            patch("ctl.machines.link.actions.compose_down", self.down),
            patch("ctl.machines.link.join_token", lambda paths=None: "t" * 64),
        ):
            item.start()
            self.addCleanup(item.stop)

    def up(self, projdir, log, **options):
        self.calls.append(("up", options))
        return 0, ""

    def down(self, projdir, log, **options):
        self.calls.append(("down", options))
        return 0, ""

    def code(self, minutes: int = 30) -> str:
        now = datetime.now(UTC).replace(microsecond=0)
        self.state.create_join(
            f"j{len(self.state.machines())}{minutes}",
            f"h{minutes}",
            "owner",
            now=now.isoformat(),
            expires_at=(now + timedelta(minutes=minutes)).isoformat(),
        )
        return f"h{minutes}"

    def test_an_open_code_opens_the_port_with_the_token_in_the_environment_only(self) -> None:
        self.code()
        self.assertEqual(link.refresh(paths=self.paths), "opened")
        (action, options) = self.calls[-1]
        self.assertEqual(action, "up")
        self.assertEqual(options["env"]["MU3LAB_JOIN_TOKEN"], "t" * 64)
        written = link.caddyfile_path(self.paths)
        self.assertEqual(written.read_text(), link.render("100.64.0.1"))
        self.assertNotIn("t" * 64, written.read_text())
        self.assertEqual(written.stat().st_mode & 0o022, 0)  # nobody else can change it

    def test_asking_again_changes_nothing(self) -> None:
        self.code()
        link.refresh(paths=self.paths)
        self.calls.clear()
        self.assertEqual(link.refresh(paths=self.paths), "unchanged")
        self.assertEqual(self.calls, [])

    def test_a_new_tailnet_address_rewrites_the_file_and_recreates_the_container(self) -> None:
        self.code()
        link.refresh(paths=self.paths)
        self.state.set_machine("home", tailnet_ip="100.64.0.9")
        self.assertEqual(link.refresh(paths=self.paths), "opened")
        self.assertTrue(self.calls[-1][1]["recreate"])
        self.assertIn("100.64.0.9:7732", link.caddyfile_path(self.paths).read_text())

    def test_it_closes_when_the_last_code_is_cancelled_or_has_expired(self) -> None:
        self.code()
        link.refresh(paths=self.paths)
        self.state.cancel_join("j130", registry.now())
        self.assertEqual(link.refresh(paths=self.paths), "closed")
        self.assertEqual(self.calls[-1][0], "down")
        self.assertFalse(link.is_open(self.paths))
        self.assertEqual(link.refresh(paths=self.paths), "unchanged")  # already shut: nothing to do

    def test_a_code_used_a_moment_ago_keeps_it_open_so_the_answer_gets_through(self) -> None:
        code_hash = self.code()
        link.refresh(paths=self.paths)
        self.state.use_join(code_hash, registry.now())
        self.assertEqual(link.refresh(paths=self.paths), "unchanged")
        later = datetime.now(UTC) + timedelta(minutes=5)
        self.assertFalse(link.wanted(self.paths, now=later))

    def test_it_stays_open_while_a_finished_computer_exists_but_not_for_one_still_joining(self) -> None:
        self.state.add_machine("box", "Box", registry.now(), node_id="n1")
        self.assertFalse(link.wanted(self.paths))  # still joining
        self.state.set_machine_state("box", "on", now=registry.now())
        self.assertTrue(link.wanted(self.paths))

    def test_the_join_key_is_its_own_made_once_and_checked_exactly(self) -> None:
        self.assertFalse(link.from_join_port("anything", self.paths))  # none made yet
        made = JOIN_TOKEN(self.paths)
        self.assertEqual(JOIN_TOKEN(self.paths), made)
        self.assertEqual(len(made), 64)
        self.assertTrue(link.from_join_port(made, self.paths))
        self.assertFalse(link.from_join_port("", self.paths))
        self.assertFalse(link.from_join_port(made[:-1] + "x", self.paths))

    def test_a_docker_that_fails_is_reported(self) -> None:
        self.code()
        with (
            patch("ctl.machines.link.actions.compose_up", lambda *a, **k: (1, "no docker")),
            self.assertRaises(link.LinkError),
        ):
            link.refresh(paths=self.paths)


class LifecycleTests(unittest.TestCase):
    def test_creating_a_code_starts_the_port_and_cancelling_the_last_one_stops_it(self) -> None:
        from ctl.machines import join

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = RuntimePaths(Path(folder.name) / "mu3lab")
        paths.state.mkdir(parents=True)
        state = ControlState(paths.state / "mu3lab.db")
        state.ensure_home_machine("Home", "home")
        state.set_machine("home", tailnet_ip="100.64.0.1", dns_name="home.ts.net")
        with (
            patch("ctl.machines.join.release", lambda root=None: "v1"),
            patch("ctl.machines.link.refresh", return_value="opened") as refresh,
        ):
            made = join.create("owner", paths)
            self.assertEqual(refresh.call_count, 1)
            join.cancel(made["id"], paths)
            self.assertEqual(refresh.call_count, 2)

    def test_upkeep_asks_the_link_to_catch_up_so_an_expired_code_closes_it(self) -> None:
        from ctl.machines import upkeep

        with patch("ctl.machines.upkeep.link.refresh", return_value="closed") as refresh:
            self.assertEqual(upkeep.keep_link_right(RuntimePaths()), "closed")
        refresh.assert_called_once()
        with patch("ctl.machines.upkeep.link.refresh", side_effect=link.LinkError("no")):
            self.assertEqual(upkeep.keep_link_right(RuntimePaths()), "unchanged")


if __name__ == "__main__":
    unittest.main()
