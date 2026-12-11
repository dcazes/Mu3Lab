"""One host-wide accelerator choice for services that opt into compute."""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

from ctl.host import process
from ctl.store.control_state import ControlState


def intel_video(drm: Path = Path("/sys/class/drm"), dev: Path = Path("/dev/dri")) -> str:
    """The render node of an Intel video engine (Quick Sync), or "" when this computer has none.

    Read from the kernel's driver for each render node: i915 or xe is Intel's. Used by apps that
    convert video (Jellyfin) on a computer without a graphics card they support.
    """
    for node in sorted(drm.glob("renderD*")):
        if (node / "device" / "driver").resolve().name in {"i915", "xe"} and (dev / node.name).exists():
            return str(dev / node.name)
    return ""


def nvidia_card() -> str:
    """The first NVIDIA card's name as ``nvidia-smi`` gives it ("NVIDIA GeForce GTX 1060 6GB"), or "".

    Video apps on the NVIDIA build convert on the first card, and what that card can decode
    depends on its generation (``apps/jellyfin/hooks.py``).
    """
    try:
        done = process.completed(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], capture_output=True, text=True, timeout=4
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    names = [line.strip() for line in done.stdout.splitlines() if line.strip()] if done.returncode == 0 else []
    return names[0] if names else ""


def detect() -> str:
    try:
        if process.completed(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=4).returncode == 0:
            return "nvidia"
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        pci = process.completed(["lspci"], capture_output=True, text=True, timeout=4).stdout.lower()
    except (OSError, subprocess.SubprocessError):
        pci = ""
    return "amd" if "amd" in pci or "advanced micro devices" in pci else "cpu"


def resolved_mode(card: str | None = None) -> str:
    """The build new installs follow: the host-wide choice on home, a machine's own graphics card elsewhere.

    ``card`` is another machine's graphics card as it reported it (``cpu``, ``nvidia``, ``amd``); that
    machine has no choice of its own and runs what its card can run. ``None`` means the home machine.
    (A kind rather than the machine: ``ctl.machines`` sits above this layer.)
    """
    if card is not None:
        return card
    state = ControlState.runtime()
    selected = str((state.system_config() if state else {}).get("compute_mode", "auto"))
    return detect() if selected == "auto" else selected


def recorded_mode(project: Path) -> str:
    """The build (cpu, nvidia, amd) an installed app's release record names; empty when unknown."""
    try:
        document = yaml.safe_load((project / "docker-compose.digest.yml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return ""
    return str((document.get("x-mu3lab-release") or {}).get("variant") or "")


def app_mode(project: Path, uses_gpu: bool, card: str | None = None) -> str:
    """An installed app keeps the build it was installed with until the owner switches it
    (ctl.lifecycle.compute_switch); only a new install follows the compute mode."""
    if not uses_gpu:
        return "cpu"
    return recorded_mode(project) or resolved_mode(card)


def build(folder: Path, project: Path, uses_gpu: bool, card: str | None = None) -> str:
    """The build the app runs (or would install): its mode where ``folder`` ships that build, else cpu."""
    mode = app_mode(project, uses_gpu, card)
    return mode if mode != "cpu" and (folder / f"docker-compose.{mode}.yml").is_file() else "cpu"


def gpu_build(folder: Path, project: Path, uses_gpu: bool, card: str | None = None) -> bool:
    """Whether the app runs (or would install) a GPU build."""
    return build(folder, project, uses_gpu, card) != "cpu"
