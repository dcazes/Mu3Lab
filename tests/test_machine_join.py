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
        self.assertTrue(self.accept(made["code"], source="100.64.0.10")["machine_id"])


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

    def test_a_different_protocol_is_refused(self) -> None:
        made = join.create("owner", self.paths)
        with self.assertRaises(join.JoinRefused):
            self.accept(made["code"], report(protocol=2))

    def test_a_computer_that_already_joined_is_refused_by_name(self) -> None:
        self.accept(join.create("owner", self.paths)["code"])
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
        ):
            self.assertIn(line, config)
        commands = self.commands()
        self.assertEqual(commands.count("docker context create mu3lab-power-pc --docker host=ssh://mu3lab-power-pc"), 2)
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

    def test_the_machine_link_is_not_deployed_yet(self) -> None:
        self.run_setup()
        self.assertFalse([c for c in self.commands() if "compose" in c])
        self.assertTrue(re.search(r"is ready", self.log[-1]))


if __name__ == "__main__":
    unittest.main()
