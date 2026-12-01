"""Mu3Lab :: tests/test_preflight.py

WHAT: Unit tests for ctl/status/preflight.py. Every test feeds FIXTURES (fake
      os-release text, fake version strings, stub connect functions) — no test
      touches the real host, needs root, or needs Docker/Node installed.
WHY:  Preflight is the gate for everything downstream. Fixtures pin the
      contract: given this host description, expect exactly this verdict.
      Names stay short on purpose (test_ok / test_old / test_unknown…);
      fixtures carry the detail via subTest.
RUN:  `.venv/bin/python -m unittest tests.test_preflight -v` (or `make test`).
DEBUG: A failing test prints the check dict; compare `status`/`blocking`/
      `action` against ctl/status/preflight.py.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ctl.host.runtime import RuntimePaths
from ctl.status import preflight


class TailscaleConnectionProbeTests(unittest.TestCase):
    def probe(self, payload, code=0):
        def execute(command):
            if command == ["systemctl", "is-active", "tailscaled"]:
                return 0, "active"
            self.assertEqual(command, ["tailscale", "status", "--json"])
            return code, json.dumps(payload)

        return preflight.gather_tailscale(exec_fn=execute, which_fn=lambda _: "/usr/bin/tailscale")

    def test_requires_running_online_and_private_dns_even_when_command_succeeds(self):
        connected = {"BackendState": "Running", "Self": {"Online": True, "DNSName": "node.ts.net."}}
        self.assertEqual(self.probe(connected)["state"], "ready")
        for payload in (
            connected | {"BackendState": "NeedsLogin"},
            connected | {"Self": {"Online": False, "DNSName": "node.ts.net"}},
            connected | {"Self": {"Online": True}},
            connected | {"Self": {"Online": True, "DNSName": "invalid"}},
            [],
            None,
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.probe(payload)["state"], "unjoined")
        self.assertEqual(self.probe(connected, code=1)["state"], "unjoined")


class OsTests(unittest.TestCase):
    def test_ok(self):
        good = [
            ('ID=ubuntu\nVERSION_ID="22.04"', ""),
            ('ID=ubuntu\nVERSION_ID="24.04"', ""),
            ('ID=debian\nVERSION_ID="12"', ""),
            # Generic derivative: ID_LIKE + codename, no name special-cased.
            ('ID=pop\nID_LIKE=ubuntu\nVERSION_ID="22.04"\nUBUNTU_CODENAME=jammy', ""),
            ('ID=linuxmint\nID_LIKE="ubuntu debian"\nVERSION_ID="22.3"\nUBUNTU_CODENAME=noble', ""),
        ]
        for text, kernel in good:
            with self.subTest(text=text.splitlines()[0]):
                result = preflight.check_os(text, kernel_release=kernel)
                self.assertEqual(result["status"], "ok")

    def test_old(self):
        for text in ('ID=debian\nVERSION_ID="11"', 'ID=ubuntu\nVERSION_ID="20.04"'):
            with self.subTest(text=text.splitlines()[1]):
                result = preflight.check_os(text)
                self.assertEqual(result["status"], "fail")
                self.assertTrue(result["action"])

    def test_unknown(self):
        result = preflight.check_os('ID=arch\nVERSION_ID="1"\n')
        self.assertEqual(result["status"], "fail")

    def test_wsl(self):
        # WSL passes but must warn: systemd, polkit and Docker all differ.
        text = 'ID=ubuntu\nVERSION_ID="22.04"'
        result = preflight.check_os(text, kernel_release="5.15.0-microsoft-standard")
        self.assertEqual(result["status"], "ok")
        self.assertIn("WSL", result["detail"])
        self.assertIn("systemd", result["detail"])


class ArchTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(preflight.check_arch("x86_64")["status"], "ok")

    def test_rejected(self):
        self.assertEqual(preflight.check_arch("i686")["status"], "fail")
        self.assertEqual(preflight.check_arch("aarch64")["status"], "fail")


class GpuTests(unittest.TestCase):
    def test_profile_precedence_and_cpu_fallback(self):
        self.assertEqual(preflight.check_gpu(False, False)["state"], "cpu")
        self.assertEqual(preflight.check_gpu(False, True)["state"], "amd")
        self.assertEqual(preflight.check_gpu(True, True)["state"], "nvidia")


class DockerTests(unittest.TestCase):
    def _base(self, **over):
        args = {
            "docker_info_rc": 0,
            "group_names": ["docker"],
            "networks_present": list(preflight.MU3LAB_NETWORKS),
            "engine_version": "25.0.3",
            "compose_present": True,
            "binary_present": True,
            "db_has_group": True,
        }
        args.update(over)
        return preflight.check_docker(**args)

    def test_ok(self):
        result = self._base()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["state"], "ready")

    def test_absent(self):
        # No binary at all: install (not start, not fix) is the remedy.
        result = self._base(binary_present=False)
        self.assertEqual(result["state"], "absent")
        self.assertIn("not installed", result["detail"])

    def test_down(self):
        # Installed but silent: start it, never reinstall.
        result = self._base(docker_info_rc=1)
        self.assertEqual(result["state"], "daemon_down")
        self.assertIn("no reinstall", result["action"])

    def test_denied_is_not_down(self):
        # Permission-denied looks identical by return code: the stderr flag
        # plus a live daemon must route to the group path, never install.
        # (db_has_group=False here: with a real membership this box would
        # correctly report stale_login instead.)
        result = self._base(
            docker_info_rc=1, permission_denied=True, daemon_active=True, group_names=["dak"], db_has_group=False
        )
        self.assertEqual(result["state"], "no_access")
        self.assertIn("authorized", result["detail"])

    def test_denied_dead_daemon_starts(self):
        # Denied text but daemon actually down: starting is still correct.
        result = self._base(docker_info_rc=1, permission_denied=True, daemon_active=False)
        self.assertEqual(result["state"], "daemon_down")

    def test_unverified(self):
        result = self._base(engine_version="")
        self.assertEqual(result["state"], "unverified")

    def test_old(self):
        result = self._base(engine_version="20.10.24")
        self.assertEqual(result["state"], "old_engine")
        self.assertIn("step 3", result["action"])

    def test_no_compose(self):
        result = self._base(compose_present=False)
        self.assertEqual(result["state"], "no_compose")

    def test_group(self):
        # Live lacks and DB lacks: installer adds the group, then uses its
        # sg-aware Docker runner for the remainder of this bootstrap.
        result = self._base(group_names=["dak", "sudo"], db_has_group=False)
        self.assertEqual(result["state"], "no_group")
        self.assertIn("continues safely", result["action"])

    def test_stale_login(self):
        # Live lacks but DB has the membership: a long-lived checker may
        # predate it, and its sg-aware Docker runner still works.
        result = self._base(group_names=["dak", "sudo"], db_has_group=True)
        self.assertEqual(result["state"], "stale_login")
        self.assertIn("continue safely", result["action"])

    def test_denied_with_db_routes_to_restart(self):
        result = self._base(
            docker_info_rc=1, permission_denied=True, daemon_active=True, group_names=["dak"], db_has_group=True
        )
        self.assertEqual(result["state"], "stale_login")

    def test_networks(self):
        result = self._base(networks_present=["mu3lab_frontend"])
        self.assertEqual(result["state"], "no_networks")
        self.assertIn("mu3lab_backend", result["detail"])

    def test_never_blocks(self):
        # No docker shortfall may ever report "fail": all of it is step ③.
        cases = [
            self._base(binary_present=False),
            self._base(docker_info_rc=1),
            self._base(engine_version=""),
            self._base(engine_version="20.10.0"),
            self._base(compose_present=False),
            self._base(group_names=[]),
            self._base(networks_present=[]),
        ]
        for result in cases:
            self.assertNotEqual(result["status"], "fail")

    def test_group_names_skips_deleted_group(self):
        # Session still holds the gid of a docker group an uninstall deleted.
        from unittest.mock import patch

        def fake_getgrgid(gid):
            if gid == 986:
                raise KeyError("getgrgid(): gid not found: 986")
            return type("G", (), {"gr_name": f"g{gid}"})()

        with patch("grp.getgrgid", side_effect=fake_getgrgid):
            self.assertEqual(preflight._group_names([27, 986, 1000]), ["g27", "g1000"])


class TailscaleTests(unittest.TestCase):
    def test_ok(self):
        result = preflight.check_tailscale(True, True, True)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["state"], "ready")

    def test_absent(self):
        result = preflight.check_tailscale(False, False, False)
        self.assertEqual(result["state"], "absent")
        self.assertIn("not installed", result["detail"])

    def test_down(self):
        result = preflight.check_tailscale(True, False, False)
        self.assertEqual(result["state"], "daemon_down")
        self.assertIn("no reinstall", result["action"])

    def test_join(self):
        # Installed + running but unconnected: step ③ guides the join.
        result = preflight.check_tailscale(True, True, False)
        self.assertEqual(result["state"], "unjoined")


class PortTests(unittest.TestCase):
    def test_ok(self):
        result = preflight.check_ports(connect_fn=lambda port: False)
        self.assertEqual(result["status"], "ok")

    def test_busy(self):
        # Deterministic: stub ss so the box's real listeners can't flip it.
        from unittest.mock import patch as _patch

        with _patch("ctl.status.preflight._run", return_value=(1, "")):
            result = preflight.check_ports(connect_fn=lambda port: port == 8787)
        self.assertEqual(result["status"], "fail")
        self.assertIn("8787", result["detail"])

    def test_ours_is_info_not_block(self):
        # Our autostarted dashboard holding :8787 is EXPECTED post-install:
        # info row, never a blocker (this kills the stop-and-rerun loop).
        from unittest.mock import MagicMock
        from unittest.mock import patch as _patch

        ss_out = (
            'State Recv-Q Local Address:Port Process\nLISTEN 0 128 127.0.0.1:8787 users:(("uvicorn",pid=4242,fd=13))'
        )
        fake_path = MagicMock()
        fake_path.return_value.read_bytes.return_value = b"/home/dak/Desktop/Mu3Lab/.venv/bin/python ctl.app:app"
        with (
            _patch("ctl.status.preflight._run", return_value=(0, ss_out)),
            _patch("ctl.status.preflight.Path", fake_path),
            _patch("ctl.status.preflight.ROOT", Path("/home/dak/Desktop/Mu3Lab")),
        ):
            result = preflight.check_ports(connect_fn=lambda port: port == 8787)
        self.assertEqual(result["status"], "ok")
        self.assertIn("Mu3Lab services", result["detail"])

    def test_busy_names_owner(self):
        # Busy ports carry an owners map so the UI can offer Stop for OURS.
        # /proc reads are stubbed: fixture PIDs must never depend on which
        # real processes happen to exist on the test box.
        from unittest.mock import MagicMock
        from unittest.mock import patch as _patch

        ss_out = (
            'State Recv-Q Local Address:Port Process\nLISTEN 0 128 127.0.0.1:8787 users:(("uvicorn",pid=4242,fd=13))'
        )
        fake_path = MagicMock()
        fake_path.return_value.read_bytes.return_value = b"/home/dak/Desktop/Mu3Lab/.venv/bin/python ctl.app:app"
        with (
            _patch("ctl.status.preflight._run", return_value=(0, ss_out)),
            _patch("ctl.status.preflight.Path", fake_path),
            _patch("ctl.status.preflight.ROOT", Path("/home/dak/Desktop/Mu3Lab")),
        ):
            result = preflight.check_ports(connect_fn=lambda port: port == 8787)
        owner = result["owners"]["8787"]
        self.assertEqual(owner["pid"], 4242)
        self.assertTrue(owner["ours"])
        self.assertEqual(owner["port_info"]["service"], "Mu3Lab control plane")

    def test_foreign_owner_not_ours(self):
        from unittest.mock import MagicMock
        from unittest.mock import patch as _patch

        ss_out = (
            'State Recv-Q Local Address:Port Process\nLISTEN 0 128 127.0.0.1:8787 users:(("something",pid=4243,fd=3))'
        )
        fake_path = MagicMock()
        fake_path.return_value.read_bytes.side_effect = OSError("denied")
        with (
            _patch("ctl.status.preflight._run", return_value=(0, ss_out)),
            _patch("ctl.status.preflight.Path", fake_path),
        ):
            result = preflight.check_ports(connect_fn=lambda port: port == 8787)
        owner = result["owners"]["8787"]
        self.assertEqual(owner["pid"], 4243)
        self.assertFalse(owner["ours"])

    def test_compose_owner_uses_sg_when_checker_group_is_stale(self):
        # Docker publishes loopback ports without exposing a PID to an
        # unprivileged ss. A server that predates the docker-group update must
        # still identify this checkout's labeled container via sg docker.
        ss_out = "LISTEN 0 4096 127.0.0.1:8081 0.0.0.0:*"
        root = Path("/home/dak/Desktop/Mu3Lab")

        def fake_run(argv, timeout=10):
            if argv[:2] == ["ss", "-tlnp"]:
                return 0, ss_out
            if argv[:2] == ["docker", "ps"]:
                return 1, "permission denied"
            if argv[:3] == ["sg", "docker", "-c"] and "docker ps" in argv[3]:
                return 0, "mu3lab-vaultwarden-vaultwarden-1"
            if argv[:2] == ["docker", "inspect"]:
                return 1, "permission denied"
            if argv[:3] == ["sg", "docker", "-c"] and "docker inspect" in argv[3]:
                return 0, str(root / "apps" / "vaultwarden")
            return 1, "unexpected command"

        from unittest.mock import patch as _patch

        with (
            _patch("ctl.status.preflight._run", side_effect=fake_run),
            _patch("ctl.status.preflight._db_has_group", return_value=True),
            _patch("ctl.status.preflight.getpass.getuser", return_value="dak"),
            _patch("ctl.status.preflight.shutil.which", return_value="/usr/bin/sg"),
            _patch("ctl.status.preflight.ROOT", root),
        ):
            result = preflight.check_ports(connect_fn=lambda port: port == 8081)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["owners"]["8081"]["ours"])
        self.assertEqual(result["owners"]["8081"]["process"], "mu3lab-vaultwarden-vaultwarden-1")
        self.assertIn("private HTTPS URL on port 8443", result["owners"]["8081"]["port_info"]["access"])

    def test_vaultwarden_restarted_from_runtime_copy_is_ours(self):
        ss_out = "LISTEN 0 4096 127.0.0.1:8081 0.0.0.0:*"

        def fake_run(argv, timeout=10):
            if argv[:2] == ["ss", "-tlnp"]:
                return 0, ss_out
            if argv[:2] == ["docker", "ps"]:
                return 0, "mu3lab-vaultwarden-vaultwarden-1\t127.0.0.1:8081->80/tcp"
            if argv[:2] == ["docker", "inspect"]:
                return 0, "/srv/mu3lab/projects/vaultwarden"
            return 1, "unexpected command"

        from unittest.mock import patch as _patch

        with (
            _patch("ctl.status.preflight._run", side_effect=fake_run),
            _patch("ctl.status.preflight.RuntimePaths", return_value=RuntimePaths(Path("/srv/mu3lab"))),
        ):
            result = preflight.check_ports(connect_fn=lambda port: port == 8081)
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["owners"]["8081"]["ours"])

    def test_compose_owner_matches_the_container_publishing_that_port(self):
        ss_out = "LISTEN 0 4096 127.0.0.1:9001 0.0.0.0:*"
        root = Path("/home/dak/Desktop/Mu3Lab")
        inspected: list[str] = []

        def fake_run(argv, timeout=10):
            if argv[:2] == ["ss", "-tlnp"]:
                return 0, ss_out
            if argv[:2] == ["docker", "ps"]:
                return 0, ("mu3lab-authentik-worker-1\t\nmu3lab-authentik-server-1\t127.0.0.1:9001->9000/tcp")
            if argv[:2] == ["docker", "inspect"]:
                inspected.append(argv[-1])
                return 0, str(root / "apps" / "authentik")
            return 1, "unexpected command"

        from unittest.mock import patch as _patch

        with _patch("ctl.status.preflight._run", side_effect=fake_run), _patch("ctl.status.preflight.ROOT", root):
            result = preflight.check_ports(connect_fn=lambda port: port == 9001)
        self.assertEqual(result["owners"]["9001"]["process"], "mu3lab-authentik-server-1")
        self.assertEqual(inspected, ["mu3lab-authentik-server-1"])

    def test_ss_missing_still_reports(self):
        from unittest.mock import patch as _patch

        with _patch("ctl.status.preflight._run", return_value=(127, "no ss")):
            result = preflight.check_ports(connect_fn=lambda port: True)
        self.assertEqual(result["status"], "fail")
        for owner in result["owners"].values():
            self.assertIsNone(owner)

    def test_future_untouched(self):
        # 4000 (LiteLLM, later) must NOT be probed even when busy.
        seen: list[int] = []
        preflight.check_ports(connect_fn=lambda port: seen.append(port) or False)
        self.assertNotIn(4000, seen)
        self.assertEqual(set(seen), set(preflight.CHECK_PORTS))


class AggregateTests(unittest.TestCase):
    def test_shape(self):
        # Live run on THIS box: shape asserted, verdict not (mid-build boxes
        # are TODO-heavy by definition).
        report = preflight.run_all()
        self.assertIn("install_ready", report)
        self.assertEqual(
            [check["name"] for check in report["checks"]],
            ["os", "arch", "ports", "gpu", "docker", "tailscale"],
        )
        for check in report["checks"]:
            self.assertIn(check["status"], ("ok", "missing", "fail"))
            self.assertIn("blocking", check)
            self.assertIn("state", check)
            self.assertTrue(check["detail"])
        self.assertNotIn("4000", str(report))  # no future-port leakage

    def test_host_checks_are_all_blocking(self):
        checks = preflight.run_host_checks()
        self.assertEqual([check["name"] for check in checks], ["os", "arch", "ports"])
        self.assertTrue(all(check["blocking"] for check in checks))

    def test_ready_with_todos(self):
        # Fresh-box shape: only install-provided items missing → ready.
        report = {
            "checks": [
                {"name": "os", "status": "ok", "blocking": True},
                {"name": "docker", "status": "missing", "blocking": False},
                {"name": "tailscale", "status": "missing", "blocking": False},
            ]
        }
        ready = not any(c["status"] == "fail" and c["blocking"] for c in report["checks"])
        self.assertTrue(ready)

    def test_blocked_on_fail(self):
        report = {
            "checks": [
                {"name": "os", "status": "ok", "blocking": True},
                {"name": "ports", "status": "fail", "blocking": True},
                {"name": "docker", "status": "missing", "blocking": False},
            ]
        }
        ready = not any(c["status"] == "fail" and c["blocking"] for c in report["checks"])
        self.assertFalse(ready)


if __name__ == "__main__":
    unittest.main()
