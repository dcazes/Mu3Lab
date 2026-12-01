"""R35: one bounded runner for every external command."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path

from ctl.host import process

PY = sys.executable


def python(code: str) -> list[str]:
    return [PY, "-c", code]


class RunTests(unittest.TestCase):
    def setUp(self) -> None:
        warnings.simplefilter("error", ResourceWarning)
        self.addCleanup(warnings.resetwarnings)

    def test_success_and_failure_keep_both_streams(self) -> None:
        result = process.run(python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"), timeout=10)
        self.assertEqual((result.status, result.returncode), ("failed", 3))
        self.assertEqual((result.stdout, result.stderr), ("out", "err"))
        self.assertIn("out", result.output)
        self.assertIn("err", result.output)
        self.assertTrue(process.run(python("pass"), timeout=10).ok)

    def test_missing_command_is_reported_not_raised(self) -> None:
        result = process.run(["/nonexistent/mu3lab-command"], timeout=5)
        self.assertEqual((result.status, result.returncode), ("not_found", 127))

    def test_child_that_closes_output_then_hangs_is_stopped_at_the_deadline(self) -> None:
        started = time.monotonic()
        result = process.run(python("import os, time; os.close(1); os.close(2); time.sleep(60)"), timeout=1)
        self.assertEqual(result.status, "timeout")
        self.assertEqual(result.returncode, 124)
        self.assertTrue(result.outcome_unknown)
        self.assertLess(time.monotonic() - started, 10)

    def test_timeout_stops_grandchildren_holding_the_pipes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            code = (
                "import subprocess, sys, time\n"
                f"child = subprocess.Popen([{PY!r}, '-c', 'import time; time.sleep(60)'])\n"
                f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
                "time.sleep(60)\n"
            )
            started = time.monotonic()
            result = process.run(python(code), timeout=2)
            self.assertEqual(result.status, "timeout")
            self.assertLess(time.monotonic() - started, 12)
            grandchild = int(pid_file.read_text())
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and _alive(grandchild):
                time.sleep(0.05)
            self.assertFalse(_alive(grandchild))

    def _descendant(self, directory: str, body: str, *, keep_pipes: bool = True) -> tuple[list[str], Path]:
        """A leader that starts ``body`` as a descendant, records its pid and exits at once."""
        pid_file = Path(directory) / "pid"
        output = "" if keep_pipes else ", stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL"
        code = (
            "import subprocess, sys\n"
            f"child = subprocess.Popen([{PY!r}, '-c', {body!r}]{output})\n"
            f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
        )
        return python(code), pid_file

    def _gone(self, pid: int, within: float = 15) -> bool:
        deadline = time.monotonic() + within
        while time.monotonic() < deadline and _alive(pid):
            time.sleep(0.05)
        return not _alive(pid)

    def test_a_descendant_holding_the_pipes_after_its_leader_exits_is_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            argv, pid_file = self._descendant(directory, "import time; time.sleep(60)")
            result = process.run(argv, timeout=2)
            self.assertEqual(result.status, "timeout")
            self.assertTrue(self._gone(int(pid_file.read_text())))

    def test_a_descendant_left_behind_by_a_finished_command_is_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            argv, pid_file = self._descendant(directory, "import time; time.sleep(60)", keep_pipes=False)
            self.assertTrue(process.run(argv, timeout=20).ok)
            self.assertTrue(self._gone(int(pid_file.read_text()), within=1))

    def test_a_leader_gone_before_its_start_time_is_read_still_has_its_group_stopped(self) -> None:
        from unittest.mock import patch

        real = process.start_ticks
        calls = iter([None])  # the leader exited before run() could read its start time
        with tempfile.TemporaryDirectory() as directory:
            argv, pid_file = self._descendant(directory, "import time; time.sleep(60)", keep_pipes=False)
            with patch("ctl.host.process.start_ticks", side_effect=lambda pid: next(calls, real(pid))):
                self.assertTrue(process.run(argv, timeout=20).ok)
            self.assertTrue(self._gone(int(pid_file.read_text()), within=1))

    def test_a_descendant_that_ignores_sigterm_is_killed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            pid_file = Path(directory) / "pid"
            body = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
            code = (
                "import subprocess, time\n"
                f"child = subprocess.Popen([{PY!r}, '-c', {body!r}])\n"
                f"open({str(pid_file)!r}, 'w').write(str(child.pid))\n"
                "time.sleep(60)\n"
            )
            result = process.run(python(code), timeout=2)
            self.assertEqual(result.status, "timeout")
            self.assertTrue(self._gone(int(pid_file.read_text())))

    def test_flood_is_kept_within_the_byte_budget_and_log_limit(self) -> None:
        lines: list[str] = []
        result = process.run(
            python("for i in range(20000): print('x' * 50, i)"),
            timeout=30,
            keep_bytes=10_000,
            forward_limit=100,
            on_line=lines.append,
        )
        self.assertTrue(result.ok)
        self.assertLessEqual(len(result.output), 11_000)
        self.assertGreater(result.dropped, 19_000)
        self.assertIn("19999", result.output.splitlines()[-1])
        self.assertEqual(len(lines), 101)
        self.assertIn("19900 more output lines were not logged", lines[-1])

    def test_a_full_stderr_pipe_cannot_deadlock_stdout(self) -> None:
        code = "import sys; sys.stderr.write('e' * 2_000_000 + '\\n'); sys.stderr.flush(); print('done')"
        result = process.run(python(code), timeout=20)
        self.assertTrue(result.ok)
        self.assertEqual(result.stdout, "done")

    def test_overlong_line_is_cut_not_buffered(self) -> None:
        result = process.run(python("print('a' * 100000); print('next')"), timeout=10, max_line=1000)
        first, second = result.stdout.splitlines()
        self.assertEqual(len(first), 1000)
        self.assertEqual(second, "next")

    def test_raising_log_callback_lets_the_command_finish_then_reraises(self) -> None:
        class Stop(BaseException):
            pass

        seen: list[str] = []

        def log(line: str) -> None:
            seen.append(line)
            raise Stop

        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "finished"
            code = f"import time; print('one', flush=True); time.sleep(0.5); open({str(marker)!r}, 'w').write('x')"
            with self.assertRaises(Stop):
                process.run(python(code), timeout=10, on_line=log)
            self.assertTrue(marker.exists())
        self.assertEqual(seen, ["one"])

    def test_standard_input_and_feed(self) -> None:
        echo = python("import sys; print(sys.stdin.read().upper())")
        self.assertEqual(process.run(echo, timeout=10, input="secret").stdout, "SECRET")
        result = process.run(echo, timeout=10, feed=lambda stream: stream.write(b"fed"))
        self.assertEqual(result.stdout, "FED")

    def test_feed_failure_is_raised_after_the_child_exits(self) -> None:
        class Broken(RuntimeError):
            pass

        def feed(_stream) -> None:
            raise Broken("archive unreadable")

        with self.assertRaises(Broken):
            process.run(python("import sys; sys.stdin.read()"), timeout=10, feed=feed)

    def test_echo_stderr_only_forwards_diagnostics(self) -> None:
        lines: list[str] = []
        code = "import sys; print('{\"ok\": true}'); print('progress', file=sys.stderr)"
        result = process.run(python(code), timeout=10, on_line=lines.append, echo="stderr")
        self.assertEqual(lines, ["progress"])
        self.assertEqual(result.stdout, '{"ok": true}')

    def test_idle_timeout_stops_a_silent_command_but_not_a_chatty_one(self) -> None:
        start = time.monotonic()
        silent = process.run(python("import time; print('hi', flush=True); time.sleep(30)"), timeout=60, idle_timeout=1)
        self.assertEqual(silent.status, "timeout")
        self.assertIn("without any output", silent.stderr)
        self.assertLess(time.monotonic() - start, 15)
        chatty = process.run(
            python("import time\nfor i in range(4):\n    print(i, flush=True); time.sleep(0.5)"),
            timeout=60,
            idle_timeout=1.5,
        )
        self.assertEqual(chatty.status, "ok")

    def test_split_cr_forwards_each_redrawn_progress_line(self) -> None:
        seen: list[str] = []
        code = "import sys, time\nfor i in range(3):\n    sys.stdout.write(f'\\r{i}/3'); sys.stdout.flush(); time.sleep(0.1)\nprint('\\r\\ndone')"
        result = process.run(python(code), timeout=10, split_cr=True, on_line=seen.append)
        self.assertEqual(result.status, "ok")
        self.assertEqual(seen, ["0/3", "1/3", "2/3", "done"])

    def test_environment_and_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            code = "import os; print(os.environ['MU3LAB_PROBE'], os.getcwd())"
            result = process.run(python(code), timeout=10, env={**os.environ, "MU3LAB_PROBE": "yes"}, cwd=directory)
            self.assertEqual(result.stdout, f"yes {os.path.realpath(directory)}")


class CompletedTests(unittest.TestCase):
    def test_matches_subprocess_run_shape(self) -> None:
        proc = process.completed(python("print('hi')"), timeout=10)
        self.assertEqual((proc.returncode, proc.stdout), (0, "hi\n"))
        self.assertEqual(process.completed(python("print('hi')"), timeout=10, text=False).stdout, b"hi\n")

    def test_raises_like_subprocess_run(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            process.completed(python("import time; time.sleep(30)"), timeout=1)
        with self.assertRaises(FileNotFoundError):
            process.completed(["/nonexistent/mu3lab-command"], timeout=5)
        with self.assertRaises(subprocess.CalledProcessError):
            process.completed(python("raise SystemExit(2)"), timeout=10, check=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A reaped-elsewhere zombie still answers kill(0); check its state.
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except OSError:
        return False


if __name__ == "__main__":
    unittest.main()


class SessionTests(unittest.TestCase):
    """sudo's cached password belongs to the terminal: a new session would lose it."""

    def session_of_child(self, **kwargs) -> int:
        result = process.run([sys.executable, "-c", "import os; print(os.getsid(0))"], timeout=10, **kwargs)
        return int(result.stdout.strip())

    def test_commands_get_their_own_session_by_default(self):
        self.assertNotEqual(self.session_of_child(), os.getsid(0))

    def test_own_session_false_keeps_the_callers_session_and_terminal(self):
        self.assertEqual(self.session_of_child(own_session=False), os.getsid(0))

    def test_a_command_in_the_callers_session_is_still_stopped_at_its_deadline(self):
        started = time.monotonic()
        result = process.run([sys.executable, "-c", "import time; time.sleep(30)"], timeout=1, own_session=False)
        self.assertEqual(result.status, "timeout")
        self.assertLess(time.monotonic() - started, 10)
