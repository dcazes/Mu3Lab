"""What a machine's agent does for a move of the home machine: start the program, and learn where home is now (plan 14.6)."""

from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace

import httpx

from ctl.machines import agent_client, become_home, registry
from tests.test_machine_agent import NOW, TOKEN, AgentServerCase

KEY = "ssh-ed25519 " + "A" * 68
LINE = f'restrict,from="127.0.0.1",command="docker system dial-stdio" {KEY} mu3lab-home\n'


class LaunchCase(AgentServerCase):
    def setUp(self) -> None:
        super().setUp()
        self.launched: list[list[str]] = []
        self.result = SimpleNamespace(returncode=0, stdout="", stderr="")

        def launch(argv):
            self.launched.append(argv)
            return self.result

        self.agent.launch = launch


class BecomeHomeEndpointTests(LaunchCase):
    def test_only_home_with_its_token_may_ask(self) -> None:
        for method, path in (
            ("POST", "/v1/become-home/prepare"),
            ("POST", "/v1/become-home/start"),
            ("POST", "/v1/become-home/abort"),
            ("GET", "/v1/become-home"),
            ("PUT", "/v1/home"),
        ):
            for token in ("wrong", None):
                self.assertEqual(self.call(method, path, token=token, json={"x": 1}).status_code, 403, path)
        self.assertEqual(self.launched, [])

    def test_prepare_and_abort_start_their_own_unit(self) -> None:
        for action in ("prepare", "abort"):
            self.assertEqual(self.call("POST", f"/v1/become-home/{action}").json(), {"ok": True})
        self.assertEqual(
            self.launched,
            [become_home.launch_argv(action, self.paths) for action in ("prepare", "abort")],
        )
        self.assertEqual(self.launched[0][:4], ["systemd-run", "--user", "--collect", "--unit=mu3lab-become-home"])

    def test_start_writes_the_body_to_a_private_file_and_passes_only_its_name(self) -> None:
        body = {"old_home": {"agent_token": "SECRET-TOKEN"}, "stayed": []}
        seen = {}

        def launch(argv):
            file = argv[argv.index("--input") + 1]
            seen["mode"] = oct(Path(file).stat().st_mode & 0o777)
            seen["body"] = json.loads(Path(file).read_text())
            self.launched.append(argv)
            return self.result

        self.agent.launch = launch
        self.assertEqual(self.call("POST", "/v1/become-home/start", json=body).status_code, 200)
        self.assertEqual((seen["mode"], seen["body"]), ("0o600", body))
        (argv,) = self.launched
        self.assertNotIn("SECRET-TOKEN", " ".join(argv))
        self.assertEqual(argv[-4:-2], ["ctl.machines.become_home", "start"])

    def test_start_without_a_body_is_refused_and_nothing_starts(self) -> None:
        self.assertEqual(self.call("POST", "/v1/become-home/start", json={}).status_code, 400)
        self.assertEqual(self.launched, [])

    def test_a_unit_that_is_already_running_gives_a_sentence_and_leaves_no_file_behind(self) -> None:
        self.result = SimpleNamespace(returncode=1, stdout="", stderr="Unit mu3lab-become-home.service already exists.")
        response = self.call("POST", "/v1/become-home/start", json={"stayed": []})
        self.assertEqual(
            (response.status_code, response.json()["message"]), (400, "This machine is already busy with it.")
        )
        self.assertEqual(list(self.paths.projects.glob(".become-home-input-*")), [])

    def test_a_unit_that_cannot_start_is_a_sentence_too(self) -> None:
        def launch(argv):
            raise subprocess.TimeoutExpired(argv, 60)

        self.agent.launch = launch
        response = self.call("POST", "/v1/become-home/abort")
        self.assertEqual(response.status_code, 400)
        self.assertIn("couldn't start", response.json()["message"])

    def test_the_progress_record_is_handed_over(self) -> None:
        self.assertEqual(self.call("GET", "/v1/become-home").json(), {"ok": True})
        become_home.write_record(self.paths, action="start", state="running", step="swap_state", detail="x")
        body = self.call("GET", "/v1/become-home").json()
        self.assertEqual((body["state"], body["step"]), ("running", "swap_state"))


class SetHomeTests(LaunchCase):
    def setUp(self) -> None:
        super().setUp()
        (self.ssh / "authorized_keys").write_text(f"ssh-ed25519 AAA person@laptop\n{LINE}")

    def put(self, address: str):
        return self.call("PUT", "/v1/home", json={"home_tailnet_ip": address})

    def test_home_s_new_address_is_trusted_and_its_key_line_follows_it(self) -> None:
        self.assertEqual(self.put("100.64.0.9").status_code, 200)
        settings = json.loads((self.paths.state / "agent.json").read_text())
        self.assertEqual(
            (settings["home_tailnet_ip"], settings["previous_home_tailnet_ip"]), ("100.64.0.9", "127.0.0.1")
        )
        self.assertEqual(settings["wol"], "enabled")  # the rest is kept
        lines = (self.ssh / "authorized_keys").read_text().splitlines()
        self.assertEqual(lines[0], "ssh-ed25519 AAA person@laptop")
        self.assertEqual(lines[1], f'restrict,from="100.64.0.9",command="docker system dial-stdio" {KEY} mu3lab-home')
        self.assertEqual(len(lines), 2)

    def test_the_old_address_may_only_tell_it_back_never_ask_for_anything_else(self) -> None:
        self.assertEqual(self.put("100.64.0.9").status_code, 200)
        self.assertEqual(self.call("GET", "/v1/health").status_code, 403)  # not home any more
        self.assertEqual(self.put("127.0.0.1").status_code, 200)  # but it can say "it stays here"
        self.assertEqual(self.call("GET", "/v1/health").status_code, 200)

    def test_an_address_that_is_not_an_address_changes_nothing(self) -> None:
        before = (self.paths.state / "agent.json").read_text()
        self.assertEqual(self.put("not-an-address").status_code, 400)
        self.assertEqual((self.paths.state / "agent.json").read_text(), before)

    def test_a_machine_with_no_key_from_home_is_refused(self) -> None:
        (self.ssh / "authorized_keys").write_text("ssh-ed25519 AAA person@laptop\n")
        self.assertEqual(self.put("100.64.0.9").status_code, 400)


class ClientTests(unittest.TestCase):
    def client(self, seen: list[httpx.Request]) -> agent_client.AgentClient:
        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"ok": True, "state": "running"})

        machine = registry.Machine(
            id="small", name="Small", icon="server", role="helper", power="always_on", idle_minutes=60,
            wake_for_backups=True, keep_awake_until=None, node_id="", tailnet_ip="100.64.0.2", dns_name="",
            ssh_user="", lan_ip="", lan_mac="", lan_iface="", lan_cidr="", facts_json="{}", agent_version="",
            state="on", state_since=NOW, last_seen=None, last_wake_seconds=None, created_at=NOW, updated_at=NOW,
        )  # fmt: skip
        client = agent_client.AgentClient(machine, transport=httpx.MockTransport(answer))
        return client

    def test_the_calls_go_to_the_endpoints_the_agent_serves(self) -> None:
        from unittest.mock import patch

        seen: list[httpx.Request] = []
        with patch("ctl.store.secrets.SecretStore.get", lambda self, scope, name: TOKEN):
            client = self.client(seen)
            client.become_home("prepare")
            client.become_home("start", {"stayed": ["a"]})
            client.become_home("abort")
            client.become_home_record()
            client.set_home("100.64.0.9")
            with self.assertRaises(ValueError):
                client.become_home("format")
        # A slow answer is waited for; a machine that is off is still noticed quickly.
        limits = {(r.extensions["timeout"]["read"], r.extensions["timeout"]["connect"]) for r in seen}
        self.assertEqual(limits, {(agent_client.SLOW_TIMEOUT, agent_client.TIMEOUT)})
        calls = [(request.method, request.url.path) for request in seen]
        self.assertEqual(
            calls,
            [
                ("POST", "/v1/become-home/prepare"),
                ("POST", "/v1/become-home/start"),
                ("POST", "/v1/become-home/abort"),
                ("GET", "/v1/become-home"),
                ("PUT", "/v1/home"),
            ],
        )
        self.assertEqual(json.loads(seen[1].content), {"stayed": ["a"]})
        self.assertEqual(json.loads(seen[4].content), {"home_tailnet_ip": "100.64.0.9"})
