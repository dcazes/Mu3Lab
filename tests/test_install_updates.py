"""Re-running the installer updates only what changed, and new steps behave."""

from __future__ import annotations

import getpass
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ctl.bootstrap import stamps
from ctl.host import actions, privilege
from ctl.install import common as install_common
from ctl.install import dispatch as install_dispatch
from ctl.install import host as install_host
from ctl.install import identity as install_identity
from ctl.install import images as install_images
from ctl.install import runner as install_runner
from ctl.install import services as install_services
from ctl.install import steps as install_steps
from ctl.install import tailscale as install_tailscale
from ctl.lifecycle import app_releases


def _checkout(tmp: str) -> Path:
    root = Path(tmp)
    (root / "ctl").mkdir()
    (root / "ctl" / "requirements.txt").write_text("fastapi==1\n", encoding="utf-8")
    (root / "ctl" / "app.py").write_text("app = 1\n", encoding="utf-8")
    (root / "dashboard" / "src").mkdir(parents=True)
    (root / "dashboard" / "src" / "main.tsx").write_text("console.log(1)\n", encoding="utf-8")
    (root / "dashboard" / "package-lock.json").write_text("{}\n", encoding="utf-8")
    (root / "dashboard" / "dist").mkdir()
    (root / "dashboard" / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    return root


class StampTests(unittest.TestCase):
    def test_digests_change_only_with_their_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _checkout(tmp)
            dashboard, control = stamps.dashboard_digest(root), stamps.control_plane_digest(root)
            (root / "ctl" / "app.py").write_text("app = 2\n", encoding="utf-8")
            self.assertEqual(stamps.dashboard_digest(root), dashboard)
            self.assertNotEqual(stamps.control_plane_digest(root), control)
            (root / "dashboard" / "src" / "main.tsx").write_text("console.log(2)\n", encoding="utf-8")
            self.assertNotEqual(stamps.dashboard_digest(root), dashboard)

    def test_generated_files_do_not_affect_digests(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _checkout(tmp)
            before = stamps.control_plane_digest(root)
            (root / "ctl" / "__pycache__").mkdir()
            (root / "ctl" / "__pycache__" / "app.cpython-312.pyc").write_bytes(b"\0")
            self.assertEqual(stamps.control_plane_digest(root), before)

    def test_read_accepts_sha256sum_output_and_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stamp"
            self.assertEqual(stamps.read(path), "")
            path.write_text("abc  ctl/requirements.txt\n", encoding="utf-8")
            self.assertEqual(stamps.read(path), "abc")


class ChangeDetectionTests(unittest.TestCase):
    def test_changed_dashboard_sources_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _checkout(tmp)
            stamps.write(root / stamps.BUILD_STAMP, stamps.dashboard_digest(root))
            self.assertEqual(install_services._build_check(root)["state"], "ready")
            (root / "dashboard" / "src" / "main.tsx").write_text("changed\n", encoding="utf-8")
            self.assertEqual(install_services._build_check(root)["state"], "stale")


class NvidiaTests(unittest.TestCase):
    def test_no_gpu_needs_nothing(self):
        with patch.object(install_host, "_nvidia_gpu_ready", return_value=False):
            check = install_host._nvidia_toolkit_check({})
        self.assertEqual(check["state"], "not_needed")
        self.assertEqual(install_dispatch.fix_for_state("nvidia_toolkit", "not_needed"), "skip")

    def test_gpu_without_toolkit_installs_it(self):
        with (
            patch.object(install_host, "_nvidia_gpu_ready", return_value=True),
            patch.object(install_common, "_dpkg_present", return_value=False),
        ):
            self.assertEqual(install_host._nvidia_toolkit_check({})["state"], "missing")

    def test_install_configures_docker_and_never_touches_drivers(self):
        commands: list[list[str]] = []

        def privileged(argv, log, **_kwargs):
            commands.append(argv)
            return {"ok": True}

        ok = {"ok": True, "log": []}
        with (
            patch.object(actions, "fetch_url", return_value=ok | {"data": b"key"}),
            patch.object(actions, "write_root_bytes", return_value=ok) as write_key,
            patch.object(actions, "write_root_file", return_value=ok) as write_file,
            patch.object(actions, "apt_update", return_value=ok),
            patch.object(actions, "apt_install", return_value=ok) as apt_install,
            patch.object(actions.privilege, "run_privileged", side_effect=privileged),
        ):
            result = install_host.fix_nvidia_toolkit({}, {"log_fn": lambda _s: lambda _l: None})
        self.assertTrue(result["ok"])
        self.assertEqual(write_key.call_args.args[1], b"key")
        apt_install.assert_called_once_with(["nvidia-container-toolkit"], unittest.mock.ANY)
        self.assertIn("signed-by=/etc/apt/keyrings/nvidia-container-toolkit.asc", write_file.call_args.args[1])
        self.assertIn(["nvidia-ctk", "runtime", "configure", "--runtime=docker"], commands)
        self.assertFalse(any("driver" in " ".join(command) for command in commands))


class CoreImageTests(unittest.TestCase):
    def test_a_new_install_downloads_only_the_foundation(self):
        with patch("ctl.store.control_state.ControlState.runtime", return_value=None):
            names = {name for name, _image, _context in install_images.core_images()}
        self.assertTrue({"Authentik", "Vaultwarden"} <= names)
        self.assertFalse(names & {"Ollama", "LiteLLM", "FreeLLMAPI", "LibreChat", "Immich"})

    def test_installed_core_apps_are_included(self):
        control = Mock()
        control.installation.side_effect = lambda app_id: {"state": "running"} if app_id == "ollama" else None
        control.placed_on.return_value = None  # every app on the home machine
        with patch("ctl.store.control_state.ControlState.runtime", return_value=control):
            names = {name for name, _image, _context in install_images.core_images()}
        self.assertIn("Ollama", names)
        self.assertNotIn("LibreChat", names)

    def test_an_installed_app_needs_the_release_it_runs_not_the_repositorys(self):
        # A server updated past the repository's version once downloaded the older one again on every install.
        runs = app_releases.Release("99", {"ollama": "ollama/ollama:99@sha256:" + "a" * 64}, "cpu")
        control = Mock()
        control.installation.side_effect = lambda app_id: {"state": "running"} if app_id == "ollama" else None
        control.placed_on.return_value = None
        with (
            patch("ctl.store.control_state.ControlState.runtime", return_value=control),
            patch.object(
                app_releases, "installed", side_effect=lambda service, _root: runs if service.id == "ollama" else None
            ),
        ):
            found = [image for name, image, _context in install_images.core_images() if name == "Ollama"]
        self.assertEqual(found, list(runs.images.values()))

    def test_check_lists_what_is_still_downloading(self):
        with (
            patch("ctl.store.control_state.ControlState.runtime", return_value=None),
            patch.object(
                install_images, "_image_present", side_effect=lambda image, _context: "vaultwarden" not in image
            ),
        ):
            check = install_images._core_images_check({"root": install_common.ROOT})
        self.assertEqual(check["state"], "missing")
        self.assertIn("Vaultwarden", check["detail"])

    def test_failed_downloads_are_named(self):
        ctx = {"root": install_common.ROOT, "log_fn": lambda _s: lambda _l: None}
        with (
            patch.object(install_images, "_missing_images", return_value=[("Ollama", "ollama/ollama:1", None)]),
            patch.object(actions, "docker_cmd", return_value=(1, "network down")),
            patch.object(actions, "docker_pull", return_value=(124, "no progress")) as pull,
        ):
            result = install_images.fix_core_images({}, ctx)
        self.assertEqual(pull.call_args.kwargs["idle_timeout"], install_images.PULL_STALL_SECONDS)
        self.assertFalse(result["ok"])
        self.assertIn("ollama/ollama:1", result["error"])


class PhaseTests(unittest.TestCase):
    def test_every_step_belongs_to_exactly_one_phase_in_run_order(self):
        flat = [step_id for _title, ids in install_steps.PHASES for step_id in ids]
        self.assertEqual(flat, [step["id"] for step in install_steps.STEPS])


class TailscaleRerunTests(unittest.TestCase):
    ERROR = (
        "Error: changing settings via 'tailscale up' requires mentioning all\n"
        "non-default flags. To proceed, either re-run your command with --reset or\n"
        "use the command below to explicitly mention the current value of\n"
        "all non-default settings:\n\n"
        "\ttailscale up --hostname=mu3lab --timeout=2m0s --operator=me --exit-node=100.64.0.1\n"
    )

    def test_suggested_command_keeps_the_users_settings(self):
        self.assertEqual(
            install_tailscale._tailscale_suggested_up(self.ERROR),
            ["tailscale", "up", "--hostname=mu3lab", "--timeout=2m0s", "--operator=me", "--exit-node=100.64.0.1"],
        )

    def test_no_suggestion_for_other_output(self):
        self.assertEqual(
            install_tailscale._tailscale_suggested_up("To authenticate, visit: https://login.tailscale.com/a/x"), []
        )

    def test_join_restates_the_operator_and_retries_with_the_suggestion(self):
        calls: list[list[str]] = []

        def privileged(argv, log, **_kwargs):
            calls.append(argv)
            if len(calls) == 1:
                return {"ok": False, "output": self.ERROR}
            return {"ok": True, "output": ""}

        ctx = {"log_fn": lambda _s: lambda _l: None, "stopped": lambda: False}
        with (
            patch.object(privilege, "run_privileged", side_effect=privileged),
            patch.object(getpass, "getuser", return_value="me"),
            patch.object(install_tailscale, "_tailscale_auth_url", return_value=""),
            patch.object(install_tailscale, "_tailscale_pkg_check", return_value={"state": "ready"}),
        ):
            result = install_tailscale.fix_tailscale_join({}, ctx)
            ctx["_tailscale_join_state"]["thread"].join(2)
            result = install_tailscale.fix_tailscale_join({}, ctx)
        self.assertIn("--operator=me", calls[0])
        self.assertIn("--exit-node=100.64.0.1", calls[1])
        self.assertTrue(result["ok"])

    def test_successful_up_keeps_waiting_for_online_status_and_dns(self):
        ctx = {"log_fn": lambda _s: lambda _l: None, "stopped": lambda: False}
        with (
            patch.object(privilege, "run_privileged", return_value={"ok": True, "output": ""}),
            patch.object(install_tailscale, "_tailscale_auth_url", return_value=""),
            patch.object(install_tailscale, "_tailscale_pkg_check", return_value={"state": "unjoined"}),
        ):
            result = install_tailscale.fix_tailscale_join({}, ctx)
        self.assertTrue(result["waiting"])
        self.assertTrue(result["prompt"]["connection_pending"])


class AuthentikSetupScanTests(unittest.TestCase):
    def test_admin_account_is_not_reported_done_before_authentik_runs(self):
        with patch.object(install_identity, "_authentik_check", return_value={"status": "missing"}):
            check = install_identity.check_authentik_setup({})
        self.assertEqual(check["state"], "needs_user")
        self.assertIn("not running yet", check["detail"])


class ExpiredSessionTests(unittest.TestCase):
    def test_run_stops_before_any_step_without_administrator_access(self):
        job = install_runner.new_job()
        events: list[dict] = []
        with patch.object(privilege, "has_fresh_sudo", return_value=False):
            install_runner.run_job(job, {"emit": events.append, "stopped": lambda: False})
        self.assertEqual(job["status"], "failed")
        self.assertIn("./install.sh", job["error"])
        self.assertTrue(all(step["status"] == "pending" for step in job["steps"]))


class HostBaseTests(unittest.TestCase):
    def test_host_packages_never_delete_package_sources(self):
        ok = {"ok": True, "log": []}
        with (
            patch.object(install_common, "_dpkg_present", return_value=False),
            patch.object(install_common, "_repair_managed_apt_keys", return_value={"ok": True}),
            patch.object(privilege, "run_privileged", return_value={"ok": True}) as root,
            patch.object(actions, "apt_update", return_value=ok),
            patch.object(actions, "apt_install", return_value=ok),
        ):
            install_host.fix_host_base({}, {"log_fn": lambda _s: lambda _l: None})
        self.assertFalse([call for call in root.call_args_list if call.args[0][0] == "rm"])


if __name__ == "__main__":
    unittest.main()
