from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import socket
import tarfile
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from ctl.engine.service_state import HomeAddress
from ctl.host.runtime import RuntimePaths
from ctl.machines import HASH_HEADER, agent, agent_client, registry
from ctl.store import db
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

NOW = "2026-12-02T10:00:00+00:00"
TOKEN = "t" * 64


class AgentServerCase(unittest.TestCase):
    """The agent's real handler on a loopback port, with a temporary runtime root."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.paths = RuntimePaths(self.root / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.ssh = self.root / "ssh"
        self.ssh.mkdir()
        (self.paths.state / "agent.json").write_text(json.dumps({"home_tailnet_ip": "127.0.0.1", "wol": "enabled"}))
        (self.paths.state / "agent.token").write_text(TOKEN + "\n")
        self.agent = agent.Agent(self.paths, self.ssh)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), agent.handler(self.agent))
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def call(self, method: str, path: str, *, token: str | None = TOKEN, **options) -> httpx.Response:
        headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
        headers |= options.pop("headers", {})
        return httpx.request(method, self.url + path, headers=headers, timeout=5, **options)

    def upload(self, app_id: str, data: bytes, digest: str | None = None) -> httpx.Response:
        return self.call(
            "PUT",
            f"/v1/projects/{app_id}",
            content=data,
            headers={HASH_HEADER: digest or hashlib.sha256(data).hexdigest()},
        )


def tarball(files: dict[str, bytes | tarfile.TarInfo], extra: list[tuple[tarfile.TarInfo, bytes | None]] = ()) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o666
            tar.addfile(info, io.BytesIO(content))
        for info, content in extra:
            tar.addfile(info, io.BytesIO(content) if content is not None else None)
    return buffer.getvalue()


class AuthTests(AgentServerCase):
    def test_a_wrong_or_missing_token_gets_an_empty_403(self):
        for token in ("wrong", "x", None):
            response = self.call("GET", "/v1/health", token=token)
            self.assertEqual((response.status_code, response.content), (403, b""))

    def test_nothing_is_answered_before_the_check(self):
        self.assertEqual(self.call("GET", "/v1/nothing", token="wrong").status_code, 403)
        self.assertEqual(self.call("GET", "/v1/nothing").status_code, 404)

    def test_missing_settings_files_refuse_everything(self):
        (self.paths.state / "agent.token").unlink()
        self.assertEqual(self.call("GET", "/v1/health").status_code, 403)
        (self.paths.state / "agent.token").write_text(TOKEN)
        (self.paths.state / "agent.json").unlink()
        self.assertEqual(self.call("GET", "/v1/health").status_code, 403)

    def test_only_homes_address_is_allowed(self):
        self.assertTrue(self.agent.allows("127.0.0.1", f"Bearer {TOKEN}"))
        self.assertFalse(self.agent.allows("100.64.0.9", f"Bearer {TOKEN}"))
        self.assertFalse(self.agent.allows("127.0.0.1", TOKEN))

    def test_an_empty_token_file_allows_nobody(self):
        (self.paths.state / "agent.token").write_text("\n")
        self.assertFalse(self.agent.allows("127.0.0.1", "Bearer"))
        self.assertFalse(self.agent.allows("127.0.0.1", "Bearer "))


class StallTests(AgentServerCase):
    """A device that connects and stalls (before the check of who it is) must not hold a thread for ever."""

    def raw(self, port: int | None = None) -> socket.socket:
        found = socket.create_connection(("127.0.0.1", port or self.server.server_address[1]), timeout=5)
        self.addCleanup(found.close)
        return found

    def test_a_connection_that_says_nothing_is_dropped_after_the_timeout(self):
        with patch.object(agent, "REQUEST_TIMEOUT", 0.3):
            server = ThreadingHTTPServer(("127.0.0.1", 0), agent.handler(self.agent))
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        silent = self.raw(server.server_address[1])
        started = time.monotonic()
        self.assertEqual(
            silent.recv(1), b""
        )  # the agent closed it; with no limit this waits for the 5 s socket timeout
        self.assertLess(time.monotonic() - started, 3)

    def test_the_timeout_is_on_by_default(self):
        self.assertEqual(agent.handler(self.agent).timeout, agent.REQUEST_TIMEOUT)
        self.assertGreater(agent.REQUEST_TIMEOUT, 0)

    def test_a_negative_length_is_refused_at_once_instead_of_waiting_for_the_end(self):
        request = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
        self.addCleanup(request.close)
        request.sendall(
            f"POST /v1/update HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: -1\r\n\r\n".encode()
            + b'{"ref": "v1.0.0"}'
        )
        self.assertTrue(request.recv(4096).startswith(b"HTTP/1.0 400"))

    def test_a_negative_length_is_not_taken_for_an_empty_upload_either(self):
        request = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
        self.addCleanup(request.close)
        request.sendall(
            f"PUT /v1/projects/immich HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\nContent-Length: -5\r\n\r\n".encode()
        )
        self.assertTrue(request.recv(4096).startswith(b"HTTP/1.0 400"))


class ReportTests(AgentServerCase):
    def test_health(self):
        body = self.call("GET", "/v1/health").json()
        self.assertEqual(body["ok"], True)
        self.assertEqual(body["protocol"], 1)
        self.assertIn("version", body)
        self.assertIn("T", body["booted_at"])
        self.assertEqual(set(body["lan"]), {"ip", "mac", "iface", "cidr"})

    def test_facts_carry_the_machine_facts_fields_and_the_addresses(self):
        lan = registry.MachineFacts  # the agent's keys must be ones MachineFacts reads
        with (
            patch("ctl.machines.agent.compute.detect", return_value="cpu"),
            # Never the wake helper of the computer running the tests.
            patch("ctl.machines.agent.WAKE_HELPER", "/nonexistent/mu3lab-wake"),
            patch("ctl.machines.agent.home_address", return_value=HomeAddress("192.168.1.5", "192.168.1.0/24", "eth0")),
            patch(
                "ctl.machines.agent._read",
                side_effect=lambda path: "02:00:00:00:00:01" if "net" in str(path) else "ssh-ed25519 AAA",
            ),
            patch("ctl.machines.agent.tailnet_ip", return_value="100.64.0.7"),
            patch("ctl.machines.agent.tailnet_dns_name", return_value="box.ts.net"),
            patch("ctl.machines.agent.hostinfo.timezone", return_value="Europe/Paris"),
        ):
            body = self.call("GET", "/v1/facts").json()
        parsed = lan.parse(json.dumps(body))
        self.assertEqual((parsed.gpu_kind, parsed.timezone, parsed.wol), ("cpu", "Europe/Paris", "enabled"))
        self.assertGreater(parsed.cores, 0)
        self.assertEqual(
            body["lan"], {"ip": "192.168.1.5", "mac": "02:00:00:00:00:01", "iface": "eth0", "cidr": "192.168.1.0/24"}
        )
        self.assertEqual((body["tailnet_ip"], body["dns_name"]), ("100.64.0.7", "box.ts.net"))
        self.assertEqual(body["ssh_host_key"], "ssh-ed25519 AAA")
        self.assertTrue(body["ssh_user"])

    def test_drives_say_which_one_holds_mu3labs_data_and_what_is_free_on_each(self):
        from collections import namedtuple

        part = namedtuple("part", "device mountpoint fstype")
        self.paths.data.mkdir(parents=True)
        partitions = [
            part("/dev/sda1", str(self.root), "ext4"),
            part("/dev/sdb1", "/proc", "ext4"),
            part("/dev/sdb1", "/proc/again", "ext4"),  # the same drive mounted twice is one drive
            part("tmpfs", "/run", "tmpfs"),
        ]
        with patch("ctl.machines.agent.psutil.disk_partitions", return_value=partitions):
            found = agent._drives(self.paths)
        self.assertEqual(
            [(drive["mount"], drive["main"]) for drive in found], [(str(self.root), True), ("/proc", False)]
        )
        first = found[0]
        self.assertEqual(first["total"] - first["used"] > 0, first["free_bytes"] > 0)
        self.assertEqual((first["fstype"], first["writable"]), ("ext4", True))
        self.assertTrue({"mount", "total", "used"} <= set(first))  # what older homes read

    def test_facts_list_the_library_folders_under_the_media_folder(self):
        (self.paths.media / "Movies").mkdir(parents=True)
        (self.paths.media / "Shows").mkdir()
        (self.paths.media / "stray-file").write_text("x")
        self.assertEqual(agent._media(self.paths), ["Movies", "Shows"])
        self.assertEqual(agent._media(RuntimePaths(self.root / "nowhere")), [])
        # What joining stores of the report, read back by the machine record.
        row = registry.Machine.from_row(
            {
                **{f.name: "" for f in registry.fields(registry.Machine)},
                "wake_for_backups": 1,
                "facts_json": json.dumps({"media": ["Movies", 3]}),
            }
        )
        self.assertEqual(row.media, ("Movies",))

    def test_system_has_the_machine_figures_and_nothing_about_backups(self):
        with (
            patch("ctl.machines.agent.observe_machine", return_value={"cpu_percent": 1.0}),
            patch("ctl.machines.agent.load_registry", return_value=object()),
        ):
            body = self.call("GET", "/v1/system").json()
        self.assertEqual(body, {"ok": True, "cpu_percent": 1.0})


class ProjectTests(AgentServerCase):
    def project(self, name: str = "demo") -> Path:
        return self.paths.projects / name

    def test_upload_unpacks_with_the_right_modes(self):
        data = tarball({"docker-compose.yml": b"services: {}", ".env": b"A=1", "conf/app.conf": b"x"})
        self.assertEqual(self.upload("demo", data).status_code, 200)
        folder = self.project()
        self.assertEqual((folder / "docker-compose.yml").read_text(), "services: {}")
        self.assertEqual(oct(folder.stat().st_mode & 0o777), "0o750")
        self.assertEqual(oct((folder / "conf").stat().st_mode & 0o777), "0o750")
        self.assertEqual(oct((folder / ".env").stat().st_mode & 0o777), "0o600")
        self.assertEqual(oct((folder / "conf/app.conf").stat().st_mode & 0o777), "0o644")
        self.assertFalse((self.paths.projects / "demo.incoming").exists())

    def test_a_file_home_kept_private_stays_private(self):
        secret = tarfile.TarInfo("secret.conf")
        secret.mode, secret.size = 0o660, 1
        self.upload("demo", tarball({}, [(secret, b"x")]))
        self.assertEqual(oct((self.project() / "secret.conf").stat().st_mode & 0o777), "0o640")

    def test_a_script_stays_executable(self):
        script = tarfile.TarInfo("run.sh")
        script.mode, script.size = 0o755, 1
        self.upload("demo", tarball({}, [(script, b"x")]))
        self.assertEqual(oct((self.project() / "run.sh").stat().st_mode & 0o777), "0o754")

    def test_a_bad_hash_changes_nothing(self):
        data = tarball({"a": b"1"})
        self.assertEqual(self.upload("demo", data, digest="0" * 64).status_code, 400)
        self.assertFalse(self.project().exists())

    def test_a_missing_hash_is_refused(self):
        response = self.call("PUT", "/v1/projects/demo", content=tarball({"a": b"1"}))
        self.assertEqual(response.status_code, 400)

    def test_unsafe_archives_are_refused_and_leave_the_old_project(self):
        self.upload("demo", tarball({"keep": b"1"}))
        links = []
        escape = tarfile.TarInfo("link")
        escape.type, escape.linkname = tarfile.SYMTYPE, "../../outside"
        absolute = tarfile.TarInfo("abs")
        absolute.type, absolute.linkname = tarfile.SYMTYPE, "/etc/passwd"
        device = tarfile.TarInfo("dev")
        device.type, device.devmajor, device.devminor = tarfile.CHRTYPE, 1, 3
        fifo = tarfile.TarInfo("fifo")
        fifo.type = tarfile.FIFOTYPE
        hard = tarfile.TarInfo("hard")
        hard.type, hard.linkname = tarfile.LNKTYPE, "../../outside"
        for info in (escape, absolute, device, fifo, hard):
            links.append(tarball({}, [(info, None)]))
        links.append(tarball({"../escape": b"x"}))
        links.append(tarball({"/tmp/mu3lab-absolute": b"x"}))
        for data in links:
            self.assertEqual(self.upload("demo", data).status_code, 400, data)
        self.assertEqual((self.project() / "keep").read_text(), "1")
        self.assertFalse((self.paths.projects.parent / "escape").exists())
        self.assertEqual(sorted(path.name for path in self.paths.projects.iterdir()), ["demo"])

    def test_a_link_that_stays_inside_is_fine(self):
        link = tarfile.TarInfo("current")
        link.type, link.linkname = tarfile.SYMTYPE, "real"
        self.assertEqual(self.upload("demo", tarball({"real": b"1"}, [(link, None)])).status_code, 200)
        self.assertTrue((self.project() / "current").is_symlink())

    def test_the_old_project_is_kept_as_previous_until_the_next_sync(self):
        self.upload("demo", tarball({"v": b"1"}))
        self.upload("demo", tarball({"v": b"2"}))
        self.assertEqual((self.project() / "v").read_text(), "2")
        self.assertEqual((self.paths.projects / "demo.previous" / "v").read_text(), "1")
        self.upload("demo", tarball({"v": b"3"}))
        self.assertEqual((self.paths.projects / "demo.previous" / "v").read_text(), "2")

    def test_a_folder_that_holds_the_same_stays_so_running_containers_keep_their_mounts(self):
        logs = tarfile.TarInfo("logs")
        logs.type = tarfile.DIRTYPE
        same = tarball({"Caddyfile": b"1", ".env": b"A=1"}, [(logs, None)])
        self.assertTrue(self.upload("demo", same).json()["replaced"])
        mounted = (self.project() / "logs").stat().st_ino, (self.project() / "Caddyfile").stat().st_ino
        (self.project() / "logs" / "home.log").write_text("used")  # a container's
        for _ in range(3):
            self.assertFalse(self.upload("demo", same).json()["replaced"])
        self.assertEqual(
            mounted, ((self.project() / "logs").stat().st_ino, (self.project() / "Caddyfile").stat().st_ino)
        )
        self.assertEqual((self.project() / "logs" / "home.log").read_text(), "used")
        self.assertEqual([path.name for path in self.paths.projects.iterdir()], ["demo"])

    def test_any_difference_replaces_the_folder(self):
        base = {"a": b"1", "conf/b": b"2"}
        script = tarfile.TarInfo("a")
        script.mode, script.size = 0o755, 1
        others = {
            "content": tarball(base | {"a": b"2"}),
            "a new file": tarball(base | {"c": b"3"}),
            "a missing file": tarball({"a": b"1"}),
            "a mode": tarball({"conf/b": b"2"}, [(script, b"1")]),
        }
        for what, data in others.items():
            with self.subTest(what):
                self.upload("demo", tarball(base))
                self.assertTrue(self.upload("demo", data).json()["replaced"])

    def test_names_must_be_an_app_or_a_connector_project(self):
        data = tarball({"a": b"1"})
        for name in ("..", "Demo", "a", "demo.previous", "x%2Fy"):
            self.assertNotEqual(self.upload(name, data).status_code, 200, name)
        for name in ("demo", "mcp-search", "mcp-search--p0123456789"):
            self.assertEqual(self.upload(name, data).status_code, 200, name)

    def test_too_large_a_body_is_refused(self):
        with patch("ctl.machines.agent.MAX_UPLOAD", 10):
            self.assertEqual(self.upload("demo", tarball({"a": b"1"})).status_code, 400)

    def test_delete_removes_the_project_and_its_previous(self):
        self.upload("demo", tarball({"v": b"1"}))
        self.upload("demo", tarball({"v": b"2"}))
        data = self.paths.data / "demo"
        data.mkdir(parents=True)
        self.assertEqual(self.call("DELETE", "/v1/projects/demo").status_code, 200)
        self.assertEqual(list(self.paths.projects.iterdir()), [])
        self.assertTrue(data.is_dir())


class KeyTests(AgentServerCase):
    def test_remove_takes_out_only_homes_lines(self):
        keys = self.ssh / "authorized_keys"
        keys.write_text(
            "ssh-ed25519 AAA person@laptop\n"
            'restrict,from="100.64.0.1",command="docker system dial-stdio" ssh-ed25519 BBB mu3lab-home\n'
            "ssh-rsa CCC other\n"
        )
        self.assertEqual(self.call("POST", "/v1/authorized-key", json={"action": "remove"}).status_code, 200)
        self.assertEqual(keys.read_text(), "ssh-ed25519 AAA person@laptop\nssh-rsa CCC other\n")
        self.assertEqual(oct(keys.stat().st_mode & 0o777), "0o600")

    def test_remove_without_the_file_is_fine_and_other_actions_are_refused(self):
        self.assertEqual(self.call("POST", "/v1/authorized-key", json={"action": "remove"}).status_code, 200)
        self.assertEqual(self.call("POST", "/v1/authorized-key", json={"action": "add"}).status_code, 400)
        self.assertEqual(self.call("POST", "/v1/authorized-key", content=b"nope").status_code, 400)


class ForgetHomeTests(AgentServerCase):
    def test_delete_home_removes_the_key_and_the_settings_but_keeps_the_token_and_the_server(self):
        keys = self.ssh / "authorized_keys"
        keys.write_text(
            "ssh-ed25519 AAA person@laptop\n"
            'restrict,from="100.64.0.1",command="docker system dial-stdio" ssh-ed25519 BBB mu3lab-home\n'
        )
        self.assertEqual(self.call("DELETE", "/v1/home").status_code, 200)
        self.assertEqual(keys.read_text(), "ssh-ed25519 AAA person@laptop\n")
        self.assertFalse((self.paths.state / "agent.json").exists())
        self.assertTrue((self.paths.state / "agent.token").is_file())
        # With no settings the agent answers no one, so the machine can join again with a new code.
        self.assertEqual(self.call("GET", "/v1/health").status_code, 403)

    def test_it_needs_the_token_and_can_be_asked_twice_in_effect(self):
        self.assertEqual(self.call("DELETE", "/v1/home", token="wrong").status_code, 403)
        self.assertTrue((self.paths.state / "agent.json").exists())
        self.agent.forget_home()
        self.agent.forget_home()  # nothing left to remove: no error


class IdleAndSleepTests(AgentServerCase):
    SS = (
        "0 0 192.168.1.50:2283 192.168.1.9:50000\n"  # a phone on the home network
        "0 0 127.0.0.1:2283 127.0.0.1:41000\n"  # the link, here
        "0 0 100.64.0.7:2283 127.0.0.1:41001\n"  # the link again, on the tailnet address
        "0 0 [::ffff:100.64.0.7]:8096 [::ffff:100.64.0.1]:55000\n"  # the link's request from home
        "0 0 192.168.1.50:22 192.168.1.9:50001\n"  # not an app
        "0 0 [::ffff:192.168.1.50]:8096 [::ffff:192.168.1.9]:50002\n"  # a TV
    )

    def project(self, app: str, name: str, ports: list[int]) -> None:
        folder = self.paths.projects / app
        folder.mkdir(parents=True)
        (folder / agent.PLACED).write_text(json.dumps({"name": name, "ports": ports}))

    def test_connections_from_the_link_or_home_are_left_out_and_each_is_named_after_its_app(self) -> None:
        found = agent.established_apps(self.SS, {2283: "Immich", 8096: "Jellyfin"}, "100.64.0.1")
        self.assertEqual(found, ["Immich", "Jellyfin"])
        self.assertEqual(agent.established_apps("garbage\n\n", {2283: "Immich"}, ""), [])

    def test_the_ports_come_from_the_placed_files_and_a_broken_one_is_skipped(self) -> None:
        self.project("immich", "Immich", [2283])
        self.project("jellyfin", "Jellyfin", [8096, 8920])
        self.project("broken", "Broken", [])
        (self.paths.projects / "broken" / agent.PLACED).write_text("not json")
        self.assertEqual(self.agent.placed(), {2283: "Immich", 8096: "Jellyfin", 8920: "Jellyfin"})

    def test_people_connected_and_a_busy_processor_are_the_reasons_and_each_keeps_it_from_being_idle(self) -> None:
        self.project("immich", "Immich", [2283])
        with patch.object(agent, "_ss", return_value=self.SS):
            quiet = self.call("GET", "/v1/idle").json()
        self.assertEqual((quiet["connections"], quiet["busy_reasons"]), (1, ["people connected to Immich"]))
        self.assertEqual(quiet["since_activity_seconds"], 0)
        self.agent.cpu.extend([90.0] * 30)
        with patch.object(agent, "_ss", return_value=""):
            busy = self.call("GET", "/v1/idle").json()
        self.assertEqual((busy["busy_reasons"], busy["cpu_percent_5m"]), (["working hard"], 90.0))

    def test_an_idle_machine_counts_the_seconds_since_it_was_last_busy(self) -> None:
        self.agent.last_activity -= 600
        with patch.object(agent, "_ss", return_value=""):
            answer = self.call("GET", "/v1/idle").json()
        self.assertEqual(answer["busy_reasons"], [])
        self.assertGreaterEqual(answer["since_activity_seconds"], 600)

    def test_sleep_answers_first_and_suspends_after_the_delay(self) -> None:
        suspended = threading.Event()
        with patch.object(agent, "_suspend", suspended.set), patch.object(agent, "SLEEP_DELAY", 0.05):
            answer = self.call("POST", "/v1/power/sleep")
            self.assertEqual((answer.status_code, answer.json()), (200, {"ok": True}))
            self.assertTrue(suspended.wait(2))
        self.assertEqual(self.call("POST", "/v1/power/sleep", token="wrong").status_code, 403)

    def test_the_client_can_ask_for_both(self) -> None:
        calls: list[str] = []

        def answer(request: httpx.Request) -> httpx.Response:
            calls.append(f"{request.method} {request.url.path}")
            return httpx.Response(200, json={"ok": True, "connections": 0})

        SecretStore(self.paths).put("machine:box", "agent_token", TOKEN)
        client = agent_client.AgentClient(
            SimpleNamespace(id="box", name="Box", tailnet_ip="100.64.0.7"),
            self.paths,
            transport=httpx.MockTransport(answer),
        )
        client.idle()
        client.sleep()
        self.assertEqual(calls, ["GET /v1/idle", "POST /v1/power/sleep"])


class NoStateTests(unittest.TestCase):
    def test_the_agent_never_opens_the_state_database_or_the_secret_store(self):
        def refuse(*args, **kwargs):
            raise AssertionError("the agent opened Mu3Lab's state")

        with (
            patch.object(ControlState, "__init__", refuse),
            patch.object(ControlState, "runtime", refuse),
            patch.object(SecretStore, "__init__", refuse),
        ):
            module = importlib.reload(agent)
            with tempfile.TemporaryDirectory() as folder:
                paths = RuntimePaths(Path(folder))
                (paths.state).mkdir()
                (paths.state / "agent.json").write_text('{"home_tailnet_ip": "127.0.0.1"}')
                (paths.state / "agent.token").write_text("x")
                server = module.ThreadingHTTPServer(("127.0.0.1", 0), module.handler(module.Agent(paths)))
                threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
                try:
                    url = f"http://127.0.0.1:{server.server_address[1]}"
                    headers = {"Authorization": "Bearer x"}
                    self.assertEqual(httpx.get(url + "/v1/health", headers=headers).status_code, 200)
                    with (
                        patch("ctl.machines.agent.observe_machine", return_value={}),
                        patch("ctl.machines.agent.load_registry", return_value=object()),
                    ):
                        self.assertEqual(httpx.get(url + "/v1/system", headers=headers).status_code, 200)
                    self.assertEqual(httpx.delete(url + "/v1/projects/demo", headers=headers).status_code, 200)
                finally:
                    server.shutdown()
                    server.server_close()


class ClientTests(AgentServerCase):
    def setUp(self) -> None:
        super().setUp()
        self.state = ControlState(db.database(self.paths))
        self.state.machines()
        with db.connect(self.state.database) as conn:
            for machine_id, role, state in (("home", "home", "on"), ("power-pc", "helper", "on")):
                conn.execute(
                    "INSERT INTO machines (id, name, role, state, state_since, tailnet_ip, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, '127.0.0.1', ?, ?)",
                    (machine_id, machine_id.title(), role, state, NOW, NOW, NOW),
                )
        SecretStore(self.paths).put("machine:power-pc", "agent_token", TOKEN)
        port = patch("ctl.machines.agent_client.AGENT_PORT", self.server.server_address[1])
        port.start()
        self.addCleanup(port.stop)
        self.machine = registry.get("power-pc", self.paths)
        self.client = agent_client.AgentClient(self.machine, self.paths)

    def test_sync_does_nothing_for_an_app_on_home(self):
        with patch.object(agent_client.AgentClient, "put_project") as put:
            agent_client.sync_project("demo", self.paths)
            self.state.place_app("demo", "home", None)
            agent_client.sync_project("demo", self.paths)
        put.assert_not_called()

    def test_sync_with_no_state_database_does_nothing(self):
        agent_client.sync_project("demo", RuntimePaths(self.root / "nowhere"))

    def test_sync_refuses_a_machine_that_is_asleep(self):
        self.state.place_app("demo", "power-pc", None)
        for state in ("asleep", "going_to_sleep", "waking"):
            self.state.set_machine_state("power-pc", state, now=NOW)
            with self.assertRaises(agent_client.MachineAsleep) as caught:
                agent_client.sync_project("demo", self.paths)
            self.assertEqual(str(caught.exception), "Power-Pc is asleep.")

    def test_sync_sends_the_project_to_its_machine(self):
        self.state.place_app("demo", "power-pc", None)
        source = self.paths.projects / "demo"
        source.mkdir(parents=True)
        (source / "docker-compose.yml").write_text("services: {}")
        # The same runtime root plays both machines here; the agent swaps the folder with itself.
        with patch.object(agent_client.AgentClient, "put_project") as put:
            agent_client.sync_project("demo", self.paths)
        put.assert_called_once_with("demo", source)

    def test_put_project_round_trips_a_folder(self):
        source = self.root / "source"
        (source / "conf").mkdir(parents=True)
        (source / "docker-compose.yml").write_text("services: {}")
        (source / "conf" / "a.conf").write_text("a")
        (source / ".env").write_text("A=1")
        self.assertTrue(self.client.put_project("demo", source))
        self.assertFalse(self.client.put_project("demo", source))
        with patch.object(agent_client.AgentClient, "_call", return_value={"ok": True}):
            self.assertTrue(self.client.put_project("demo", source))  # an older agent always replaces it
        target = self.paths.projects / "demo"
        self.assertEqual((target / "conf/a.conf").read_text(), "a")
        self.assertEqual(oct((target / ".env").stat().st_mode & 0o777), "0o600")
        self.client.delete_project("demo")
        self.assertFalse(target.exists())

    def test_a_big_folder_goes_through_a_temporary_file(self):
        source = self.root / "big"
        source.mkdir()
        (source / "blob").write_bytes(os.urandom(4096))
        with patch("ctl.machines.agent_client.IN_MEMORY_LIMIT", 64):
            self.client.put_project("demo", source)
        self.assertEqual(len((self.paths.projects / "demo" / "blob").read_bytes()), 4096)

    def test_health_facts_and_key_removal_reach_the_agent(self):
        self.assertTrue(self.client.health()["ok"])
        self.client.remove_key()

    def test_a_wrong_token_or_a_dead_machine_is_unreachable(self):
        SecretStore(self.paths).put("machine:power-pc", "agent_token", "wrong")
        with self.assertRaises(agent_client.MachineUnreachable) as caught:
            self.client.health()
        self.assertEqual(caught.exception.machine_name, "Power-Pc")
        SecretStore(self.paths).delete("machine:power-pc", "agent_token")
        with self.assertRaises(agent_client.MachineUnreachable):
            self.client.health()
        SecretStore(self.paths).put("machine:power-pc", "agent_token", TOKEN)
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaises(agent_client.MachineUnreachable):
            self.client.health()


if __name__ == "__main__":
    unittest.main()
