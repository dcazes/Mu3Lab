"""The program on another machine that does what Docker can't (docs/multi-machine-plan.md, 8.1).

Home calls it over the tailnet; it never calls home. It reports facts about this computer, receives
the project folders home renders, and removes home's SSH key when the machine leaves. It accepts
only home's tailnet address with the bearer token the installer wrote, so a phone or another
computer on the tailnet gets nothing.

It holds no Mu3Lab state: it never opens the state database or the secret store, and the only
secret it knows is its own token (``state/agent.token``). Keep it that way: this machine has
neither.

Run by ``mu3lab-agent.service`` as ``python -m ctl.machines.agent``.
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.parse
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil

from ctl.catalog.registry import load as load_registry
from ctl.engine.service_state import home_address, tailnet_dns_name, tailnet_ip, tailnet_online
from ctl.host import compute, hostinfo
from ctl.host.runtime import RuntimePaths
from ctl.machines import AGENT_PORT, HASH_HEADER, INCOMING, KEY_MARKER, PROTOCOL, stand_in_page
from ctl.manifest.models import APP_ID
from ctl.status import resource_usage
from ctl.status.host import observe_machine

MAX_REQUEST = 256 * 1024  # a JSON request body, such as home's hand-over to a machine that becomes home
MAX_UPLOAD = 200 * 1024 * 1024
MAX_UNPACKED = 2 * 1024**3  # a gzip bomb must not fill the disk
# How long one read or write on a connection may stall. The check of who is asking comes after the request
# line and headers are read, so without a limit any device on the tailnet could hold a thread open for ever.
REQUEST_TIMEOUT = 30.0
BIND_WAIT_SECONDS = 120  # the tailnet address can appear late after a boot
SAMPLE_SECONDS = 10  # how often the background thread looks at the processor and the connections
CPU_WINDOW = 30  # samples in the 5 minutes the processor average covers
CPU_BUSY = 25.0  # a 5-minute average above this is "working hard" (a transcode, a model download)
# Standing in without a person: not looked at before the shortest silence that can be chosen, then every minute;
# a try that failed is repeated after a while, and only a few times until home has spoken again.
AUTO_AFTER, AUTO_EVERY, AUTO_RETRY, AUTO_TRIES = 5 * 60.0, 60.0, 15 * 60.0, 3
TAILSCALE_API = ("api.tailscale.com", 443)
SLEEP_DELAY = 2.0  # the answer goes out before the computer suspends
RESTART_DELAY = 2.0  # the answer to an update goes out before the agent restarts itself
# What home may ask this machine to run: a release tag, or the exact commit of a checkout that has none.
UPDATE_REF = re.compile(r"v\d+\.\d+\.\d+|[0-9a-f]{7,40}")
LOGS = "logs"  # a folder in a project that its containers write to (the link's), so its content is theirs
PLACED = ".placed.json"  # in each app's project folder: the ports home says that app answers on
HOST_KEY = Path("/etc/ssh/ssh_host_ed25519_key.pub")
ROOT = Path(__file__).resolve().parents[2]
# An app's project, or a connector's: ``mcp-<connector>`` and one person's ``mcp-<connector>--<person>``.
CONNECTOR_PROJECT = re.compile(r"mcp-[a-z0-9][a-z0-9-]{1,30}(--[a-z0-9]+)?")
# The machine-link, tailnet relay and backup client projects home mirrors here, named after this machine's id.
PLATFORM_PROJECT = re.compile(r"(mu3lab-link|tailnet-relay|backup-client)-[a-z0-9][a-z0-9-]{0,39}")


class BadRequest(Exception):
    """A request the agent refuses; the message is safe to show home."""


class Agent:
    """One machine's answers, kept apart from HTTP so tests can call them directly."""

    def __init__(self, paths: RuntimePaths, ssh_dir: Path | None = None) -> None:
        self.paths = paths
        self.ssh_dir = ssh_dir or Path.home() / ".ssh"
        self.booted_at = datetime.fromtimestamp(psutil.boot_time(), UTC).isoformat(timespec="seconds")
        self.swapping = threading.Lock()  # two syncs of one project must not interleave
        self.cpu: deque[float] = deque(maxlen=CPU_WINDOW)
        self.last_activity = time.monotonic()
        self.launch: Callable[[list[str]], subprocess.CompletedProcess[str]] = _launch
        self.later: Callable[[Callable[[], None]], None] = _in_thread  # tests run it at once
        # The stand-in page (plan 16.7): when home last spoke to this agent (its start counts), and
        # wrong passphrases.
        self.home_heard = time.monotonic()
        self.stand_in_guard = stand_in_page.Guard()
        self.network_answers: Callable[[str, int], bool] = stand_in_page.answers
        # Standing in by itself: what Tailscale says is online, when to look again, tries, and the last reason not to.
        self.online: Callable[[str], bool | None] = tailnet_online
        self.turned_off: Callable[[str], bool] = stand_in_page.turned_off
        self.serves: Callable[[str], bool] = _serves
        self.names_next = 0.0
        self.auto_next = 0.0
        self.auto_tries = 0
        self.auto_reason = ""

    # ------------------------------------------------------------ who may ask

    def settings(self) -> dict[str, Any]:
        """``state/agent.json``; empty while the installer hasn't written it."""
        try:
            value = json.loads((self.paths.state / "agent.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def allows(self, client: str, authorization: str, *, previous_ok: bool = False) -> bool:
        """Whether this request comes from home's tailnet address with the right token.

        ``previous_ok`` also accepts the address home had before its last move, which is how a move
        that fails is told back to the machines that were told about the new home.
        """
        settings = self.settings()
        home = settings.get("home_tailnet_ip")
        if (
            previous_ok
            and client == settings.get("previous_home_tailnet_ip")
            and settings.get("previous_home_tailnet_ip")
        ):
            home = client
        try:
            token = (self.paths.state / "agent.token").read_text(encoding="utf-8").strip()
        except OSError:
            return False
        if not token or not isinstance(home, str) or not home:
            return False
        sent = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        # Both comparisons always run, so the answer's timing says nothing about which one failed.
        right_address = hmac.compare_digest(client.encode(), home.encode())
        right_token = hmac.compare_digest(sent.encode(), token.encode())
        if right_address and right_token:
            self.home_heard = time.monotonic()
            self.auto_tries = 0
            return True
        return False

    # ------------------------------------------------------------ answers

    def health(self) -> dict[str, Any]:
        from ctl.machines import (
            become_home,
            home_guard,
            make_home,
            own_version,
            passphrase,
            versions,  # imported here: it reads the store, which this process rarely needs
        )

        return {
            "ok": True,
            "version": versions.home_version(),
            "protocol": PROTOCOL,
            "booted_at": self.booted_at,
            "lan": _lan(),  # the router may change it at any time
            # Plan 16.7: the home generation it follows, and the state a step-down kept aside ("" if none).
            "generation": home_guard.read(self.paths.state),
            "diverged": home_guard.diverged(self.paths.root),
            # Home's copy is still here to stand in from: a takeover that was undone used it up.
            "copy": (self.paths.root / INCOMING / "mu3lab.db").is_file(),
            # It served Mu3Lab itself meanwhile: combined before anything replaces it (plan 16.16). "" when not.
            "own_version": own_version.waiting(self.paths),
            # It may stand in (it holds the passphrase's hash), and whether it is doing so at this moment.
            "stand_in": (self.paths.state / passphrase.FILE).is_file(),
            "taking_over": become_home.starting(self.paths),
            # It was home until a moment ago and is still becoming an ordinary machine (Move home's last step).
            "handing_over": make_home._unit_active(),
        }

    def facts(self) -> dict[str, Any]:
        """Hardware and addresses, in the fields of ``MachineFacts`` plus what joining records."""
        kind = compute.detect()
        gpu = resource_usage.gpu_memory(load_registry(), ROOT) if kind == "nvidia" else None
        memory = psutil.virtual_memory()
        return {
            "cpu_model": _cpu_model(),
            "cores": psutil.cpu_count() or 0,
            "memory_bytes": memory.total,
            "gpu_kind": kind,
            "video_device": compute.intel_video(),
            "gpu_name": (gpu or {}).get("name", ""),
            "gpu_memory_bytes": (gpu or {}).get("total", 0),
            "drives": _drives(self.paths),
            "media": _media(self.paths),
            "timezone": hostinfo.timezone(),
            **wake_state(self.settings()),
            "os": _os_name(),
            "kernel": platform.release(),
            "lan": _lan(),
            "tailnet_ip": tailnet_ip(),
            "dns_name": tailnet_dns_name(),
            "ssh_user": getpass.getuser(),
            "ssh_host_key": _read(HOST_KEY),
        }

    def system(self) -> dict[str, Any]:
        """What home's ``observe_system`` shows for itself, less backups, Tailscale Serve and the worker."""
        return {"ok": True, **observe_machine(load_registry(), ROOT)}

    # ------------------------------------------------------------ idle and sleep

    def placed(self) -> dict[int, str]:
        """The apps' ports and names, from the ``.placed.json`` home puts in each project it sends."""
        found: dict[int, str] = {}
        for path in sorted(self.paths.projects.glob(f"*/{PLACED}")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                found.update({int(port): str(data.get("name") or path.parent.name) for port in data["ports"]})
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return found

    def sample(self) -> None:
        """Take one reading of the processor; the background thread calls this every ``SAMPLE_SECONDS``."""
        self.cpu.append(psutil.cpu_percent(interval=None))
        self.idle()

    def idle(self) -> dict[str, Any]:
        """How busy this machine is: connections to its apps (not home's link), the processor, and for how long it was not."""
        apps = established_apps(_ss(), self.placed(), str(self.settings().get("home_tailnet_ip", "")))
        average = sum(self.cpu) / len(self.cpu) if self.cpu else 0.0
        reasons = [f"people connected to {name}" for name in sorted(set(apps))]
        if average > CPU_BUSY:
            reasons.append("working hard")
        if reasons:
            self.last_activity = time.monotonic()
        return {
            "connections": len(apps),
            "cpu_percent_5m": round(average, 1),
            "since_activity_seconds": int(time.monotonic() - self.last_activity),
            "busy_reasons": reasons,
        }

    def sleep(self) -> dict[str, Any]:
        """Suspend this computer in a moment, so the answer to home goes out first."""
        timer = threading.Timer(SLEEP_DELAY, _suspend)
        timer.daemon = True
        timer.start()
        return {"ok": True}

    def set_wake(self, kind: str, on: bool) -> dict[str, Any]:
        """Switch waking by cable (``lan``) or Wi-Fi (``wifi``) on or off through the root helper (plan 16.9)."""
        if kind not in {"lan", "wifi"}:
            raise BadRequest("That isn't a way to wake a computer.")
        try:
            result = subprocess.run(
                ["sudo", "-n", WAKE_HELPER, kind, "on" if on else "off"], capture_output=True, text=True, timeout=60
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise BadRequest(f"The wake switch couldn't be changed: {exc}") from exc
        if result.returncode:
            said = (result.stderr or result.stdout).strip().splitlines()
            reason = said[-1] if said else "the computer refused"
            if "password" in reason.lower() or "sudo" in reason.lower():
                reason = "this computer doesn't allow it yet. Run ./install.sh on it once"
            raise BadRequest(f"The wake switch couldn't be changed: {reason}.")
        return wake_state(self.settings())

    def power_off(self) -> dict[str, Any]:
        """Shut this computer down in a moment (Turn off, plan 16.11); refused when it may not."""
        if not _may("org.freedesktop.login1.power-off"):
            raise BadRequest("This computer doesn't let Mu3Lab shut it down yet. Run ./install.sh on it once.")
        timer = threading.Timer(SLEEP_DELAY, _power_off)
        timer.daemon = True
        timer.start()
        return {"ok": True}

    def update(self, ref: str) -> dict[str, Any]:
        """Move this machine to home's Mu3Lab version: fetch it, then install it and restart in the background.

        The answer says only that the release exists here; home waits for ``health`` to show the new
        version. A step that fails after that leaves the running version as it was, and home gives up
        waiting with a sentence.
        """
        self._refuse_while_taking_over()
        if not UPDATE_REF.fullmatch(ref):
            raise BadRequest("That isn't a Mu3Lab version.")
        git = ["git", "-C", str(ROOT)]
        try:
            self.launch([*git, "fetch", "--tags", "--quiet"])  # a failed fetch is fine when the release is here already
            found = self.launch([*git, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"])
        except (OSError, subprocess.SubprocessError) as exc:
            raise BadRequest(f"This machine couldn't look for that version: {exc}") from exc
        if found.returncode:
            raise BadRequest("This machine can't find that version.")
        self.later(lambda: self._install_update(ref))
        return {"ok": True}

    def _install_update(self, ref: str) -> None:
        from ctl.host import toolchain

        before = self.launch(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).stdout.strip()
        if self.launch(["git", "-C", str(ROOT), "checkout", "--quiet", "--detach", ref]).returncode:
            print(f"The update to {ref} could not be checked out.", file=sys.stderr, flush=True)
            return
        code, output = toolchain.sync_python(ROOT)
        if code:
            print(f"The update's packages could not be installed: {output[-300:]}", file=sys.stderr, flush=True)
            if before:  # keep running what was running
                self.launch(["git", "-C", str(ROOT), "checkout", "--quiet", "--detach", before])
            return
        time.sleep(RESTART_DELAY)
        self.launch(["systemctl", "--user", "restart", "mu3lab-agent"])

    # ------------------------------------------------------------ project folders

    def put_project(self, app_id: str, archive: Path, sha256: str) -> bool:
        """Replace ``projects/<app>`` with the folder in ``archive``, keeping the old one as ``.previous``.

        False when it held the same already. It is left alone then: running containers have its files and
        folders mounted, and would keep the ones of a folder that is moved aside now and deleted next time.
        """
        _check_project(app_id)
        self._refuse_while_taking_over()
        if not hmac.compare_digest(_sha256(archive), sha256.lower()):
            raise BadRequest("The project folder arrived damaged.")
        projects = self.paths.projects
        incoming = projects / f"{app_id}.incoming"
        with self.swapping:
            shutil.rmtree(incoming, ignore_errors=True)
            try:
                _unpack(archive, incoming)
                target, previous = projects / app_id, projects / f"{app_id}.previous"
                if target.is_dir() and _same(incoming, target):
                    return False
                if target.exists():
                    shutil.rmtree(previous, ignore_errors=True)
                    os.rename(target, previous)
                os.rename(incoming, target)
                return True
            finally:
                shutil.rmtree(incoming, ignore_errors=True)

    def _refuse_while_taking_over(self) -> None:
        """Home came back in the middle: what it would change here is what this machine is starting from."""
        from ctl.machines import become_home

        if become_home.starting(self.paths):
            raise BadRequest("This machine is taking over as home.")

    def delete_project(self, app_id: str) -> None:
        """Remove the project folder and its ``.previous``; an app's data is never here."""
        _check_project(app_id)
        with self.swapping:
            for suffix in ("", ".previous", ".incoming"):
                shutil.rmtree(self.paths.projects / f"{app_id}{suffix}", ignore_errors=True)

    def remove_key(self) -> None:
        """Take home's line out of ``authorized_keys``, leaving every other key as it was."""
        keys = self.ssh_dir / "authorized_keys"
        try:
            lines = keys.read_text(encoding="utf-8").splitlines(keepends=True)
        except FileNotFoundError:
            return
        kept = [line for line in lines if line.split()[-1:] != [KEY_MARKER]]
        if len(kept) == len(lines):
            return
        temporary = keys.with_name(f"{keys.name}.mu3lab")
        temporary.write_text("".join(kept), encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, keys)

    def set_home(self, tailnet_ip: str) -> None:
        """Home moved: trust its new address, in ``agent.json`` and in the ``from=`` of home's key line.

        The key stays the same (home's key pair moves with it). The address home had is kept, so a
        move that fails can be told back from there.
        """
        from ctl.install import join as install_join

        try:
            address = str(ipaddress.ip_address(tailnet_ip))
        except ValueError:
            raise BadRequest("That isn't a private network address.") from None
        try:
            lines = (self.ssh_dir / "authorized_keys").read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        line = next((item.split() for item in lines if item.split()[-1:] == [KEY_MARKER]), None)
        if line is None:
            raise BadRequest("This machine has no key from home to update.")
        install_join.install_home_key(" ".join(line[-3:-1]), address, self.ssh_dir)
        before = self.settings().get("home_tailnet_ip")
        install_join.write_settings(self.paths, home_tailnet_ip=address, previous_home_tailnet_ip=before)

    def become_home(self, action: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start, as its own unit, the program that makes this machine the home machine (``ctl.machines.become_home``).

        ``start``'s body (home's tokens among it) is written to a private file the program deletes
        once read; it is never logged.
        """
        from ctl.machines import become_home

        input_file = None
        if action == "start":
            if not isinstance(body, dict) or not body:
                raise BadRequest("That is not a request.")
            descriptor, name = tempfile.mkstemp(dir=_scratch(self.paths), prefix=".become-home-input-", suffix=".json")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(body, handle)
            input_file = Path(name)
        try:
            result = self.launch(become_home.launch_argv(action, self.paths, input_file))
        except (OSError, subprocess.SubprocessError) as exc:
            _drop(input_file)
            raise BadRequest(f"This machine couldn't start that: {exc}") from exc
        if result.returncode:
            _drop(input_file)
            said = (result.stdout + result.stderr).strip()
            if "already" in said.lower() or "exists" in said.lower():
                raise BadRequest("This machine is already busy with it.")
            raise BadRequest(f"This machine couldn't start that: {said[-200:]}")
        return {"ok": True}

    def set_stand_in(self, hash_text: str) -> dict[str, Any]:
        """Keep (or, given "", delete) the takeover passphrase's hash that guards this machine's stand-in page.

        Only the hash comes here; the passphrase itself never leaves home (docs/multi-machine-plan.md, 16.5).
        """
        from ctl.machines import passphrase

        path = self.paths.state / passphrase.FILE
        if not hash_text:
            path.unlink(missing_ok=True)
            return {"ok": True, "stand_in": False}
        if not passphrase.valid_hash(hash_text):
            raise BadRequest("That isn't a passphrase hash.")
        from ctl.store.secret_file import write_atomic

        write_atomic(path, (hash_text.strip() + "\n").encode())
        return {"ok": True, "stand_in": True}

    # ------------------------------------------------------------ the stand-in page (plan 16.7)

    def _stand_in_facts(self) -> tuple[dict[str, Any], bool]:
        from ctl.machines import passphrase, stand_in

        try:
            facts = stand_in.copy_facts(self.paths)
        except (OSError, LookupError, ValueError) as exc:
            print(f"The copy couldn't be read: {exc}", file=sys.stderr, flush=True)
            facts = {}
        if facts.get("home_id") == self.settings().get("machine_id"):
            facts = {}  # from when this machine was home itself: the new home sends its own copy soon
        return facts, (self.paths.state / passphrase.FILE).is_file()

    def _stand_in_busy(self) -> str:
        from ctl.machines import become_home

        record = become_home.read_record(self.paths)
        if record.get("action") == "start" and record.get("state") in {"running", "done"}:
            return "This machine is already starting Mu3Lab, or serving it."
        return ""

    def _home_on_network(self, facts: dict[str, Any]) -> bool:
        from ctl.machines import LINK_CONTROL_PORT

        home_ip = str(self.settings().get("home_tailnet_ip") or "")
        return self.network_answers(home_ip, LINK_CONTROL_PORT) or self.network_answers(
            str(facts.get("home_lan_ip") or ""), 22
        )

    def stand_in_view(self, message: str = "") -> str:
        from ctl.machines import stand_in

        facts, has_hash = self._stand_in_facts()
        reason = stand_in_page.offer(facts, time.monotonic() - self.home_heard, has_hash, self._stand_in_busy())
        return stand_in_page.page(
            facts,
            reason=reason,
            copy_at=stand_in.copy_time(self.paths),
            home_on_network=not reason and self._home_on_network(facts),
            message=message,
            paused=self.stand_in_guard.paused(),
        )

    def stand_in(self, given: str, confirmed: bool) -> tuple[bool, str]:
        """Check the passphrase and start standing in; (started, the page to show)."""
        from ctl.machines import home_address, passphrase, stand_in

        facts, has_hash = self._stand_in_facts()
        reason = stand_in_page.offer(facts, time.monotonic() - self.home_heard, has_hash, self._stand_in_busy())
        if reason or self.stand_in_guard.paused():
            return False, self.stand_in_view()
        try:
            saved = (self.paths.state / passphrase.FILE).read_text(encoding="utf-8")
        except OSError:
            return False, self.stand_in_view()
        if not passphrase.matches(given, saved):
            self.stand_in_guard.failed()
            return False, self.stand_in_view("That isn't the takeover passphrase.")
        self.stand_in_guard.succeeded()
        if self._home_on_network(facts) and not confirmed:
            return False, self.stand_in_view("Tick the box to serve here while the home machine is on.")
        try:
            stand_in.launch(self.paths)
        except (stand_in.StandInError, OSError, subprocess.SubprocessError) as exc:
            return False, self.stand_in_view(f"Standing in couldn't start: {exc}")
        address = facts.get("home_dns_name") if facts.get("can_rename") else tailnet_dns_name()
        return True, stand_in_page.progress_page(home_address.dashboard_url(str(address or "")))

    def consider_standing_in(self) -> bool:
        """Stand in without a person, when that is switched on and the home is surely off; True when it starts.

        Two homes are worse than none, so silence alone is never enough: this machine may be the one that lost
        its network. Either the home's own wake page says Mu3Lab was turned off there, or nothing of the home
        answers on either network and Tailscale's service, which sees both machines from outside, says that this
        one is online and the home isn't.
        """
        now = time.monotonic()
        if now - self.home_heard < AUTO_AFTER or now < self.auto_next:
            return False
        self.auto_next = now + AUTO_EVERY
        facts, has_hash = self._stand_in_facts()
        if not facts.get("automatic"):
            reason = "it waits for an administrator (Settings > Machines)." if facts else "it has no copy of the home."
            self._say_why(reason)
            return False
        reason = stand_in_page.offer(facts, now - self.home_heard, has_hash, self._stand_in_busy())
        if not reason:
            reason = self._doubt(facts)
        if reason:
            self._say_why(reason)
            return False
        from ctl.machines import stand_in

        self.auto_tries += 1
        self.auto_next = now + AUTO_RETRY
        self.auto_reason = ""
        print(f"{facts['home_name']} is off: standing in by itself.", file=sys.stderr, flush=True)
        try:
            stand_in.launch(self.paths, automatic=True)
        except (stand_in.StandInError, OSError, subprocess.SubprocessError) as exc:
            print(f"Standing in couldn't start: {exc}", file=sys.stderr, flush=True)
            return False
        return True

    def _say_why(self, reason: str) -> None:
        """Once for each reason: a takeover that never comes must not be silent in the log."""
        if reason != self.auto_reason:
            print(f"Not standing in by itself: {reason}", file=sys.stderr, flush=True)
        self.auto_reason = reason

    def _doubt(self, facts: dict[str, Any]) -> str:
        """Why the home may not really be off, or couldn't be replaced now; "" when there is no doubt."""
        if self.auto_tries >= AUTO_TRIES:
            return "it was tried and undone several times; this machine's page can still start it."
        if not facts.get("can_rename"):
            return "Mu3Lab's address can't be moved here."
        if self.online("") is not True or not self.network_answers(*TAILSCALE_API):
            return "this machine isn't connected to Tailscale."
        own_id = self.settings().get("machine_id")
        if any(self.serves(ip) for name, ip in facts["others"].items() if name not in {own_id, facts["home_id"]}):
            return "another machine already serves Mu3Lab."
        if self.turned_off(str(facts["home_dns_name"])):
            return ""  # the home says so itself: its computer is on, with Mu3Lab turned off there
        if self._home_on_network(facts):
            return "the home machine still answers on the network."
        if self.online(str(facts["home_node_id"])) is not False:
            return "Tailscale doesn't say the home machine is offline."
        return ""

    def give_names_back(self) -> None:
        """An undone takeover couldn't give the Tailscale names back (no network, say): keep trying, once a minute."""
        from ctl.machines import become_home

        now = time.monotonic()
        if now >= self.names_next and (self.paths.state / become_home.RENAMED).is_file():
            self.names_next = now + AUTO_EVERY
            if not become_home.starting(self.paths):
                become_home.names_back(self.paths, lambda line: print(line, file=sys.stderr, flush=True))

    def stand_in_status(self) -> dict[str, Any]:
        from ctl.machines import become_home

        record = become_home.read_record(self.paths)
        shown = {key: record.get(key, "") for key in ("action", "state", "step", "detail", "error", "cause", "address")}
        return shown | {"taking_over": become_home.starting(self.paths)}

    def become_home_record(self) -> dict[str, Any]:
        from ctl.machines import become_home

        return {"ok": True, **become_home.read_record(self.paths)}

    def forget_home(self) -> None:
        """Forget home: take its key out and delete ``state/agent.json``, so this computer can join again.

        The agent keeps running (and keeps its token); with no ``agent.json`` it answers no one
        until the installer is run again with a new code.
        """
        self.remove_key()
        (self.paths.state / "agent.json").unlink(missing_ok=True)


def _ss() -> str:
    """The established TCP connections, one per line, from ``ss``."""
    try:
        return subprocess.run(
            ["ss", "-Htn", "state", "established"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def established_apps(text: str, ports: dict[int, str], home: str) -> list[str]:
    """The app name of each connection to one of ``ports`` in ``ss -Htn`` output, leaving out home's link.

    Everything home sends (the link's requests and its keep-alive probes) arrives from this machine's
    own loopback address or from home's tailnet address, so those can't tell a person from a probe: home
    watches that traffic itself, in the link's log. What is left are devices that connect directly.
    """
    found = []
    for line in text.splitlines():
        columns = line.split()
        if len(columns) < 4:
            continue
        port = columns[2].rpartition(":")[2]
        peer = columns[3].rpartition(":")[0].strip("[]").removeprefix("::ffff:")
        if port.isdigit() and int(port) in ports and not peer.startswith("127.") and peer not in {"::1", home}:
            found.append(ports[int(port)])
    return found


def _in_thread(work: Callable[[], None]) -> None:
    threading.Thread(target=work, daemon=True).start()


def _launch(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)


def _drop(path: Path | None) -> None:
    if path is not None:
        path.unlink(missing_ok=True)


def _suspend() -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["systemctl", "suspend"], check=False, timeout=30)


WAKE_HELPER = "/usr/local/libexec/mu3lab-wake"


def wake_state(settings: dict[str, Any]) -> dict[str, Any]:
    """``wol`` and ``wowlan`` (supported, enabled or none) and whether the switches may be used (``wake_switch``).

    The helper answers fully as root; without that permission it still sees the Wi-Fi card, and the cable's
    state is what joining recorded.
    """
    recorded = settings.get("wol", "none")
    for argv in (["sudo", "-n", WAKE_HELPER, "status"], [WAKE_HELPER, "status"]):
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=20)
            answer = json.loads(result.stdout.strip().splitlines()[-1]) if result.returncode == 0 else None
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            answer = None
        if isinstance(answer, dict):
            allowed = argv[0] == "sudo"
            lan = answer.get("lan") if allowed else (recorded if answer.get("lan_iface") else "none")
            return {
                "wol": lan if lan in {"supported", "enabled", "none"} else "none",
                "wowlan": answer.get("wifi") if answer.get("wifi") in {"supported", "enabled", "none"} else "none",
                "wake_switch": allowed,
            }
    return {"wol": recorded, "wowlan": "none", "wake_switch": False}


def _power_off() -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["systemctl", "poweroff"], check=False, timeout=30)


def _may(action: str) -> bool:
    """Ask polkit, without doing it, whether this program may do ``action``."""
    try:
        result = subprocess.run(
            ["pkcheck", "--action-id", action, "--process", str(os.getpid())],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _media(paths: RuntimePaths) -> list[str]:
    """The names of the library folders under this machine's media folder."""
    try:
        return sorted(item.name for item in paths.media.iterdir() if item.is_dir())
    except OSError:
        return []


def _check_project(app_id: str) -> None:
    if not (APP_ID.fullmatch(app_id) or CONNECTOR_PROJECT.fullmatch(app_id) or PLATFORM_PROJECT.fullmatch(app_id)):
        raise BadRequest("That is not a project name.")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _same(new: Path, old: Path) -> bool:
    """Whether two project folders hold the same, what containers wrote to ``LOGS`` aside."""
    try:
        return _content(new) == _content(old)
    except OSError:  # a file only a container's user may read: home never sent that one
        return False


def _content(folder: Path) -> dict[str, str]:
    found = {}
    for path in folder.rglob("*"):
        name = path.relative_to(folder)
        if name.parts[0] == LOGS and len(name.parts) > 1:
            continue
        if path.is_symlink():
            found[str(name)] = f"link {os.readlink(path)}"
        elif path.is_file():
            found[str(name)] = f"file {path.stat().st_mode:o} {_sha256(path)}"
        else:
            found[str(name)] = "folder" if path.is_dir() else "other"
    return found


def _unpack(archive: Path, destination: Path) -> None:
    """Unpack a project tarball, refusing anything that could write outside ``destination``.

    Absolute paths are refused here, because the ``data`` filter would quietly strip the slash. The
    filter refuses ``..``, links pointing outside and device or fifo files. Modes are then set the
    way home keeps its own projects: private folders, files readable by the owner and group, and
    ``.env`` for the owner alone. A file that was executable stays so (an entrypoint script a
    container runs), and one home made readable by everyone stays so: a container that drops all
    capabilities (the tailnet relay's nginx) can only read a bind-mounted file through that bit.
    """
    destination.mkdir(mode=0o750, parents=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            if any(member.name.startswith("/") for member in members):
                raise BadRequest("The project folder has an absolute path in it.")  # the filter would strip it
            if sum(member.size for member in members) > MAX_UNPACKED:
                raise BadRequest("The project folder is too large.")
            tar.extractall(destination, filter="data")
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise BadRequest(f"The project folder could not be unpacked: {exc}") from exc
    for path in [destination, *destination.rglob("*")]:
        if path.is_symlink():
            continue
        if path.is_dir():
            path.chmod(0o750)
        elif path.name == ".env":
            path.chmod(0o600)
        else:
            mode = path.stat().st_mode
            path.chmod((0o750 if mode & 0o100 else 0o640) | (mode & 0o004))


# ---------------------------------------------------------------- facts


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _cpu_model() -> str:
    for line in _read(Path("/proc/cpuinfo")).splitlines():
        if line.startswith("model name"):
            return line.partition(":")[2].strip()
    return ""


def _os_name() -> str:
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME", "")
    except OSError:
        return ""


def _drives(paths: RuntimePaths) -> list[dict[str, Any]]:
    """Each real drive (not tmpfs, snaps or loop devices): where it is mounted, its size and what home needs to choose one.

    ``main`` marks the drive that holds Mu3Lab's data folder, ``writable`` whether this user can write to
    it and ``fstype`` its filesystem. Home picks where a moved library goes from these; the first three
    keys are what older homes read.
    """
    data = paths.data if paths.data.exists() else paths.root
    try:
        data_device = os.stat(data).st_dev
    except OSError:
        data_device = None
    found, seen = [], set()
    for part in psutil.disk_partitions(all=False):
        # A drive mounted in several places (bind mounts, subvolumes) is counted once.
        if not part.device.startswith("/dev/") or part.device.startswith("/dev/loop") or part.device in seen:
            continue
        seen.add(part.device)
        try:
            usage = psutil.disk_usage(part.mountpoint)
            device = os.stat(part.mountpoint).st_dev
        except OSError:
            continue
        found.append(
            {
                "mount": part.mountpoint,
                "total": usage.total,
                "used": usage.used,
                "free_bytes": usage.free,
                "fstype": part.fstype,
                "main": data_device is not None and device == data_device,
                "writable": os.access(part.mountpoint, os.W_OK),
            }
        )
    return found


def _lan() -> dict[str, str]:
    """The home-network address, hardware address, interface and network of the default route."""
    address = home_address()
    if address is None:
        return {"ip": "", "mac": "", "iface": "", "cidr": ""}
    mac = _read(Path("/sys/class/net") / address.device / "address")
    return {"ip": address.ip, "mac": mac, "iface": address.device, "cidr": address.network}


# ---------------------------------------------------------------- HTTP


def handler(agent: Agent) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Mu3Lab"
        sys_version = ""
        timeout = REQUEST_TIMEOUT  # ``StreamRequestHandler`` puts it on the connection's socket

        def log_message(self, format: str, *args: Any) -> None:
            pass  # home polls often; a journal line for each would bury real ones

        def _send(self, status: int, value: dict[str, Any] | None = None) -> None:
            body = json.dumps(value).encode() if value is not None else b""
            self.send_response(status)
            if value is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _body(self, limit: int) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0:  # ``read(-1)`` would wait for the other end to close
                    raise ValueError(length)
                body = json.loads(self.rfile.read(min(length, limit)))
            except ValueError as exc:
                raise BadRequest("That is not a request.") from exc
            if not isinstance(body, dict):
                raise BadRequest("That is not a request.")
            return body

        def _run(self, route: Any, *, previous_ok: bool = False) -> None:
            """Answer one request: the check comes first, so a stranger learns nothing, not even the paths."""
            if not agent.allows(self.client_address[0], self.headers.get("Authorization", ""), previous_ok=previous_ok):
                self._send(HTTPStatus.FORBIDDEN)
                return
            path = self.path.split("?", 1)[0]
            try:
                self._send(HTTPStatus.OK, route(path))
            except BadRequest as exc:
                self._send(HTTPStatus.BAD_REQUEST, {"ok": False, "message": str(exc)})
            except LookupError:
                self._send(HTTPStatus.NOT_FOUND, {"ok": False, "message": "No such address."})
            except OSError as exc:
                print(f"{self.command} {path} failed: {exc}", file=sys.stderr, flush=True)
                self._send(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": "This machine couldn't do that."})

        def _page(self, status: int, text: str) -> None:
            body = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; "
                "script-src 'unsafe-inline'; connect-src 'self'; form-action 'self'",
            )
            self.end_headers()
            self.wfile.write(body)

        def _stand_in(self) -> bool:
            """The stand-in page: no token (home is what's missing), tailnet addresses only. True when answered."""
            path = self.path.split("?", 1)[0]
            if path not in {"/stand-in", "/stand-in/status"}:
                return False
            if not stand_in_page.on_tailnet(self.client_address[0]):
                self._send(HTTPStatus.FORBIDDEN)
                return True
            if self.command == "GET" and path == "/stand-in/status":
                self._send(HTTPStatus.OK, agent.stand_in_status())
            elif self.command == "GET":
                self._page(HTTPStatus.OK, agent.stand_in_view())
            elif path == "/stand-in":
                length = min(int(self.headers.get("Content-Length") or 0), 4096)
                form = urllib.parse.parse_qs(self.rfile.read(length).decode(errors="replace"))
                started, text = agent.stand_in(
                    (form.get("passphrase") or [""])[0], (form.get("confirm") or [""])[0] == "yes"
                )
                self._page(HTTPStatus.OK if started else HTTPStatus.FORBIDDEN, text)
            else:
                self._send(HTTPStatus.NOT_FOUND)
            return True

        def do_GET(self) -> None:
            if self._stand_in():
                return

            def route(path: str) -> dict[str, Any]:
                answers = {
                    "/v1/health": agent.health,
                    "/v1/facts": agent.facts,
                    "/v1/system": agent.system,
                    "/v1/idle": agent.idle,
                    "/v1/become-home": agent.become_home_record,
                }
                if path not in answers:
                    raise LookupError(path)
                return answers[path]()

            self._run(route)

        def do_PUT(self) -> None:
            def route(path: str) -> dict[str, Any]:
                if path == "/v1/home":
                    agent.set_home(str(self._body(4096).get("home_tailnet_ip") or ""))
                    return {"ok": True}
                if path == "/v1/stand-in":
                    return agent.set_stand_in(str(self._body(4096).get("hash") or ""))
                app_id = _project_of(path)
                length = int(raw) if (raw := self.headers.get("Content-Length", "")).isdigit() else 0
                if not 0 < length <= MAX_UPLOAD:
                    raise BadRequest("The project folder is empty or too large.")
                with tempfile.NamedTemporaryFile(dir=_scratch(agent.paths), prefix=".upload-") as upload:
                    remaining = length
                    while remaining:
                        block = self.rfile.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise BadRequest("The project folder ended early.")
                        upload.write(block)
                        remaining -= len(block)
                    upload.flush()
                    replaced = agent.put_project(app_id, Path(upload.name), self.headers.get(HASH_HEADER, ""))
                return {"ok": True, "replaced": replaced}

            # A move that failed is told back from the address home had before, so this call allows it.
            self._run(route, previous_ok=self.path.split("?", 1)[0] == "/v1/home")

        def do_DELETE(self) -> None:
            def route(path: str) -> dict[str, Any]:
                if path == "/v1/home":
                    agent.forget_home()
                    return {"ok": True}
                agent.delete_project(_project_of(path))
                return {"ok": True}

            self._run(route)

        def do_POST(self) -> None:
            if self._stand_in():
                return

            def route(path: str) -> dict[str, Any]:
                if path == "/v1/power/sleep":
                    return agent.sleep()
                if path == "/v1/power/off":
                    return agent.power_off()
                if path == "/v1/wake":
                    body = self._body(4096)
                    return agent.set_wake(str(body.get("kind") or ""), body.get("on") is True)
                if path == "/v1/update":
                    return agent.update(str(self._body(4096).get("ref") or ""))
                action = path.removeprefix("/v1/become-home/")
                if action in {"prepare", "start", "abort"} and path.startswith("/v1/become-home/"):
                    return agent.become_home(action, self._body(MAX_REQUEST) if action == "start" else None)
                if path != "/v1/authorized-key":
                    raise LookupError(path)
                if self._body(4096).get("action") != "remove":
                    raise BadRequest("That is not a request.")
                agent.remove_key()
                return {"ok": True}

            self._run(route)

    return Handler


def _project_of(path: str) -> str:
    prefix = "/v1/projects/"
    if not path.startswith(prefix):
        raise LookupError(path)
    return path.removeprefix(prefix)


def _scratch(paths: RuntimePaths) -> Path:
    """Where uploads wait while they are checked: beside the projects, so the swap stays on one disk."""
    paths.projects.mkdir(mode=0o750, parents=True, exist_ok=True)
    return paths.projects


def bind(address: str, agent: Agent, port: int = AGENT_PORT, wait: float = BIND_WAIT_SECONDS) -> ThreadingHTTPServer:
    """Listen on ``address`` (this machine's tailnet address when empty), waiting for it to exist.

    Tailscale can come up after this program on a boot, and until it does its address can't be
    bound. The address is looked up again on every try for the same reason.
    """
    deadline = time.monotonic() + wait
    while True:
        host = address or tailnet_ip()
        try:
            if not host:
                raise OSError("this machine has no tailnet address yet")
            server = ThreadingHTTPServer((host, port), handler(agent))
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise
            print(f"Waiting for the tailnet address: {exc}", file=sys.stderr, flush=True)
            time.sleep(2)
            continue
        server.daemon_threads = True
        return server


def _sample_forever(agent: Agent) -> None:
    while True:
        agent.sample()
        try:
            agent.give_names_back()
            agent.consider_standing_in()
        except Exception as exc:  # whatever went wrong, the next look may go right
            print(f"Looking for a silent home failed: {exc!r}", file=sys.stderr, flush=True)
        time.sleep(SAMPLE_SECONDS)


def _serves(address: str) -> bool:
    """Whether the machine at a tailnet address is a home: only a home tells its generation there."""
    from ctl.machines import home_guard

    return isinstance(home_guard._ask(address).get("generation"), int)


def _undo_interrupted(paths: RuntimePaths) -> None:
    """A power cut while this machine was taking over left it half home: put it back, so it can try again."""
    from ctl.machines import become_home

    become_home.mend_folders(paths)
    if become_home.interrupted(paths):
        print("Standing in was interrupted: putting this machine back.", file=sys.stderr, flush=True)
        _launch(become_home.launch_argv("abort", paths))


@dataclass(frozen=True)
class _PathsWithState(RuntimePaths):
    """The usual folders, with ``state`` somewhere else: the old home machine answers as an ordinary
    machine from ``state.helper`` while its own ``state`` is still the home's."""

    state_folder: Path = Path()

    @property
    def state(self) -> Path:
        return self.state_folder


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--listen", default="", help="<ip>:<port>; default: this machine's tailnet address")
    parser.add_argument("--state", type=Path, help="read agent.json and agent.token from this folder instead of state/")
    args = parser.parse_args(argv)
    address, _, port = args.listen.partition(":")
    paths = RuntimePaths()
    agent = Agent(_PathsWithState(paths.root, args.state) if args.state else paths)
    _undo_interrupted(agent.paths)
    threading.Thread(target=_sample_forever, args=(agent,), daemon=True).start()
    server = bind(address, agent, int(port) if port else AGENT_PORT)
    print(f"The agent answers on port {server.server_port}.", flush=True)
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
