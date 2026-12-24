"""The program that runs on the machine becoming home: the order of its steps, the swap of Mu3Lab's state and putting it back (plan 14.6)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path
from typing import Any
from unittest.mock import patch

from cryptography.fernet import Fernet

from ctl.backup import backup_service
from ctl.catalog.platform_apps import by_capability
from ctl.home import home_board
from ctl.host.runtime import RuntimePaths
from ctl.install import join as install_join
from ctl.machines import become_home, join, registry
from ctl.machines.agent import _PathsWithState
from ctl.machines.become_home import BecomeHomeError, Effects
from ctl.machines.home_address import AddressChange
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

NOW = "2026-12-03T10:00:00+00:00"
TOKEN = "t" * 64
PUBLIC_KEY = "ssh-ed25519 " + "A" * 68
DATA: dict[str, Any] = {
    "old_home": {
        "id": "big",
        "fields": {
            "node_id": "n-big",
            "tailnet_ip": "100.64.0.1",
            "dns_name": "power-pc.tail1.ts.net",
            "ssh_user": "dak",
            "lan_ip": "192.168.1.10",
            "agent_version": "v1",
        },
        "agent_token": "a" * 64,
        "ssh_host_key": "ssh-ed25519 " + "A" * 60,
        "link_token": "l" * 64,
    },
    "stayed": ["immich", "jellyfin"],
    "address": {"choice": "keep", "old_dns_name": "power-pc.tail1.ts.net", "new_dns_name": "dak-desktop.tail1.ts.net"},
}


RENAMED = AddressChange("keep", old_dns_name="x", new_dns_name="y")


class Fakes(Effects):
    """Every outside effect, recorded in the order it happens."""

    def __init__(self, *, fail: str = "") -> None:
        self.calls: list[str] = []
        self.machines: list[registry.Machine] = []
        self.alerted: tuple[str, str] | None = None
        for name in ("prepare_units", "build_dashboard", "install_vault_tool", "download_images"):
            setattr(self, name, self.note(name, fail))
        for name in (
            "render_core",
            "publish_routes",
            "start_apps",
            "start_services",
            "refresh_links",
            "verify",
            "stop_agent_later",
            "stop_here",
            "load_dumps",
            "release_link",
        ):
            setattr(self, name, self.note(name, fail))

        def connect(paths, machines, own, log):
            self.calls.append("connect")
            self.machines = machines

        def alert(machine_id, name, paths):
            self.calls.append("alert")
            self.alerted = (machine_id, name)

        self.connect, self.alert = connect, alert
        self.write_kit = lambda paths, own, other, log: self.calls.append(f"write_kit {own} {other}")

        def stand_in_address(paths, old, log):
            (paths.state / become_home.RENAMED).write_text(json.dumps(asdict(RENAMED)))
            return {"choice": "keep", "old_dns_name": "x", "new_dns_name": "y"}

        self.stand_in_address = stand_in_address
        self.undo_address = lambda change, log: self.calls.append(f"undo_address {change.new_dns_name}")

    def note(self, name: str, fail: str):
        def run(paths, log):
            self.calls.append(name)
            if name == fail:
                raise BecomeHomeError(f"{name} failed.")

        return run


class BecomeHomeCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        root = self.paths.root
        # This machine's own state: what its agent needs.
        self.paths.state.mkdir(parents=True)
        (self.paths.state / "agent.json").write_text(
            json.dumps({"home_tailnet_ip": "100.64.0.1", "machine_id": "small"})
        )
        (self.paths.state / "agent.token").write_text(TOKEN + "\n")
        (self.paths.state / "own-only.txt").write_text("mine")
        ControlState(self.paths.state / "mu3lab.db")  # real ones have this too: every table, and nothing in them
        # Home's state, as the copy leaves it.
        incoming = root / "state.incoming"
        incoming.mkdir()
        (incoming / "secrets.key").write_bytes(Fernet.generate_key())
        self.incoming = _PathsWithState(self.paths.root, incoming)
        state = ControlState(incoming / "mu3lab.db")
        state.ensure_home_machine("Dak Desktop", "big")
        state.set_machine("big", dns_name="dak-desktop.tail1.ts.net", tailnet_ip="100.64.0.1")
        state.add_machine("small", "Small", NOW, node_id="n-small", tailnet_ip="100.64.0.2", dns_name="small.t.ts.net")
        state.set_machine_state("small", "on", now=NOW)
        state.add_machine("third", "Third", NOW, node_id="n-third", tailnet_ip="100.64.0.3")
        state.place_app("outline", "third", None)
        state.place_app("kept", "small", {"machine": "big", "paths": [], "bytes": 1, "moved_at": NOW})
        self.fx = Fakes()

    def start(self, fx: Effects | None = None) -> None:
        become_home.start(self.paths, json.loads(json.dumps(DATA)), lambda _line: None, fx or self.fx)


class PrepareTests(BecomeHomeCase):
    def test_a_stand_in_gets_the_bitwarden_tool_of_the_version_it_would_serve(self) -> None:
        become_home.prepare(self.paths, lambda _line: None, self.fx)
        self.assertEqual(self.fx.calls, ["prepare_units", "build_dashboard", "install_vault_tool", "download_images"])

    def test_a_tool_that_cannot_be_installed_stops_getting_ready(self) -> None:
        with (
            patch("ctl.host.toolchain.ensure_bw", return_value=(1, "no internet")),
            self.assertRaisesRegex(BecomeHomeError, "Bitwarden tool couldn't be installed here: no internet"),
        ):
            become_home._install_vault_tool(self.paths, lambda _line: None)


class StartTests(BecomeHomeCase):
    def test_the_steps_run_in_the_plans_order_and_the_record_says_done(self) -> None:
        self.start()
        self.assertEqual(
            self.fx.calls,
            [
                "connect",
                "render_core",
                "release_link",
                "publish_routes",
                "start_apps",
                "start_services",
                "refresh_links",
                "verify",
                "alert",
                "stop_agent_later",
            ],
        )
        record = become_home.read_record(self.paths)
        self.assertEqual((record["state"], record["action"]), ("done", "start"))
        self.assertEqual(self.fx.alerted, ("small", "Small"))

    def test_a_takeover_that_stops_gives_the_names_back_while_it_still_has_homes_credential(self) -> None:
        fx = Fakes(fail="start_apps")
        seen: list[bool] = []

        def undo(change, log) -> None:
            seen.append((self.paths.state / "mu3lab.db").is_file())
            fx.calls.append(f"undo_address {change.new_dns_name}")

        fx.undo_address = undo
        data = json.loads(json.dumps(DATA)) | {"stand_in": True}
        with self.assertRaises(BecomeHomeError):
            become_home.start(self.paths, data, lambda _line: None, fx)
        become_home.abort(self.paths, lambda _line: None, fx)
        self.assertEqual(fx.calls[-2:], ["undo_address y", "stop_here"])
        self.assertEqual(seen, [True])

    def test_a_core_app_that_stayed_behind_is_neither_started_nor_waited_for(self) -> None:
        from ctl.lifecycle import app_control, health, signin_check

        kopia, vault = backup_service.service_id(), by_capability("password_store").id
        (self.paths.projects / vault).mkdir(parents=True)
        (self.paths.projects / vault / "docker-compose.yml").write_text("services: {}")
        started: list[str] = []
        checked: list[str] = []
        closed: set[str] = set()
        with (
            patch.object(app_control, "start", lambda service, *_a: (started.append(service.id), (True, ""))[1]),
            patch.object(health, "wait_healthy", lambda service, **_k: (checked.append(service.id), (True, ""))[1]),
            patch.object(signin_check, "verify_sign_in", lambda *_a, **_k: ""),
            patch.object(become_home.power, "_answers", lambda _url: True),
            patch("ctl.engine.service_state.tailnet_dns_name", lambda: "y"),
            patch(
                "ctl.install.tailscale._serve_port_check",
                lambda port: {"status": "missing" if port in closed else "ok"},
            ),
        ):
            become_home._start_apps(self.paths, lambda _line: None)
            become_home._verify(self.paths, lambda _line: None)
            closed.add("8443")
            with self.assertRaisesRegex(BecomeHomeError, "Vaultwarden's private address isn't open"):
                become_home._verify(self.paths, lambda _line: None)
        self.assertIn(vault, started)
        self.assertIn(vault, checked)
        self.assertNotIn(kopia, started + checked)

    def verify_with(self, refused: str) -> tuple[dict[str, float], list[str]]:
        """What each core app's sign-in check was given to wait, and the log, when ``refused``'s isn't ready."""
        from ctl.lifecycle import health, signin_check

        for app in (backup_service.service_id(), by_capability("password_store").id):
            (self.paths.projects / app).mkdir(parents=True, exist_ok=True)
            (self.paths.projects / app / "docker-compose.yml").write_text("services: {}")
        waits: dict[str, float] = {}
        lines: list[str] = []

        def check(app: str, _host: str, _log: object, *, patience: float) -> str:
            waits[app] = patience
            if app == refused:
                raise signin_check.SignInError("Authentik is not guarding this app's address yet (HTTP 404).")
            return ""

        with (
            patch.object(health, "wait_healthy", lambda _service, **_k: (True, "")),
            patch.object(signin_check, "verify_sign_in", check),
            patch.object(become_home.power, "_answers", lambda _url: True),
            patch("ctl.engine.service_state.tailnet_dns_name", lambda: "y"),
            patch("ctl.install.tailscale._serve_port_check", lambda _port: {"status": "ok"}),
        ):
            become_home._verify(self.paths, lines.append)
        return waits, lines

    def test_the_backups_page_that_is_not_ready_never_undoes_a_new_home(self) -> None:
        """Authentik takes minutes to guard it after a start: each takeover by the machine with Kopia was undone."""
        waits, lines = self.verify_with(backup_service.service_id())
        self.assertIn("not guarding", " ".join(lines))
        self.assertGreater(waits[by_capability("password_store").id], 60)  # sign-in itself has just started, too

    def test_a_vault_nobody_can_sign_in_to_does(self) -> None:
        with self.assertRaisesRegex(BecomeHomeError, "Signing in to Vaultwarden"):
            self.verify_with(by_capability("password_store").id)

    def test_sign_in_the_vault_and_the_dashboard_get_their_private_addresses_too(self) -> None:
        opened: list[tuple[int, int]] = []

        def serve(port: int, loopback: int, _log: Any) -> dict[str, Any]:
            opened.append((port, loopback))
            return {"ok": port != 8443 or not refuse_vault}

        refuse_vault = False
        with (
            patch("ctl.engine.routes.reconcile_core", lambda *_a: (True, "")),
            patch("ctl.host.actions.tailscale_serve", serve),
            patch.object(become_home, "_relay_here", lambda *_a: None),
        ):
            become_home._publish_routes(self.paths, lambda _line: None)
            self.assertEqual(set(opened), {(443, 19461), (8443, 19462), (8446, 19460)})
            refuse_vault = True
            with self.assertRaisesRegex(BecomeHomeError, "Vaultwarden"):
                become_home._publish_routes(self.paths, lambda _line: None)

    def test_abandoning_puts_the_link_and_the_relay_back(self) -> None:
        called: list[str] = []
        with (
            patch("ctl.machines.core_move.stop_core", lambda *_a, **_k: called.append("stop_core")),
            patch.object(become_home.subprocess, "run", lambda argv, **_k: called.append(argv[1])),
            patch("ctl.machines.link.resume", lambda _log: called.append("link")),
            patch("ctl.sharing.tailnet_relay.restore", lambda own, *_a: called.append(f"relay {own}")),
        ):
            become_home._stop_here(self.paths, lambda _line: None)
        self.assertEqual(called, ["stop_core", "serve", "link", "relay small"])

    def test_a_move_home_that_stops_leaves_the_names_to_the_old_home(self) -> None:
        fx = Fakes(fail="start_apps")
        with self.assertRaises(BecomeHomeError):
            self.start(fx)
        self.assertEqual(fx.calls[-1], "start_apps")

    def test_the_other_machines_are_connected_but_not_this_one_nor_home(self) -> None:
        self.start()
        self.assertEqual({machine.id for machine in self.fx.machines if not machine.is_home}, {"big", "third"})

    def test_home_s_state_takes_the_place_of_state_and_the_agents_files_come_along(self) -> None:
        self.start()
        root = self.paths.root
        self.assertFalse((root / "state.incoming").exists())
        self.assertEqual((root / "state.joined-previous" / "own-only.txt").read_text(), "mine")
        self.assertFalse((self.paths.state / "own-only.txt").exists())
        self.assertEqual((self.paths.state / "agent.token").read_text().strip(), TOKEN)
        self.assertEqual(json.loads((self.paths.state / "agent.json").read_text())["machine_id"], "small")
        self.assertEqual(self.paths.state.stat().st_mode & 0o777, 0o700)

    def test_this_machine_is_home_the_old_home_an_ordinary_machine_that_is_on(self) -> None:
        self.start()
        home, big = registry.home(self.paths), registry.get("big", self.paths)
        self.assertEqual(home.id, "small")
        self.assertEqual((big.role, big.state, big.tailnet_ip, big.ssh_user), ("helper", "on", "100.64.0.1", "dak"))
        self.assertEqual(big.dns_name, "power-pc.tail1.ts.net")  # the name it was given
        self.assertEqual(home.dns_name, "dak-desktop.tail1.ts.net")  # the address everyone knows

    def test_apps_that_stayed_are_placed_on_the_old_home_and_other_placements_are_kept(self) -> None:
        self.start()
        placed = ControlState(self.paths.state / "mu3lab.db").placements()
        self.assertEqual(placed["immich"], "big")
        self.assertEqual(placed["jellyfin"], "big")
        self.assertEqual(placed["outline"], "third")
        self.assertEqual(placed["kept"], "small")  # an app already here: now simply the home machine's
        state = ControlState(self.paths.state / "mu3lab.db")
        self.assertEqual(state.placed_on("kept")["role"], "home")
        self.assertEqual(state.old_copies()["kept"]["machine"], "big")

    def test_the_old_home_is_noted_as_keeping_its_old_state_for_the_old_copies_card(self) -> None:
        self.start()
        self.assertTrue(registry.previous_home_record("big", self.paths))
        self.assertEqual(registry.previous_home_record("third", self.paths), {})

    def test_secrets_for_the_old_home_are_stored_and_this_machines_own_are_dropped(self) -> None:
        for name in ("agent_token", "ssh_host_key", "link_token"):
            SecretStore(self.incoming).put("machine:small", name, "was-here")
        self.start()
        vault = SecretStore(self.paths)
        self.assertEqual(vault.get("machine:big", "agent_token"), "a" * 64)
        self.assertEqual(vault.get("machine:big", "link_token"), "l" * 64)
        self.assertTrue(str(vault.get("machine:big", "ssh_host_key")).startswith("ssh-ed25519"))
        self.assertIsNone(vault.get("machine:small", "agent_token"))
        self.assertIsNone(vault.get("machine:small", "ssh_host_key"))
        self.assertEqual(vault.get("machine:small", "link_token"), "was-here")  # its link keeps its own key

    def test_boards_are_swapped_between_the_two_machines_for_everyone(self) -> None:
        records.put(
            "home_board", "uid1", {"machines": {"big": {"tabs": ["B"]}, "small": {"tabs": ["S"]}}}, self.incoming
        )
        records.put(
            "home_board",
            "household",
            {"machines": {"big": {"widgets": ["hb"]}, "third": {"widgets": []}}},
            self.incoming,
        )
        records.put("home_board", "old", {"tabs": ["legacy"]}, self.incoming)
        self.start()
        self.assertEqual(
            records.get("home_board", "uid1", self.paths)["machines"],
            {"big": {"tabs": ["S"]}, "small": {"tabs": ["B"]}},
        )
        shared = records.get("home_board", "household", self.paths)["machines"]
        self.assertEqual(shared, {"small": {"widgets": ["hb"]}, "third": {"widgets": []}})
        self.assertEqual(records.get("home_board", "old", self.paths), {"machines": {"small": {"tabs": ["legacy"]}}})

    def test_a_failing_step_stops_the_rest_and_the_record_says_why(self) -> None:
        fx = Fakes(fail="publish_routes")
        with self.assertRaises(BecomeHomeError):
            self.start(fx)
        self.assertEqual(fx.calls, ["connect", "render_core", "release_link", "publish_routes"])
        record = become_home.read_record(self.paths)
        self.assertEqual(
            (record["state"], record["step"], record["error"]), ("failed", "publish_routes", "publish_routes failed.")
        )

    def test_an_unexpected_error_is_a_plain_sentence_in_the_record(self) -> None:
        fx = Fakes()

        def boom(paths, log):
            raise RuntimeError("secret detail")

        fx.render_core = boom
        with self.assertRaises(RuntimeError):
            self.start(fx)
        self.assertNotIn("secret", become_home.read_record(self.paths)["error"])

    def test_it_refuses_when_home_s_state_has_not_arrived_or_an_earlier_try_left_one(self) -> None:
        (self.paths.root / "state.incoming" / "mu3lab.db").rename(self.paths.root / "elsewhere.db")
        (self.paths.root / "state.incoming").rename(self.paths.root / "gone")
        with self.assertRaises(BecomeHomeError):
            self.start()
        (self.paths.root / "gone").rename(self.paths.root / "state.incoming")
        ControlState(self.paths.state / "mu3lab.db").ensure_home_machine("Dak Desktop", "big")
        half_way = self.paths.root / "state.joined-previous"
        half_way.mkdir()
        with self.assertRaises(BecomeHomeError):
            self.start()
        self.assertTrue(half_way.is_dir())  # it would be this machine's only settings
        self.assertTrue((self.paths.state / "own-only.txt").exists())  # nothing was moved

    def test_a_machine_can_become_home_again(self) -> None:
        """Its own settings from before the first time are left over (found live, 2026-12-17)."""
        left = self.paths.root / "state.joined-previous"
        left.mkdir()
        (left / "agent.token").write_text("old")
        with self.assertRaises(BecomeHomeError):
            self.start(Fakes(fail="start_apps"))
        become_home.abort(self.paths, lambda _line: None, Fakes())
        self.assertEqual((self.paths.state / "own-only.txt").read_text(), "mine")
        self.assertEqual((self.paths.state / "agent.token").read_text().strip(), TOKEN)

    def test_undoing_a_takeover_that_never_swapped_leaves_this_machines_settings_alone(self) -> None:
        left = self.paths.root / "state.joined-previous"
        left.mkdir()
        (left / "own-only.txt").write_text("old")
        become_home.abort(self.paths, lambda _line: None, Fakes())
        self.assertEqual((self.paths.state / "own-only.txt").read_text(), "mine")

    def test_the_old_homes_unfinished_jobs_are_not_run_again_here(self) -> None:
        from ctl.tasks.jobs import JobStore

        jobs = JobStore(self.paths.root / "state.incoming" / "mu3lab.db")
        made = jobs.create(
            kind="lifecycle",
            service_id="system:machines",
            action="stand-in-copy",
            actor="machine-upkeep",
            params={"machine": "small"},
        )
        jobs.claim("the-old-home")
        self.start()
        here = JobStore(self.paths.state / "mu3lab.db")
        self.assertEqual(here.active_jobs(), [])
        self.assertEqual(here.get(made["id"])["state"], "cancelled")

    def test_what_home_sent_is_checked(self) -> None:
        for broken in (
            None,
            {},
            {"old_home": {"id": "../x", "fields": {}, "agent_token": "", "ssh_host_key": ""}, "stayed": []},
            {**DATA, "old_home": {**DATA["old_home"], "fields": {"bogus": 1, "tailnet_ip": "100.64.0.1"}}},
            {**DATA, "old_home": {**DATA["old_home"], "fields": {"tailnet_ip": "not an address"}}},
            {**DATA, "stayed": "immich"},
        ):
            with self.assertRaises(BecomeHomeError, msg=broken):
                become_home.check_input(broken)
        self.assertIs(become_home.check_input(DATA), DATA)


class AbortTests(BecomeHomeCase):
    def test_abort_after_a_failure_gives_this_machine_its_own_state_back(self) -> None:
        with self.assertRaises(BecomeHomeError):
            self.start(Fakes(fail="start_apps"))
        fx = Fakes()
        become_home.abort(self.paths, lambda _line: None, fx)
        root = self.paths.root
        self.assertEqual(fx.calls, ["stop_here"])
        self.assertEqual((self.paths.state / "own-only.txt").read_text(), "mine")
        self.assertEqual((self.paths.state / "agent.token").read_text().strip(), TOKEN)
        self.assertFalse((root / "state.joined-previous").exists())
        (failed,) = root.glob("state.failed-home-*")
        self.assertTrue((failed / "mu3lab.db").is_file())
        self.assertEqual(failed.stat().st_mode & 0o777, 0o700)
        self.assertEqual(become_home.read_record(self.paths)["state"], "done")
        self.assertEqual(become_home.read_record(self.paths)["action"], "abort")

    def test_what_stopped_a_takeover_is_still_told_after_it_was_undone(self) -> None:
        data = json.loads(json.dumps(DATA)) | {"stand_in": True}
        with self.assertRaises(BecomeHomeError):
            become_home.start(self.paths, data, lambda _line: None, Fakes(fail="start_apps"))
        self.assertTrue(str(become_home.read_record(self.paths)["address"]).startswith("https://y:"))
        become_home.abort(self.paths, lambda _line: None, Fakes())
        record = become_home.read_record(self.paths)
        self.assertEqual((record["action"], record["state"], record["cause"]), ("abort", "done", "start_apps failed."))

    def test_abort_before_the_swap_moves_nothing_and_can_run_twice(self) -> None:
        for _ in range(2):
            become_home.abort(self.paths, lambda _line: None, Fakes())
        self.assertEqual((self.paths.state / "own-only.txt").read_text(), "mine")
        self.assertTrue((self.paths.root / "state.incoming").is_dir())
        self.assertFalse(list(self.paths.root.glob("state.failed-home-*")))


class LaunchTests(unittest.TestCase):
    def test_the_agent_starts_each_program_as_its_own_user_unit(self) -> None:
        paths = RuntimePaths(Path("/srv/x"))
        argv = become_home.launch_argv("start", paths, Path("/srv/x/projects/.in.json"))
        self.assertEqual(argv[:4], ["systemd-run", "--user", "--collect", "--unit=mu3lab-become-home"])
        self.assertIn("--setenv=MU3LAB_RUNTIME_ROOT=/srv/x", argv)
        self.assertEqual(argv[-5:], ["-m", "ctl.machines.become_home", "start", "--input", "/srv/x/projects/.in.json"])
        self.assertEqual(become_home.launch_argv("abort", paths)[-3:], ["-m", "ctl.machines.become_home", "abort"])
        with self.assertRaises(ValueError):
            become_home.launch_argv("rm", paths)


class BoardSwapTests(unittest.TestCase):
    def test_the_two_machines_exchange_boards_and_others_are_left_alone(self) -> None:
        saved = {"machines": {"a": {"x": 1}, "b": {"x": 2}, "c": {"x": 3}}}
        self.assertEqual(
            home_board.swap_machine_boards(saved, "a", "b")["machines"], {"a": {"x": 2}, "b": {"x": 1}, "c": {"x": 3}}
        )

    def test_a_machine_with_no_board_gives_the_other_none(self) -> None:
        self.assertEqual(
            home_board.swap_machine_boards({"machines": {"a": {"x": 1}}}, "a", "b"), {"machines": {"b": {"x": 1}}}
        )

    def test_an_old_record_and_one_saved_under_home_were_the_first_machines(self) -> None:
        self.assertEqual(home_board.swap_machine_boards({"tabs": [1]}, "a", "b"), {"machines": {"b": {"tabs": [1]}}})
        self.assertEqual(
            home_board.swap_machine_boards({"machines": {"home": {"x": 1}}}, "a", "b"), {"machines": {"b": {"x": 1}}}
        )

    def test_an_empty_record_stays_empty(self) -> None:
        self.assertEqual(home_board.swap_machine_boards({}, "a", "b"), {})


class SwapHomeStateTests(BecomeHomeCase):
    def test_only_another_machine_can_take_over_from_the_home_machine(self) -> None:
        state = ControlState(self.paths.root / "state.incoming" / "mu3lab.db")
        for old, new in (("small", "big"), ("big", "big"), ("big", "nobody"), ("third", "small")):
            with self.assertRaises(ValueError, msg=(old, new)):
                state.swap_home_machine(old, new, {}, now=NOW)
        with self.assertRaises(ValueError):
            state.swap_home_machine("big", "small", {"role": "home"}, now=NOW)  # not a column it may set
        self.assertEqual(state.home_machine()["id"], "big")  # nothing changed


class HomeFollowsThePowerTests(BecomeHomeCase):
    """Plan 16.6: the generation, the usual home, who stands in, and where backups wait."""

    def start_with(self, **extra: object) -> ControlState:
        data = json.loads(json.dumps(DATA)) | extra
        become_home.start(self.paths, data, lambda _line: None, self.fx)
        return ControlState(self.paths.state / "mu3lab.db")

    def test_the_move_records_its_generation_in_the_database_and_the_file(self) -> None:
        from ctl.machines import home_guard

        state = self.start_with(generation=5)
        self.assertEqual((state.home_epoch()["generation"], state.home_epoch()["machine_id"]), (5, "small"))
        self.assertEqual(home_guard.read(self.paths.state), 5)

    def test_for_good_this_machine_becomes_the_usual_home(self) -> None:
        state = self.start_with(generation=2, usual=True)
        self.assertTrue(registry.get("small", self.paths).preferred_home)
        self.assertFalse(registry.get("big", self.paths).preferred_home)
        self.assertTrue(state.home_epoch())

    def test_for_a_while_the_usual_home_stays_and_the_old_home_stands_in(self) -> None:
        self.start_with(generation=2, old_stands_in=True)
        big, small = registry.get("big", self.paths), registry.get("small", self.paths)
        self.assertTrue(big.preferred_home)
        self.assertTrue(big.can_stand_in)
        self.assertIsNone(big.standby_copy_at)  # its dumps are older than its core: a copy is due at once
        self.assertFalse(small.can_stand_in)
        self.assertNotIn("previous-home:big", str(records.get("machines", "previous-home:big", self.paths)))

    def home_lines_after_a_move(self, *, old_stands_in: bool) -> list[str]:
        """Home's lines in ``authorized_keys`` here after a move, with the real key functions."""
        ssh = self.paths.root / "home" / ".ssh"
        ssh.mkdir(parents=True)
        person = "ssh-ed25519 AAA person@laptop\n"
        (ssh / "authorized_keys").write_text(install_join.authorized_keys_text(person, PUBLIC_KEY, "100.64.0.1"))
        SecretStore(self.incoming).put(
            join.HOME_KEY_SCOPE, join.HOME_KEY_NAME, {"private": "private", "public": PUBLIC_KEY}
        )
        self.fx.write_kit, self.fx.stop_agent_later = become_home._write_kit, become_home._stop_agent_later
        with (
            patch("pathlib.Path.home", return_value=ssh.parent),
            patch("ctl.machines.standby.host_key", return_value="ssh-ed25519 " + "B" * 60),
            patch.object(become_home.subprocess, "run") as run,
        ):
            self.start_with(generation=2, old_stands_in=old_stands_in)
        run.assert_called_once()  # the agent still stops
        first, *home = (ssh / "authorized_keys").read_text().splitlines(keepends=True)
        self.assertEqual(first, person)
        return home

    def test_the_old_home_that_stands_in_now_is_let_in_for_when_it_takes_over(self) -> None:
        home = self.home_lines_after_a_move(old_stands_in=True)
        self.assertEqual(len(home), 1)
        self.assertIn('from="100.64.0.1"', home[0])

    def test_an_old_home_that_does_not_stand_in_is_not_let_in_any_more(self) -> None:
        self.assertEqual(self.home_lines_after_a_move(old_stands_in=False), [])

    def test_backups_wait_on_the_old_home_when_kopia_did_not_come_along(self) -> None:
        self.start_with(generation=2)
        self.assertEqual(records.get("machines", "backups-on", self.paths), {"machine": "big"})

    def test_a_request_with_a_strange_generation_is_refused(self) -> None:
        with self.assertRaises(become_home.BecomeHomeError):
            become_home.check_input(json.loads(json.dumps(DATA)) | {"generation": "7"})
        with self.assertRaises(become_home.BecomeHomeError):
            become_home.check_input(json.loads(json.dumps(DATA)) | {"usual": "yes"})


class StandingInTests(BecomeHomeCase):
    """Plan 16.7: starting from the copy while the home is silent."""

    def stand_in(self, **fx_changes: object) -> ControlState:
        for name, value in fx_changes.items():
            setattr(self.fx, name, value)
        data = json.loads(json.dumps(DATA)) | {"generation": 4, "stand_in": True}
        become_home.start(self.paths, data, lambda _line: None, self.fx)
        return ControlState(self.paths.state / "mu3lab.db")

    def test_the_databases_come_from_the_copy_and_the_silent_home_is_offline(self) -> None:
        state = self.stand_in()
        self.assertIn("load_dumps", self.fx.calls)
        self.assertLess(self.fx.calls.index("render_core"), self.fx.calls.index("load_dumps"))
        self.assertLess(self.fx.calls.index("load_dumps"), self.fx.calls.index("start_apps"))
        self.assertEqual(registry.get("big", self.paths).state, "offline")
        self.assertEqual((state.home_epoch()["generation"], state.home_epoch()["reason"]), (4, "stand_in"))

    def test_the_address_is_settled_here_and_written_down(self) -> None:
        self.stand_in()
        self.assertEqual(registry.home(self.paths).dns_name, "y")
        self.assertEqual(registry.get("big", self.paths).dns_name, "x")

    def test_a_silent_home_that_cannot_be_linked_does_not_stop_it(self) -> None:
        def refuse(paths, log):
            raise BecomeHomeError("big didn't answer")

        self.stand_in(refresh_links=refuse)
        self.assertEqual(become_home.read_record(self.paths)["state"], "done")

    def test_it_keeps_its_stand_in_mark_and_alerts_differently(self) -> None:
        ControlState(self.paths.root / "state.incoming" / "mu3lab.db").set_machine("small", can_stand_in=1)
        with patch("ctl.alerts.checks.standing_in") as standing_in:
            self.stand_in()
        self.assertTrue(registry.get("small", self.paths).can_stand_in)
        standing_in.assert_called_once()
        self.assertNotIn("alert", self.fx.calls)

    def test_nothing_is_left_of_the_kept_copy_that_a_later_takeover_could_read(self) -> None:
        """SQLite would apply a journal left beside the next copy's database to it."""
        for ending in ("-wal", "-shm"):
            (self.paths.root / "state.incoming" / f"{become_home.COPY_DATABASE}{ending}").write_bytes(b"old")
        self.stand_in()
        self.assertEqual([path.name for path in self.paths.state.glob(f"{become_home.COPY_DATABASE}*")], [])

    def copy_waits_as_it_came(self) -> None:
        """This machine is as it was, and the copy can be stood in from again."""
        self.assertEqual((self.paths.state / "own-only.txt").read_text(), "mine")
        copy = self.paths.root / "state.incoming"
        self.assertEqual(ControlState(copy / "mu3lab.db").home_machine()["id"], "big")
        self.assertFalse({"agent.token", become_home.COPY_DATABASE, become_home.RENAMED} & set(os.listdir(copy)))
        self.assertFalse(list(self.paths.root.glob("state.failed-home-*")))

    def test_an_undone_takeover_keeps_the_copy_so_it_can_be_tried_again(self) -> None:
        with self.assertRaises(BecomeHomeError):
            self.stand_in(start_apps=Fakes(fail="start_apps").start_apps)
        become_home.abort(self.paths, lambda _line: None, Fakes())
        self.copy_waits_as_it_came()
        self.fx = Fakes()
        self.stand_in()
        self.assertEqual(registry.home(self.paths).id, "small")
        left = {become_home.COPY_DATABASE, become_home.RENAMED} & set(os.listdir(self.paths.state))
        self.assertFalse(left)

    def test_a_takeover_cut_off_by_a_power_cut_is_undone_with_its_names(self) -> None:
        def power_cut(paths, log):
            raise KeyboardInterrupt  # nothing catches it, as nothing runs after a power cut

        with self.assertRaises(KeyboardInterrupt):
            self.stand_in(start_apps=power_cut)
        with patch.object(become_home, "_active", lambda _unit: True):
            self.assertFalse(become_home.interrupted(self.paths))  # still at it
        with patch.object(become_home, "_active", lambda _unit: False):
            self.assertTrue(become_home.interrupted(self.paths))
        undone: list[AddressChange] = []
        fx = Fakes()
        fx.undo_address = lambda change, log: undone.append(change)
        become_home.abort(self.paths, lambda _line: None, fx)
        self.assertEqual(undone, [RENAMED])
        self.copy_waits_as_it_came()
        self.assertFalse(become_home.interrupted(self.paths))
        self.assertFalse((self.paths.state / become_home.RENAMED).exists())

    def test_names_that_cannot_be_given_back_yet_are_tried_again_later(self) -> None:
        from ctl.machines.home_address import AddressError

        with self.assertRaises(BecomeHomeError):
            self.stand_in(start_apps=Fakes(fail="start_apps").start_apps)
        fx = Fakes()

        def offline(change, log):
            raise AddressError("Tailscale could not be reached")

        fx.undo_address = offline
        become_home.abort(self.paths, lambda _line: None, fx)
        self.copy_waits_as_it_came()
        pending = self.paths.state / become_home.RENAMED
        self.assertTrue(pending.is_file())
        given: list[tuple[AddressChange, Path]] = []
        with patch.object(
            become_home, "_undo_address", lambda change, log, credential: given.append((change, credential.state))
        ):
            become_home.names_back(self.paths, lambda _line: None)
        self.assertEqual(given, [(RENAMED, self.paths.root / "state.incoming")])  # with the copy's credential
        self.assertFalse(pending.exists())

    def test_a_power_cut_between_the_two_renames_is_mended(self) -> None:
        root = self.paths.root
        real = os.rename

        def cut(source, target):
            if Path(source).name == "state.incoming":
                raise KeyboardInterrupt
            real(source, target)

        with patch.object(become_home.os, "rename", cut), self.assertRaises(KeyboardInterrupt):
            self.stand_in()
        self.assertFalse(self.paths.state.exists())
        become_home.mend_folders(self.paths)
        self.copy_waits_as_it_came()
        self.assertFalse((root / become_home.PREVIOUS).exists())
        become_home.mend_folders(self.paths)  # nothing to mend
        self.assertEqual((self.paths.state / "own-only.txt").read_text(), "mine")

    def test_a_power_cut_while_the_copy_is_put_back_is_mended(self) -> None:
        from ctl.machines.home_address import AddressError

        def offline(change, log):
            raise AddressError("Tailscale could not be reached")

        def cut(*_args):
            raise KeyboardInterrupt

        with self.assertRaises(BecomeHomeError):
            self.stand_in(start_apps=Fakes(fail="start_apps").start_apps)
        fx = Fakes()
        fx.undo_address = offline
        with (
            patch.object(become_home.os, "replace", cut),
            patch.object(become_home, "write_record", lambda *_a, **_k: None),
            self.assertRaises(KeyboardInterrupt),
        ):
            become_home.abort(self.paths, lambda _line: None, fx)  # the folders are back, the rest isn't
        with patch.object(become_home, "_active", lambda _unit: False):
            become_home.mend_folders(self.paths)
        self.copy_waits_as_it_came()
        self.assertTrue((self.paths.state / become_home.RENAMED).is_file())  # still to give back

    def test_with_nobody_asking_it_serves_at_homes_address_or_not_at_all(self) -> None:
        own = {"choice": "target", "old_dns_name": "x", "new_dns_name": "y"}
        self.fx.stand_in_address = lambda paths, old, log: own
        data = json.loads(json.dumps(DATA)) | {"generation": 4, "stand_in": True}
        with self.assertRaisesRegex(BecomeHomeError, "address couldn't be moved"):
            become_home.start(self.paths, data | {"automatic": True}, lambda _line: None, self.fx)
        self.assertEqual(self.fx.calls, [])  # nothing was started
        become_home.abort(self.paths, lambda _line: None, Fakes())
        become_home.start(self.paths, data, lambda _line: None, self.fx)  # an administrator may
        self.assertEqual(registry.home(self.paths).id, "small")

    def test_a_plain_move_neither_loads_dumps_nor_settles_the_address_itself(self) -> None:
        self.start()
        self.assertNotIn("load_dumps", self.fx.calls)
