"""Which fix runs for each step's checked state (pure; tested without touching the host)."""

from __future__ import annotations

from ctl.catalog.platform_apps import by_capability

# ---------------------------------------------------------------------------
# Pure dispatch: state -> fix action name. Tested without touching the host.
# ---------------------------------------------------------------------------

# Maps (step_id, state) to the fix function suffix. "skip" means check-first
# short-circuit; "wait_*" means user action required (never failure).
DISPATCH = {
    ("host_supported", "unsupported"): "report_unsupported",
    ("host_supported", "ready"): "skip",
    ("nvidia_toolkit", "not_needed"): "skip",
    ("nvidia_toolkit", "missing"): "nvidia_install",
    ("nvidia_toolkit", "ready"): "skip",
    ("core_images", "missing"): "pull_images",
    ("core_images", "ready"): "skip",
    ("host_base", "missing"): "apt_base",
    ("host_base", "ready"): "skip",
    ("dashboard_src", "missing"): "report_incomplete",
    ("dashboard_src", "ready"): "skip",
    ("dashboard_build", "stale"): "npm_build",
    ("dashboard_build", "ready"): "skip",
    ("root_env", "missing"): "write_env",
    ("root_env", "ready"): "skip",
    ("runtime_layout", "missing"): "create_runtime_layout",
    ("runtime_layout", "ready"): "skip",
    ("restore_backup", "not_requested"): "skip",
    ("restore_backup", "interrupted"): "report_interrupted_restore",
    ("restore_backup", "missing"): "restore_from_backups",
    ("restore_backup", "ready"): "skip",
    ("service", "no_unit"): "render_unit",
    ("service", "outdated"): "restart_service",
    ("service", "inactive"): "start_service",
    ("service", "unhealthy"): "restart_service",
    ("service", "ready"): "skip",
    ("docker", "absent"): "docker_install",
    ("docker", "daemon_down"): "docker_start",
    ("docker", "unverified"): "docker_start",
    ("docker", "old_engine"): "docker_upgrade",
    ("docker", "no_compose"): "docker_compose_plugin",
    ("docker", "no_access"): "docker_group",
    ("docker", "stale_login"): "docker_group",
    ("docker", "no_group"): "docker_group",
    ("docker", "no_networks"): "docker_group",  # group first; networks later
    ("docker", "ready"): "skip",
    ("docker_address_pools", "missing"): "configure_address_pools",
    ("docker_address_pools", "ready"): "skip",
    ("docker_networks", "missing"): "create_networks",
    ("docker_networks", "denied"): "report_denied",
    ("docker_networks", "ready"): "skip",
    ("caddy", "down"): "caddy_up",
    ("caddy", "ready"): "skip",
    (by_capability("password_store").id, "down"): "vaultwarden_up",
    (by_capability("password_store").id, "outdated"): "vaultwarden_up",
    (by_capability("password_store").id, "ready"): "skip",
    ("vaultwarden_setup", "needs_user"): "create_account",
    ("vaultwarden_setup", "ready"): "skip",
    ("tailscale_pkg", "absent"): "tailscale_install",
    ("tailscale_pkg", "daemon_down"): "tailscale_start",
    ("tailscale_pkg", "unjoined"): "skip",  # join is the NEXT step's job
    ("tailscale_pkg", "ready"): "skip",
    ("tailscale_operator", "missing"): "set_operator",
    ("tailscale_operator", "ready"): "skip",
    ("tailscale_join", "unjoined"): "guided_join",
    ("tailscale_join", "ready"): "skip",
    ("vaultwarden_serve", "unshared"): "share_vaultwarden",
    ("vaultwarden_serve", "ready"): "skip",
    ("browser_extension", "missing"): "write_browser_policy",
    ("browser_extension", "not_needed"): "skip",
    ("browser_extension", "no_address"): "skip",  # a convenience; never block the install on it
    ("browser_extension", "ready"): "skip",
    (by_capability("identity_provider").id, "down"): "authentik_up",
    (by_capability("identity_provider").id, "ready"): "skip",
    ("authentik_serve", "unshared"): "share_authentik",
    ("authentik_serve", "ready"): "skip",
    ("tailnet_relay", "missing"): "start_relay",
    ("tailnet_relay", "ready"): "skip",
    ("lobehub_serve", "unshared"): "share_lobehub",
    ("lobehub_serve", "ready"): "skip",
    ("authentik_setup", "needs_user"): "create_account",
    ("authentik_setup", "ready"): "skip",
    ("dashboard_protection", "needs_apply"): "apply_dashboard_protection",
    ("dashboard_protection", "needs_attention"): "apply_dashboard_protection",
    ("dashboard_protection", "ready"): "skip",
    ("serve", "unshared"): "share_tailnet",
    ("serve", "ready"): "skip",
    # Only with ./install.sh --join (ctl/install/join.py).
    ("ssh_server", "missing"): "install_openssh",
    ("ssh_server", "disabled"): "report_pubkey_off",
    ("ssh_server", "ready"): "skip",
    ("wake_on_lan", "missing"): "set_wake_on_lan",
    ("wake_on_lan", "ready"): "skip",
    ("suspend_permission", "missing"): "allow_suspend",
    ("suspend_permission", "ready"): "skip",
    ("wake_switch", "missing"): "allow_wake_switch",
    ("wake_switch", "ready"): "skip",
    ("agent_service", "missing"): "start_agent",
    ("agent_service", "ready"): "skip",
    ("join_home", "missing"): "join_home",
    ("join_home", "ready"): "skip",
}


def fix_for_state(step_id: str, state: str) -> str:
    """Pure mapping used by the runner AND the tests. Unknown → "unknown"."""
    return DISPATCH.get((step_id, state), "unknown")
