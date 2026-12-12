"""Downloading the core apps' images ahead of the steps that need them, with progress."""

from __future__ import annotations

import json
import platform
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from ctl.host import actions
from ctl.host.runtime import RuntimePaths
from ctl.install import common

# home only: the core apps' images are for the apps that run on home

# ---------------------------------------------------------------------------
# Platform app images. Downloads start in the background as soon as Docker
# works, so they overlap with the account steps that need the user; the final
# "core_images" step only waits for whatever is still downloading. A new
# install downloads only the foundation (vault, sign-in, gateway): the core
# apps download inside the worker's core job, after the terminal hands off to
# the dashboard. For an app already installed it is the release this computer
# runs, as running the installer again keeps it: an update downloads its own.
# ---------------------------------------------------------------------------

# Docker and its GPU runtime are final once this step is done; downloads that
# start earlier could be interrupted by the Docker restart the GPU step needs.
PREFETCH_AFTER = "nvidia_toolkit"
_prefetch_lock = threading.Lock()
_prefetch_thread: threading.Thread | None = None


def core_images(root: Path = common.ROOT) -> list[tuple[str, str, str | None]]:
    """(app name, image, Docker context) for the foundation and every installed core app, in catalog order.

    The context is the machine the app runs on: the foundation is always on home, but an installed
    core app (Ollama, LiteLLM...) may have been placed on another machine, which needs its images.
    """
    from ctl.catalog.registry import load as load_registry
    from ctl.lifecycle import app_releases
    from ctl.manifest.catalog import compose_images, load
    from ctl.store.control_state import ControlState

    registry = load_registry()

    def images(app) -> dict[str, str]:
        release = app_releases.installed(registry.get(app.id), root)
        return compose_images(app.folder / "docker-compose.yml") | (release.images if release else {})

    control = ControlState.runtime()
    projects = RuntimePaths().projects
    return [
        (app.manifest.name, image, actions.project_context(projects / app.id))
        for app in load(root / "apps").apps
        if app.manifest.tier == "foundation"
        or (app.manifest.tier == "core" and control is not None and control.installation(app.id))
        for image in images(app).values()
    ]


def _image_present(image: str, context: str | None) -> bool:
    return (
        actions.docker_cmd(["docker", "image", "inspect", image], lambda _line: None, timeout=30, context=context)[0]
        == 0
    )


def _missing_images(root: Path) -> list[tuple[str, str, str | None]]:
    return [(name, image, context) for name, image, context in core_images(root) if not _image_present(image, context)]


def _core_images_check(ctx: dict) -> dict:
    try:
        missing = _missing_images(ctx["root"])
    except Exception as exc:  # registry or Docker unavailable: report, never crash
        return common._row("core_images", "missing", f"Could not check the app images yet: {exc}.", "missing")
    if missing:
        names = sorted({name for name, _image, _context in missing})
        return common._row("core_images", "missing", f"Still to download: {', '.join(names)}.", "missing")
    return common._row("core_images", "ok", "All core app images are downloaded.", "ready")


# docker pull's own units (decimal, as its progress bar prints them).
_PULL_UNITS = {"B": 1, "kB": 1000, "KB": 1000, "MB": 1000**2, "GB": 1000**3}
_PULL_LINE = re.compile(r"^([0-9a-f]{12}): (.*)$")
_PULL_BYTES = re.compile(r"([\d.]+)\s*([kKMG]?B)/([\d.]+)\s*([kKMG]?B)")
_DOCKER_ARCH = {"x86_64": "amd64", "aarch64": "arm64"}
# Seconds of speed history behind the estimate: long enough to be steady on Wi-Fi.
_SPEED_WINDOW = 30
# A download that shows no progress for this long has stalled and is retried.
PULL_STALL_SECONDS = 300


def _layer_sizes(image: str) -> dict[str, int]:
    """Compressed size of each layer this machine downloads, keyed like docker pull's short ids.

    Read from the registry before pulling, so the total is known from the start
    rather than growing as layers begin. Empty when the registry cannot be asked;
    progress then counts the layers docker has reported so far.
    """
    rc, out = actions.docker_cmd(["docker", "manifest", "inspect", "-v", image], lambda _line: None, timeout=60)
    if rc != 0:
        return {}
    try:
        entries = json.loads(out)
        if isinstance(entries, dict):
            entries = [entries]
        arch = _DOCKER_ARCH.get(platform.machine(), platform.machine())
        for entry in entries:
            target = entry.get("Descriptor", {}).get("platform") or {}
            if len(entries) > 1 and (target.get("architecture"), target.get("os")) != (arch, "linux"):
                continue
            manifest = entry.get("OCIManifest") or entry.get("SchemaV2Manifest") or {}
            return {layer["digest"].split(":")[-1][:12]: int(layer["size"]) for layer in manifest.get("layers", [])}
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return {}


def _megabytes(count: float) -> str:
    return f"{count / 1000**2:,.0f}"


def _time_left(seconds: float) -> str:
    if seconds < 60:
        return "under a minute left"
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"about {minutes} min left"
    return f"about {minutes // 60} h {minutes % 60} min left"


class _PullProgress:
    """Turns ``docker pull`` terminal output into MB done of the total, speed and time left."""

    def __init__(
        self, report: Callable[[str], None], label: str, sizes: dict[str, int] | None = None, clock=time.monotonic
    ) -> None:
        self.report = report
        self.label = label
        self.clock = clock
        self.sizes: dict[str, int] = dict(sizes or {})
        self.done: dict[str, float] = {}
        self.present: set[str] = set()
        self.samples: list[tuple[float, float]] = []
        self.last_report = 0.0

    def _bytes(self) -> tuple[float, float]:
        layers = [layer for layer in self.sizes if layer not in self.present]
        total = sum(self.sizes[layer] for layer in layers)
        return min(total, sum(self.done.get(layer, 0) for layer in layers)), total

    def __call__(self, line: str) -> None:
        match = _PULL_LINE.match(line.strip())
        if not match:
            return
        layer, status = match.groups()
        if status.startswith("Already exists"):
            self.present.add(layer)
        elif status.startswith("Downloading"):
            amounts = _PULL_BYTES.search(status)
            if amounts:
                now, size = (float(amounts.group(i)) * _PULL_UNITS[amounts.group(i + 1)] for i in (1, 3))
                self.sizes.setdefault(layer, int(size))
                self.done[layer] = now
        elif (
            status.startswith(("Download complete", "Verifying", "Extracting", "Pull complete")) and layer in self.sizes
        ):
            self.done[layer] = self.sizes[layer]
        now = self.clock()
        self.samples.append((now, self._bytes()[0]))
        while len(self.samples) > 2 and now - self.samples[1][0] > _SPEED_WINDOW:
            self.samples.pop(0)
        if now - self.last_report < 2:
            return
        self.last_report = now
        self.report(self.summary())

    def summary(self) -> str:
        done, total = self._bytes()
        if not total:
            return f"{self.label} · starting"
        if done >= total:
            return f"{self.label} · {_megabytes(total)} MB downloaded, unpacking"
        text = f"{self.label} · {_megabytes(done)} of {_megabytes(total)} MB"
        (first_time, first_done), (last_time, last_done) = self.samples[0], self.samples[-1]
        if last_time - first_time >= 5:
            speed = (last_done - first_done) / (last_time - first_time)
            if speed > 0:
                text += f" · {speed / 1000**2:.1f} MB/s · {_time_left((total - done) / speed)}"
            else:
                text += " · waiting for the network"
        return text


# The newest download line, so the waiting step can show it straight away.
_download_activity = ""


def _pull_missing(ctx: dict) -> list[str]:
    """Pull every missing core image; return the images that failed."""
    log = ctx["log_fn"]("core_images")
    missing = _missing_images(ctx["root"])
    failed: list[str] = []

    def show(activity: str) -> None:
        global _download_activity
        _download_activity = activity
        common._update_progress(ctx, "core_images", phase="downloading", activity=activity)

    for index, (name, image, context) in enumerate(missing, start=1):
        label = f"{name} ({index} of {len(missing)})"
        show(f"{label} · starting")
        progress = _PullProgress(show, label, _layer_sizes(image))
        rc, out = actions.docker_pull(image, log, on_output=progress, idle_timeout=PULL_STALL_SECONDS, context=context)
        if rc != 0:
            log(out[-500:] if out else f"(exit {rc})")
            failed.append(image)
    return failed


def start_image_prefetch(ctx: dict) -> None:
    """Begin background downloads once; later calls are no-ops while running."""
    global _prefetch_thread
    with _prefetch_lock:
        if _prefetch_thread is not None and _prefetch_thread.is_alive():
            return

        def run() -> None:
            try:
                _pull_missing(ctx)
            except Exception as exc:  # the final step retries and reports
                ctx["log_fn"]("core_images")(f"background download stopped: {exc}")

        _prefetch_thread = threading.Thread(target=run, name="mu3lab-image-prefetch", daemon=True)
        _prefetch_thread.start()


def fix_core_images(check: dict, ctx: dict) -> dict:
    thread = _prefetch_thread
    if thread is not None and thread.is_alive():
        common._update_progress(
            ctx, "core_images", phase="waiting", activity=_download_activity or "Finishing downloads"
        )
        thread.join()
    failed = _pull_missing(ctx)
    if failed:
        return {
            "ok": False,
            "error": "Some app images could not be downloaded. Check the internet connection and retry: "
            + ", ".join(failed),
        }
    return {"ok": True}
