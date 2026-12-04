"""The private network: Tailscale's package, operator and join, and each private (serve) address."""

from __future__ import annotations

import getpass
import json
import subprocess
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path

from ctl.catalog.platform_apps import by_capability
from ctl.host import actions, privilege
from ctl.host.runtime import RuntimePaths
from ctl.install import common, identity

# home only: Tailscale's own container belongs to this computer's set-up; other machines install their own through join


def fix_tailscale_pkg(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("tailscale_pkg")
    state = check.get("state", "")
    common._update_progress(
        ctx,
        "tailscale_pkg",
        phase="preparing_package",
        activity="Preparing the signed Tailscale package source.",
        timeout_seconds=600,
    )
    if state == "absent":
        res = common._repair_managed_apt_keys(log)
        if not res["ok"]:
            return common._propagate(res)
        distro = common._distro_slug()
        codename = common._repo_codename() or "noble"
        key_tmp = Path("/tmp/mu3lab-tailscale.gpg")
        res = actions.fetch_url(common.tailscale_key_url(common._distro_slug(), codename), key_tmp, log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.write_root_bytes("/etc/apt/keyrings/tailscale.gpg", key_tmp.read_bytes(), log)
        if not res["ok"]:
            return common._propagate(res)
        repo = (
            f"deb [signed-by=/etc/apt/keyrings/tailscale.gpg] "
            f"https://pkgs.tailscale.com/stable/{distro}/ {codename} main\n"
        )
        res = actions.write_root_file("/etc/apt/sources.list.d/tailscale.list", repo, log)
        if not res["ok"]:
            return common._propagate(res)
        res = actions.apt_update(log)
        if not res["ok"]:
            return common._propagate(res)
        common._update_progress(
            ctx,
            "tailscale_pkg",
            phase="installing_package",
            activity="Downloading and installing Tailscale.",
            timeout_seconds=600,
        )
        res = actions.apt_install(["tailscale"], log)
        if not res["ok"]:
            return common._propagate(res)
    res = actions.systemctl_enable_now("tailscaled", log)
    return common._propagate(res)


def _tailscale_serve_port(port: str, target: str, log: Callable[[str], None]) -> dict:
    loopback_port = int(target.rsplit(":", 1)[-1])
    result = actions.tailscale_serve(int(port), loopback_port, log)
    if result.get("terminal_command"):
        return {
            "waiting": True,
            "prompt": {
                "kind": "terminal",
                "title": "Tailscale needs one administrator command",
                "body": "Run this command, then press Retry.",
                "terminal_command": result["terminal_command"],
            },
        }
    return {"ok": bool(result.get("ok")), "error": "Tailscale Serve could not publish this route."}


def _serve_port_check(port: str) -> dict:
    """Verify a Tailscale Serve HTTPS listener, including default port 443."""
    try:
        result = subprocess.run(["tailscale", "serve", "status"], capture_output=True, text=True, timeout=10)
    except OSError:
        return {"status": "missing", "state": "unshared", "detail": "Tailscale Serve is unavailable."}
    from urllib.parse import urlsplit

    expected_port = int(port)
    published_ports = set()
    for token in result.stdout.split():
        if not token.startswith("https://"):
            continue
        try:
            parsed_port = urlsplit(token.rstrip("(")).port
        except ValueError:
            continue
        published_ports.add(parsed_port or 443)
    ready = result.returncode == 0 and expected_port in published_ports
    return {
        "status": "ok" if ready else "missing",
        "state": "ready" if ready else "unshared",
        "detail": f"Private HTTPS route {'is' if ready else 'is not'} published on :{port}.",
    }


def fix_vaultwarden_serve(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("vaultwarden_serve")
    domain = identity.vaultwarden_tailnet_domain(identity._tailscale_dns_name_for_install())
    if not domain:
        return {"ok": False, "error": "Tailscale did not provide a valid MagicDNS name for Vaultwarden."}
    projdir = ctx["root"] / "apps" / by_capability("password_store").id
    common._update_progress(
        ctx,
        "vaultwarden_serve",
        phase="applying_private_url",
        activity="Applying Vaultwarden's private HTTPS origin.",
        timeout_seconds=300,
    )
    rc, out = actions.compose_up(
        projdir,
        log,
        env={"MU3LAB_DATA_ROOT": str(RuntimePaths().data), "VAULTWARDEN_DOMAIN": domain},
        extra_files=[projdir / "docker-compose.tailnet.yml"],
    )
    log(out or f"(exit {rc})")
    if rc != 0:
        return {"ok": False, "error": "Vaultwarden could not apply its private HTTPS URL (see log)."}
    return _tailscale_serve_port(
        common.VAULTWARDEN_SERVE_PORT, f"http://127.0.0.1:{common.VAULTWARDEN_PROXY_PORT}", log
    )


def fix_authentik_serve(check: dict, ctx: dict) -> dict:
    common._update_progress(
        ctx,
        "authentik_serve",
        phase="publishing_private_url",
        activity="Publishing Authentik on its private Tailscale HTTPS route.",
        timeout_seconds=120,
    )
    return _tailscale_serve_port(
        common.AUTHENTIK_SERVE_PORT, f"http://127.0.0.1:{common.AUTHENTIK_PROXY_PORT}", ctx["log_fn"]("authentik_serve")
    )


def fix_lobehub_serve(check: dict, ctx: dict) -> dict:
    """Reserve LobeChat's stable private origin before core reconciliation."""
    return _tailscale_serve_port(
        common.LOBEHUB_SERVE_PORT, f"http://127.0.0.1:{common.LOBEHUB_PROXY_PORT}", ctx["log_fn"]("lobehub_serve")
    )


def _join_prompt(login_url: str) -> dict:
    """Guided Tailscale connection prompt (shown in the waiting row).

    The user approves the normal Tailscale web login, then resumes this job.
    """
    return {
        "kind": "tailscale_login",
        "title": "Connect this computer to your tailnet",
        "body": (
            "Sign in to Tailscale (or create a free account) and approve this "
            "computer. Mu3Lab never sees your Tailscale password. Come back here "
            "when the Tailscale page says the device is connected."
        ),
        "signup_url": "https://tailscale.com",
        "login_url": login_url.strip().rstrip(".,);"),
        "terminal_command": "./tools/open_tailscale_login.sh",
    }


def _tailscale_auth_url() -> str:
    """Read a pending login URL from the local daemon without logging status data."""
    try:
        proc = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=10)
    except OSError:
        return ""
    if proc.returncode != 0:
        return ""
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return ""
    url = payload.get("AuthURL", "")
    return url if isinstance(url, str) else ""


def _tailscale_suggested_up(output: str) -> list[str]:
    """The settings-preserving `tailscale up` command Tailscale suggests, if any."""
    if "requires mentioning all" not in output:
        return []
    for line in output.splitlines():
        words = line.strip().split()
        if words[:2] == ["tailscale", "up"] and all(word.startswith("--") for word in words[2:]):
            return words
    return []


def fix_tailscale_join(check: dict, ctx: dict) -> dict:
    """Join through the installer's existing Polkit worker.

    ``tailscale up`` can keep running while the operator approves the device,
    so waiting for its captured stdout would hide the login URL for the whole
    CLI timeout.  Run the bounded privileged command in one thread while the
    installer polls the local daemon's status in this thread.  The URL is
    opened as soon as the daemon exposes it, and the same command is reused
    when the operator presses ``Check again``.
    """
    log = ctx["log_fn"]("tailscale_join")
    # Restate the operator the previous step granted: `tailscale up` refuses
    # to run if it would silently drop a non-default setting.
    command = [
        "tailscale",
        "up",
        "--hostname=" + common.TS_HOSTNAME,
        "--operator=" + getpass.getuser(),
        "--timeout=" + common.TAILSCALE_JOIN_TIMEOUT,
    ]
    state = ctx.setdefault("_tailscale_join_state", {})
    thread = state.get("thread")
    if thread is None:
        log("waiting for Tailscale to provide the approval link")
        state["result"] = None

        def run_join() -> None:
            result = privilege.run_privileged(command, log, timeout=common.TAILSCALE_WORKER_TIMEOUT)
            suggested = _tailscale_suggested_up(str(result.get("output", "")))
            if suggested:
                # Other settings on this computer are non-default; Tailscale
                # names the exact command that keeps them. Use it once.
                result = privilege.run_privileged(suggested, log, timeout=common.TAILSCALE_WORKER_TIMEOUT)
            state["result"] = result

        thread = threading.Thread(target=run_join, daemon=True, name="mu3lab-tailscale-join")
        state["thread"] = thread
        thread.start()
        # Unit-test fakes complete immediately; this also avoids an
        # unnecessary polling interval for a fast already-authorized join.
        thread.join(timeout=0.2)

    import re as _re

    # If the command completed quickly, use its result now.  Otherwise keep
    # polling the daemon while it waits for the browser approval.  This makes
    # the manual prompt appear as soon as AuthURL exists instead of after 120s.
    while thread.is_alive():
        if ctx.get("stopped", lambda: False)():
            return {"ok": False, "error": "Tailscale join was stopped."}
        common._update_progress(
            ctx,
            "tailscale_join",
            phase="waiting_for_login",
            activity="Waiting for Tailscale to provide the approval link.",
            timeout_seconds=common.TAILSCALE_WORKER_TIMEOUT,
        )
        time.sleep(1)
        login_url = _tailscale_auth_url()
        if login_url:
            if not state.get("opened"):
                try:
                    webbrowser.open(login_url, new=2)
                    log("opened the Tailscale login page in the default browser")
                except Exception as exc:
                    log(f"could not open browser automatically: {exc}")
                state["opened"] = True
            return {"waiting": True, "prompt": _join_prompt(login_url)}

    result = state.get("result") or {"ok": False, "output": ""}
    out = result.get("output", "")
    match = _re.search(r"https://login\.tailscale\.com/[A-Za-z0-9/_-]+", out)
    login_url = match.group(0).rstrip(".,);") if match else _tailscale_auth_url()
    if login_url:
        if not state.get("opened"):
            try:
                webbrowser.open(login_url, new=2)
                log("opened the Tailscale login page in the default browser")
            except Exception as exc:
                log(f"could not open browser automatically: {exc}")
            state["opened"] = True
        return {"waiting": True, "prompt": _join_prompt(login_url)}
    if result.get("need_terminal"):
        return {"waiting": True, "prompt": _join_prompt("")}
    if result.get("ok"):
        if _tailscale_pkg_check(ctx).get("state") == "ready":
            return {"ok": True}
        # A successful `up` can precede online status and MagicDNS. Keep the
        # terminal's connection wait active instead of failing verification.
        return {"waiting": True, "prompt": _join_prompt("") | {"connection_pending": True}}
    return {"waiting": True, "prompt": _join_prompt("")}


def fix_serve(check: dict, ctx: dict) -> dict:
    """Publish the dashboard on a nonstandard private port.

    Authentik owns tailnet HTTPS :443 because its browser UI requires a
    standard HTTPS origin for API and WebSocket requests.
    """
    log = ctx["log_fn"]("serve")
    result = actions.tailscale_serve(int(common.DASHBOARD_SERVE_PORT), common.CADDY_PORT, log)
    if result.get("terminal_command"):
        return {
            "waiting": True,
            "prompt": {
                "kind": "terminal",
                "title": "Tailscale needs one administrator command",
                "body": "Run this command, then press Retry.",
                "terminal_command": result["terminal_command"],
            },
        }
    if not result.get("ok"):
        return {"ok": False, "error": "tailscale serve failed (see log)."}
    return {"ok": True}


def _tailscale_pkg_check(ctx: dict) -> dict:
    # Shared probe (same anti-drift contract as docker above).
    from ctl.host import preflight as _pre

    return _pre.gather_tailscale(exec_fn=actions.privilege._exec)


def _tailscale_operator_check(ctx: dict) -> dict:
    """Check whether this local user is Tailscale's configured operator.

    ``tailscale debug prefs`` is a read-only LocalAPI query. The operator
    preference is persisted by tailscaled, so later bootstrap runs can skip
    this one-time privileged setup instead of prompting again.
    """
    user = getpass.getuser()
    rc, output = actions.privilege._exec(["tailscale", "debug", "prefs"])
    configured = ""
    if rc == 0:
        try:
            configured = str(json.loads(output).get("OperatorUser", ""))
        except (TypeError, ValueError):
            configured = ""
    if configured == user:
        return {
            "name": "tailscale_operator",
            "status": "ok",
            "detail": f"Tailscale operator is configured for {user}.",
            "action": "",
            "state": "ready",
            "blocking": False,
        }
    return {
        "name": "tailscale_operator",
        "status": "missing",
        "detail": "Tailscale still requires administrator access for this user.",
        "action": "step 3 grants this user persistent Tailscale operator access.",
        "state": "missing",
        "blocking": False,
    }


def fix_tailscale_operator(check: dict, ctx: dict) -> dict:
    """Grant the bootstrap user persistent access to tailscaled once."""
    user = getpass.getuser()
    result = privilege.run_privileged(
        ["tailscale", "set", f"--operator={user}"], ctx["log_fn"]("tailscale_operator"), timeout=60
    )
    return common._propagate(result)


def _serve_check(ctx: dict) -> dict:
    rc, out = actions.privilege._exec(["tailscale", "serve", "status"])
    if rc == 0 and f":{common.DASHBOARD_SERVE_PORT}" in out:
        return {
            "name": "serve",
            "status": "ok",
            "detail": f"Tailnet serving the dashboard on :{common.DASHBOARD_SERVE_PORT}.",
            "action": "",
            "state": "ready",
            "blocking": False,
        }
    return {
        "name": "serve",
        "status": "missing",
        "detail": "Tailnet sharing not configured yet.",
        "action": "step 3 shares it after Tailscale connects.",
        "state": "unshared",
        "blocking": False,
    }
