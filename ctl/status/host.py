"""Host observations collected only by the background worker."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import psutil

from ctl.backup.backups import readiness as backup_readiness
from ctl.engine.service_state import tailnet_serve_status, tailscale_status
from ctl.host import process
from ctl.host.actions import docker_argv
from ctl.host.runtime import RuntimePaths
from ctl.status import resource_usage


def _worker_state() -> str:
    """systemd's word for the background worker ("active", "failed", ...), or "unknown"."""
    try:
        proc = process.completed(
            ["systemctl", "--user", "is-active", "mu3lab-worker.service"], capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    state = proc.stdout.strip()
    # No user session bus (e.g. a development run) prints nothing useful.
    return state if state in {"active", "activating", "deactivating", "inactive", "failed"} else "unknown"


def observe_machine(registry=None, root: Path | None = None) -> dict:
    """What this computer's own hardware and containers show: CPU, memory, disk, GPU, Docker.

    Shared by the home machine's ``observe_system`` and the agent on another machine, so both
    report the same shape. Nothing here reads the state database.
    """
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(str(RuntimePaths().root.parent))
    try:
        docker = (
            process.completed(docker_argv(["docker", "info"]), capture_output=True, text=True, timeout=5).returncode
            == 0
        )
    except (OSError, subprocess.SubprocessError):
        docker = False
    by_name, by_owner, core_parts = (
        resource_usage.memory(registry, root) if docker and registry is not None and root else ({}, {}, {})
    )
    # None without an NVIDIA GPU (nvidia-smi missing or not answering).
    gpu = resource_usage.gpu_memory(registry, root) if registry is not None and root else None
    return {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "uptime_seconds": max(0, int(time.time() - psutil.boot_time())),
        "memory": {"total": memory.total, "used": memory.used, "percent": memory.percent},
        "disk": {"total": disk.total, "used": disk.used, "free": disk.free, "percent": disk.percent},
        "docker_ready": docker,
        "container_memory": by_name,
        "memory_by_owner": by_owner,
        "memory_by_core_part": core_parts,
        "gpu": gpu,
        "runtime_root": str(RuntimePaths().root),
    }


def observe_system(registry=None, root: Path | None = None) -> dict:
    """Read-only host capacity and private-network status for the dashboard."""
    machine = observe_machine(registry, root)
    if machine["memory_by_owner"]:
        # Each app's highest use, so a local model is suggested with room left for it (ctl/ai/model_fit.py).
        from ctl.ai import model_fit

        try:
            model_fit.remember(machine["memory_by_owner"], (machine["gpu"] or {}).get("by_owner") or {})
        except OSError:
            pass
    tailscale = tailscale_status()
    tailscale["serve"] = tailnet_serve_status()
    return {
        "ok": True,
        **machine,
        "drives": resource_usage.other_drives(),
        "disk_usage": resource_usage.stored_disk(),
        "worker_state": _worker_state(),
        "tailnet_dns_name": tailscale["dns_name"],
        "tailscale": tailscale,
        "backup": backup_readiness(),
    }
