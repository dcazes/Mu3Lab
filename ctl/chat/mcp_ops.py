"""Durable runtime operations for reviewed application-data MCP servers."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from ctl.catalog.platform_apps import by_capability
from ctl.catalog.registry import load as load_registry
from ctl.chat.mcp_catalog import load as load_catalog
from ctl.chat.mcp_credentials import ensure as ensure_credentials
from ctl.chat.mcp_credentials import revoke as revoke_credentials
from ctl.chat.mcp_registry import credential_path, missing_credentials
from ctl.host import actions, job_guard
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, registry
from ctl.store.control_state import ControlState
from ctl.store.env_secrets import read_runtime_env, runtime_env_text
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import JobStore, redact
from ctl.updates import platform_releases

ROOT = Path(__file__).resolve().parents[2]
SUPPORTED_ACTIONS = frozenset({"prepare", "enable", "install", "restart", "disable", "verify", "update", "switch"})


def _app_name(service_id: str) -> str:
    return next((service.name for service in load_registry().services if service.id == service_id), service_id)


def changers(app_id: str) -> set[str]:
    """Who may change a shared app's data through chat: administrators, and anyone they let (emails)."""
    from ctl.chat import chat_rights
    from ctl.household.people import chat_people

    rights = chat_rights.everyone()
    return {
        person["email"]
        for uid, person in chat_people().items()
        if person["email"] and (person["operator"] or app_id in rights.get(uid, set()))
    }


def sync_access(server, log) -> bool:
    """Keep a shared connector's "look up" server and its changes team right (``contextforge_ops.sync_access``)."""
    from ctl.chat import contextforge_ops
    from ctl.household.people import PeopleError

    if server.per_person:
        return False
    try:
        allowed = changers(server.service_id)
    except PeopleError as exc:
        log(f"Who may change {server.name} through chat was not checked: {exc}")
        return False
    return contextforge_ops.sync_access(server, _app_name(server.service_id), allowed, log)


def bind(server, tools: list[dict[str, Any]], log) -> tuple[bool, str]:
    """Register a live connector in ContextForge, then give everyone its app's assistant."""
    job_guard.checkpoint()
    from ctl.chat import contextforge_ops
    from ctl.chat.chat_ops import sync_agents

    ok, detail = contextforge_ops.connect(server, _app_name(server.service_id), log)
    if not ok:
        return False, detail
    if server.per_person:
        from ctl.chat import person_connectors

        # Everyone else's own copy, before chat is told which assistants exist.
        person_connectors.sync(server, ROOT, log)
    else:
        # Everyone may look things up; only administrators (and whom they let) may change things.
        sync_access(server, log)
    return sync_agents(log)


def unbind(server, log) -> tuple[bool, str]:
    """Switch a connector off in ContextForge and mark its assistant out of reach in chat; call after its state is updated.

    Chat is told even when ContextForge cannot be (it is stopped, say), so no assistant goes on as if it were ready.
    """
    job_guard.checkpoint()
    from ctl.chat import contextforge_ops
    from ctl.chat.chat_ops import sync_agents

    ok, detail = contextforge_ops.disconnect(server, log)
    if ok and server.per_person:
        from ctl.chat import person_connectors

        person_connectors.stop(server, log)
    synced = sync_agents(log)
    return synced if ok else (False, detail)


def _siblings(server, state: ControlState) -> list:
    """This app's other connectors that are switched on."""
    return [
        other
        for other in load_catalog(load_registry())
        if other.service_id == server.service_id
        and other.id != server.id
        and (runtime := state.mcp_server(other.id))
        and runtime["enabled"]
    ]


def _stop_connector(server, state: ControlState, log) -> tuple[bool, str]:
    project = credential_path(server.id).parent
    if (project / "docker-compose.yml").is_file():
        rc, output = actions.compose_action(project, "stop", log)
        if rc:
            return False, redact(output)
    state.set_mcp_server(server.id, server.service_id, enabled=False, state="disabled")
    if server.per_person:
        from ctl.chat import person_connectors

        person_connectors.remove_all(server, log)
    return unbind(server, log)


def _ready(server, project: Path) -> bool:
    """Whether the connector's files are in place: its .env for a built-in one, else its Compose project."""
    return (project / (".env" if server.builtin else "docker-compose.yml")).is_file()


def _mirror(server, project: Path) -> None:
    """Send the connector's folder to the machine its app runs on: its containers run beside the app there."""
    state = ControlState.runtime()
    placed = state.placed_on(server.service_id) if state else None
    machine = registry.Machine.from_row(placed) if placed else None
    if machine is None or machine.is_home:
        return
    try:
        agent_client.sync_folder(machine, project.name)
    except (agent_client.MachineUnreachable, agent_client.MachineAsleep) as exc:
        raise ValueError(str(exc)) from exc


def _materialize(server, root: Path) -> Path:
    source = server.compose_path(root)
    if not server.builtin and (source is None or not (source / "docker-compose.yml").is_file()):
        raise ValueError("reviewed MCP runtime is not available")
    target = credential_path(server.id).parent
    target.mkdir(mode=0o750, parents=True, exist_ok=True)
    for item in () if server.builtin else source.iterdir():
        if item.name.startswith(".env") or item.is_symlink():
            continue
        destination = target / item.name
        if item.is_file():
            shutil.copy2(item, destination)
        elif item.is_dir():
            shutil.copytree(item, destination, dirs_exist_ok=True)
    for relative in server.include:
        shutil.copy2(root / relative, target / Path(relative).name)
    env_path = credential_path(server.id)
    store = SecretStore()
    values = store.get("connector", server.id) or read_runtime_env(env_path)
    values.setdefault("MU3LAB_DATA_ROOT", str(RuntimePaths().data))
    for secret in server.secrets:
        values.setdefault(str(secret["env"]), secrets.token_urlsafe(int(secret["length"])))
    store.put("connector", server.id, values)
    env_path.write_text(runtime_env_text(values), encoding="utf-8")
    os.chmod(env_path, 0o600)
    if not server.builtin:
        platform_releases.pin_compose(root, source / "docker-compose.yml", target / "docker-compose.yml")
    _mirror(server, target)
    return target


def _probe(url: str, headers: tuple[tuple[str, str], ...] = ()) -> tuple[bool, str]:
    if not url:
        return False, "MCP health contract is missing"
    try:
        request = urllib.request.Request(url, headers=dict(headers), method="GET")
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status < 500, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        # MCP POST endpoints commonly return 404/405 (or 406 without an event-stream
        # Accept header) to a GET while the process is healthy. Authentication and
        # tool discovery are separate.
        return exc.code in {400, 401, 403, 404, 405, 406}, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        return False, str(exc)


def _local_endpoint(server) -> str:
    """Map the catalog's container endpoint onto its loopback test port."""
    health = urllib.parse.urlsplit(server.local_health)
    endpoint = urllib.parse.urlsplit(server.endpoint)
    if not health.scheme or not health.netloc or not endpoint.path:
        return ""
    return urllib.parse.urlunsplit((health.scheme, health.netloc, endpoint.path, "", ""))


def _decode_rpc_response(payload: bytes, content_type: str) -> dict:
    """Decode either JSON or the SSE envelope used by Streamable HTTP MCP."""
    text = payload.decode("utf-8", errors="replace")
    if "text/event-stream" in content_type or text.lstrip().startswith(("event:", "data:")):
        candidates = [line[5:].strip() for line in text.splitlines() if line.startswith("data:")]
        if not candidates:
            raise ValueError("MCP returned an empty event stream")
        text = candidates[-1]
    decoded = json.loads(text)
    if not isinstance(decoded, dict):
        raise ValueError("MCP returned a non-object response")
    if decoded.get("error"):
        raise ValueError(f"MCP error: {decoded['error']}")
    return decoded


def _rpc_request(
    url: str,
    method: str,
    request_id: int,
    *,
    token: str = "",
    session_id: str = "",
    params: dict | None = None,
    extra: tuple[tuple[str, str], ...] = (),
) -> tuple[dict, str]:
    if params is None:
        params = (
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "mu3lab-verifier", "version": "1"},
            }
            if method == "initialize"
            else {}
        )
    headers = {
        **dict(extra),
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2025-03-26",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    payload = json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:
        payload = response.read(2_000_001)
        if len(payload) > 2_000_000:
            raise ValueError("MCP response exceeded the 2 MB limit")
        decoded = _decode_rpc_response(payload, response.headers.get("Content-Type", ""))
        return decoded, response.headers.get("Mcp-Session-Id", session_id)


def _rpc_notification(
    url: str, method: str, *, token: str = "", session_id: str = "", extra: tuple[tuple[str, str], ...] = ()
) -> None:
    headers = {
        **dict(extra),
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "MCP-Protocol-Version": "2025-03-26",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    payload = json.dumps({"jsonrpc": "2.0", "method": method}).encode("utf-8")
    request = urllib.request.Request(url, data=payload, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=15):
        return


def _tool_risk(name: str) -> str:
    write_words = (
        "create",
        "add",
        "update",
        "delete",
        "remove",
        "set",
        "upload",
        "move",
        "write",
        "mark",
        "send",
        "share",
        "publish",
        "run",
        "start",
        "stop",
        "execute",
    )
    read_words = ("get", "list", "search", "find", "query", "read", "describe", "fetch", "view", "lookup", "inspect")
    words = set(re.split(r"[^a-z0-9]+", name.lower()))
    if words.intersection(write_words):
        return "write"
    return "read" if words.intersection(read_words) else "write"


def _discover_tools(server, values: dict[str, str]) -> list[dict[str, Any]]:
    """Verify the actual tool surface instead of treating an open port as success."""
    if server.transport == "openapi-bridge":
        request = urllib.request.Request(server.local_health, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=15) as response:
            schema = json.load(response)
        paths = schema.get("paths", {}) if isinstance(schema, dict) else {}
        tools: list[dict[str, Any]] = []
        for path, operations in paths.items():
            if not isinstance(operations, dict):
                continue
            for verb, operation in operations.items():
                if verb.lower() not in {"get", "post", "put", "patch", "delete"} or not isinstance(operation, dict):
                    continue
                name = str(operation.get("operationId") or f"{verb}_{path}").strip()
                tools.append(
                    {
                        "id": name,
                        "title": str(operation.get("summary") or name),
                        "risk": "read" if verb.lower() == "get" else "write",
                        "enabled": True,
                    }
                )
        if not tools:
            raise ValueError("MCP OpenAPI bridge exposed no tools")
        return tools

    url = _local_endpoint(server)
    if not url:
        raise ValueError("MCP verification endpoint is missing")
    token = values.get("MCP_AUTH_TOKEN", "")
    extra = getattr(server, "headers", ())
    _, session_id = _rpc_request(url, "initialize", 1, token=token, extra=extra)
    _rpc_notification(url, "notifications/initialized", token=token, session_id=session_id, extra=extra)
    response, _ = _rpc_request(url, "tools/list", 2, token=token, session_id=session_id, extra=extra)
    result = response.get("result", {})
    raw_tools = result.get("tools", []) if isinstance(result, dict) else []
    tools = [
        {
            "id": str(tool.get("name", "")),
            "title": str(tool.get("title") or tool.get("description") or tool.get("name", ""))[:240],
            "risk": _tool_risk(str(tool.get("name", ""))),
            "enabled": True,
            "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
        }
        for tool in raw_tools
        if isinstance(tool, dict) and tool.get("name")
    ]
    if not tools:
        raise ValueError("MCP server returned no tools")
    if getattr(server, "id", "") in {"nextcloud-context-agent", by_capability("travel").id}:
        name = "list_files" if server.id == "nextcloud-context-agent" else "list_collections"
        check, _ = _rpc_request(
            url, "tools/call", 3, token=token, session_id=session_id, params={"name": name, "arguments": {}}
        )
        result = check.get("result", {})
        if not isinstance(result, dict) or result.get("isError"):
            raise ValueError(f"{server.name} could not read app data with the saved credential")
    return tools


def sync_application(service_id: str, *, running: bool, root: Path, log) -> bool:
    """Follow an installed application's lifecycle without enabling new MCPs."""
    job_guard.checkpoint()
    state = ControlState.runtime()
    if state is None:
        return True
    catalog = load_catalog(load_registry())
    success = True
    for server in catalog:
        if server.service_id != service_id or server.status != "accepted":
            continue
        runtime = state.mcp_server(server.id)
        if not runtime or not runtime["enabled"]:
            continue
        project = credential_path(server.id).parent
        if not _ready(server, project):
            # Enabled before its files were copied (or they were deleted): restore them from the repo.
            try:
                project = _materialize(server, root)
            except (OSError, ValueError) as exc:
                log(f"Could not restore {server.name}: {redact(str(exc))}")
        if not _ready(server, project):
            state.set_mcp_server(
                server.id,
                service_id,
                enabled=True,
                state="failed",
                error={"message": "MCP runtime is missing; reinstall the MCP."},
            )
            success = success and not running
            continue
        if not running:
            if runtime["state"] in {"prepared", "authentication_required"}:
                continue
            rc, output = (0, "") if server.builtin else actions.compose_action(project, "stop", log)
            # A connector ContextForge refused keeps saying so while stopped (install stops apps after setup).
            unregistered = runtime["last_error"] if runtime["state"] == "incompatible" else {}
            state.set_mcp_server(
                server.id,
                service_id,
                enabled=True,
                state="stopped" if rc == 0 else "failed",
                error=unregistered if rc == 0 else {"message": redact(output)},
            )
            success = success and rc == 0
            linked, detail = unbind(server, log)
            if not linked:
                log(detail)
            continue
        missing = missing_credentials(server)
        if missing:
            provisioned, provision_detail = ensure_credentials(server, log)
            if provisioned:
                log(provision_detail)
            missing = missing_credentials(server)
        if missing:
            state.set_mcp_server(
                server.id,
                service_id,
                enabled=True,
                state="authentication_required",
                error={"message": provision_detail},
            )
            continue
        rc, output = (0, "") if server.builtin else actions.compose_up(project, log, wait_timeout=120)
        if rc:
            state.set_mcp_server(server.id, service_id, enabled=True, state="failed", error={"message": redact(output)})
            success = False
            continue
        healthy, detail = _probe(server.local_health, server.headers)
        if not healthy:
            state.set_mcp_server(
                server.id, service_id, enabled=True, state="degraded", error={"message": redact(detail)}
            )
            success = False
            continue
        try:
            tools = _discover_tools(server, read_runtime_env(credential_path(server.id)))
            state.set_mcp_server(server.id, service_id, enabled=True, state="live", tools=tools, verified=True)
            linked, link_detail = bind(server, tools, log)
            if not linked:
                state.set_mcp_server(
                    server.id, service_id, enabled=True, state="incompatible", error={"message": link_detail}
                )
                success = False
                # Chat says the assistant is out of reach rather than keeping what it had before.
                from ctl.chat.chat_ops import sync_agents

                sync_agents(log)
        except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError) as exc:
            state.set_mcp_server(
                server.id, service_id, enabled=True, state="degraded", error={"message": redact(str(exc))}
            )
            success = False
    return success


def _shipped(project: Path) -> dict[str, bytes]:
    return {
        str(item.relative_to(project)): item.read_bytes()
        for item in sorted(project.rglob("*"))
        if item.is_file() and not item.name.startswith(".env")
    }


def refresh_files(service_id: str, *, running: bool, root: Path, log) -> None:
    """After an app update, give its chat connectors the files that release ships.

    A release can move the app (qBittorrent to port 8097), and its connector's files
    say where to find it; a connector whose files changed is restarted on them.
    """
    state = ControlState.runtime()
    if state is None:
        return
    for server in load_catalog(load_registry()):
        runtime = state.mcp_server(server.id)
        if server.service_id != service_id or server.builtin or not runtime or not runtime["enabled"]:
            continue
        project = credential_path(server.id).parent
        if not _ready(server, project):
            continue
        before = _shipped(project)
        try:
            _materialize(server, root)
        except (OSError, ValueError) as exc:
            log(f"{server.name} kept its previous files: {redact(str(exc))}")
            continue
        if _shipped(project) == before or not running or runtime["state"] != "live":
            continue
        rc, output = actions.compose_up(project, log, wait_timeout=120, build=True)
        if rc:
            log(f"{server.name} did not restart on its new files: {redact(output)[-300:]}")
        else:
            log(f"{server.name} restarted with {server.service_id}'s new release.")


def preenable(service_id: str, root: Path) -> None:
    """Switch on an app's default connector when the app is installed.

    The installer's final ``sync_application`` creates its credential, starts
    it and links it to the app's assistant once the app is healthy. An app
    whose connectors the owner already enabled, disabled or switched is left
    as it is.
    """
    state = ControlState.runtime()
    if state is None:
        return
    catalog = load_catalog(load_registry())
    # The owner chose before: any of this app's connectors has a record.
    if any(state.mcp_server(server.id) for server in catalog if server.service_id == service_id):
        return
    for server in catalog:
        if server.service_id != service_id or server.status != "accepted" or not server.preferred:
            continue
        _materialize(server, root)
        state.set_mcp_server(server.id, service_id, enabled=True, state="prepared")


def reconcile_lifecycle(root: Path, log) -> None:
    """Recover MCP state after host boots or out-of-band app state changes."""
    state = ControlState.runtime()
    if state is None:
        return
    from ctl.chat import contextforge_ops

    contextforge_ops.retire_old_gateway(log)
    registry = load_registry()
    from ctl.catalog.platform_apps import by_capability
    from ctl.chat import chat_ops
    from ctl.engine.service_state import _healthy

    # Stopped on purpose: nothing can be registered in it, so don't start connectors only to fail.
    # Starting it links every connector again (``app_control.refresh_chat``).
    gateway_stopped = chat_ops.stopped(by_capability(chat_ops.GATEWAY).id, state)
    for server in load_catalog(registry):
        runtime = state.mcp_server(server.id)
        if not runtime or not runtime["enabled"] or server.status != "accepted":
            continue
        installation = state.app_installation(server.service_id)
        app_healthy = bool(
            installation and installation.get("state") == "running" and _healthy(registry.get(server.service_id))[0]
        )
        if gateway_stopped and app_healthy:
            continue
        mcp_healthy = _probe(server.local_health, server.headers)[0] if runtime["state"] == "live" else False
        if app_healthy and (runtime["state"] != "live" or not mcp_healthy):
            sync_application(server.service_id, running=True, root=root, log=log)
        elif not app_healthy and runtime["state"] not in {"stopped", "prepared", "authentication_required"}:
            sync_application(server.service_id, running=False, root=root, log=log)
        elif app_healthy and server.per_person:
            # People joining or leaving, someone opening the app for the first time, or a copy that stopped.
            from ctl.chat import person_connectors
            from ctl.chat.chat_ops import sync_agents

            if person_connectors.sync(server, root, log):
                sync_agents(log)
        elif app_healthy:
            # People joining, leaving or changing role, or an administrator letting someone change things.
            from ctl.chat.chat_ops import sync_agents

            if sync_access(server, log):
                sync_agents(log)


def _update_claimed(store: JobStore, job_id: str, actor: str, server, root: Path, log) -> None:
    """Apply one checked-in reviewed runtime, restoring the previous files on failure."""
    candidate = server.reviewed_update
    if not candidate:
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail="No reviewed MCP update is available.",
            error_code="mcp_update_unavailable",
            step_id="validate",
        )
        return
    source = (root / candidate["compose_dir"]).resolve()
    if root.resolve() not in source.parents or not (source / "docker-compose.yml").is_file():
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail="Reviewed update bundle is missing.",
            error_code="mcp_update_missing",
            step_id="validate",
        )
        return
    target = credential_path(server.id).parent
    if not (target / "docker-compose.yml").is_file():
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail="Install the current MCP before updating.",
            error_code="mcp_not_installed",
            step_id="validate",
        )
        return
    state = ControlState.runtime()
    if state is None:
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail="Runtime state is not initialized.",
            error_code="runtime_unavailable",
            step_id="validate",
        )
        return
    previous = state.mcp_server(server.id) if state else None
    with tempfile.TemporaryDirectory(prefix="mu3lab-mcp-rollback-") as directory:
        backup = Path(directory) / "previous"
        shutil.copytree(target, backup)
        try:
            for item in source.iterdir():
                if item.name.startswith(".env") or item.is_symlink():
                    continue
                destination = target / item.name
                if item.is_file():
                    shutil.copy2(item, destination)
                elif item.is_dir():
                    shutil.copytree(item, destination, dirs_exist_ok=True)
            platform_releases.pin_compose(root, source / "docker-compose.yml", target / "docker-compose.yml")
            rc, output = actions.compose_up(target, log, recreate=True, wait_timeout=120)
            if rc:
                raise ValueError("Updated MCP did not start: " + redact(output))
            healthy, detail = _probe(server.local_health, server.headers)
            if not healthy:
                raise ValueError("Updated MCP health check failed: " + redact(detail))
            tools = _discover_tools(server, read_runtime_env(credential_path(server.id)))
            state.set_mcp_server(server.id, server.service_id, enabled=True, state="live", tools=tools, verified=True)
            linked, detail = bind(server, tools, log)
            if not linked:
                raise ValueError(detail)
            store.transition(
                job_id,
                "succeeded",
                actor=actor,
                detail=f"{server.name} updated to {candidate['version']} and verified.",
                step_id="complete",
            )
        except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
            for item in target.iterdir():
                if item.name != ".env":
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
            shutil.copytree(backup, target, dirs_exist_ok=True)
            rc, output = actions.compose_up(target, log, recreate=True, wait_timeout=120)
            state.set_mcp_server(
                server.id,
                server.service_id,
                enabled=True,
                state="live" if rc == 0 else "failed",
                tools=(previous or {}).get("tool_snapshot") if rc == 0 else None,
                error={} if rc == 0 else {"message": redact(output)},
            )
            store.transition(
                job_id,
                "failed",
                actor=actor,
                detail="Update failed; prior MCP runtime " + ("restored." if rc == 0 else "could not be restored."),
                error_code="mcp_update_rolled_back" if rc == 0 else "mcp_rollback_failed",
                step_id="rollback",
            )


def execute_claimed(store: JobStore, job: dict, worker_id: str, root: Path) -> None:
    job_id, actor = str(job["id"]), str(job.get("actor") or worker_id)
    action = str(job.get("action") or "")
    server_id = str(job.get("service_id") or "").removeprefix("mcp:")
    registry = load_registry()
    catalog = load_catalog(registry)
    server = next((candidate for candidate in catalog if candidate.id == server_id), None)
    state = ControlState.runtime()
    if not server or server.status != "accepted" or action not in SUPPORTED_ACTIONS or state is None:
        store.transition(
            job_id,
            "failed",
            actor=worker_id,
            detail="The worker rejected an unavailable MCP operation.",
            error_code="unsupported_mcp_action",
            step_id="validate",
        )
        return
    others = _siblings(server, state)
    if others and action not in {"switch", "disable"}:
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=f"{others[0].name} is this app's active connector. Switch connectors instead.",
            error_code="mcp_other_connector_active",
            step_id="validate",
        )
        return
    installation = state.app_installation(server.service_id)
    if action != "disable" and (not installation or installation.get("state") != "running"):
        if action == "prepare" and installation and installation.get("installed_at"):
            try:
                _materialize(server, root)
                state.set_mcp_server(server.id, server.service_id, enabled=True, state="prepared")
                store.transition(
                    job_id,
                    "succeeded",
                    actor=actor,
                    detail=f"{server.name} prepared; it will connect when the app and credentials are ready.",
                    step_id="complete",
                )
            except (OSError, ValueError) as exc:
                store.transition(
                    job_id,
                    "failed",
                    actor=actor,
                    detail=redact(str(exc)),
                    error_code="mcp_materialize_failed",
                    step_id="materialize",
                )
            return
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=f"Start {server.service_id} before enabling its MCP.",
            error_code="mcp_application_stopped",
            step_id="validate",
        )
        return

    def log(line: str) -> None:
        store.append_event(job_id, "log", line)

    if action == "update":
        _update_claimed(store, job_id, actor, server, root, log)
        return
    if action == "prepare":
        try:
            _materialize(server, root)
            state.set_mcp_server(server.id, server.service_id, enabled=True, state="prepared")
            store.transition(
                job_id,
                "succeeded",
                actor=actor,
                detail=f"{server.name} prepared. Add credentials and connect to verify its tools.",
                step_id="complete",
            )
        except (OSError, ValueError) as exc:
            store.transition(
                job_id,
                "failed",
                actor=actor,
                detail=redact(str(exc)),
                error_code="mcp_materialize_failed",
                step_id="materialize",
            )
        return
    if action == "disable":
        project = credential_path(server.id).parent
        if (project / "docker-compose.yml").is_file():
            rc, output = actions.compose_action(project, "stop", log)
            if rc:
                store.transition(
                    job_id,
                    "failed",
                    actor=actor,
                    detail=redact(output),
                    error_code="mcp_stop_failed",
                    step_id="stop",
                )
                return
        state.set_mcp_server(server.id, server.service_id, enabled=False, state="disabled")
        linked, link_detail = unbind(server, log)
        if not linked:
            store.transition(
                job_id,
                "failed",
                actor=actor,
                detail=link_detail,
                error_code="contextforge_registration_failed",
                step_id="register",
            )
            return
        revoked, revoke_detail = revoke_credentials(server, log)
        if not revoked:
            # Switched off either way; the key is replaced the next time it is switched on.
            log(f"{server.name}'s chat key could not be deleted yet: {redact(revoke_detail)}")
        elif revoke_detail:
            log(revoke_detail)
        store.transition(job_id, "succeeded", actor=actor, detail=f"{server.name} disabled.", step_id="complete")
        return
    for other in others:
        log(f"Switching off {other.name}.")
        stopped, stop_detail = _stop_connector(other, state, log)
        if not stopped:
            store.transition(
                job_id,
                "failed",
                actor=actor,
                detail=f"{other.name} could not be switched off: {stop_detail}",
                error_code="mcp_switch_failed",
                step_id="switch",
            )
            return
    missing = missing_credentials(server)
    if missing:
        provisioned, provision_detail = ensure_credentials(server, log)
        if provisioned:
            log(provision_detail)
        missing = missing_credentials(server)
    if missing:
        # Stay switched on: the worker retries, so the connector connects as
        # soon as the app can issue a credential (for example after first sign-in).
        state.set_mcp_server(
            server.id,
            server.service_id,
            enabled=True,
            state="authentication_required",
            error={"message": provision_detail},
        )
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=provision_detail,
            error_code="mcp_authentication_required",
            step_id="validate",
        )
        return
    try:
        project = _materialize(server, root)
    except (OSError, ValueError) as exc:
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=redact(str(exc)),
            error_code="mcp_materialize_failed",
            step_id="materialize",
        )
        return
    state.set_mcp_server(server.id, server.service_id, enabled=True, state="starting")
    rc, output = (0, "") if server.builtin else actions.compose_up(project, log, wait_timeout=120)
    if rc:
        state.set_mcp_server(
            server.id, server.service_id, enabled=True, state="failed", error={"message": redact(output)}
        )
        store.transition(
            job_id, "failed", actor=actor, detail=redact(output), error_code="mcp_start_failed", step_id="start"
        )
        return
    healthy, detail = _probe(server.local_health, server.headers)
    if not healthy:
        state.set_mcp_server(
            server.id, server.service_id, enabled=True, state="degraded", error={"message": redact(detail)}
        )
        store.transition(
            job_id, "failed", actor=actor, detail=redact(detail), error_code="mcp_verify_failed", step_id="verify"
        )
        return
    try:
        tools = _discover_tools(server, read_runtime_env(credential_path(server.id)))
    except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError) as exc:
        detail = f"Tool discovery failed: {exc}"
        state.set_mcp_server(
            server.id, server.service_id, enabled=True, state="degraded", error={"message": redact(detail)}
        )
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=redact(detail),
            error_code="mcp_tool_discovery_failed",
            step_id="verify_tools",
        )
        return
    state.set_mcp_server(server.id, server.service_id, enabled=True, state="live", tools=tools, verified=True)
    linked, link_detail = bind(server, tools, log)
    if not linked:
        state.set_mcp_server(
            server.id, server.service_id, enabled=True, state="incompatible", error={"message": link_detail}
        )
        store.transition(
            job_id,
            "failed",
            actor=actor,
            detail=link_detail,
            error_code="contextforge_registration_failed",
            step_id="register_lobehub",
        )
        return
    store.transition(
        job_id,
        "succeeded",
        actor=actor,
        detail=f"{server.name} is live and registered with LobeChat.",
        step_id="complete",
    )
