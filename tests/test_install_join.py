"""./install.sh --join: the shorter list of steps and each new step (plan 8.3, 8.9).

Nothing here installs, restarts or contacts anything: every command goes through ``privilege._exec``
or ``privilege.run_privileged`` (or ``actions``), which these tests replace.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.install import join as joining
from ctl.install import runner, steps
from ctl.machines import KEY_MARKER

ROOT = Path(__file__).resolve().parents[1]
HOME_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIHOMEKEYHOMEKEYHOMEKEYHOMEKEYHOMEKEY12 mu3lab-home"
NEW_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINEWKEYNEWKEYNEWKEYNEWKEYNEWKEYNEW12 mu3lab-home"


class JoinCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = RuntimePaths(self.root / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.log: list[str] = []
        self.ctx = {"root": ROOT, "log_fn": lambda step: self.log.append, "stopped": lambda: False}
        for item in (patch("ctl.install.join._paths", lambda: self.paths),):
            item.start()
            self.addCleanup(item.stop)


class StepSelectionTests(unittest.TestCase):
    def test_joining_is_chosen_by_the_environment_the_script_sets(self) -> None:
        with patch.dict(os.environ, {"MU3LAB_JOIN": ""}):
            self.assertIs(steps.active_steps(), steps.STEPS)
        with patch.dict(os.environ, {"MU3LAB_JOIN": "home.ts.net/ABCD"}):
            self.assertIs(steps.active_steps(), steps.JOIN_STEPS)

    def test_the_join_steps_are_the_reused_ones_then_the_new_ones_in_order(self) -> None:
        self.assertEqual(
            [step["id"] for step in steps.JOIN_STEPS],
            [
                "host_supported",
                "host_base",
                "tailscale_pkg",
                "tailscale_operator",
                "tailscale_join",
                "docker",
                "docker_address_pools",
                "docker_networks",
                "nvidia_toolkit",
                "runtime_layout",
                "ssh_server",
                "wake_on_lan",
                "suspend_permission",
                "wake_switch",
                "agent_service",
                "join_home",
            ],
        )
        everything = {step["id"] for step in steps.JOIN_STEPS}
        for skipped in ("dashboard_build", "caddy", "authentik", "vaultwarden", "core_images", "service", "root_env"):
            self.assertNotIn(skipped, everything)

    def test_reused_steps_are_the_very_same_objects_and_new_ones_are_complete(self) -> None:
        shared = {step["id"]: step for step in steps.STEPS}
        for step in steps.JOIN_STEPS:
            self.assertTrue(callable(step["check"]) and callable(step["fix"]), step["id"])
            if step["id"] in shared:
                self.assertIs(step, shared[step["id"]])

    def test_every_join_step_has_a_phase_and_every_state_a_fix(self) -> None:
        from ctl.install import dispatch

        with patch.dict(os.environ, {"MU3LAB_JOIN": "home.ts.net/ABCD"}):
            job = runner.new_job()
        self.assertEqual([item["id"] for item in job["steps"]], [step["id"] for step in steps.JOIN_STEPS])
        self.assertTrue(all(item["phase"] for item in job["steps"]))
        for step in ("ssh_server", "wake_on_lan", "suspend_permission", "agent_service", "join_home"):
            self.assertEqual(dispatch.fix_for_state(step, "ready"), "skip")
            self.assertNotEqual(dispatch.fix_for_state(step, "missing"), "unknown")
        self.assertNotEqual(dispatch.fix_for_state("ssh_server", "disabled"), "unknown")

    def test_an_ordinary_install_is_unchanged(self) -> None:
        with patch.dict(os.environ, {"MU3LAB_JOIN": ""}):
            self.assertEqual([m["id"] for m in runner.new_job()["steps"]], [s["id"] for s in steps.STEPS])

    def test_no_word_a_person_shouldnt_see_is_in_a_label(self) -> None:
        for step in steps.JOIN_STEPS[10:]:
            for word in ("node", "agent", "context", "hub", "helper"):
                self.assertNotIn(word, step["label"].lower())


class RunnerTests(unittest.TestCase):
    def test_joining_runs_only_its_steps_and_never_starts_the_core_apps_or_downloads(self) -> None:
        ran: list[str] = []

        def meta(step_id: str) -> dict:
            return {
                "id": step_id,
                "label": step_id,
                "check": lambda ctx: (
                    {"status": "missing", "state": "missing", "detail": ""}
                    if step_id not in ran
                    else {"status": "ok", "state": "ready", "detail": ""}
                ),
                "fix": lambda check, ctx: ran.append(step_id) or {"ok": True},
            }

        # nvidia_toolkit is where an ordinary install starts downloading the core images.
        fake = [meta("nvidia_toolkit"), meta("join_home")]
        events: list[dict] = []
        ctx = {"root": ROOT, "log_fn": lambda step: lambda line: None, "stopped": lambda: False, "emit": events.append}
        with (
            patch.dict(os.environ, {"MU3LAB_JOIN": "home.ts.net/ABCD-EFGH-JKMN-PQRS"}),
            patch.object(steps, "JOIN_STEPS", fake),
            patch.object(steps, "JOIN_PHASE_OF", {"nvidia_toolkit": "A", "join_home": "B"}),
            patch("ctl.install.runner.privilege.has_fresh_sudo", return_value=True),
            patch("ctl.install.runner.images.start_image_prefetch") as prefetch,
            patch("ctl.install.runner.launch_core_setup") as core,
        ):
            job = runner.new_job()
            runner.run_job(job, ctx)
        self.assertEqual((job["status"], ran), ("ready", ["nvidia_toolkit", "join_home"]))
        prefetch.assert_not_called()
        core.assert_not_called()


class ScriptTests(unittest.TestCase):
    """The shell script refuses before it asks for a password or installs anything."""

    def run_script(self, *args: str, runtime: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, "MU3LAB_RUNTIME_ROOT": str(runtime or Path(tempfile.mkdtemp()) / "none")}
        return subprocess.run(
            ["bash", str(ROOT / "install.sh"), *args], capture_output=True, text=True, env=env, timeout=60, check=False
        )

    def test_help_names_the_flag(self) -> None:
        done = self.run_script("--help")
        self.assertEqual(done.returncode, 0)
        self.assertIn("--join HOME/CODE", done.stdout)
        self.assertIn("Add this computer to an existing Mu3Lab", done.stdout)

    def test_join_cannot_be_combined_with_restore(self) -> None:
        done = self.run_script("--join", "home.ts.net/ABCD", "--restore")
        self.assertEqual(done.returncode, 1)
        self.assertIn("--join can't be combined with --restore", done.stderr)

    def test_join_needs_its_value(self) -> None:
        for args in (("--join",), ("--join", "--restore")):
            done = self.run_script(*args)
            self.assertEqual(done.returncode, 1, args)
            self.assertIn("--join needs", done.stderr)

    def test_a_computer_that_already_runs_a_home_is_refused_with_the_plans_sentence(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "state").mkdir()
            (Path(folder) / "state" / "mu3lab.db").write_text("")
            done = self.run_script("--join", "home.ts.net/ABCD", runtime=Path(folder))
        self.assertEqual(done.returncode, 1)
        self.assertIn("This computer already runs a Mu3Lab home.", done.stderr)
        self.assertIn("Use a fresh computer, or uninstall first.", done.stderr)

    def test_on_a_joined_computer_only_its_own_setup_runs_again(self) -> None:
        """The guide and the wake switches ask for plain ./install.sh there: it must never set up a second home."""
        with tempfile.TemporaryDirectory() as folder:
            runtime, tools = Path(folder) / "runtime", Path(folder) / "bin"
            tools.mkdir()
            (runtime / "state").mkdir(parents=True)

            def mode(agent_enabled: bool, *args: str) -> str:
                """What the script decided, read where it would first ask for something ("root" stops it)."""
                for name, code in (("systemctl", 0 if agent_enabled else 1), ("id", 0)):
                    (tools / name).write_text(f"#!/bin/sh\necho 0\nexit {code}\n")
                    (tools / name).chmod(0o755)
                env = {**os.environ, "MU3LAB_RUNTIME_ROOT": str(runtime), "PATH": f"{tools}:{os.environ['PATH']}"}
                done = subprocess.run(
                    ["bash", "-x", str(ROOT / "install.sh"), *args],
                    capture_output=True, text=True, env=env, timeout=60, check=False,
                )  # fmt: skip
                self.assertIn("not as root", done.stderr)
                return "joined" if "+ JOIN=again" in done.stderr else "home"

            self.assertEqual(mode(agent_enabled=True), "home")  # never joined
            (runtime / "state" / "agent.json").write_text("{}")
            self.assertEqual(mode(agent_enabled=True), "joined")
            self.assertEqual(mode(agent_enabled=False), "home")  # it became home: its agent is off
            self.assertEqual(mode(True, "--restore"), "home")
        with patch.dict(os.environ, {"MU3LAB_JOIN": joining.AGAIN}):
            self.assertIs(steps.active_steps(), steps.JOIN_STEPS)
            self.assertEqual(joining.check_join_home({})["state"], "ready")
            self.assertEqual(joining.result(), joining.SET_UP_AGAIN)

    def test_unknown_options_are_still_refused(self) -> None:
        self.assertIn("Unknown option", self.run_script("--nope").stderr)


class TargetTests(unittest.TestCase):
    def test_the_target_splits_into_the_home_name_and_the_code(self) -> None:
        self.assertEqual(
            joining.split_target("home.tail1.ts.net/ABCD-EFGH-JKMN-PQRS"), ("home.tail1.ts.net", "ABCD-EFGH-JKMN-PQRS")
        )
        self.assertEqual(joining.split_target("home.tail1.ts.net./ABCD-EFGH-JKMN-PQRS")[0], "home.tail1.ts.net")
        for bad in ("", "no-slash", "/CODE1234", "home/x", "ho st/ABCD-EFGH-JKMN-PQRS"):
            self.assertEqual(joining.split_target(bad), ("", ""), bad)


class SshServerTests(JoinCase):
    def test_openssh_is_installed_when_missing_and_sshd_config_is_never_written(self) -> None:
        installed: list[list[str]] = []
        with (
            patch("ctl.install.join.common._dpkg_present", return_value=False),
            patch("ctl.install.join.actions.apt_update", return_value={"ok": True}),
            patch(
                "ctl.install.join.actions.apt_install", lambda packages, log: installed.append(packages) or {"ok": True}
            ),
            patch("ctl.install.join.actions.systemctl_enable_now", return_value={"ok": True, "log": []}) as enable,
            patch("ctl.install.join.actions.write_root_file") as write,
        ):
            check = joining.check_ssh_server(self.ctx)
            self.assertEqual(check["state"], "missing")
            self.assertEqual(joining.fix_ssh_server(check, self.ctx), {"ok": True})
        self.assertEqual(installed, [["openssh-server"]])
        enable.assert_called_once()
        write.assert_not_called()

    def test_a_present_ssh_server_is_left_alone(self) -> None:
        with (
            patch("ctl.install.join.common._dpkg_present", return_value=True),
            patch("ctl.install.join.pubkey_login_disabled", return_value=False),
        ):
            self.assertEqual(joining.check_ssh_server(self.ctx)["state"], "ready")

    def test_key_sign_in_turned_off_says_which_line_to_change(self) -> None:
        with (
            patch("ctl.install.join.common._dpkg_present", return_value=True),
            patch("ctl.install.join.pubkey_login_disabled", return_value=True),
        ):
            check = joining.check_ssh_server(self.ctx)
            self.assertEqual(check["state"], "disabled")
            result = joining.fix_ssh_server(check, self.ctx)
        self.assertFalse(result["ok"])
        self.assertIn('"PubkeyAuthentication no"', result["error"])
        self.assertIn('"PubkeyAuthentication yes"', result["error"])

    def test_the_first_pubkey_setting_wins_and_includes_and_match_blocks_are_read(self) -> None:
        folder = self.root / "ssh"
        (folder / "sshd_config.d").mkdir(parents=True)
        config = folder / "sshd_config"
        config.write_text("Include sshd_config.d/*.conf\nPubkeyAuthentication yes\n")
        self.assertFalse(joining.pubkey_login_disabled(config))
        (folder / "sshd_config.d" / "10-hardening.conf").write_text("PubkeyAuthentication no\n")
        self.assertTrue(joining.pubkey_login_disabled(config))
        config.write_text("# PubkeyAuthentication no\nMatch User bob\n  PubkeyAuthentication no\n")
        (folder / "sshd_config.d" / "10-hardening.conf").unlink()
        self.assertFalse(joining.pubkey_login_disabled(config))
        self.assertFalse(joining.pubkey_login_disabled(folder / "missing"))

    def test_sshd_own_answer_wins_and_the_files_are_read_when_it_cannot_answer(self) -> None:
        def answer(code: int, text: str):
            return lambda *a, **k: subprocess.CompletedProcess(a[0], code, stdout=text, stderr="")

        with patch("ctl.install.join.shutil.which", return_value="/usr/sbin/sshd"):
            with patch("ctl.install.join.subprocess.run", answer(0, "port 22\npubkeyauthentication no\n")):
                self.assertTrue(joining.pubkey_login_disabled())
            with patch("ctl.install.join.subprocess.run", answer(0, "pubkeyauthentication yes\n")):
                self.assertFalse(joining.pubkey_login_disabled())
            # Not root: sshd can't load its host keys, so the files decide.
            with (
                patch("ctl.install.join.subprocess.run", answer(1, "")),
                patch("ctl.install.join._sshd_values", return_value=["no"]) as files,
            ):
                self.assertTrue(joining.pubkey_login_disabled())
            files.assert_called_once()


class WakeOnLanTests(JoinCase):
    ETHTOOL_G = "Settings for enp5s0:\n\tSupports Wake-on: pumbg\n\tWake-on: d\n"
    ETHTOOL_NONE = "Settings for enp5s0:\n\tSupports Wake-on: d\n\tWake-on: d\n"

    def run_step(self, *, iface: str = "enp5s0", wireless: bool = False, output: str = ETHTOOL_G) -> dict:
        self.commands: list[list[str]] = []
        self.root_files: dict[str, str] = {}

        def exec_(argv, timeout=300, env=None):
            self.commands.append(argv)
            return 0, output

        def write_root(path, content, log, mode="644"):
            self.root_files[path] = content
            return {"ok": True, "log": []}

        with (
            patch("ctl.install.join._wake_interface", return_value=iface),
            patch("ctl.install.join._is_wireless", return_value=wireless),
            patch("ctl.install.join.shutil.which", return_value="/usr/sbin/ethtool"),
            patch("ctl.install.join.privilege._exec", exec_),
            patch(
                "ctl.install.join.privilege.run_privileged",
                lambda argv, log, **kw: self.commands.append(argv) or {"ok": True, "output": output},
            ),
            patch("ctl.install.join.actions.write_root_file", write_root),
            patch(
                "ctl.install.join.actions.systemctl_enable_now",
                lambda unit, log, user_scope=False: self.commands.append(["enable", unit]) or {"ok": True},
            ),
        ):
            return joining.fix_wake_on_lan({}, self.ctx)

    def recorded(self) -> str:
        return json.loads((self.paths.state / "agent.json").read_text())["wol"]

    def test_a_card_with_magic_packet_gets_a_unit_enabled_for_its_interface(self) -> None:
        self.assertEqual(self.run_step(), {"ok": True})
        self.assertEqual(self.recorded(), "enabled")
        (text,) = self.root_files.values()
        self.assertEqual(list(self.root_files), [str(joining.WOL_UNIT)])
        self.assertIn("ExecStart=/usr/sbin/ethtool -s %i wol g", text)
        self.assertIn("WantedBy=multi-user.target", text)
        self.assertIn(["enable", "mu3lab-wol@enp5s0.service"], self.commands)

    def test_wifi_records_none_with_the_warning_and_touches_nothing(self) -> None:
        self.assertEqual(self.run_step(iface="wlp3s0", wireless=True), {"ok": True})
        self.assertEqual(self.recorded(), "none")
        self.assertIn(joining.NO_WAKE, self.log)
        self.assertFalse(self.root_files)
        self.assertFalse([c for c in self.commands if c[:1] == ["ethtool"]])

    def test_a_card_without_magic_packet_or_no_default_route_records_none(self) -> None:
        self.run_step(output=self.ETHTOOL_NONE)
        self.assertEqual(self.recorded(), "none")
        self.assertFalse(self.root_files)
        self.run_step(iface="")
        self.assertEqual(self.recorded(), "none")

    def test_running_again_rewrites_the_same_answer_and_keeps_other_settings(self) -> None:
        (self.paths.state / "agent.json").write_text(json.dumps({"home_tailnet_ip": "100.64.0.1", "wol": "none"}))
        self.run_step()
        self.run_step()
        saved = json.loads((self.paths.state / "agent.json").read_text())
        self.assertEqual(saved, {"home_tailnet_ip": "100.64.0.1", "wol": "enabled"})

    def test_the_agents_facts_report_what_was_recorded(self) -> None:
        self.run_step()
        from ctl.machines.agent import Agent

        self.assertEqual(Agent(self.paths).settings()["wol"], "enabled")
        self.assertTrue(joining.check_wake_on_lan(self.ctx)["status"] == "ok")

    def test_the_letters_after_supports_wake_on_decide(self) -> None:
        self.assertEqual(joining.supports_magic_packet(self.ETHTOOL_G), True)
        self.assertEqual(joining.supports_magic_packet(self.ETHTOOL_NONE), False)


class SuspendPermissionTests(JoinCase):
    def test_the_rule_allows_this_user_to_suspend_and_is_checked_without_suspending(self) -> None:
        written: dict[str, str] = {}
        commands: list[list[str]] = []
        with (
            patch("ctl.install.join._user", return_value="dak"),
            patch(
                "ctl.install.join.actions.write_root_file",
                lambda path, text, log, mode="644": written.update({path: text}) or {"ok": True},
            ),
            patch("ctl.install.join.privilege._exec", lambda argv, **kw: commands.append(argv) or (0, "")),
        ):
            self.assertEqual(joining.fix_suspend_permission({}, self.ctx), {"ok": True})
        (text,) = written.values()
        self.assertEqual(list(written), ["/etc/polkit-1/rules.d/50-mu3lab-suspend.rules"])
        for needle in (
            "org.freedesktop.login1.suspend",
            "org.freedesktop.login1.suspend-multiple-sessions",
            'subject.user == "dak"',
        ):
            self.assertIn(needle, text)
        self.assertIn(["systemctl", "suspend", "--dry-run"], commands)
        self.assertNotIn(["systemctl", "suspend"], commands)


class AgentServiceTests(JoinCase):
    def test_the_token_is_made_once_as_64_hex_characters_with_mode_0600_and_then_reused(self) -> None:
        first = joining.ensure_token(self.paths)
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(oct((self.paths.state / "agent.token").stat().st_mode & 0o777), "0o600")
        self.assertEqual(joining.ensure_token(self.paths), first)
        (self.paths.state / "agent.token").write_text("damaged")
        self.assertRegex(joining.ensure_token(self.paths), r"^[0-9a-f]{64}$")

    def test_the_unit_is_rendered_enabled_and_restarted_and_lingering_is_set(self) -> None:
        commands: list[list[str]] = []
        unit_dir = self.root / "units"
        with (
            patch("ctl.install.services._unit_dir", return_value=unit_dir),
            patch("ctl.install.join.services._linger_enabled", return_value=False),
            patch("ctl.install.join._user", return_value="dak"),
            patch(
                "ctl.install.join.privilege.run_privileged",
                lambda argv, log, **kw: commands.append(argv) or {"ok": True},
            ),
            patch("ctl.install.join.privilege._exec", lambda argv, **kw: commands.append(argv) or (0, "")),
        ):
            self.assertEqual(joining.fix_agent_service({}, self.ctx), {"ok": True})
            self.assertEqual(joining.fix_agent_service({}, self.ctx), {"ok": True})
        rendered = (unit_dir / "mu3lab-agent.service").read_text()
        self.assertIn(f"ExecStart={ROOT}/.venv/bin/python -m ctl.machines.agent", rendered)
        self.assertNotIn("@MU3LAB_ROOT@", rendered)
        self.assertIn(["loginctl", "enable-linger", "dak"], commands)
        self.assertIn(["systemctl", "--user", "restart", "mu3lab-agent.service"], commands)
        self.assertTrue((self.paths.state / "agent.token").is_file())

    def test_a_failing_start_is_reported(self) -> None:
        with (
            patch("ctl.install.services._unit_dir", return_value=self.root / "units"),
            patch("ctl.install.join.services._linger_enabled", return_value=True),
            patch(
                "ctl.install.join.privilege._exec",
                lambda argv, **kw: (1, "boom") if "restart" in argv or "enable" in argv else (0, ""),
            ),
        ):
            result = joining.fix_agent_service({}, self.ctx)
        self.assertFalse(result["ok"])

    def test_the_check_wants_a_current_unit_a_token_and_a_running_service(self) -> None:
        unit_dir = self.root / "units"
        unit_dir.mkdir()
        with (
            patch("ctl.install.services._unit_dir", return_value=unit_dir),
            patch("ctl.install.join.services._user_service_active", return_value=True),
        ):
            self.assertEqual(joining.check_agent_service(self.ctx)["state"], "missing")
            joining.ensure_token(self.paths)
            (unit_dir / "mu3lab-agent.service").write_text(
                (ROOT / "deploy" / "mu3lab-agent.service").read_text().replace("@MU3LAB_ROOT@", str(ROOT))
            )
            self.assertEqual(joining.check_agent_service(self.ctx)["state"], "ready")


class KeyLineTests(unittest.TestCase):
    def test_the_line_carries_the_restriction_and_the_marker(self) -> None:
        text = joining.authorized_keys_text("", HOME_KEY, "100.64.0.1")
        self.assertEqual(text, 'restrict,from="100.64.0.1",command="docker system dial-stdio" ' + HOME_KEY + "\n")

    def test_running_it_again_replaces_homes_line_and_keeps_every_other_key(self) -> None:
        other = "ssh-ed25519 AAA person@laptop\n"
        once = joining.authorized_keys_text(other, HOME_KEY, "100.64.0.1")
        twice = joining.authorized_keys_text(once, NEW_KEY, "100.64.0.9")
        self.assertEqual(twice.count(KEY_MARKER), 1)
        self.assertIn(other, twice)
        self.assertIn('from="100.64.0.9"', twice)
        self.assertNotIn("HOMEKEY", twice)

    def test_an_answer_that_is_not_plainly_a_key_and_an_address_is_refused(self) -> None:
        for key, address in (
            ('command="sh" ssh-ed25519', "100.64.0.1"),
            ("ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABAQCxxxxxxxxxxxxxxxxxxxxxxxxx", "100.64.0.1"),
            (HOME_KEY, '100.64.0.1",command="sh'),
        ):
            with self.subTest(key=key, address=address), self.assertRaises(ValueError):
                joining.authorized_keys_text("", key, address)

    def test_a_file_without_a_final_newline_is_not_glued_to_the_new_line(self) -> None:
        text = joining.authorized_keys_text("ssh-rsa CCC other", HOME_KEY, "100.64.0.1")
        self.assertTrue(text.startswith("ssh-rsa CCC other\nrestrict,"))

    def test_the_file_is_written_atomically_with_mode_0600(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            ssh = Path(folder) / ".ssh"
            joining.install_home_key(HOME_KEY, "100.64.0.1", ssh)
            joining.install_home_key(HOME_KEY, "100.64.0.1", ssh)
            keys = ssh / "authorized_keys"
            self.assertEqual(keys.read_text().count(KEY_MARKER), 1)
            self.assertEqual(oct(keys.stat().st_mode & 0o777), "0o600")
            self.assertEqual(oct(ssh.stat().st_mode & 0o777), "0o700")
            self.assertFalse((ssh / "authorized_keys.mu3lab").exists())


class JoinHomeTests(JoinCase):
    PEERS: ClassVar[dict] = {
        "Peer": {
            "nodekey:1": {"DNSName": "phone.tail1.ts.net.", "TailscaleIPs": ["100.64.0.5"]},
            "nodekey:2": {"DNSName": "Home.tail1.ts.net.", "TailscaleIPs": ["100.64.0.1", "fd7a::1"]},
        }
    }
    ANSWER: ClassVar[dict] = {
        "machine_id": "power-pc",
        "home_ssh_key": HOME_KEY,
        "link_token": "t",
        "home_tailnet_ip": "100.64.0.1",
        "home_dns_name": "home.tail1.ts.net",
    }

    def setUp(self) -> None:
        super().setUp()
        self.posted: list[tuple[str, dict]] = []
        self.reply: tuple[int, dict] = (200, self.ANSWER)
        env = patch.dict(os.environ, {"MU3LAB_JOIN": "home.tail1.ts.net/ABCD-EFGH-JKMN-PQRS"})
        env.start()
        self.addCleanup(env.stop)
        for item in (
            patch("ctl.install.join.process.completed", self.tailscale),
            patch("ctl.install.join._facts_report", lambda paths: {"wol": "none", "tailnet_ip": "100.64.0.7"}),
            patch("ctl.install.join.service_state.tailnet_node_id", return_value="n123"),
            patch("ctl.install.join._hostname", return_value="power-pc"),
            patch("ctl.install.join.home_join.release", lambda root=None: "v0.2.0"),
            patch("ctl.install.join._post", self.post),
            patch("ctl.install.join.install_home_key", self.save_key),
        ):
            item.start()
            self.addCleanup(item.stop)

    def save_key(self, key: str, ip: str, folder: Path | None = None) -> None:
        self.saved = (key, ip)

    def tailscale(self, argv, **kw):
        return subprocess.CompletedProcess(argv, 0, json.dumps(self.PEERS), "")

    def post(self, url, body):
        self.posted.append((url, body))
        return self.reply

    def test_home_is_found_among_the_peers_by_dns_name_and_gets_the_report(self) -> None:
        self.assertEqual(joining.find_home("home.tail1.ts.net"), "100.64.0.1")
        self.assertEqual(joining.find_home("nobody.ts.net"), "")
        result = joining.fix_join_home({}, self.ctx)
        self.assertEqual(result["ok"], True)
        (url, body) = self.posted[0]
        self.assertEqual(url, "http://100.64.0.1:7732/api/v1/machines/join")
        self.assertEqual(sorted(body), ["agent_token", "code", "facts", "hostname", "node_id", "protocol", "version"])
        self.assertEqual(
            (body["code"], body["protocol"], body["version"], body["node_id"]),
            ("ABCD-EFGH-JKMN-PQRS", 1, "v0.2.0", "n123"),
        )
        self.assertRegex(body["agent_token"], r"^[0-9a-f]{64}$")

    def test_success_keeps_homes_key_writes_the_settings_and_says_where_to_finish(self) -> None:
        result = joining.fix_join_home({}, self.ctx)
        self.assertEqual(result["detail"], "Joined. Finish in the dashboard: Settings → Machines.")
        self.assertEqual(self.saved, (HOME_KEY, "100.64.0.1"))
        saved = json.loads((self.paths.state / "agent.json").read_text())
        self.assertEqual(
            saved, {"home_tailnet_ip": "100.64.0.1", "home_dns_name": "home.tail1.ts.net", "machine_id": "power-pc"}
        )
        self.assertEqual(joining.check_join_home(self.ctx)["status"], "ok")  # done in this run
        self.assertEqual(joining.check_join_home({})["status"], "missing")  # never from an earlier run

    def test_the_settings_keep_the_wol_answer_and_are_swapped_in_whole(self) -> None:
        (self.paths.state / "agent.json").write_text(json.dumps({"wol": "enabled"}))
        joining.fix_join_home({}, self.ctx)
        self.assertEqual(json.loads((self.paths.state / "agent.json").read_text())["wol"], "enabled")
        self.assertFalse((self.paths.state / "agent.json.tmp").exists())

    def test_homes_refusal_is_shown_unchanged_and_nothing_is_written(self) -> None:
        sentence = "Use Mu3Lab v0.3.0 on the new computer (git checkout v0.3.0)."
        self.reply = (422, {"ok": False, "message": sentence, "error": sentence})
        result = joining.fix_join_home({}, self.ctx)
        self.assertEqual(result, {"ok": False, "error": sentence})
        self.assertFalse((self.paths.state / "agent.json").exists())
        self.assertFalse(hasattr(self, "saved"))

    def test_a_computer_home_already_holds_is_told_so_in_homes_words(self) -> None:
        sentence = "This computer is already part of Mu3Lab as Power Pc."
        self.reply = (409, {"message": sentence})
        self.assertEqual(joining.fix_join_home({}, self.ctx)["error"], sentence)

    def test_home_missing_from_the_peers_or_a_closed_port_has_a_plain_sentence(self) -> None:
        with patch("ctl.install.join.find_home", return_value=""):
            self.assertIn("can't see home.tail1.ts.net", joining.fix_join_home({}, self.ctx)["error"])
        with patch("ctl.install.join._post", side_effect=ConnectionRefusedError("refused")):
            self.assertIn("isn't taking new computers right now", joining.fix_join_home({}, self.ctx)["error"])
        with patch.dict(os.environ, {"MU3LAB_JOIN": "garbage"}):
            self.assertIn("home-name", joining.fix_join_home({}, self.ctx)["error"])

    def test_an_answer_that_is_not_json_still_reports_the_status(self) -> None:
        self.reply = (502, {})
        self.assertIn("502", joining.fix_join_home({}, self.ctx)["error"])


if __name__ == "__main__":
    unittest.main()


class RootFileTests(unittest.TestCase):
    def test_the_target_folder_is_made_before_the_file_is_copied_into_it(self) -> None:
        from ctl.host import actions

        with patch("ctl.host.actions.privilege.run_privileged", return_value={"ok": True}) as run:
            result = actions.write_root_file("/usr/local/libexec/mu3lab-wake", "#!/bin/sh\n", lambda _line: None, "755")
        self.assertTrue(result["ok"])
        commands = [call.args[0][0] for call in run.call_args_list]
        self.assertEqual(commands, ["mkdir", "cp", "chmod"])
        self.assertEqual(run.call_args_list[0].args[0], ["mkdir", "-p", "/usr/local/libexec"])
