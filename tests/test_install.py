"""Mu3Lab :: tests/test_install.py

WHAT: Tests for ctl/install/ dispatch WITHOUT touching the host: the pure
      state→fix mapping, plus fix functions with mocked actions asserting
      that each state triggers EXACTLY its remedy (daemon_down starts but
      never reinstalls; ready touches nothing).
WHY:  "Remediate precisely, never reinstall" is the core promise of card ③.
      These tests are the executable proof: wrong remedy = red test.
RUN:  `.venv/bin/python -m unittest tests.test_install -v`.
DEBUG: Patch target is `ctl.install.actions` attributes (module looked up at
      call time, so production code paths stay identical).
"""

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ctl.host.runtime import RuntimePaths
from ctl.install import common as install_common
from ctl.install import dispatch as install_dispatch
from ctl.install import host as install_host
from ctl.install import identity as install_identity
from ctl.install import images as install_images
from ctl.install import ingress as install_ingress
from ctl.install import runner as install_runner
from ctl.install import services as install_services
from ctl.install import steps as install_steps
from ctl.install import tailscale as install_tailscale


def _ctx(log=None, inputs=None):
    lines: list[str] = []
    return {
        "root": Path("/nonexistent"),
        "log_fn": lambda step: lines.append,
        "inputs": inputs or {},
        "wait_input": lambda step: {},
        "stopped": lambda: False,
        "lines": lines,
    }


def _ok(*args, **kwargs):
    return {"ok": True, "changed": kwargs.get("changed", True), "log": []}


class DispatchTests(unittest.TestCase):
    def test_serve_check_accepts_standard_https_without_explicit_port(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "https://mu3lab.example.ts.net (tailnet only)\n"
            result = install_tailscale._serve_port_check("443")
        self.assertEqual(result["state"], "ready")

    def test_serve_check_requires_explicit_nonstandard_port(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "https://mu3lab.example.ts.net (tailnet only)\n"
            result = install_tailscale._serve_port_check("8444")
        self.assertEqual(result["state"], "unshared")

    def test_every_state_maps(self):
        # Every dispatchable (step, state) pair resolves; typos surface as
        # "unknown" instead of silently skipping.
        for (step, state), fix in install_dispatch.DISPATCH.items():
            self.assertEqual(install_dispatch.fix_for_state(step, state), fix)

    def test_unknown_state(self):
        self.assertEqual(install_dispatch.fix_for_state("docker", "nope"), "unknown")

    def test_ready_always_skips(self):
        for step in ("host_base", "docker", "tailscale_pkg", "caddy"):
            self.assertEqual(install_dispatch.fix_for_state(step, "ready"), "skip")

    def test_steps_have_check_and_fix(self):
        # Every STEPS entry is runnable by run_job: id unique, check+fix set.
        ids = [meta["id"] for meta in install_steps.STEPS]
        self.assertEqual(len(ids), len(set(ids)))
        for meta in install_steps.STEPS:
            self.assertTrue(callable(meta["check"]), meta["id"])
            self.assertTrue(callable(meta["fix"]), meta["id"])

    def test_job_matches_steps(self):
        job = install_runner.new_job()
        self.assertEqual([s["id"] for s in job["steps"]], [m["id"] for m in install_steps.STEPS])
        for step in job["steps"]:
            self.assertEqual(step["status"], "pending")

    def test_runtime_layout_check_uses_persistent_root_not_checkout(self):
        step = next(meta for meta in install_steps.STEPS if meta["id"] == "runtime_layout")
        with patch("ctl.install.host._runtime_layout_check", return_value={"state": "ready"}) as check:
            step["check"](_ctx())
        self.assertEqual(check.call_args.args[0], RuntimePaths().root)

    def test_tailscale_serve_uses_privilege_boundary(self):
        with patch("ctl.host.actions.tailscale_serve", return_value={"ok": True}) as run:
            result = install_tailscale.fix_serve({}, _ctx())
        self.assertTrue(result["ok"])
        run.assert_called_once_with(8446, 19460, unittest.mock.ANY)

    def test_tailscale_operator_check_skips_when_persisted(self):
        output = '{"OperatorUser":"dak"}'
        with (
            patch("getpass.getuser", return_value="dak"),
            patch("ctl.host.actions.privilege._exec", return_value=(0, output)),
        ):
            result = install_tailscale._tailscale_operator_check(_ctx())
        self.assertEqual(result["state"], "ready")

    def test_tailscale_operator_fix_sets_user_once(self):
        with (
            patch("getpass.getuser", return_value="dak"),
            patch("ctl.host.privilege.run_privileged", return_value={"ok": True}) as run,
        ):
            result = install_tailscale.fix_tailscale_operator({}, _ctx())
        self.assertTrue(result["ok"])
        self.assertEqual(run.call_args.args[0], ["tailscale", "set", "--operator=dak"])
        self.assertEqual(run.call_args.kwargs["timeout"], 60)

    def test_service_check_names_a_failed_worker_without_blaming_dashboard(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            unit_dir = home / ".config" / "systemd" / "user"
            unit_dir.mkdir(parents=True)
            for unit in install_services.RENDERED_UNITS:
                (unit_dir / unit).touch()
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("ctl.install.services._rendered_unit", return_value=""),
                patch("ctl.bootstrap.stamps.read", return_value="current"),
                patch("ctl.bootstrap.stamps.control_plane_digest", return_value="current"),
                patch("ctl.install.services._user_service_active", side_effect=(True, False)),
            ):
                check = install_services._service_check(Path("/unused"))
        self.assertEqual(check["state"], "inactive")
        self.assertIn("dashboard is running", check["detail"])
        self.assertIn("workflow worker", check["detail"])

    def test_service_check_restarts_after_a_code_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            unit_dir = home / ".config" / "systemd" / "user"
            unit_dir.mkdir(parents=True)
            for unit in install_services.RENDERED_UNITS:
                (unit_dir / unit).touch()
            with (
                patch("pathlib.Path.home", return_value=home),
                patch("ctl.install.services._rendered_unit", return_value=""),
                patch("ctl.bootstrap.stamps.read", return_value="old"),
                patch("ctl.bootstrap.stamps.control_plane_digest", return_value="new"),
            ):
                check = install_services._service_check(Path("/unused"))
        self.assertEqual(check["state"], "outdated")
        self.assertEqual(install_dispatch.fix_for_state("service", "outdated"), "restart_service")


class VaultwardenDomainTests(unittest.TestCase):
    def test_local_compose_omits_domain(self):
        compose = (Path(__file__).resolve().parents[1] / "apps" / "vaultwarden" / "docker-compose.yml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("DOMAIN:", compose)

    def test_tailnet_domain_requires_magicdns_and_https(self):
        self.assertEqual(
            install_identity.vaultwarden_tailnet_domain("mu3lab-1.example.ts.net."),
            "https://mu3lab-1.example.ts.net:8443",
        )
        self.assertEqual(install_identity.vaultwarden_tailnet_domain("mu3lab.local"), "")
        self.assertEqual(install_identity.vaultwarden_tailnet_domain("https://bad.ts.net"), "")

    def test_private_route_applies_tailnet_override(self):
        ctx = _ctx()
        with (
            patch("ctl.install.identity._tailscale_dns_name_for_install", return_value="mu3lab-1.example.ts.net"),
            patch("ctl.host.actions.compose_up", return_value=(0, "started")) as up,
            patch("ctl.host.privilege.run_privileged", return_value={"ok": True}),
        ):
            result = install_tailscale.fix_vaultwarden_serve({}, ctx)
        self.assertTrue(result["ok"])
        self.assertEqual(up.call_args.kwargs["env"]["VAULTWARDEN_DOMAIN"], "https://mu3lab-1.example.ts.net:8443")
        self.assertEqual(
            up.call_args.kwargs["extra_files"], [Path("/nonexistent/apps/vaultwarden/docker-compose.tailnet.yml")]
        )


class DockerFixTests(unittest.TestCase):
    def _check(self, state):
        return {"name": "docker", "status": "missing", "detail": state, "action": "", "state": state, "blocking": False}

    def test_down_starts_never_reinstalls(self):
        with (
            patch("ctl.host.actions.systemctl_enable_now", return_value=_ok()) as start,
            patch("ctl.host.actions.apt_install") as apt,
            patch("ctl.host.actions.ensure_system_group", return_value=_ok(changed=False)),
            patch("ctl.host.actions.usermod_add_group", return_value=_ok()),
        ):
            result = install_host.fix_docker(self._check("daemon_down"), _ctx())
        self.assertTrue(result.get("ok"))
        start.assert_called_once()
        apt.assert_not_called()

    def test_networks_only_creates_missing(self):
        # Networks are a DEDICATED step now (fix_networks_router): only the
        # missing ones get created, and liveness is someone else's job.
        # Live group is stubbed (never the test box's real groups).
        created: list[str] = []

        def fake_net(name, log, internal=False):
            created.append(name)
            return _ok()

        import types as _types

        fake_grp = _types.SimpleNamespace(gr_name="docker")
        with (
            patch("ctl.host.actions.docker_network_create", side_effect=fake_net),
            patch("ctl.host.actions.privilege") as priv,
            patch("ctl.install.host.preflight") as _pre,
            patch("os.getgroups", return_value=[999]),
            patch("grp.getgrgid", return_value=fake_grp),
        ):
            _pre.MU3LAB_NETWORKS = ["mu3lab_frontend", "mu3lab_backend"]
            # frontend present, backend missing: only backend gets created.
            priv._exec.side_effect = lambda argv, **kw: (0, "") if argv[-1] == "mu3lab_frontend" else (1, "")
            result = install_host.fix_networks_router(self._check("missing"), _ctx())
        self.assertTrue(result.get("ok"))
        self.assertEqual(created, ["mu3lab_backend"])

    def test_group_ensures_membership_defers_liveness(self):
        # fix_docker ensures membership but NEVER judges liveness (that's the
        # checkpoint's job): no waiting here, just ok.
        with (
            patch("ctl.host.actions.ensure_system_group", return_value=_ok(changed=False)),
            patch("ctl.host.actions.systemctl_restart") as restart,
            patch("ctl.host.actions.usermod_add_group", return_value=_ok()) as mod,
        ):
            result = install_host.fix_docker(self._check("no_group"), _ctx())
        self.assertTrue(result.get("ok"))
        self.assertIsNone(result.get("waiting"))
        mod.assert_called_once()
        restart.assert_not_called()

    def test_recreates_deleted_docker_group(self):
        # REGRESSION: an uninstall deleted the docker group but left Docker
        # installed; usermod then failed ("group 'docker' does not exist") and
        # docker.socket couldn't start. Recreate the group, restart the socket.
        calls: list[str] = []
        with (
            patch(
                "ctl.host.actions.ensure_system_group",
                side_effect=lambda g, log: calls.append("groupadd") or _ok(changed=True),
            ),
            patch(
                "ctl.host.actions.systemctl_restart",
                side_effect=lambda units, log: calls.append("restart") or _ok(),
            ) as restart,
            patch(
                "ctl.host.actions.usermod_add_group",
                side_effect=lambda u, g, log: calls.append("usermod") or _ok(),
            ),
        ):
            result = install_host.fix_docker(self._check("no_group"), _ctx())
        self.assertTrue(result.get("ok"))
        self.assertEqual(calls, ["groupadd", "restart", "usermod"])
        self.assertEqual(restart.call_args[0][0], ["docker.socket", "docker.service"])

    def test_probe_distinguishes_denied_from_down(
        self,
    ):  # REGRESSION: the install-side probe once discarded docker-info
        # stderr, misreading "permission denied" as a dead daemon (which then
        # failed verify after a pointless start). It must mirror run_all().
        def fake_exec(argv, timeout=300):
            if argv[:2] == ["docker", "info"]:
                return 1, "permission denied while trying to connect"
            if argv[:2] == ["systemctl", "is-active"]:
                return 0, "active"
            return 1, ""

        import shutil as _sh

        with (
            patch("ctl.host.actions.privilege") as priv,
            patch.object(_sh, "which", return_value="/usr/bin/docker"),
            patch("ctl.host.preflight._db_has_group", return_value=False),
        ):
            priv._exec.side_effect = fake_exec
            check = install_host._docker_check(_ctx())
        self.assertEqual(check["state"], "no_access")

    def test_verify_tolerates_downstream_states(self):
        meta = next(m for m in install_steps.STEPS if m["id"] == "docker")
        for state in ("ready", "no_group", "no_networks", "no_access"):
            self.assertIn(state, meta["verify_ok_states"])
        self.assertNotIn("daemon_down", meta["verify_ok_states"])


class CaddyFixTests(unittest.TestCase):
    """`compose up -d` returns at container START, not when Caddy listens:
    the fix must poll the port (the live failure), not declare victory."""

    def _ctx(self, root):
        return {
            "root": root,
            "log_fn": lambda step: lambda line: None,
            "inputs": {},
            "wait_input": lambda step: {},
            "stopped": lambda: False,
        }

    def _projdir(self, root):
        projdir = root / "apps" / "ingress"
        projdir.mkdir(parents=True)
        (projdir / "docker-compose.yml").touch()
        source = Path(__file__).resolve().parents[1] / "apps/ingress"
        for name in ("Caddyfile", "Caddyfile.authenticated"):
            (projdir / name).write_text((source / name).read_text())
        from ctl.store.env_secrets import ensure_platform_tokens

        ensure_platform_tokens(token_factory=lambda: "test-only-token")
        return projdir

    def test_waits_for_port(self):
        import tempfile
        import urllib.request as _url

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._projdir(root)
            calls = {"n": 0}
            requests = []

            class FakeResp:
                status = 204

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class FakeOpener:
                def open(self, request, timeout=3):
                    requests.append(request)
                    return FakeResp()

            with (
                patch("ctl.host.actions.compose_up", return_value=(0, "up")),
                patch(
                    "ctl.install.common._tcp_open",
                    side_effect=lambda port: calls.__setitem__("n", calls["n"] + 1) or calls["n"] >= 2,
                ),
                patch.object(_url, "build_opener", return_value=FakeOpener()),
            ):
                result = install_ingress.fix_caddy({"state": "down"}, self._ctx(root))
            self.assertTrue(result.get("ok"))
            self.assertGreaterEqual(calls["n"], 2)
            self.assertTrue(requests[0].full_url.endswith(install_common.CADDY_HEALTH_PATH))

    def test_times_out_honestly(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._projdir(root)
            with (
                patch("ctl.host.actions.compose_up", return_value=(0, "up")),
                patch("ctl.install.common._tcp_open", return_value=False),
                patch("time.sleep", return_value=None),
            ):
                result = install_ingress.fix_caddy({"state": "down"}, self._ctx(root))
            self.assertFalse(result.get("ok"))
            self.assertIn("19460", result.get("error", ""))


class AuthentikReadinessTests(unittest.TestCase):
    """First boot is long but normal; transient HTTP resets must not fail it."""

    def test_connection_reset_is_retried_until_ready(self):
        events: list[dict] = []
        ctx = _ctx()
        ctx["progress"] = lambda step, update: events.append(update)
        checks = iter(
            [
                {"status": "missing", "state": "down", "detail": "Connection reset by peer"},
                {"status": "missing", "state": "down", "detail": "Connection refused"},
                {"status": "ok", "state": "ready", "detail": "healthy"},
            ]
        )
        containers = [
            [
                {"name": "mu3lab-authentik-server-1", "status": "Up 1 minute (health: starting)"},
                {"name": "mu3lab-authentik-worker-1", "status": "Up 1 minute (healthy)"},
            ]
        ]
        with (
            patch("ctl.install.identity._authentik_check", side_effect=lambda ctx: next(checks)),
            patch("ctl.install.identity._authentik_containers", side_effect=containers * 3),
            patch("time.sleep", return_value=None),
        ):
            result = install_identity._authentik_readiness(ctx, {"id": "authentik"})
        self.assertTrue(result["ok"])
        self.assertTrue(any(e["phase"] == "ready" for e in events))
        self.assertTrue(any("Connection reset" in e["activity"] for e in events))

    def test_exited_container_fails_with_actionable_reason(self):
        with patch(
            "ctl.install.identity._authentik_containers",
            return_value=[{"name": "mu3lab-authentik-server-1", "status": "Exited (1)"}],
        ):
            result = install_identity._authentik_readiness(_ctx(), {"id": "authentik"})
        self.assertFalse(result["ok"])
        self.assertIn("exited", result["error"].lower())

    def test_first_start_uses_compose_health_wait(self):
        ctx = _ctx()
        ctx["progress"] = lambda step, update: None
        ctx["account"] = lambda: {"email": "owner@example.test", "name": "Owner", "password": "test-password"}
        env_file = Path("/tmp/authentik.env")
        with (
            patch("ctl.install.identity._tailscale_dns_name_for_install", return_value="mu3lab.example.ts.net"),
            patch("ctl.install.identity._authentik_containers", return_value=[]),
            patch("ctl.host.actions.compose_up", return_value=(0, "started")) as up,
            patch("time.sleep", return_value=None),
            # fix_authentik imports secrets and the blueprint writer locally
            # to avoid bootstrap-time dependency cycles.
            patch("ctl.install.identity.ensure_authentik_env", return_value=(env_file, [])),
            patch(
                "ctl.lifecycle.compose_settings.read_runtime_env",
                return_value={"AUTHENTIK_POSTGRESQL__PASSWORD": "test-db"},
            ),
        ):
            result = install_identity.fix_authentik({"state": "down"}, ctx)
        self.assertTrue(result["ok"])
        self.assertEqual(up.call_args.kwargs["wait_timeout"], install_common.AUTHENTIK_READINESS_TIMEOUT)

    def test_dashboard_probe_rejects_localhost_auth_redirect(self):
        host = "mu3lab.example.ts.net"
        self.assertTrue(
            install_ingress._authentik_redirect_is_expected(f"https://{host}/application/o/authorize/", host)
        )
        self.assertFalse(
            install_ingress._authentik_redirect_is_expected("http://localhost/application/o/authorize/", host)
        )
        self.assertFalse(
            install_ingress._authentik_redirect_is_expected(f"https://{host}:8444/application/o/authorize/", host)
        )


class VaultwardenReadinessTests(unittest.TestCase):
    """Container start must not be mistaken for Rocket application readiness."""

    def test_connection_reset_is_retried_until_ready(self):
        events: list[dict] = []
        ctx = _ctx()
        ctx["progress"] = lambda step, update: events.append(update)
        checks = iter(
            [
                {"status": "missing", "state": "down", "detail": "Connection reset by peer"},
                {"status": "ok", "state": "ready", "detail": "healthy"},
            ]
        )
        with (
            patch("ctl.install.identity._vaultwarden_check", side_effect=lambda ctx: next(checks)),
            patch("time.sleep", return_value=None),
        ):
            result = install_common._compose_readiness(
                ctx, {"id": "vaultwarden"}, lambda: install_identity._vaultwarden_check(ctx), "Vaultwarden", 60
            )
        self.assertTrue(result["ok"])
        self.assertTrue(any("Connection reset" in e["activity"] for e in events))
        self.assertTrue(any(e["phase"] == "ready" for e in events))

    def test_a_running_vault_on_an_older_image_is_updated(self):
        wanted = "vaultwarden/server:1.37.3-alpine@sha256:abc"
        answers = {
            "config": (0, wanted + "\n"),
            "ps": (0, "c0ffee\n"),
            "inspect": (0, "vaultwarden/server:1.34.3-alpine\n"),
        }

        def docker(argv, _log, timeout=0):
            return next(answer for word, answer in answers.items() if word in argv)

        ctx = {**_ctx(), "root": Path(".")}
        healthy = {"status": "ok", "state": "ready", "detail": "healthy"}
        with (
            patch("ctl.install.common._compose_health", return_value=healthy),
            patch("ctl.host.actions.docker_cmd", side_effect=docker),
        ):
            self.assertEqual(install_identity._vaultwarden_check(ctx)["state"], "outdated")
            answers["inspect"] = (0, wanted + "\n")
            self.assertEqual(install_identity._vaultwarden_check(ctx)["state"], "ready")
            # If Docker cannot answer, a healthy vault is left alone.
            answers["ps"] = (1, "permission denied")
            self.assertEqual(install_identity._vaultwarden_check(ctx)["state"], "ready")
        self.assertEqual(install_dispatch.DISPATCH[("vaultwarden", "outdated")], "vaultwarden_up")

    def test_account_check_requires_a_real_local_user(self):
        import sqlite3
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data" / "vaultwarden"
            data.mkdir(parents=True)
            database = data / "db.sqlite3"
            connection = sqlite3.connect(database)
            connection.execute("CREATE TABLE users (id INTEGER)")
            connection.commit()
            connection.close()
            fake_paths = type("Paths", (), {"data": Path(tmp) / "data"})()
            with patch("ctl.install.identity.RuntimePaths", return_value=fake_paths):
                self.assertFalse(install_identity._vaultwarden_account_exists())
                connection = sqlite3.connect(database)
                connection.execute("INSERT INTO users VALUES (1)")
                connection.commit()
                connection.close()
                self.assertTrue(install_identity._vaultwarden_account_exists())


class WorkspaceStepTests(unittest.TestCase):
    def _ctx(self, root):
        return {
            "root": root,
            "log_fn": lambda step: lambda line: None,
            "inputs": {},
            "wait_input": lambda step: {},
            "stopped": lambda: False,
        }

    def test_build_stale_rebuilds(self):
        import tempfile
        import time
        from unittest.mock import patch as _patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dash = root / "dashboard"
            (dash / "src").mkdir(parents=True)
            (dash / "src" / "a.tsx").touch()
            (dash / "dist").mkdir(parents=True)
            (dash / "dist" / "index.html").touch()
            # Make src NEWER than dist → stale.
            now = time.time()
            import os as _os

            _os.utime(dash / "dist" / "index.html", (now - 100, now - 100))
            check = install_services._build_check(root)
            self.assertEqual(check["state"], "stale")
            with _patch("ctl.updates.dashboard_build.actions.docker_cmd_stream", return_value=(0, "built")) as run:
                result = install_services.fix_dashboard_build(check, self._ctx(root))
            self.assertTrue(result.get("ok"))
            run.assert_called_once()  # build only, no npm ci

    def test_src_missing_fails_plainly(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            check = install_services._src_check(Path(tmp))
            self.assertEqual(check["status"], "fail")
            result = install_services.fix_dashboard_src(check, self._ctx(Path(tmp)))
            self.assertFalse(result.get("ok"))

    def test_step_order(self):
        # Questions first: the Tailscale approval happens before the long
        # downloads; Vaultwarden is published only after its owner exists.
        ids = [m["id"] for m in install_steps.STEPS]
        self.assertLess(ids.index("host_base"), ids.index("tailscale_pkg"))
        self.assertLess(ids.index("tailscale_join"), ids.index("docker"))
        self.assertLess(ids.index("tailscale_join"), ids.index("dashboard_build"))
        self.assertLess(ids.index("runtime_layout"), ids.index("root_env"))
        self.assertLess(ids.index("runtime_layout"), ids.index("service"))
        self.assertLess(ids.index("docker_networks"), ids.index("dashboard_build"))
        self.assertLess(ids.index("docker"), ids.index("docker_address_pools"))
        self.assertLess(ids.index("docker_address_pools"), ids.index("docker_networks"))
        self.assertLess(ids.index("docker_networks"), ids.index("caddy"))
        self.assertLess(ids.index("caddy"), ids.index("vaultwarden"))
        self.assertLess(ids.index("vaultwarden"), ids.index("vaultwarden_setup"))
        self.assertLess(ids.index("vaultwarden_setup"), ids.index("vaultwarden_serve"))
        self.assertLess(ids.index("tailscale_operator"), ids.index("tailscale_join"))
        self.assertLess(ids.index("tailscale_join"), ids.index("vaultwarden_serve"))
        self.assertLess(ids.index("vaultwarden_serve"), ids.index("authentik"))
        self.assertLess(ids.index("authentik_setup"), ids.index("dashboard_protection"))
        self.assertLess(ids.index("dashboard_protection"), ids.index("serve"))

    def test_pkg_verify_tolerates_unjoined(self):
        # Installing must not flunk itself on the NEXT step's job.
        meta = next(m for m in install_steps.STEPS if m["id"] == "tailscale_pkg")
        self.assertIn("unjoined", meta["verify_ok_states"])
        meta = next(m for m in install_steps.STEPS if m["id"] == "docker")
        self.assertIn("no_access", meta["verify_ok_states"])

    def test_join_prompt_guides(self):
        prompt = install_tailscale._join_prompt("https://login.example/abc")
        self.assertEqual(prompt["kind"], "tailscale_login")
        for needle in ("approve this computer", "https://login.example/abc", "open_tailscale_login.sh"):
            self.assertIn(needle, prompt["body"] + prompt.get("login_url", "") + prompt.get("terminal_command", ""))
        self.assertNotIn("keys_url", prompt)
        self.assertEqual(prompt["login_url"], "https://login.example/abc")

    def test_join_prompt_keeps_copyable_fallback_command(self):
        prompt = install_tailscale._join_prompt("")
        self.assertFalse(prompt["login_url"])
        self.assertEqual(prompt["terminal_command"], "./tools/open_tailscale_login.sh")

    def test_tailscale_join_uses_elevation_worker_and_opens_url(self):
        with (
            patch(
                "ctl.host.privilege.run_privileged",
                return_value={"ok": True, "output": "To authenticate, visit: https://login.tailscale.com/a/abc123"},
            ) as run,
            patch("webbrowser.open", return_value=True) as opened,
            patch("getpass.getuser", return_value="dak"),
        ):
            result = install_tailscale.fix_tailscale_join({"state": "unjoined"}, self._ctx(Path("/nonexistent")))
        run.assert_called_once_with(
            ["tailscale", "up", "--hostname=mu3lab", "--operator=dak", "--timeout=1200s"],
            unittest.mock.ANY,
            timeout=1260,
        )
        opened.assert_called_once_with("https://login.tailscale.com/a/abc123", new=2)
        self.assertTrue(result["waiting"])
        self.assertEqual(result["prompt"]["login_url"], "https://login.tailscale.com/a/abc123")

    def test_tailscale_join_reads_pending_url_from_local_status(self):
        status = type(
            "Proc",
            (),
            {
                "returncode": 0,
                "stdout": '{"AuthURL":"https://login.tailscale.com/a/from-status"}',
            },
        )()
        with (
            patch("ctl.host.privilege.run_privileged", return_value={"ok": False, "output": "timeout waiting"}),
            patch("subprocess.run", return_value=status) as status_run,
            patch("webbrowser.open", return_value=True),
        ):
            result = install_tailscale.fix_tailscale_join({"state": "unjoined"}, self._ctx(Path("/nonexistent")))
        status_run.assert_called_once_with(
            ["tailscale", "status", "--json"], capture_output=True, text=True, timeout=10
        )
        self.assertEqual(result["prompt"]["login_url"], "https://login.tailscale.com/a/from-status")

    def test_tailscale_join_polls_status_before_cli_timeout(self):
        # A real tailscale up can stay alive while the browser approval is
        # pending.  The installer must surface AuthURL without waiting for
        # the full 120-second CLI timeout.
        class PendingThread:
            def __init__(self, target, **_kwargs):
                self._target = target
                self._alive = True

            def start(self):
                self._alive = True

            def join(self, timeout=None):
                return None

            def is_alive(self):
                return self._alive

        with (
            patch("threading.Thread", PendingThread),
            patch("ctl.install.tailscale._tailscale_auth_url", return_value="https://login.tailscale.com/a/live"),
            patch("webbrowser.open", return_value=True) as opened,
        ):
            result = install_tailscale.fix_tailscale_join({"state": "unjoined"}, self._ctx(Path("/nonexistent")))
        self.assertTrue(result["waiting"])
        self.assertEqual(result["prompt"]["login_url"], "https://login.tailscale.com/a/live")
        opened.assert_called_once_with("https://login.tailscale.com/a/live", new=2)

    def test_tailscale_key_url_shape(self):
        # Slash-separated or it 404s (verified live against pkgs.tailscale.com
        # after the dotted form failed a real install). Never trust memory.
        self.assertEqual(
            install_common.tailscale_key_url("ubuntu", "noble"), "https://pkgs.tailscale.com/stable/ubuntu/noble.gpg"
        )
        self.assertEqual(
            install_common.tailscale_key_url("linuxmint", "noble"), "https://pkgs.tailscale.com/stable/ubuntu/noble.gpg"
        )
        self.assertEqual(
            install_common.tailscale_key_url("debian", "bookworm"),
            "https://pkgs.tailscale.com/stable/debian/bookworm.gpg",
        )


class DockerSessionTests(unittest.TestCase):
    """A stale bootstrap process continues via the Docker group safely."""

    def _ctx(self):
        return {
            "root": Path("/nonexistent"),
            "log_fn": lambda step: lambda line: None,
            "inputs": {},
            "wait_input": lambda step: {},
            "stopped": lambda: False,
        }

    def test_stale_bootstrap_has_no_wait_step(self):
        ids = [m["id"] for m in install_steps.STEPS]
        self.assertNotIn("docker_session", ids)
        self.assertEqual(install_dispatch.fix_for_state("docker", "stale_login"), "docker_group")

    def test_networks_denied_proceeds(self):
        # denied probes no longer fail: fix_networks runs through docker_cmd
        # (sg when needed). Only a genuinely dead daemon fails.
        # (sg when needed). Only a genuinely dead daemon fails.
        check = {
            "name": "docker_networks",
            "status": "missing",
            "detail": "x",
            "action": "y",
            "state": "denied",
            "blocking": False,
        }
        created: list[str] = []

        def fake_cmd(argv, log, timeout=300):
            created.append(" ".join(argv))
            return 0, "created"

        with (
            unittest.mock.patch("ctl.host.actions.docker_cmd", side_effect=fake_cmd),
            unittest.mock.patch("ctl.install.host.preflight") as _pre,
        ):
            _pre.MU3LAB_NETWORKS = ["mu3lab_backend"]
            result = install_host.fix_networks_router(check, self._ctx())
        self.assertTrue(result.get("ok"))
        self.assertTrue(any("mu3lab_backend" in cmd for cmd in created))

    def test_verify_uses_sg_path(self):
        # REGRESSION (the incident): fix ran through sg successfully while
        # verify probed the raw socket → red on existing networks. The check
        # must use docker_cmd (sg-aware) like the fix does.
        def fake_cmd(argv, log=None, timeout=300):
            joined = " ".join(argv)
            if "network inspect" in joined:
                return 0, "exists"  # all present via sg
            if argv[:2] == ["docker", "info"]:
                return 0, "ok"
            return 0, ""

        with unittest.mock.patch("ctl.host.actions.docker_cmd", side_effect=fake_cmd):
            check = install_host._networks_check(self._ctx())
        self.assertEqual((check["status"], check["state"]), ("ok", "ready"))

    def test_full_dispatch_coverage(self):  # Every state any step check can emit must map to a real fix.
        states = {
            "host_base": ["missing", "ready"],
            "host_supported": ["unsupported", "ready"],
            "nvidia_toolkit": ["not_needed", "missing", "ready"],
            "core_images": ["missing", "ready"],
            "dashboard_src": ["missing", "ready"],
            "dashboard_build": ["stale", "ready"],
            "root_env": ["missing", "ready"],
            "runtime_layout": ["missing", "ready"],
            "service": ["no_unit", "outdated", "inactive", "unhealthy", "ready"],
            "docker": [
                "absent",
                "daemon_down",
                "unverified",
                "old_engine",
                "no_compose",
                "no_access",
                "stale_login",
                "no_group",
                "no_networks",
                "ready",
            ],
            "tailscale_pkg": ["absent", "daemon_down", "unjoined", "ready"],
            "tailscale_join": ["unjoined", "ready"],
            "serve": ["unshared", "ready"],
            "docker_address_pools": ["missing", "ready"],
            "docker_networks": ["missing", "denied", "ready"],
            "caddy": ["down", "ready"],
            "vaultwarden": ["down", "ready"],
            "vaultwarden_setup": ["needs_user", "ready"],
            "tailscale_operator": ["missing", "ready"],
            "vaultwarden_serve": ["unshared", "ready"],
            "browser_extension": ["missing", "no_address", "not_needed", "ready"],
            "authentik": ["down", "ready"],
            "authentik_serve": ["unshared", "ready"],
            "tailnet_relay": ["missing", "ready"],
            "restore_backup": ["not_requested", "interrupted", "missing", "ready"],
            "lobehub_serve": ["unshared", "ready"],
            "authentik_setup": ["needs_user", "ready"],
            "dashboard_protection": ["needs_apply", "needs_attention", "ready"],
            "suspend_permission": ["missing", "ready"],
            "wake_switch": ["missing", "ready"],
        }
        step_ids = {m["id"] for m in install_steps.STEPS}
        self.assertEqual(set(states), step_ids)
        for step, lst in states.items():
            for state in lst:
                self.assertNotEqual(install_dispatch.fix_for_state(step, state), "unknown", f"{step}/{state}")


class PropagateTests(unittest.TestCase):
    def test_expired_session_is_a_clear_failure(self):
        result = install_common._propagate(
            {"ok": False, "log": [], "need_terminal": True, "terminal_command": "sudo apt-get update"}
        )
        self.assertFalse(result["ok"])
        self.assertIn("./install.sh", result["error"])

    def test_failure_passes_error(self):
        result = install_common._propagate({"ok": False, "changed": False, "log": ["boom"]})
        self.assertFalse(result.get("ok"))
        self.assertIn("boom", result.get("error", ""))

    def test_retry_clears_stale_state(self):
        # REGRESSION (the Caddy contradiction): a failed attempt's error text
        # rendered forever under a later success. Every terminal state must
        # write ALL of status/error/prompt/detail; only logs accumulate.
        events: list[dict] = []
        ctx = {"emit": events.append}
        step = {
            "id": "caddy",
            "label": "Caddy",
            "status": "pending",
            "log": ["old line"],
            "prompt": None,
            "error": "",
            "detail": "",
        }
        job = {"status": "running", "steps": [step], "events": []}
        install_runner._finish_step(job, ctx, step, {"ok": False, "error": "port never answered"})
        self.assertEqual(step["status"], "failed")
        self.assertTrue(step["error"])
        install_runner._finish_step(job, ctx, step, {"ok": True, "skipped": True})
        self.assertEqual(step["status"], "ready")
        self.assertEqual(step["error"], "")
        self.assertIsNone(step["prompt"])
        self.assertIn("skipped", step["detail"])
        self.assertEqual(step["log"], ["old line"])

    def test_success_keeps_verification_detail(self):
        events: list[dict] = []
        ctx = {"emit": events.append}
        step = {
            "id": "vaultwarden_setup",
            "label": "Vaultwarden",
            "status": "waiting",
            "log": [],
            "prompt": {"kind": "manual_setup"},
            "error": "",
            "detail": "",
        }
        job = {"status": "running", "steps": [step], "events": []}
        install_runner._finish_step(
            job,
            ctx,
            step,
            {
                "ok": True,
                "detail": "Vaultwarden account detected in its local database.",
            },
        )
        self.assertEqual(step["status"], "ready")
        self.assertEqual(step["detail"], "Vaultwarden account detected in its local database.")
        self.assertIsNone(step["prompt"])


class RunnerTests(unittest.TestCase):
    def test_tailscale_resume_rechecks_after_browser_approval(self):
        # Regression: the pre-approval `check` was reused after the browser
        # approval. If tailscale up had already timed out, its stale result
        # kept the step waiting even though a fresh status probe was ready.
        entered_wait = threading.Event()
        release_wait = threading.Event()
        checks = iter(
            [
                {"status": "missing", "state": "unjoined", "detail": "login needed"},
                {"status": "ok", "state": "ready", "detail": "tailnet connected"},
                {"status": "ok", "state": "ready", "detail": "tailnet connected"},
            ]
        )
        fixes = []

        def check(_ctx):
            return next(checks)

        def fix(value, _ctx):
            fixes.append(value)
            return {"waiting": True, "prompt": {"kind": "tailscale_login", "title": "login"}}

        meta = {"id": "tailscale_join", "label": "Tailscale connection", "check": check, "fix": fix}
        step = {
            "id": "tailscale_join",
            "label": "Tailscale connection",
            "status": "pending",
            "log": [],
            "prompt": None,
            "error": "",
            "detail": "",
        }
        job = {"id": "job", "status": "queued", "steps": [step], "events": []}

        def wait_input(_step):
            entered_wait.set()
            release_wait.wait(timeout=2)
            return {}

        events = []
        ctx = {"emit": events.append, "stopped": lambda: False, "wait_input": wait_input}
        with (
            patch.object(install_steps, "STEPS", [meta]),
            patch("ctl.host.privilege.has_fresh_sudo", return_value=True),
        ):
            worker = threading.Thread(target=install_runner.run_job, args=(job, ctx))
            worker.start()
            self.assertTrue(entered_wait.wait(timeout=2))
            release_wait.set()
            worker.join(timeout=2)

        self.assertFalse(worker.is_alive())
        self.assertEqual(job["status"], "ready")
        self.assertEqual(len(fixes), 1)
        self.assertEqual(fixes[0]["state"], "unjoined")
        self.assertEqual(step["detail"], "tailnet connected")


class PullProgressTests(unittest.TestCase):
    def make(self, sizes=None):
        shown: list[str] = []
        clock = [100.0]
        progress = install_images._PullProgress(shown.append, "Open WebUI (1 of 2)", sizes, clock=lambda: clock[0])
        return progress, shown, clock

    def test_reports_mb_done_of_total_speed_and_time_left(self):
        mb = 1000**2
        progress, shown, clock = self.make(
            {"aaaaaaaaaaaa": 100 * mb, "bbbbbbbbbbbb": 300 * mb, "cccccccccccc": 50 * mb}
        )
        progress("cccccccccccc: Already exists")
        progress("aaaaaaaaaaaa: Pulling fs layer")
        progress("bbbbbbbbbbbb: Downloading [>    ]  0B/300MB")
        clock[0] += 10
        progress("aaaaaaaaaaaa: Download complete")
        progress.last_report = 0
        progress("bbbbbbbbbbbb: Downloading [==>  ]  100MB/300MB")
        # 200 of 400 MB (the layer already here is not counted) at 20 MB/s: 10 s left.
        self.assertEqual(shown[-1], "Open WebUI (1 of 2) · 200 of 400 MB · 20.0 MB/s · under a minute left")

    def test_sizes_come_from_the_progress_bar_when_the_registry_was_not_asked(self):
        progress, shown, _clock = self.make()
        progress("bbbbbbbbbbbb: Downloading [==>  ]  1.5GB/3GB")
        self.assertEqual(shown[-1], "Open WebUI (1 of 2) · 1,500 of 3,000 MB")

    def test_time_left_reads_naturally(self):
        self.assertEqual(install_images._time_left(30), "under a minute left")
        self.assertEqual(install_images._time_left(600), "about 10 min left")
        self.assertEqual(install_images._time_left(3900), "about 1 h 5 min left")

    def test_ignores_lines_without_a_layer(self):
        progress, shown, _clock = self.make()
        progress("Digest: sha256:abc")
        self.assertEqual(shown, [])


if __name__ == "__main__":
    unittest.main()
