"""A long copy reports how far it is and stops at once when its job is paused (ctl/drives/transfer.py)."""

from __future__ import annotations

import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl.drives import transfer
from ctl.host import job_guard


class FakeStore:
    def __init__(self, pause_after: int) -> None:
        self.asked = 0
        self.pause_after = pause_after
        self.events: list[tuple[str, str]] = []

    def interruption(self, job_id: str, worker_id: str) -> str:
        self.asked += 1
        return job_guard.CANCELLED if self.asked > self.pause_after else ""

    def append_event(self, job_id: str, event: str, detail: str) -> None:
        self.events.append((event, detail))


class CopyProgressTests(unittest.TestCase):
    def test_progress_text(self):
        self.assertEqual(
            transfer.progress_text(30_000_000_000, 60_000_000_000, (0.0, 0), now=600.0),
            "Copied 30.0 of 60.0 GB (50%), about 10 min left.",
        )
        self.assertEqual(transfer.progress_text(5, 10, (0.0, 5), now=0.0), "Copied 0.0 of 0.0 GB (50%).")

    def _copy(self, store: FakeStore) -> tuple[list[list[str]], BaseException | None]:
        stopped = threading.Event()
        commands: list[list[str]] = []

        def docker_cmd(argv, log, timeout=300, context=None):
            commands.append(argv)
            stopped.set()
            return 0, ""

        def rsync(*_args, **kwargs):
            # The copy runs until the watcher stops its container, like a real rsync.
            if not stopped.wait(5):
                return ""
            raise transfer.TransferError("A file step failed: ")

        sizes = iter([100, 40, 60, 80, 100, 100, 100])
        raised: BaseException | None = None
        with (
            patch.object(transfer, "PROGRESS_SECONDS", 0.05),
            patch.object(transfer, "_prepare"),
            patch.object(transfer, "_rsync", side_effect=rsync),
            patch.object(transfer, "size", side_effect=lambda *_a, **_k: next(sizes, 100)),
            patch.object(transfer.actions, "docker_cmd", side_effect=docker_cmd),
            job_guard.executing(store, "job-1", "worker-1"),
        ):
            source = transfer.Endpoint(None, Path("/from"))
            target = transfer.Endpoint(None, Path("/to"))
            try:
                transfer.copy(source, target, lambda _line: None, final=False)
            except BaseException as exc:
                raised = exc
        return commands, raised

    def test_a_pause_stops_the_copy_at_once_and_ends_cancelled(self):
        store = FakeStore(pause_after=3)
        commands, raised = self._copy(store)
        self.assertIsInstance(raised, job_guard.JobInterrupted)
        self.assertEqual(commands[0][:3], ["docker", "stop", "--time"])
        self.assertTrue(commands[0][-1].startswith("mu3lab-copy-"))
        progress = [detail for event, detail in store.events if event == "progress"]
        self.assertTrue(progress and progress[0].startswith("Copied 0.0 of 0.0 GB (40%)"), progress)

    def test_measuring_never_keeps_the_drive_busy(self):
        store, clock, measured = FakeStore(pause_after=8), [0.0], []

        def size(place, **_kwargs):
            clock[0] += 20  # a slow drive: each look at the folder takes 20 seconds
            measured.append(str(place))
            return 100

        class Done:
            def is_set(self):
                return False

            def set(self):
                pass

            def wait(self, seconds):
                clock[0] += seconds
                return False

        class Now:
            """The watcher runs to its end before the copy goes on."""

            def __init__(self, target, daemon):
                self.start = target

        with (
            patch.object(transfer.threading, "Event", Done),
            patch.object(transfer.threading, "Thread", Now),
            patch.object(transfer.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(transfer, "size", side_effect=size),
            patch.object(transfer.actions, "docker_cmd", return_value=(0, "")),
            patch.object(
                job_guard,
                "current",
                return_value=SimpleNamespace(store=store, job_id="job-1", worker_id="worker-1", shielded=0),
            ),
        ):
            source, target = transfer.Endpoint(None, Path("/from")), transfer.Endpoint(None, Path("/to"))
            with transfer._watching(source, target, "copy", progress=True):
                pass
        # Eight looks for a pause, four and a half minutes: the folder was measured twice, not eight times.
        self.assertEqual(measured, ["/from", "/to", "/to"])


if __name__ == "__main__":
    unittest.main()
