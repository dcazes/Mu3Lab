"""Adding a computer: join codes, what home checks, and the set-up job's commands (plan 8.4, 8.9).

No Docker, SSH or ssh-keygen is run: commands are captured where they would be executed.
"""

from __future__ import annotations

import hashlib
import re
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.machines import join, registry
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import JobStore

TAG = "v0.2.0"
HOST_KEY = "ssh-ed25519 " + "A" * 68
TOKEN = "a" * 64


def report(**changes) -> dict:
    """What a new computer sends, as the installer builds it."""
    facts = {
        "cpu_model": "Ryzen 9",
        "cores": 16,
        "memory_bytes": 64 * 1024**3,
        "wol": "enabled",
        "lan": {"ip": "192.168.1.20", "mac": "aa:bb:cc:dd:ee:ff", "iface": "enp5s0", "cidr": "192.168.1.0/24"},
        "tailnet_ip": "100.64.0.7",
        "dns_name": "power-pc.tail1234.ts.net",
        "ssh_user": "dak",
        "ssh_host_key": f"{HOST_KEY} root@power-pc",
    }
    payload = {
        "protocol": 1,
        "version": TAG,
        "node_id": "n123",
        "hostname": "power-pc",
        "agent_token": TOKEN,
        "facts": facts,
    }
    return payload | changes


def fake_keygen(private: Path) -> None:
    private.write_text("PRIVATE KEY\n")
    private.with_suffix(".pub").write_text("ssh-ed25519 AAAAHOMEKEY mu3lab-home\n")


def from_address(address: str) -> dict:
    """A report of a computer whose private network address is ``address``."""
    payload = report()
    payload["facts"] = {**payload["facts"], "tailnet_ip": address}
    return payload


class HomeCase(unittest.TestCase):
    """A temporary runtime root with a home machine, and nothing that touches the real computer."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = RuntimePaths(self.root / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home Server", "home-server")
        self.state.set_machine("home-server", tailnet_ip="100.64.0.1", dns_name="home.tail1234.ts.net")
        for target, value in (
            ("ctl.machines.join._keygen", fake_keygen),
            ("ctl.machines.join.release", lambda root=None: TAG),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Opening and closing the control port runs Docker; tests only look at when it is asked to.
        refresh = patch("ctl.machines.join.link.refresh", return_value="unchanged")
        self.link_refresh = refresh.start()
        self.addCleanup(refresh.stop)
        join._tries.clear()
        self.addCleanup(join._tries.clear)

    def accept(self, code: str, payload: dict | None = None, source: str = "100.64.0.7") -> dict:
        return join.accept(code, payload or report(), source, self.paths)

    def jobs(self) -> list[dict]:
        return JobStore.runtime(self.paths).jobs()

    def finish_jobs(self) -> None:
        """Let the queued set-up end: one machine job runs at a time (they share a service id)."""
        store = JobStore.runtime(self.paths)
        for job in store.active_jobs():
            store.transition(str(job["id"]), "failed", actor="test", detail="ended")


class JoinCodeTests(HomeCase):
    def test_a_code_is_80_bits_in_crockford_base32_and_only_its_hash_is_kept(self) -> None:
        made = join.create("owner", self.paths)
        self.assertRegex(made["code"], r"^[0-9A-HJKMNP-TV-Z]{4}(-[0-9A-HJKMNP-TV-Z]{4}){3}$")
        row = self.state.join(made["id"])
        self.assertEqual(row["code_hash"], hashlib.sha256(made["code"].replace("-", "").encode()).hexdigest())
        self.assertNotIn(made["code"].replace("-", ""), str(row))
        self.assertEqual(row["created_by"], "owner")

    def test_a_code_lasts_thirty_minutes(self) -> None:
        made = join.create("owner", self.paths)
        left = datetime.fromisoformat(made["expires_at"]) - datetime.now(UTC)
        self.assertLess(abs(left - timedelta(minutes=30)), timedelta(seconds=10))

    def test_the_command_names_the_release_the_repository_and_home(self) -> None:
        made = join.create("owner", self.paths)
        self.assertEqual(
            made["command"],
            "git clone https://github.com/dcazes/Mu3Lab mu3lab && cd mu3lab && git checkout v0.2.0"
            f" && ./install.sh --join home.tail1234.ts.net/{made['code']}",
        )

    def test_a_code_works_once(self) -> None:
        made = join.create("owner", self.paths)
        self.accept(made["code"])
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept(made["code"], report(node_id="n999"))
        self.assertEqual(refused.exception.status, 401)

    def test_a_typed_code_may_use_lowercase_and_look_alike_letters(self) -> None:
        made = join.create("owner", self.paths)
        typed = made["code"].lower().replace("0", "o").replace("1", "l")
        self.assertEqual(self.accept(typed)["machine_id"], "power-pc")

    def test_an_expired_or_cancelled_code_is_refused(self) -> None:
        for end in ("expire", "cancel"):
            with self.subTest(end):
                join._tries.clear()
                made = join.create("owner", self.paths)
                if end == "cancel":
                    join.cancel(made["id"], self.paths)
                else:
                    with self.state._connect() as conn:
                        conn.execute("UPDATE machine_joins SET expires_at = '2020-01-01T00:00:00+00:00'")
                self.assertEqual(join.status(made["id"], self.paths)[0], "expired")
                with self.assertRaises(join.JoinRefused) as refused:
                    self.accept(made["code"], report(node_id=f"n-{end}"))
                self.assertEqual(refused.exception.status, 401)

    def test_a_wrong_code_is_refused(self) -> None:
        join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept("AAAA-AAAA-AAAA-AAAA")
        self.assertEqual(refused.exception.status, 401)

    def test_six_tries_a_minute_from_one_address_are_too_many(self) -> None:
        made = join.create("owner", self.paths)
        statuses = []
        for _ in range(6):
            with self.assertRaises(join.JoinRefused) as refused:
                self.accept("AAAA-AAAA-AAAA-AAAA", source="100.64.0.9")
            statuses.append(refused.exception.status)
        self.assertEqual(statuses, [401] * 5 + [429])
        # Another address is not held back, and the real code still works.
        self.assertTrue(self.accept(made["code"], from_address("100.64.0.10"), source="100.64.0.10")["machine_id"])


class AcceptTests(HomeCase):
    def test_an_accepted_computer_is_recorded_and_its_setup_queued(self) -> None:
        made = join.create("owner", self.paths)
        answer = self.accept(made["code"])
        machine = registry.get("power-pc", self.paths)
        self.assertEqual((machine.state, machine.role, machine.name), ("joining", "helper", "Power Pc"))
        self.assertEqual(
            (machine.tailnet_ip, machine.ssh_user, machine.lan_cidr), ("100.64.0.7", "dak", "192.168.1.0/24")
        )
        self.assertEqual(machine.node_id, "n123")
        self.assertNotIn("ssh_host_key", machine.facts_json)
        self.assertEqual(answer["home_ssh_key"], "ssh-ed25519 AAAAHOMEKEY mu3lab-home")
        self.assertEqual((answer["home_tailnet_ip"], answer["home_dns_name"]), ("100.64.0.1", "home.tail1234.ts.net"))
        vault = SecretStore(self.paths)
        self.assertEqual(vault.get("machine:power-pc", "agent_token"), TOKEN)
        self.assertEqual(vault.get("machine:power-pc", "link_token"), answer["link_token"])
        self.assertEqual(vault.get("machine:power-pc", "ssh_host_key"), HOST_KEY)
        self.assertEqual(self.state.join(made["id"])["machine_id"], "power-pc")
        (job,) = self.jobs()
        self.assertEqual((job["service_id"], job["action"], job["state"]), ("system:machines", "setup", "queued"))
        self.assertEqual(join.status(made["id"], self.paths)[0], "joined")

    def test_the_home_key_is_made_once(self) -> None:
        for node in ("n1", "n2"):
            made = join.create("owner", self.paths)
            self.accept(made["code"], report(node_id=node, hostname=f"box-{node}"))
            self.finish_jobs()
        private = self.paths.state / "ssh" / "id_ed25519"
        self.assertEqual(private.read_text(), "PRIVATE KEY\n")
        self.assertEqual(private.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            SecretStore(self.paths).get("machines", "ssh_key")["public"], "ssh-ed25519 AAAAHOMEKEY mu3lab-home"
        )

    def test_a_different_version_is_refused_and_the_code_stays_usable(self) -> None:
        made = join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept(made["code"], report(version="v0.1.0"))
        self.assertEqual(refused.exception.message, "Use Mu3Lab v0.2.0 on the new computer (git checkout v0.2.0).")
        self.assertEqual(join.status(made["id"], self.paths)[0], "waiting")
        self.assertTrue(self.accept(made["code"])["machine_id"])

    def test_a_report_of_another_devices_address_is_refused_and_the_code_stays_usable(self) -> None:
        made = join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept(made["code"], from_address("100.64.0.99"), source="100.64.0.7")
        self.assertIn("other than the one it connected from", refused.exception.message)
        self.assertEqual(self.state.machines().__len__(), 1)  # only home: nothing was recorded
        self.assertEqual(join.status(made["id"], self.paths)[0], "waiting")
        self.assertTrue(self.accept(made["code"])["machine_id"])

    def test_an_unreadable_or_missing_source_address_is_refused(self) -> None:
        made = join.create("owner", self.paths)
        for source in ("", "not-an-ip", "127.0.0.1"):
            with self.subTest(source), self.assertRaises(join.JoinRefused):
                self.accept(made["code"], source=source)
        self.assertTrue(self.accept(made["code"])["machine_id"])

    def test_a_mapped_ipv4_source_counts_as_the_ipv4_address(self) -> None:
        made = join.create("owner", self.paths)
        self.assertTrue(self.accept(made["code"], source="::ffff:100.64.0.7")["machine_id"])

    def test_a_different_protocol_is_refused(self) -> None:
        made = join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused):
            self.accept(made["code"], report(protocol=2))

    def test_a_computer_that_already_joined_is_refused_by_name(self) -> None:
        self.accept(join.create("owner", self.paths)["code"])
        self.state.set_machine_state("power-pc", "on", now=registry.now())
        again = join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept(again["code"], report(hostname="other-name"))
        self.assertEqual(refused.exception.message, "This computer is already part of Mu3Lab as Power Pc.")
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(join.status(again["id"], self.paths)[0], "waiting")
        self.assertEqual(len(self.state.machines()), 2)

    def test_two_computers_with_one_hostname_get_different_ids(self) -> None:
        for node in ("n1", "n2"):
            self.accept(join.create("owner", self.paths)["code"], report(node_id=node))
            self.finish_jobs()
        self.assertEqual([m["id"] for m in self.state.machines()], ["home-server", "power-pc", "power-pc-2"])

    def test_a_report_that_could_break_the_ssh_settings_is_refused(self) -> None:
        made = join.create("owner", self.paths)
        for field, value in (
            ("ssh_user", "dak\n    ProxyCommand evil"),
            ("tailnet_ip", "not-an-ip"),
            ("ssh_host_key", "x"),
        ):
            with self.subTest(field), self.assertRaises(join.JoinRefused):
                payload = report()
                payload["facts"][field] = value
                self.accept(made["code"], payload)
        self.assertEqual(len(self.state.machines()), 1)

    def test_a_busy_job_list_leaves_no_machine_behind_and_the_code_unused(self) -> None:
        made = join.create("owner", self.paths)
        JobStore.runtime(self.paths).create(
            kind="lifecycle", service_id="system:machines", action="setup", actor="x", params={"machine": "other"}
        )
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept(made["code"])
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(len(self.state.machines()), 1)
        self.assertIsNone(SecretStore(self.paths).get("machine:power-pc", "agent_token"))
        self.assertEqual(join.status(made["id"], self.paths)[0], "waiting")


class SetupTests(HomeCase):
    """The commands the set-up job runs. ``privilege._exec`` is where every Docker command ends."""

    def setUp(self) -> None:
        super().setUp()
        self.seen: list[list[str]] = []
        self.failing: tuple[str, ...] = ()
        self.user_config = self.root / "home-ssh" / "config"
        for target, value in (
            ("ctl.host.privilege._exec", self.exec),
            ("ctl.host.preflight._live_group_names", lambda: ["docker"]),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Telling the administrators reaches their phones; the one test about it patches only the push.
        alert = patch("ctl.machines.join.alert_checks.machine_joined")
        self.alert = alert.start()
        self.addCleanup(alert.stop)
        # Linking the machine and starting its relay are Docker and the agent's business (their own tests).
        self.linked: list[str] = []
        for target, name in (
            ("ctl.machines.join.link.refresh_all", "links"),
            ("ctl.machines.join.tailnet_relay.ensure", "relay"),
        ):
            patcher = patch(target, side_effect=lambda *a, _name=name, **k: self.linked.append(_name) or {})
            patcher.start()
            self.addCleanup(patcher.stop)
        self.accept(join.create("owner", self.paths)["code"])
        self.machine = registry.get("power-pc", self.paths)
        self.log: list[str] = []

    def exec(self, argv, timeout=None, env=None):
        self.seen.append(argv)
        words = " ".join(argv)
        if self.failing and all(word in words for word in self.failing):
            return 1, "it did not work"
        return (1, "no such network") if "network inspect" in words else (0, "")

    def run_setup(self) -> None:
        join.setup(self.machine, self.log.append, self.paths, user_ssh_config=self.user_config)

    def commands(self) -> list[str]:
        return [" ".join(argv) for argv in self.seen]

    def test_it_pins_the_key_adds_the_context_checks_docker_and_makes_the_networks(self) -> None:
        self.run_setup()
        ssh = self.paths.state / "ssh"
        self.assertEqual((ssh / "known_hosts").read_text(), f"100.64.0.7 {HOST_KEY}\n")
        config = (ssh / "config").read_text()
        for line in (
            "Host mu3lab-power-pc",
            "HostName 100.64.0.7",
            "User dak",
            f"IdentityFile {ssh / 'id_ed25519'}",
            f"UserKnownHostsFile {ssh / 'known_hosts'}",
            "StrictHostKeyChecking yes",
            "ConnectTimeout 5",
        ):
            self.assertIn(line, config)
        commands = self.commands()
        # One copy only: Mu3Lab's Docker folder shares the person's contexts folder (actions._share_contexts).
        self.assertEqual(commands.count("docker context create mu3lab-power-pc --docker host=ssh://mu3lab-power-pc"), 1)
        self.assertIn("docker --context mu3lab-power-pc info", commands)
        for network in ("mu3lab_frontend", "mu3lab_backend", "mu3lab_mcp", "mu3lab_mcp_upstream", "mu3lab_media"):
            created = [
                c
                for c in commands
                if c.startswith("docker --context mu3lab-power-pc network create") and c.endswith(network)
            ]
            self.assertEqual(len(created), 1, network)
        self.assertIn("docker --context mu3lab-power-pc network create --internal mu3lab_backend", commands)
        self.assertNotIn("docker context create mu3lab-power-pc --internal", commands)
        done = registry.get("power-pc", self.paths)
        self.assertEqual(done.state, "on")
        self.assertIsNotNone(done.last_seen)

    def test_running_it_again_changes_nothing_on_disk(self) -> None:
        self.run_setup()
        ssh = self.paths.state / "ssh"
        before = [(ssh / name).read_text() for name in ("known_hosts", "config")] + [self.user_config.read_text()]
        self.run_setup()
        after = [(ssh / name).read_text() for name in ("known_hosts", "config")] + [self.user_config.read_text()]
        self.assertEqual(before, after)

    def test_the_users_ssh_config_gets_one_include_at_the_top_and_keeps_the_rest(self) -> None:
        self.user_config.parent.mkdir()
        self.user_config.write_text("Host github.com\n    User git\n")
        self.run_setup()
        self.run_setup()
        text = self.user_config.read_text()
        self.assertEqual(text.count("Include "), 1)
        self.assertLess(text.index("Include "), text.index("Host github.com"))
        self.assertTrue(text.endswith("Host github.com\n    User git\n"))
        self.assertEqual(self.user_config.stat().st_mode & 0o777, 0o600)

    def test_a_docker_that_does_not_answer_stops_the_setup_and_leaves_the_machine_joining(self) -> None:
        self.failing = ("--context", "info")
        with self.assertRaises(join.SetupFailed) as failed:
            self.run_setup()
        self.assertIn("Power Pc", str(failed.exception))
        self.assertEqual(registry.get("power-pc", self.paths).state, "joining")
        self.assertFalse([c for c in self.commands() if "network create" in c])

    def test_the_administrators_are_told_once_the_machine_is_on(self) -> None:
        self.run_setup()
        self.alert.assert_called_once_with("power-pc", "Power Pc", self.paths)

    def test_a_failed_setup_tells_no_one(self) -> None:
        self.failing = ("--context", "info")
        with self.assertRaises(join.SetupFailed):
            self.run_setup()
        self.alert.assert_not_called()

    def test_the_links_and_the_relay_come_after_the_networks_and_before_the_machine_is_on(self) -> None:
        self.run_setup()
        self.assertEqual(self.linked, ["links", "relay"])
        self.assertTrue(re.search(r"is ready", self.log[-1]))
        self.assertEqual(registry.get("power-pc", self.paths).state, "on")

    def test_a_link_or_relay_that_cannot_start_stops_the_setup_with_its_sentence(self) -> None:
        broken = patch(
            "ctl.machines.join.link.refresh_all", side_effect=join.link.LinkError("Power Pc's link is down.")
        )
        with broken, self.assertRaises(join.SetupFailed) as failed:
            self.run_setup()
        self.assertEqual(str(failed.exception), "Power Pc's link is down.")
        self.assertEqual(registry.get("power-pc", self.paths).state, "joining")
        no_relay = patch(
            "ctl.machines.join.tailnet_relay.ensure", side_effect=join.tailnet_relay.RelayError("No relay.")
        )
        with no_relay, self.assertRaises(join.SetupFailed):
            self.run_setup()
        self.alert.assert_not_called()

    def test_starting_over_deletes_homes_copies_of_the_machines_link_and_relay_folders(self) -> None:
        for name in ("mu3lab-link-power-pc", "tailnet-relay-power-pc", "mu3lab-link"):
            (self.paths.projects / name).mkdir(parents=True)
        join.undo(self.machine, self.paths)
        self.assertFalse((self.paths.projects / "mu3lab-link-power-pc").exists())
        self.assertFalse((self.paths.projects / "tailnet-relay-power-pc").exists())
        self.assertTrue((self.paths.projects / "mu3lab-link").exists())  # home's own is not its to delete


class AlertTests(HomeCase):
    def test_the_machines_category_reaches_the_administrators_once_and_is_listed_as_done(self) -> None:
        from ctl.alerts import checks, store

        with patch("ctl.alerts.checks.push.deliver") as deliver:
            checks.machine_joined("power-pc", "Power Pc", self.paths)
            checks.machine_joined("power-pc", "Power Pc", self.paths)
        self.assertEqual(deliver.call_count, 2)
        seen = store.visible("owner", True, self.paths)
        titles = [item["title"] for item in seen]
        self.assertEqual(titles.count("Power Pc joined Mu3Lab"), 1)
        self.assertIn("machines", store.CATEGORIES)
        self.assertTrue(store.CATEGORIES["machines"][1])  # administrators only


class StartingOverTests(HomeCase):
    """A computer that stopped part-way: trying again, removing it, or running the command again (plan 8.10)."""

    def setUp(self) -> None:
        super().setUp()
        self.seen: list[str] = []
        patcher = patch("ctl.host.privilege._exec", self.exec)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("ctl.host.preflight._live_group_names", lambda: ["docker"])
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user_config = self.root / "home-ssh" / "config"
        self.first = self.accept(join.create("owner", self.paths)["code"])
        self.machine = registry.get("power-pc", self.paths)

    def exec(self, argv, timeout=None, env=None):
        self.seen.append(" ".join(argv))
        return (1, "no such network") if "network inspect" in " ".join(argv) else (0, "")

    def test_a_computer_still_joining_that_runs_the_command_again_is_cleared_and_joins_as_new(self) -> None:
        self.finish_jobs()
        folder = join.ssh_dir(self.paths)
        folder.mkdir(parents=True, exist_ok=True)
        join._write_known_hosts(self.machine, HOST_KEY, folder)
        join._replace_block(folder / "config", self.machine.context, join._block(self.machine, folder))
        again = self.accept(join.create("owner", self.paths)["code"])
        self.assertEqual(again["machine_id"], "power-pc")
        rows = [row for row in self.state.machines() if row["id"] == "power-pc"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["state"], "joining")
        self.assertEqual((folder / "known_hosts").read_text().count("100.64.0.7"), 0)
        self.assertNotIn("BEGIN mu3lab-power-pc", (folder / "config").read_text())
        self.assertIn("docker context rm -f mu3lab-power-pc", self.seen)
        self.assertEqual(len([job for job in self.jobs() if job["state"] == "queued"]), 1)

    def test_it_waits_while_a_machine_job_is_still_running(self) -> None:
        made = join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused) as busy:
            self.accept(made["code"])
        self.assertEqual(busy.exception.status, 409)
        self.assertEqual(len(self.state.machines()), 2)  # nothing was cleared

    def test_a_computer_that_is_on_keeps_the_old_refusal(self) -> None:
        self.finish_jobs()
        self.state.set_machine_state("power-pc", "on", now=registry.now())
        with self.assertRaises(join.JoinRefused) as refused:
            self.accept(join.create("owner", self.paths)["code"])
        self.assertEqual(refused.exception.message, "This computer is already part of Mu3Lab as Power Pc.")

    def test_removing_undoes_everything_home_made_and_is_safe_to_run_twice(self) -> None:
        folder = join.ssh_dir(self.paths)
        folder.mkdir(parents=True, exist_ok=True)
        join._write_known_hosts(self.machine, HOST_KEY, folder)
        join._replace_block(folder / "config", self.machine.context, join._block(self.machine, folder))
        (folder / "config").write_text(
            (folder / "config").read_text() + "# BEGIN mu3lab-other\nHost x\n# END mu3lab-other\n"
        )
        asked: list[str] = []

        class Client:
            def __init__(self, machine, paths) -> None:
                pass

            def forget_home(self) -> None:
                asked.append("forget")

        now = registry.now()
        self.state.create_join("j-old", "h-old", "owner", now=now, expires_at=now)
        self.state.set_join_machine("j-old", self.machine.id)
        log: list[str] = []
        join.remove(self.machine, log.append, self.paths, client=Client)
        self.assertEqual(asked, ["forget"])
        # The used code no longer names the machine, so a later one with the same id isn't mistaken for it.
        self.assertIsNone(self.state.join("j-old")["machine_id"])
        self.assertEqual([row["id"] for row in self.state.machines()], ["home-server"])
        self.assertIsNone(SecretStore(self.paths).get("machine:power-pc", "agent_token"))
        self.assertEqual((folder / "known_hosts").read_text(), "")
        text = (folder / "config").read_text()
        self.assertNotIn("mu3lab-power-pc", text)
        self.assertIn("BEGIN mu3lab-other", text)
        self.assertIn("docker context rm -f mu3lab-power-pc", self.seen)
        join.undo(self.machine, self.paths)  # every step copes with its thing already gone
        join.undo(self.machine, self.paths)
        self.assertEqual([row["id"] for row in self.state.machines()], ["home-server"])

    def test_a_computer_that_does_not_answer_is_still_removed(self) -> None:
        from ctl.machines.agent_client import MachineUnreachable

        class Silent:
            def __init__(self, machine, paths) -> None:
                pass

            def forget_home(self) -> None:
                raise MachineUnreachable("Power Pc", "no route")

        log: list[str] = []
        join.remove(self.machine, log.append, self.paths, client=Silent)
        self.assertEqual([row["id"] for row in self.state.machines()], ["home-server"])
        self.assertTrue(any("didn't answer" in line for line in log))

    def test_only_a_computer_still_joining_can_be_removed(self) -> None:
        self.state.set_machine_state("power-pc", "on", now=registry.now())
        with self.assertRaises(join.SetupFailed):
            join.remove(registry.get("power-pc", self.paths), lambda line: None, self.paths)
        self.assertEqual(len(self.state.machines()), 2)

    def test_the_worker_runs_remove_jobs(self) -> None:
        from ctl.machines import jobs

        self.finish_jobs()
        store = JobStore.runtime(self.paths)
        queued = join.queue(store, "remove", "power-pc", "owner", "Removing Power Pc.")
        claimed = store.get(queued["id"])
        with (
            patch("ctl.machines.jobs.RuntimePaths", lambda: self.paths),
            patch("ctl.machines.jobs.registry.get", lambda machine_id: self.machine),
            patch("ctl.machines.jobs.join.remove") as remove,
        ):
            jobs.execute_claimed(store, claimed, "worker", Path("."))
        remove.assert_called_once()
        self.assertEqual(store.get(queued["id"])["state"], "succeeded")


if __name__ == "__main__":
    unittest.main()
