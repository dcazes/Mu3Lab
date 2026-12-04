"""This computer: supported system, base packages, Mu3Lab's folders, Docker, its networks and the NVIDIA toolkit."""

from __future__ import annotations

import getpass
import os
import platform
from pathlib import Path

from ctl.host import actions, docker_config, preflight
from ctl.host.runtime import RuntimePaths
from ctl.install import common

# home only: set-up of the computer the installer runs on (every machine runs it for itself); not about an app's machine

# ---------------------------------------------------------------------------
# Fix implementations. Each takes (check, ctx) and returns a result dict:
# {"ok": True} | {"ok": False, "error"} | {"waiting": True, "prompt": {...}}.
# ctx = {"root": Path, "log": fn(step_id, line), "inputs": dict,
#        "wait_input": fn(step_id) -> dict, "stopped": fn() -> bool}.
# ---------------------------------------------------------------------------


def fix_host_base(check: dict, ctx: dict) -> dict:
    missing = [pkg for pkg in common.BASE_PACKAGES if not common._dpkg_present(pkg)]
    if not missing:
        return {"ok": True, "skipped": True}
    common._update_progress(
        ctx,
        "host_base",
        phase="preparing_packages",
        activity="Preparing the host package sources.",
        timeout_seconds=600,
    )
    # A Mu3Lab package source whose signing key went missing would make the
    # apt update below fail. Repair the key; never delete the source, because
    # Docker, Node.js and Tailscale receive their updates through it.
    res = common._repair_managed_apt_keys(ctx["log_fn"]("host_base"))
    if not res["ok"]:
        return common._propagate(res)
    res = actions.apt_update(ctx["log_fn"]("host_base"))
    if not res["ok"]:
        return common._propagate(res)
    common._update_progress(
        ctx,
        "host_base",
        phase="installing_packages",
        activity="Installing the required host packages.",
        timeout_seconds=600,
    )
    res = actions.apt_install(missing, ctx["log_fn"]("host_base"))
    return common._propagate(res)


def _runtime_layout_check(root: Path) -> dict:
    """Check the approved persistent-data root without creating it."""
    paths = RuntimePaths(root)
    user_paths = (paths.data, paths.media, paths.backups, paths.runtime, paths.projects)
    try:
        missing = [path for path in user_paths if not path.is_dir()]
        # Secrets are deliberately root-only. Checking the directory itself
        # must not require the operator to read its contents.
        secrets_ready = not paths.state.exists() or paths.state.stat().st_mode & 0o077 == 0
        accessible = [path for path in user_paths if not os.access(path, os.R_OK | os.X_OK)]
    except OSError:
        missing, secrets_ready, accessible = list(user_paths), False, list(user_paths)
    if missing or not secrets_ready or accessible:
        return {
            "name": "runtime_layout",
            "status": "missing",
            "detail": "Persistent runtime layout is missing or inaccessible to the operator.",
            "action": "step 3 repairs /srv/mu3lab ownership and permissions.",
            "state": "missing",
            "blocking": False,
        }
    return {
        "name": "runtime_layout",
        "status": "ok",
        "detail": "Persistent runtime layout is ready.",
        "action": "",
        "state": "ready",
        "blocking": False,
    }


def fix_runtime_layout(check: dict, ctx: dict) -> dict:
    """Create persistent paths using the auditable privilege boundary."""
    return common._propagate(
        actions.ensure_runtime_layout(RuntimePaths().root, getpass.getuser(), ctx["log_fn"]("runtime_layout"))
    )


def fix_docker(check: dict, ctx: dict) -> dict:
    """Dispatch on the granular docker state — exactly one remedy each."""
    log = ctx["log_fn"]("docker")
    state = check.get("state", "")
    common._update_progress(
        ctx,
        "docker",
        phase="preparing_engine",
        activity="Preparing Docker and its signed package source.",
        timeout_seconds=900,
    )
    if state == "absent":
        res = common._repair_managed_apt_keys(log)
        if not res["ok"]:
            return common._propagate(res)
        slug = common._distro_slug()
        codename = common._repo_codename()
        key_tmp = Path("/tmp/mu3lab-docker.asc")
        res = actions.fetch_url(common.DOCKER_KEY_URL.format(slug=slug), key_tmp, log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.write_root_bytes("/etc/apt/keyrings/docker.asc", key_tmp.read_bytes(), log, mode="644")
        if not res["ok"]:
            return common._propagate(res)
        arch = "amd64" if platform.machine() == "x86_64" else "arm64"
        repo = (
            f"deb [arch={arch} signed-by=/etc/apt/keyrings/docker.asc] "
            f"https://download.docker.com/linux/{slug} {codename} stable\n"
        )
        res = actions.write_root_file("/etc/apt/sources.list.d/docker.list", repo, log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.apt_update(log)
        if not res["ok"]:
            return common._propagate(res)
        common._update_progress(
            ctx,
            "docker",
            phase="installing_engine",
            activity="Downloading and installing Docker Engine.",
            timeout_seconds=900,
        )
        res = actions.apt_install(common.DOCKER_PACKAGES, log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.systemctl_enable_now("docker", log)
        if not res["ok"]:
            return common._propagate(res)
    elif state in ("daemon_down", "unverified"):
        res = actions.systemctl_enable_now("docker", log)
        if not res["ok"]:
            return common._propagate(res)
    elif state == "old_engine":
        res = common._repair_managed_apt_keys(log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.apt_update(log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.apt_install(common.DOCKER_PACKAGES, log)
        if not res["ok"]:
            return common._propagate(res)
    elif state == "no_compose":
        res = actions.apt_install(["docker-compose-plugin"], log)
        if not res["ok"]:
            return common._propagate(res)
    if state in (
        "absent",
        "old_engine",
        "no_compose",
        "daemon_down",
        "unverified",
        "no_group",
        "stale_login",
        "no_networks",
        "no_access",
    ):
        # Membership (idempotent): ensures the user is in the group. Whether
        # THIS process can use it yet is the restart checkpoint's question —
        # getgrouplist() would lie here (it reads /etc/group, not process
        # credentials), so this step never judges liveness.
        res = actions.ensure_system_group("docker", log)
        if not res["ok"]:
            return common._propagate(res)
        if res.get("changed"):
            # docker.socket chowns the socket to this group at start and
            # fails outright while it's missing; restart both so the socket
            # comes back group-owned and the daemon behind it is up.
            res = actions.systemctl_restart(["docker.socket", "docker.service"], log)
            if not res["ok"]:
                return common._propagate(res)
        user = getpass.getuser()
        res = actions.usermod_add_group(user, "docker", log)
        if not res["ok"]:
            return common._propagate(res)
    return {"ok": True}


def _address_pools_check(ctx: dict) -> dict:
    try:
        text = Path(docker_config.DAEMON_JSON).read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    except OSError as exc:
        return common._row("docker_address_pools", "missing", f"Docker's settings could not be read: {exc}", "missing")
    if docker_config.pools_sufficient(text):
        return common._row("docker_address_pools", "ok", "Docker has room for every app's private network.", "ready")
    return common._row(
        "docker_address_pools",
        "missing",
        "Docker's default network space holds about 30 networks, which a full app catalog uses up.",
        "missing",
        "Give Docker a larger private network space.",
    )


def fix_address_pools(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("docker_address_pools")
    try:
        current = Path(docker_config.DAEMON_JSON).read_text(encoding="utf-8")
    except FileNotFoundError:
        current = ""
    except OSError as exc:
        return {"ok": False, "error": f"Docker's settings could not be read: {exc}"}
    try:
        updated = docker_config.with_pools(current)
    except ValueError:
        # Never overwrite a settings file we cannot understand.
        return {
            "ok": False,
            "error": f"{docker_config.DAEMON_JSON} is not valid JSON. Fix or remove it, then run the installer again.",
        }
    res = actions.privilege.run_privileged(["mkdir", "-p", str(Path(docker_config.DAEMON_JSON).parent)], log)
    if res.get("need_terminal") or not res.get("ok"):
        return common._propagate(res)
    res = actions.write_root_file(docker_config.DAEMON_JSON, updated, log)
    if not res["ok"]:
        return common._propagate(res)
    res = actions.systemctl_restart(["docker.socket", "docker.service"], log)
    if not res["ok"]:
        return common._propagate(res)
    return {"ok": True}


def _networks_check(ctx: dict) -> dict:
    """Shared-network presence, probed the SAME way the fix executes.

    Symmetry rule (learned the hard way): a step verifies with the transport
    it fixes with. The fix runs through actions.docker_cmd (sg when the
    process lacks the group), so the check does too — otherwise a stale
    checker reports failure on networks that exist. Raw-socket honesty
    belongs to card ②'s preflight probes, never to install verification.
    """
    rc, out = actions.docker_cmd(["docker", "info"], lambda line: None)
    if rc != 0:
        return {
            "name": "docker_networks",
            "status": "missing",
            "detail": "Docker not usable yet: " + (out or "unknown cause"),
            "action": "step 3 proceeds via on-demand group access.",
            "state": "denied",
            "blocking": False,
        }
    missing = [
        net
        for net in preflight.MU3LAB_NETWORKS
        if actions.docker_cmd(["docker", "network", "inspect", net], lambda line: None)[0] != 0
    ]
    if missing:
        return {
            "name": "docker_networks",
            "status": "missing",
            "detail": f"Missing networks: {', '.join(missing)}.",
            "action": "step 3 creates only the missing ones.",
            "state": "missing",
            "blocking": False,
        }
    return {
        "name": "docker_networks",
        "status": "ok",
        "detail": "All shared networks present.",
        "action": "",
        "state": "ready",
        "blocking": False,
    }


def fix_networks_router(check: dict, ctx: dict) -> dict:
    """All non-ready networks states fix the same way (docker_cmd adds sg
    when the process lacks the group). Kept as a router so new states get
    an explicit branch instead of falling through."""
    return fix_networks(check, ctx)


def fix_networks(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("docker_networks")
    for net in preflight.MU3LAB_NETWORKS:
        rc, _ = actions.docker_cmd(["docker", "network", "inspect", net], lambda line: None)
        if rc == 0:
            continue
        res = actions.docker_network_create(net, log, internal=net in preflight.INTERNAL_NETWORKS)
        if not res["ok"]:
            return common._propagate(res)
    return {"ok": True}


# ---------------------------------------------------------------------------
# Step table + runner. check fns reuse preflight probes; verify == re-check.
# ---------------------------------------------------------------------------


def _docker_check(ctx: dict) -> dict:
    # Delegates to the SHARED probe (preflight.gather_docker) with the
    # installer's exec backend — the two can never disagree about docker
    # state again (that drift caused the denied-vs-down misdiagnosis).
    from ctl.host import preflight as _pre

    return _pre.gather_docker(exec_fn=actions.privilege._exec)


# ---------------------------------------------------------------------------
# This computer: the checks the installer cannot fix for the user.
# ---------------------------------------------------------------------------


def _host_supported_check(ctx: dict) -> dict:
    """Blocking host facts (OS, CPU, Python, free ports) in one row."""
    report = preflight.run_host_checks()
    failed = [item for item in report if item["status"] == "fail"]
    if failed:
        detail = " ".join(f"{item['detail']} {item.get('action', '')}".strip() for item in failed)
        return {**common._row("host_supported", "fail", detail, "unsupported"), "blocking": True}
    return common._row("host_supported", "ok", "; ".join(item["detail"] for item in report), "ready")


def fix_host_supported(check: dict, ctx: dict) -> dict:
    return {"ok": False, "error": check.get("detail", "This computer is not supported.")}


# ---------------------------------------------------------------------------
# NVIDIA GPU support for containers (Ollama, Immich machine learning).
# Installed only when an NVIDIA GPU with a working driver is present; the
# driver itself is never installed or changed.
# ---------------------------------------------------------------------------


def _nvidia_gpu_ready() -> bool:
    return actions.privilege._exec(["nvidia-smi", "-L"], timeout=10)[0] == 0


def _nvidia_toolkit_check(ctx: dict) -> dict:
    if not _nvidia_gpu_ready():
        return common._row(
            "nvidia_toolkit", "ok", "No NVIDIA GPU with a working driver; apps will use the CPU.", "not_needed"
        )
    if common._dpkg_present("nvidia-container-toolkit"):
        return common._row("nvidia_toolkit", "ok", "NVIDIA GPU support for containers is installed.", "ready")
    return common._row(
        "nvidia_toolkit", "missing", "An NVIDIA GPU was found; container GPU support will be installed.", "missing"
    )


def fix_nvidia_toolkit(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("nvidia_toolkit")
    common._update_progress(
        ctx, "nvidia_toolkit", phase="installing", activity="Installing NVIDIA container support.", timeout_seconds=600
    )
    key_tmp = Path("/tmp/mu3lab-nvidia-container-toolkit.asc")
    res = actions.fetch_url(common.NVIDIA_KEY_URL, key_tmp, log)
    if not res["ok"]:
        return common._propagate(res)
    steps = (
        lambda: actions.write_root_bytes(common.NVIDIA_KEYRING, key_tmp.read_bytes(), log, mode="644"),
        lambda: actions.write_root_file(common.NVIDIA_LIST_PATH, common.NVIDIA_LIST, log),
        lambda: actions.apt_update(log),
        lambda: actions.apt_install(["nvidia-container-toolkit"], log),
        lambda: actions.privilege.run_privileged(["nvidia-ctk", "runtime", "configure", "--runtime=docker"], log),
        lambda: actions.privilege.run_privileged(["systemctl", "restart", "docker"], log),
    )
    for step in steps:
        res = step()
        if res.get("need_terminal") or not res.get("ok"):
            return common._propagate(res)
    return {"ok": True}
