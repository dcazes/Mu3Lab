"""Entry-script invariants: one safe install command that anyone can re-run."""

from __future__ import annotations

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from ctl.host import toolchain
from ctl.install import join as install_join
from ctl.machines import KEY_MARKER
from ctl.machines import join as machine_join

ROOT = Path(__file__).resolve().parents[1]


class EntryScriptTests(unittest.TestCase):
    def test_scripts_exist_and_parse(self):
        for name in ("install.sh", "uninstall.sh", "start.sh", "tools/vm/fresh-vm.sh", "tools/open_tailscale_login.sh"):
            with self.subTest(name=name):
                path = ROOT / name
                self.assertTrue(path.is_file())
                result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_install_refuses_root_and_asks_for_sudo_once(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('[[ "$(id -u)" -ne 0 ]]', text)
        self.assertEqual(text.count("sudo -v"), 1)
        self.assertIn("do sudo -n true", text)  # keep-alive never prompts

    def test_install_builds_python_from_the_lock_file_with_a_verified_uv(self):
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        toolchain = (ROOT / "tools" / "toolchain.sh").read_text(encoding="utf-8")
        self.assertIn('source "$ROOT/tools/toolchain.sh"', install)
        self.assertIn("sync --frozen --no-dev", toolchain)
        self.assertIn("sha256sum", toolchain)
        self.assertRegex(toolchain, r'\[x86_64\]="[0-9a-f]{64}"')

    def test_a_machine_without_the_bitwarden_tool_is_not_given_one_by_an_update(self):
        with tempfile.TemporaryDirectory() as folder:  # a joined machine: the vault is at home
            self.assertEqual(toolchain.ensure_bw(Path(folder)), (0, ""))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_install_runs_the_terminal_installer(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("-m ctl.bootstrap.terminal", text)

    def test_uninstall_dry_run_changes_nothing_and_never_touches_base_packages(self):
        result = subprocess.run(
            [str(ROOT / "uninstall.sh"), "--dry-run", "--everything"], capture_output=True, text=True, timeout=120
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nothing was changed", result.stdout)
        text = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        for protected in ("python3", "autoremove", "nvidia-driver", " curl", " git"):
            self.assertNotIn(f"purge {protected}", text)
        self.assertNotIn("apt-get autoremove", text)

    def test_help_exits_without_side_effects(self):
        result = subprocess.run([str(ROOT / "install.sh"), "--help"], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertIn("safe to run again", result.stdout)

    def test_uninstall_names_everything_joining_and_home_add(self):
        """The script finds the pieces by name, so each name must be the one the code really uses."""
        text = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        for name in (
            install_join.AGENT_UNIT,
            str(install_join.POLKIT_RULE),
            str(install_join.WOL_UNIT),
            KEY_MARKER,
            machine_join.INCLUDE_MARK,
        ):
            with self.subTest(name=name):
                self.assertIn(name, text)
        self.assertIn("docker context rm", text)


class UninstallFunctionTests(unittest.TestCase):
    """The two edits uninstall makes to files shared with the user, run for real on temporary copies."""

    def run_functions(self, call: str, *, dry_run: bool = False) -> subprocess.CompletedProcess:
        text = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
        parts = []
        for name in ("run", "forget_home_key", "forget_ssh_include"):
            found = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(found, name)
            parts.append(found.group(0))
        script = f"DRY_RUN={'true' if dry_run else 'false'}\nFAILURES=()\n" + "".join(parts) + call + "\n"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)

    def test_home_key_is_the_only_key_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            keys = Path(folder) / "authorized_keys"
            mine = "ssh-ed25519 AAAAmine me@laptop\n"
            other = "ssh-rsa AAAAother work\n"
            home = f'restrict,from="100.64.0.1",command="docker system dial-stdio" ssh-ed25519 AAAAhome {KEY_MARKER}\n'
            keys.write_text(mine + home + other, encoding="utf-8")
            for _ in range(2):  # the second pass finds nothing and must change nothing
                result = self.run_functions(f'forget_home_key "{keys}"')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(keys.read_text(encoding="utf-8"), mine + other)
            self.assertEqual(self.run_functions(f'forget_home_key "{folder}/missing"').returncode, 0)

    def test_dry_run_changes_neither_file(self):
        with tempfile.TemporaryDirectory() as folder:
            keys = Path(folder) / "authorized_keys"
            keys.write_text(f"ssh-ed25519 AAAAhome {KEY_MARKER}\n", encoding="utf-8")
            config = Path(folder) / "config"
            machine_join._include_in_user_config(config, Path(folder) / "state" / "ssh" / "config")
            before = (keys.read_text(encoding="utf-8"), config.read_text(encoding="utf-8"))
            result = self.run_functions(f'forget_home_key "{keys}"; forget_ssh_include "{config}"', dry_run=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((keys.read_text(encoding="utf-8"), config.read_text(encoding="utf-8")), before)

    def test_ssh_include_is_removed_and_the_users_settings_stay(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            users = "Host work\n    HostName work.example\n    User me\n"
            config.write_text(users, encoding="utf-8")
            machine_join._include_in_user_config(config, Path(folder) / "state" / "ssh" / "config")
            self.assertIn("Include ", config.read_text(encoding="utf-8"))
            for _ in range(2):
                result = self.run_functions(f'forget_ssh_include "{config}"')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(config.read_text(encoding="utf-8").strip(), users.strip())

    def test_an_include_the_user_wrote_themselves_is_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config"
            own = "Include ~/.ssh/config.d/*\nHost work\n    User me\n"
            config.write_text(own, encoding="utf-8")
            self.assertEqual(self.run_functions(f'forget_ssh_include "{config}"').returncode, 0)
            self.assertEqual(config.read_text(encoding="utf-8"), own)


if __name__ == "__main__":
    unittest.main()
