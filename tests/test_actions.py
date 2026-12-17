"""Mu3Lab :: tests/test_actions.py

WHAT: Tests for ctl/host/actions.py with the privilege layer mocked — no apt,
      systemctl, usermod, or docker ever runs. What's pinned: exact argv
      handed to elevation, terminal-fallback propagation, and the ok/changed
      envelope shape.
WHY:  Host mutations are the blast radius. Reviewing recorded argv in tests
      is how we audit "what would this run on my box" without running it.
RUN:  `.venv/bin/python -m unittest tests.test_actions -v`.
DEBUG: Patch target is `ctl.host.actions.privilege` (module attribute) so production
      code paths stay identical; only the elevation backend is fake.
"""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ctl.host import actions


def _silent(message: str) -> None:
    pass


def _privileged_ok(argv, log):
    log("$ sudo " + " ".join(argv))
    return {"ok": True, "rc": 0, "output": "ok"}


def _privileged_terminal(argv, log):
    return {"ok": False, "need_terminal": True, "terminal_command": "sudo " + " ".join(argv)}


class EnvelopeTests(unittest.TestCase):
    def test_ok_shape(self):
        result = actions._ok(["line"])
        self.assertEqual((result["ok"], result["changed"], result["log"]), (True, True, ["line"]))

    def test_fail_shape(self):
        result = actions._fail(["boom"])
        self.assertEqual((result["ok"], result["changed"]), (False, False))


class AptTests(unittest.TestCase):
    def test_install_argv(self):
        seen: list[list[str]] = []

        def fake(argv, log):
            seen.append(argv)
            return _privileged_ok(argv, log)

        with patch.object(actions.privilege, "run_privileged", fake):
            result = actions.apt_install(["docker-ce", "tailscale"], _silent)
        self.assertTrue(result["ok"])
        self.assertEqual(seen[0], ["apt-get", "install", "-y", "docker-ce", "tailscale"])

    def test_empty_list_rejected(self):
        result = actions.apt_install([], _silent)
        self.assertFalse(result["ok"])

    def test_terminal_propagates(self):
        with patch.object(actions.privilege, "run_privileged", _privileged_terminal):
            result = actions.apt_install(["docker-ce"], _silent)
        self.assertFalse(result["ok"])
        self.assertIn("terminal_command", result)
        self.assertIn("docker-ce", result["terminal_command"])


class SystemTests(unittest.TestCase):
    def test_enable_argv(self):
        seen: list[list[str]] = []

        def fake(argv, log):
            seen.append(argv)
            return _privileged_ok(argv, log)

        with patch.object(actions.privilege, "run_privileged", fake):
            result = actions.systemctl_enable_now("docker", _silent)
        self.assertTrue(result["ok"])
        self.assertEqual(seen[0], ["systemctl", "enable", "--now", "docker"])

    def test_usermod_append_only(self):
        # -aG (append) is load-bearing: without -a the user LOSES groups.
        seen: list[list[str]] = []

        def fake(argv, log):
            seen.append(argv)
            return _privileged_ok(argv, log)

        with patch.object(actions.privilege, "run_privileged", fake):
            actions.usermod_add_group("dak", "docker", _silent)
        self.assertEqual(seen[0], ["usermod", "-aG", "docker", "dak"])

    def test_group_created_only_when_missing(self):
        seen: list[list[str]] = []

        def fake(argv, log):
            seen.append(argv)
            return _privileged_ok(argv, log)

        with patch.object(actions.privilege, "run_privileged", fake), patch("grp.getgrnam", return_value=object()):
            self.assertFalse(actions.ensure_system_group("docker", _silent)["changed"])
        self.assertEqual(seen, [])
        with patch.object(actions.privilege, "run_privileged", fake), patch("grp.getgrnam", side_effect=KeyError):
            self.assertTrue(actions.ensure_system_group("docker", _silent)["changed"])
        self.assertEqual(seen, [["groupadd", "--system", "docker"]])

    def test_network_unprivileged(self):
        # Network creation must NOT go through elevation (relies on group
        # or the sg fallback inside docker_cmd, never pkexec/sudo).
        seen: list[list[str]] = []

        def fake(argv, timeout=300, env=None):
            seen.append(argv)
            return 0, "created"

        def _no_elevate(*args, **kwargs):
            raise AssertionError("must not elevate")

        with (
            patch.object(actions.privilege, "_exec", fake),
            patch.object(actions.privilege, "run_privileged", _no_elevate),
            patch("shutil.which", return_value="/usr/bin/sg"),
            patch("ctl.host.preflight._db_has_group", return_value=True),
        ):
            result = actions.docker_network_create("mu3lab_backend", _silent, internal=True)
        self.assertTrue(result["ok"])
        # Direct or sg-wrapped — but never elevated.
        flat = " ".join(seen[0])
        self.assertIn("docker", flat)
        self.assertIn("mu3lab_backend", flat)

    def test_docker_argv_bridges_a_session_that_predates_the_docker_group(self):
        # The user's systemd services start with the login session, so right
        # after install they lack the docker group until the next login.
        with (
            patch("os.getgroups", return_value=[]),
            patch("shutil.which", return_value="/usr/bin/sg"),
            patch("ctl.host.preflight._db_has_group", return_value=True),
        ):
            self.assertEqual(actions.docker_argv(["docker", "info"]), ["sg", "docker", "-c", "docker info"])

    def test_runtime_layout_keeps_secrets_root_only(self):
        seen: list[list[str]] = []

        def fake(argv, log):
            seen.append(argv)
            return {"ok": True}

        with patch.object(actions.privilege, "run_privileged", fake):
            result = actions.ensure_runtime_layout(Path("/srv/mu3lab"), "tester", _silent)
        self.assertTrue(result["ok"])
        self.assertIn(["install", "-d", "-m", "0700", "/srv/mu3lab/state"], seen)
        # Moving home swaps folders beside state/, so the operator's group may write in the root.
        self.assertIn(["install", "-d", "-m", "0770", "/srv/mu3lab"], seen)
        self.assertIn(["chown", "root:tester", "/srv/mu3lab"], seen)
        self.assertIn("/srv/mu3lab/state", seen[-1])

    def test_remove_root_file_uses_exact_path(self):
        seen: list[list[str]] = []

        def fake(argv, log):
            seen.append(argv)
            return _privileged_ok(argv, log)

        with patch.object(actions.privilege, "run_privileged", fake):
            result = actions.remove_root_file("/etc/apt/sources.list.d/docker.list", _silent)
        self.assertTrue(result["ok"])
        self.assertEqual(seen[0], ["rm", "-f", "/etc/apt/sources.list.d/docker.list"])


class DockerCmdTests(unittest.TestCase):
    """Selection contract for the docker choke point: live group → direct;
    DB-member-only → `sg docker -c`; neither → clean error, nothing runs."""

    def test_direct_with_live_group(self):
        seen: list = []

        def fake(argv, timeout=300, env=None):
            seen.append(argv)
            return 0, "ok"

        # Step 1 must run before Docker is installed.  Do not make this unit
        # test depend on the host's /etc/group (a fresh host has no docker
        # group yet).
        docker_gid = 4242
        with (
            patch.object(actions.privilege, "_exec", fake),
            patch("os.getgroups", return_value=[docker_gid]),
            patch("grp.getgrgid") as getgrgid,
        ):
            getgrgid.return_value.gr_name = "docker"
            rc, _ = actions.docker_cmd(["docker", "info"], _silent)
        self.assertEqual(rc, 0)
        self.assertEqual(seen[0][:2], ["docker", "info"])

    def test_sg_when_db_only(self):
        seen: list = []

        def fake(argv, timeout=300, env=None):
            seen.append(argv)
            return 0, "ok"

        with (
            patch.object(actions.privilege, "_exec", fake),
            patch("os.getgroups", return_value=[1000]),
            patch("shutil.which", return_value="/usr/bin/sg"),
            patch("ctl.host.preflight._db_has_group", return_value=True),
        ):
            rc, _ = actions.docker_cmd(["docker", "network", "create", "net with space"], _silent)
        self.assertEqual(rc, 0)
        # sg wrapper, single -c string, space-containing arg safely quoted.
        self.assertEqual(seen[0][:3], ["sg", "docker", "-c"])
        self.assertIn("net with space", seen[0][3])
        self.assertNotIn("sudo", seen[0])
        self.assertNotIn("pkexec", seen[0])

    def test_error_when_nowhere(self):
        with (
            patch("os.getgroups", return_value=[1000]),
            patch("shutil.which", return_value=None),
            patch("ctl.host.preflight._db_has_group", return_value=False),
        ):
            rc, out = actions.docker_cmd(["docker", "info"], _silent)
        self.assertNotEqual(rc, 0)
        self.assertIn("docker unavailable", out)

    def test_docker_config_isolated(self):
        # Worker/root-run docker must not poison ~/.docker for the user.
        seen: list = []

        def fake(argv, timeout=300, env=None):
            seen.append(env or {})
            return 0, "ok"

        with (
            patch.object(actions.privilege, "_exec", fake),
            patch("os.getgroups", return_value=[4242]),
            patch("grp.getgrgid") as getgrgid,
        ):
            getgrgid.return_value.gr_name = "docker"
            actions.docker_cmd(["docker", "info"], _silent)
        self.assertIn("DOCKER_CONFIG", seen[0])
        self.assertNotIn(".docker", seen[0]["DOCKER_CONFIG"].replace("mu3lab-docker-cfg", ""))


class DockerContextsTests(unittest.TestCase):
    """Mu3Lab's isolated Docker folder shares the person's contexts folder, so there is one copy."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.theirs = self.root / "person-docker"
        for item in (
            patch("tempfile.tempdir", str(self.root / "tmp")),
            patch.dict("os.environ", {"DOCKER_CONFIG": str(self.theirs)}),
        ):
            item.start()
            self.addCleanup(item.stop)
        (self.root / "tmp").mkdir()

    def config(self) -> Path:
        return Path(actions._docker_config_env()["DOCKER_CONFIG"])

    def test_the_contexts_folder_is_a_link_to_the_persons_own_and_is_made_private(self) -> None:
        config = self.config()
        self.assertTrue((config / "contexts").is_symlink())
        self.assertEqual((config / "contexts").resolve(), (self.theirs / "contexts").resolve())
        self.assertEqual(oct((self.theirs / "contexts").stat().st_mode & 0o777), "0o700")
        # A context made through Mu3Lab's folder is the person's: it is still there next time and in their listing.
        (config / "contexts" / "meta").mkdir()
        (config / "contexts" / "meta" / "abc").write_text("{}")
        self.assertEqual((self.theirs / "contexts" / "meta" / "abc").read_text(), "{}")

    def test_asking_again_changes_nothing(self) -> None:
        self.config()
        before = (self.root / "tmp").rglob("*")
        names = sorted(str(path) for path in before)
        self.config()
        self.assertEqual(sorted(str(path) for path in (self.root / "tmp").rglob("*")), names)

    def test_contexts_made_before_the_link_existed_are_moved_over(self) -> None:
        config = self.config()
        (config / "contexts").unlink()
        (config / "contexts" / "meta").mkdir(parents=True)
        (config / "contexts" / "meta" / "old").write_text("{}")
        self.config()
        self.assertTrue((config / "contexts").is_symlink())
        self.assertEqual((self.theirs / "contexts" / "meta" / "old").read_text(), "{}")

    def test_the_rest_of_the_folder_stays_apart_from_the_persons_own(self) -> None:
        config = self.config()
        (config / "config.json").write_text("{}")
        self.assertFalse((self.theirs / "config.json").exists())


class ComposeTests(unittest.TestCase):
    def test_down_removes_containers_without_volumes(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None):
            seen.append(argv)
            return 0, "removed"

        project = Path("/srv/mu3lab/projects/nextcloud")
        with patch.object(actions, "docker_cmd", fake):
            rc, _ = actions.compose_down(project, _silent)
        self.assertEqual(rc, 0)
        self.assertEqual(seen[0][-4:], ["--project-directory", str(project), "down", "--remove-orphans"])
        self.assertNotIn("--volumes", seen[0])

    def test_down_falls_back_to_project_name_when_the_file_cannot_be_read(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None):
            seen.append(argv)
            if len(seen) == 1:
                return 1, "error while interpolating services.agent.environment.KEY: required variable KEY is missing"
            return 0, "removed"

        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / "livekit"
            project.mkdir()
            (project / "docker-compose.yml").write_text("name: mu3lab-livekit\n\nservices: {}\n")
            with patch.object(actions, "docker_cmd", fake):
                rc, _ = actions.compose_down(project, _silent)
        self.assertEqual(rc, 0)
        self.assertEqual(seen[1], ["docker", "compose", "-p", "mu3lab-livekit", "down", "--remove-orphans"])

    def test_extra_compose_file_is_appended_after_base(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None):
            seen.append(argv)
            return 0, "ok"

        project = Path("/srv/mu3lab/projects/vaultwarden")
        with patch.object(actions, "docker_cmd", fake):
            actions.compose_up(project, _silent, extra_files=[project / "docker-compose.tailnet.yml"])
        self.assertEqual(
            seen[0],
            [
                "docker",
                "compose",
                "-f",
                "/srv/mu3lab/projects/vaultwarden/docker-compose.yml",
                "-f",
                "/srv/mu3lab/projects/vaultwarden/docker-compose.tailnet.yml",
                "--project-directory",
                "/srv/mu3lab/projects/vaultwarden",
                "up",
                "-d",
            ],
        )

    def test_wait_flags_are_explicit_and_reviewable(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None):
            seen.append(argv)
            return 0, "ok"

        project = Path("/srv/mu3lab/projects/authentik")
        with patch.object(actions, "docker_cmd", fake):
            actions.compose_up(project, _silent, wait_timeout=600)
        self.assertEqual(seen[0][-4:], ["-d", "--wait", "--wait-timeout", "600"])

    def test_up_rebuilds_source_built_images_only_when_asked(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None):
            seen.append(argv)
            return 0, "ok"

        project = Path("/srv/mu3lab/projects/livekit")
        with patch.object(actions, "docker_cmd", fake):
            actions.compose_up(project, _silent, recreate=True, build=True)
            actions.compose_up(project, _silent, recreate=True)
        self.assertEqual(seen[0][-3:], ["-d", "--force-recreate", "--build"])
        self.assertNotIn("--build", seen[1])

    def test_exec_uses_curated_project_and_never_a_shell(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None):
            seen.append(argv)
            return 0, "ok"

        project = Path("/srv/mu3lab/projects/ollama")
        with patch.object(actions, "docker_cmd", fake):
            rc, _ = actions.compose_exec(project, "ollama", ["ollama", "pull", "nomic-embed-text"], _silent)
        self.assertEqual(rc, 0)
        self.assertEqual(
            seen[0],
            [
                "docker",
                "compose",
                "-f",
                "/srv/mu3lab/projects/ollama/docker-compose.yml",
                "--project-directory",
                "/srv/mu3lab/projects/ollama",
                "exec",
                "-T",
                "ollama",
                "ollama",
                "pull",
                "nomic-embed-text",
            ],
        )

    def test_project_status_probe_uses_compose_label(self):
        seen: list[list[str]] = []

        def fake(argv, log, timeout=300, env=None, context=None):
            seen.append(argv)
            return 0, "server\tUp 5 seconds"

        with patch.object(actions, "docker_cmd", fake):
            rc, out = actions.docker_container_statuses("authentik")
        self.assertEqual(rc, 0)
        self.assertIn("label=com.docker.compose.project=authentik", seen[0])
        self.assertIn("Up", out)


if __name__ == "__main__":
    unittest.main()


class StreamingTests(unittest.TestCase):
    """R35: a cancelled job must not abandon a running Docker command."""

    def test_interrupting_log_lets_the_command_finish_and_reraises(self):
        import tempfile

        from ctl.host import job_guard

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "finished"
            child = [
                sys.executable,
                "-c",
                f"import time; print('pulling', flush=True); time.sleep(0.5); open({str(marker)!r}, 'w').write('x')",
            ]
            seen = []

            def log(line):
                seen.append(line)
                if line == "pulling":
                    raise job_guard.JobInterrupted(job_guard.CANCELLED)

            with (
                patch("ctl.host.actions._docker_invocation", return_value=child),
                self.assertRaises(job_guard.JobInterrupted),
            ):
                actions.docker_cmd_stream(["docker", "pull", "x"], log, timeout=10)
            self.assertTrue(marker.exists())
        self.assertEqual(seen, ["$ docker pull x", "pulling"])

    def test_stream_timeout_reports_124(self):
        child = [sys.executable, "-c", "import time; time.sleep(30)"]
        with patch("ctl.host.actions._docker_invocation", return_value=child):
            self.assertEqual(actions.docker_cmd_stream(["docker", "pull", "x"], _silent, timeout=1)[0], 124)
