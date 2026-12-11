"""The ordered install steps, each a check plus its fix, and the phases the setup page shows."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import TypedDict

from ctl.catalog.platform_apps import by_capability
from ctl.host.runtime import RuntimePaths
from ctl.install import common, host, identity, images, ingress, restore, services, tailscale
from ctl.install import join as join_steps


class Step(TypedDict, total=False):
    """One installer step: a read-only check plus the fix for each gap."""

    id: str
    label: str
    check: Callable[[dict], dict]
    fix: Callable[[dict, dict], dict]
    # Optional wait for a started service to become usable before verifying.
    readiness: Callable[[dict, dict], dict]
    # States that still count as done because a later step owns the rest.
    verify_ok_states: tuple[str, ...]


STEPS: list[Step] = [
    {
        "id": "host_supported",
        "label": "This computer is supported",
        "check": host._host_supported_check,
        "fix": host.fix_host_supported,
    },
    {
        "id": "host_base",
        "label": "System packages",
        "check": lambda ctx: (
            {
                "name": "host_base",
                "status": "missing",
                "detail": "curl/git/venv tooling.",
                "action": "step 3 installs them.",
                "state": "missing",
                "blocking": False,
            }
            if any(not common._dpkg_present(p) for p in common.BASE_PACKAGES)
            else {
                "name": "host_base",
                "status": "ok",
                "detail": "Base packages present.",
                "action": "",
                "state": "ready",
                "blocking": False,
            }
        ),
        "fix": host.fix_host_base,
    },
    # Tailscale comes straight after the system packages so its one human step
    # (approving this computer) happens in the first minutes, together with the
    # account questions; everything after it runs unattended. Joining early
    # exposes nothing: Vaultwarden and Authentik bind to loopback, and the
    # *_serve steps publish them only after their owner accounts exist.
    {
        "id": "tailscale_pkg",
        "label": "Install Tailscale",
        "check": tailscale._tailscale_pkg_check,
        "fix": tailscale.fix_tailscale_pkg,
        "verify_ok_states": ("ready", "unjoined"),
    },
    {
        "id": "tailscale_operator",
        "label": "Let Mu3Lab manage Tailscale",
        "check": tailscale._tailscale_operator_check,
        "fix": tailscale.fix_tailscale_operator,
    },
    {
        "id": "tailscale_join",
        "label": "Connect to your Tailscale network",
        "check": lambda ctx: (
            lambda r: {
                "name": "tailscale_join",
                "status": "ok" if r["state"] == "ready" else "missing",
                "detail": r["detail"],
                "action": r["action"],
                "state": ("ready" if r["state"] == "ready" else "unjoined"),
                "blocking": False,
            }
        )(tailscale._tailscale_pkg_check(ctx)),
        "fix": tailscale.fix_tailscale_join,
    },
    {
        "id": "docker",
        "label": "Docker",
        "check": host._docker_check,
        "fix": host.fix_docker,
        # Daemon-level states are owned downstream (networks step); group
        # authorization never blocks because fixes run via sg when needed.
        # Verify passes while any of these hold (the step's own work is done).
        "verify_ok_states": ("ready", "no_group", "stale_login", "no_networks", "no_access"),
    },
    {
        "id": "docker_address_pools",
        "label": "Room for app networks",
        "check": host._address_pools_check,
        "fix": host.fix_address_pools,
    },
    {
        "id": "docker_networks",
        "label": "Docker networks",
        "check": host._networks_check,
        "fix": host.fix_networks_router,
    },
    {
        "id": "nvidia_toolkit",
        "label": "GPU support for apps",
        "check": host._nvidia_toolkit_check,
        "fix": host.fix_nvidia_toolkit,
    },
    {
        "id": "dashboard_src",
        "label": "Dashboard files",
        "check": lambda ctx: services._src_check(ctx["root"]),
        "fix": services.fix_dashboard_src,
    },
    {
        "id": "dashboard_build",
        "label": "Build the dashboard",
        "check": lambda ctx: services._build_check(ctx["root"]),
        "fix": services.fix_dashboard_build,
    },
    {
        "id": "runtime_layout",
        "label": "Data folders",
        "check": lambda ctx: host._runtime_layout_check(RuntimePaths().root),
        "fix": host.fix_runtime_layout,
    },
    # Only with ./install.sh --restore: put the old computer's Mu3Lab back
    # before anything below creates new secrets, a database or app data.
    {
        "id": "restore_backup",
        "label": "Restore from your backups",
        "check": lambda ctx: restore._restore_check(ctx),
        "fix": restore.fix_restore_backup,
    },
    {
        "id": "root_env",
        "label": "Generate private keys",
        "check": lambda ctx: services._env_check(ctx["root"]),
        "fix": services.fix_root_env,
    },
    # The worker service needs this root for its durable SQLite queue.  It is
    # deliberately created before the service is started, not after Docker.
    # Plan 16.11: the home may be put to sleep or shut down from Turn off, and sleeps when it isn't home.
    {
        "id": "suspend_permission",
        "label": "Allow Mu3Lab to put this computer to sleep or shut it down",
        "check": join_steps.check_suspend_permission,
        "fix": join_steps.fix_suspend_permission,
    },
    {
        "id": "wake_switch",
        "label": "Allow the wake switches in Settings",
        "check": join_steps.check_wake_switch,
        "fix": join_steps.fix_wake_switch,
    },
    {
        "id": "service",
        "label": "Start the dashboard",
        "check": lambda ctx: services._service_check(ctx["root"]),
        "fix": services.fix_service,
    },
    {"id": "caddy", "label": "Private web gateway", "check": ingress._caddy_check, "fix": ingress.fix_caddy},
    {
        "id": by_capability("password_store").id,
        "label": "Start Vaultwarden",
        "check": identity._vaultwarden_check,
        "fix": identity.fix_vaultwarden,
        "readiness": lambda ctx, step: common._compose_readiness(
            ctx, step, lambda: identity._vaultwarden_check(ctx), "Vaultwarden", common.VAULTWARDEN_HTTP_GRACE_TIMEOUT
        ),
    },
    {
        "id": "vaultwarden_setup",
        "label": "Create your Vaultwarden account",
        "check": identity.check_vaultwarden_setup,
        "fix": identity.fix_vaultwarden_setup,
    },
    {
        "id": "vaultwarden_serve",
        "label": "Private address for Vaultwarden",
        "check": lambda ctx: tailscale._serve_port_check(common.VAULTWARDEN_SERVE_PORT),
        "fix": tailscale.fix_vaultwarden_serve,
    },
    {
        "id": "browser_extension",
        "label": "Add the Bitwarden password manager to your browser",
        "check": identity._browser_extension_check,
        "fix": identity.fix_browser_extension,
    },
    {
        "id": by_capability("identity_provider").id,
        "label": "Start Authentik (sign-in)",
        "check": identity._authentik_check,
        "fix": identity.fix_authentik,
        "readiness": lambda ctx, step: identity._authentik_readiness(
            ctx, step, timeout=common.AUTHENTIK_HTTP_GRACE_TIMEOUT
        ),
    },
    {
        "id": "authentik_serve",
        "label": "Private address for Authentik",
        "check": lambda ctx: tailscale._serve_port_check(common.AUTHENTIK_SERVE_PORT),
        "fix": tailscale.fix_authentik_serve,
    },
    {
        "id": "tailnet_relay",
        "label": "Let apps reach sign-in",
        "check": identity._tailnet_relay_check,
        "fix": identity.fix_tailnet_relay,
    },
    {
        "id": "lobehub_serve",
        "label": "Private address for LobeChat",
        "check": lambda ctx: tailscale._serve_port_check(common.LOBEHUB_SERVE_PORT),
        "fix": tailscale.fix_lobehub_serve,
    },
    {
        "id": "authentik_setup",
        "label": "Create your Authentik admin account",
        "check": identity.check_authentik_setup,
        "fix": identity.fix_authentik_setup,
    },
    {
        "id": "dashboard_protection",
        "label": "Require sign-in for the dashboard",
        "check": ingress.check_dashboard_protection,
        "fix": ingress.fix_dashboard_protection,
    },
    # The gate probe uses loopback with the tailnet Host; no published route is needed.
    {
        "id": "serve",
        "label": "Private address for the dashboard",
        "check": tailscale._serve_check,
        "fix": tailscale.fix_serve,
    },
    {
        "id": "core_images",
        "label": "Download the vault and sign-in apps",
        "check": images._core_images_check,
        "fix": images.fix_core_images,
    },
]


# Steps grouped into the phases the bootstrap page shows, in run order.
PHASES = (
    ("Check this computer", ("host_supported",)),
    ("Install system software", ("host_base",)),
    ("Connect your private network", ("tailscale_pkg", "tailscale_operator", "tailscale_join")),
    ("Install Docker", ("docker", "docker_address_pools", "docker_networks", "nvidia_toolkit")),
    (
        "Set up Mu3Lab",
        (
            "dashboard_src",
            "dashboard_build",
            "runtime_layout",
            "restore_backup",
            "root_env",
            "suspend_permission",
            "wake_switch",
            "service",
        ),
    ),
    (
        "Start your password vault",
        ("caddy", by_capability("password_store").id, "vaultwarden_setup", "vaultwarden_serve", "browser_extension"),
    ),
    (
        "Set up sign-in",
        (
            by_capability("identity_provider").id,
            "authentik_serve",
            "tailnet_relay",
            "lobehub_serve",
            "authentik_setup",
            "dashboard_protection",
            "serve",
        ),
    ),
    ("Finish downloads", ("core_images",)),
)
PHASE_OF = {step_id: title for title, ids in PHASES for step_id in ids}

# ./install.sh --join HOME/CODE (docs/multi-machine-plan.md, 8.3): the same steps for Tailscale and
# Docker, then this computer's own. The dashboard, Caddy, Authentik, Vaultwarden and the core apps are
# left out: they run at home.
_BY_ID = {step["id"]: step for step in STEPS}
JOIN_STEPS: list[Step] = [
    *(
        _BY_ID[step_id]
        for step_id in (
            "host_supported",
            "host_base",
            "tailscale_pkg",
            "tailscale_operator",
            "tailscale_join",
            "docker",
            "docker_address_pools",
            "docker_networks",
            "nvidia_toolkit",
            "runtime_layout",
        )
    ),
    {
        "id": "ssh_server",
        "label": "Allow secure remote access",
        "check": join_steps.check_ssh_server,
        "fix": join_steps.fix_ssh_server,
    },
    {
        "id": "wake_on_lan",
        "label": "Let this computer be woken over the network",
        "check": join_steps.check_wake_on_lan,
        "fix": join_steps.fix_wake_on_lan,
    },
    _BY_ID["suspend_permission"],
    _BY_ID["wake_switch"],
    {
        "id": "agent_service",
        "label": "Start Mu3Lab on this computer",
        "check": join_steps.check_agent_service,
        "fix": join_steps.fix_agent_service,
    },
    {
        "id": "join_home",
        "label": "Join your Mu3Lab",
        "check": join_steps.check_join_home,
        "fix": join_steps.fix_join_home,
    },
]
JOIN_PHASES = (
    ("Check this computer", ("host_supported",)),
    ("Install system software", ("host_base",)),
    ("Connect your private network", ("tailscale_pkg", "tailscale_operator", "tailscale_join")),
    ("Install Docker", ("docker", "docker_address_pools", "docker_networks", "nvidia_toolkit")),
    (
        "Set up this computer",
        ("runtime_layout", "ssh_server", "wake_on_lan", "suspend_permission", "wake_switch", "agent_service"),
    ),
    ("Join your Mu3Lab", ("join_home",)),
)
JOIN_PHASE_OF = {step_id: title for title, ids in JOIN_PHASES for step_id in ids}


def joining() -> bool:
    """Whether this run is ``./install.sh --join``: the installer script sets ``MU3LAB_JOIN`` for it."""
    return bool(os.environ.get("MU3LAB_JOIN"))


def active_steps() -> list[Step]:
    """The steps this run goes through: ``JOIN_STEPS`` when joining, else ``STEPS``."""
    return JOIN_STEPS if joining() else STEPS


def phase_of(step_id: str) -> str:
    """The title the terminal shows above a step."""
    return (JOIN_PHASE_OF if joining() else PHASE_OF)[step_id]
