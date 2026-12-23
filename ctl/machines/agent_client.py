"""Home's side of the agent on another machine (docs/multi-machine-plan.md, 8.2).

``AgentClient`` asks one machine's agent (``ctl.machines.agent``) over the tailnet. The token it
sends is in the secret store under the machine's own scope, written when the machine joined.
"""

from __future__ import annotations

import hashlib
import tarfile
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any

import httpx

from ctl.host.runtime import RuntimePaths
from ctl.machines import AGENT_PORT, HASH_HEADER, registry
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore

TIMEOUT = 5.0
SLOW_TIMEOUT = 30.0  # work that can first wake a disk, a graphics card or a program there
UPLOAD_TIMEOUT = 300.0
UPDATE_TIMEOUT = 180.0  # the machine fetches the release before it answers
IN_MEMORY_LIMIT = 50 * 1024 * 1024  # a bigger folder is tarred into a temporary file instead
SECRET_NAME = "agent_token"


class MachineUnreachable(Exception):
    """The machine's agent didn't answer, or refused; ``detail`` says why in plain words."""

    def __init__(self, machine_name: str, detail: str) -> None:
        super().__init__(f"{machine_name} didn't answer: {detail}")
        self.machine_name = machine_name
        self.detail = detail


class MachineAsleep(Exception):
    """The machine is asleep or waking, so there is nothing to send to yet."""

    def __init__(self, machine_name: str) -> None:
        super().__init__(f"{machine_name} is asleep.")
        self.machine_name = machine_name


class AgentClient:
    def __init__(
        self,
        machine: registry.Machine,
        paths: RuntimePaths = RuntimePaths(),
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.machine = machine
        self.paths = paths
        self._transport = transport

    def health(self) -> dict[str, Any]:
        return self._call("GET", "/v1/health")

    def facts(self) -> dict[str, Any]:
        return self._call("GET", "/v1/facts", timeout=SLOW_TIMEOUT)

    def system(self) -> dict[str, Any]:
        return self._call("GET", "/v1/system")

    def idle(self) -> dict[str, Any]:
        return self._call("GET", "/v1/idle")

    def sleep(self) -> None:
        """Ask the machine to suspend in a moment; it answers first."""
        self._call("POST", "/v1/power/sleep")

    def set_wake(self, kind: str, on: bool) -> dict[str, Any]:
        """Switch waking by cable (``lan``) or Wi-Fi (``wifi``) on or off; returns its new wake state."""
        return self._call("POST", "/v1/wake", json={"kind": kind, "on": on})

    def power_off(self) -> None:
        """Ask the machine to shut down in a moment; it answers first, or refuses when it may not."""
        self._call("POST", "/v1/power/off")

    def update(self, ref: str) -> None:
        """Ask the machine to install Mu3Lab ``ref`` (a release tag or commit) and restart; it answers first."""
        self._call("POST", "/v1/update", json={"ref": ref}, timeout=UPDATE_TIMEOUT)

    def put_project(self, app_id: str, folder: Path) -> bool:
        """Send ``folder`` as the machine's ``projects/<app>``; False when it had the same and kept it."""
        with _archive(folder) as (blocks, size, digest):
            # The size is sent up front: the agent's server doesn't read chunked bodies.
            answer = self._call(
                "PUT",
                f"/v1/projects/{app_id}",
                content=blocks,
                headers={HASH_HEADER: digest, "Content-Length": str(size)},
                timeout=UPLOAD_TIMEOUT,
            )
        return answer.get("replaced") is not False  # an agent from before it said so always replaced it

    def delete_project(self, app_id: str) -> None:
        self._call("DELETE", f"/v1/projects/{app_id}")

    def remove_key(self) -> None:
        """Ask the machine to take home's SSH key out of its ``authorized_keys``."""
        self._call("POST", "/v1/authorized-key", json={"action": "remove"})

    def forget_home(self) -> None:
        """Ask the machine to forget home (its key and ``agent.json``), so it can join again later."""
        self._call("DELETE", "/v1/home")

    def set_home(self, tailnet_ip: str) -> None:
        """Tell the machine where home is now: its new address, in the machine's settings and in its key line for home."""
        self._call("PUT", "/v1/home", json={"home_tailnet_ip": tailnet_ip}, timeout=SLOW_TIMEOUT)

    def set_stand_in(self, hash_text: str) -> None:
        """Give the machine the takeover passphrase's hash for its stand-in page ("" takes it away)."""
        self._call("PUT", "/v1/stand-in", json={"hash": hash_text}, timeout=SLOW_TIMEOUT)

    def become_home(self, action: str, body: dict[str, Any] | None = None) -> None:
        """Start ``prepare``, ``start`` or ``abort`` of making this machine home; its progress is ``become_home_record``.

        ``start``'s body carries tokens: it is sent as it is and never kept or logged here.
        """
        if action not in {"prepare", "start", "abort"}:
            raise ValueError(action)
        self._call("POST", f"/v1/become-home/{action}", json=body, timeout=SLOW_TIMEOUT)

    def become_home_record(self) -> dict[str, Any]:
        """The machine's progress in becoming home (``state``: running, done or failed; ``step``, ``detail``, ``error``)."""
        return self._call("GET", "/v1/become-home", timeout=SLOW_TIMEOUT)

    def _call(self, method: str, path: str, *, timeout: float = TIMEOUT, **options: Any) -> dict[str, Any]:
        name = self.machine.name
        token = SecretStore(self.paths).get(f"machine:{self.machine.id}", SECRET_NAME)
        if not isinstance(token, str) or not token:
            raise MachineUnreachable(name, "Mu3Lab has no sign-in for it.")
        headers = {"Authorization": f"Bearer {token}", **options.pop("headers", {})}
        url = f"http://{self.machine.tailnet_ip}:{AGENT_PORT}{path}"
        try:
            # However long the answer may take, a machine that is off is known to be within TIMEOUT.
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=TIMEOUT), transport=self._transport) as client:
                response = client.request(method, url, headers=headers, **options)
        except httpx.HTTPError as exc:
            raise MachineUnreachable(name, str(exc) or type(exc).__name__) from exc
        if response.status_code == httpx.codes.FORBIDDEN:
            raise MachineUnreachable(name, "It refused this computer's sign-in.")
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.is_error:
            raise MachineUnreachable(name, str(body.get("message") or f"it answered {response.status_code}"))
        return body if isinstance(body, dict) else {}


@contextmanager
def _archive(folder: Path) -> Iterator[tuple[Iterator[bytes], int, str]]:
    """A project folder as a tar.gz: its blocks, its size and its SHA-256.

    In memory when small and in a temporary file otherwise, so a big project can't fill the memory.
    """
    with tempfile.SpooledTemporaryFile(max_size=IN_MEMORY_LIMIT) as file:
        with tarfile.open(fileobj=file, mode="w:gz") as tar:
            tar.add(folder, arcname=".")
        size = file.tell()
        file.seek(0)
        digest = hashlib.sha256()
        for block in _blocks(file):
            digest.update(block)
        file.seek(0)
        yield _blocks(file), size, digest.hexdigest()


def _blocks(file: IO[bytes]) -> Iterator[bytes]:
    return iter(lambda: file.read(1024 * 1024), b"")


def sync_project(app_id: str, paths: RuntimePaths = RuntimePaths(), *, client: AgentClient | None = None) -> None:
    """Send an app's rendered project to the machine it runs on, after every render.

    The remote Docker looks for the project's bind-mounted files on its own disk, so each render
    is mirrored there. An app on the home machine needs nothing, and a machine that is asleep
    can't take it: callers turn that into "<machine> is asleep". Home keeps the original.
    """
    state = ControlState.runtime(paths)
    placed = state.placed_on(app_id) if state else None
    if placed is None:
        return
    machine = registry.Machine.from_row(placed)
    if machine.is_home:
        return
    sync_folder(machine, app_id, paths, client=client)


def sync_folder(
    machine: registry.Machine, name: str, paths: RuntimePaths = RuntimePaths(), *, client: AgentClient | None = None
) -> bool:
    """Send ``projects/<name>`` to another machine; whether it replaced what was there (False: it had the same).

    For an app's project, and for the machine-link and tailnet relay folders home keeps per machine
    (``mu3lab-link-<id>``, ``tailnet-relay-<id>``). A machine that is asleep can't take it.
    """
    if machine.state in {"asleep", "going_to_sleep", "waking"}:
        raise MachineAsleep(machine.name)
    return (client or AgentClient(machine, paths)).put_project(name, paths.projects / name)
