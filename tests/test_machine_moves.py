"""Moving an app and its data to another machine (docs/multi-machine-plan.md, section 10).

Docker, the agent, the link and the file copy are never run: their calls are patched and recorded.
The state database, the job store, the project folders and the order of the steps are real.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest.mock import MagicMock, patch

from ctl.catalog.registry import load
from ctl.drives import libraries, transfer
from ctl.drives.libraries import Library
from ctl.host import job_guard
from ctl.host.runtime import RuntimePaths
from ctl.machines import RSYNC_PORT, drive_list, jobs, moves, registry
from ctl.machines.placement import DataItem, DriveChoice, Layout, LibraryMove, MovePlan
from ctl.manifest.catalog import cached
from ctl.store import db
from ctl.store.control_state import ControlState
from ctl.tasks.jobs import JobStore

GROUP = ("radarr", "sonarr")  # dependency order: sonarr starts after radarr
HOME_IP, POWER_IP = "100.64.0.1", "100.64.0.7"


def no_log(_line: str) -> None:
    return None


class Household(unittest.TestCase):
    """A state database with a home machine and Power PC, and project folders for the apps."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir(parents=True)
        self.paths.projects.mkdir(parents=True)
        self.state = ControlState(db.database(self.paths))
        self.state.ensure_home_machine("Home", "home")
        self.state.set_machine("home", tailnet_ip=HOME_IP)
        self.state.add_machine("power-pc", "Power PC", registry.now(), node_id="n1", tailnet_ip=POWER_IP)
        self.state.set_machine_state("power-pc", "on", now=registry.now())
        self.home = registry.get("home", self.paths)
        self.power = registry.get("power-pc", self.paths)


class TransferTests(Household):
    """The copy between two machines: who runs what, and that the secret never reaches a command line."""

    def setUp(self) -> None:
        super().setUp()
        self.commands: list[tuple[list[str], dict | None, str | None]] = []
        self.answers: dict[str, int] = {}
        patcher = patch.object(transfer.actions, "docker_cmd_stream", side_effect=self.stream)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(transfer.actions, "docker_cmd", side_effect=self.plain)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(transfer, "_image", return_value="example/file-mover:1")
        patcher.start()
        self.addCleanup(patcher.stop)

    def stream(self, argv, _log, *, env=None, context=None, **_kwargs):
        self.commands.append((list(argv), env, context))
        verb = "run" if "run" in argv else "other"
        return self.answers.get(verb, 0), ""

    def plain(self, argv, _log, *, env=None, context=None, **_kwargs):
        self.commands.append((list(argv), env, context))
        return self.answers.get(argv[1], 0), ""

    def runs(self, *words: str) -> list[tuple[list[str], dict | None, str | None]]:
        return [entry for entry in self.commands if all(word in entry[0] for word in words)]

    def test_on_one_machine_a_copy_is_one_rsync_in_the_file_mover_with_no_network(self):
        source, target = (transfer.Endpoint(None, Path("/srv/mu3lab/data/a")), transfer.Endpoint(None, Path("/x/b")))
        transfer.copy(source, target, no_log, final=False, exclude=("/.marker",))
        argv, env, context = self.commands[-1]
        self.assertEqual(argv[:6], ["docker", "compose", "-f", str(transfer.MOVER), "run", "--rm"])
        self.assertIn("/srv/mu3lab/data/a:/from:ro", argv)
        self.assertIn("/x/b:/to", argv)
        self.assertEqual(
            argv[-7:], ["mover", "-aHAX", "--numeric-ids", "--delete", "--exclude=/.marker", "/from/", "/to/"]
        )
        self.assertNotIn("--network", argv)
        self.assertEqual((env, context), (None, None))
        # The target's folder is made first, as root.
        self.assertIn("mkdir -p /parent/b", self.commands[0][0])

    def test_a_listing_reads_the_folder_through_its_parent_on_that_machine(self):
        with patch.object(transfer.actions, "docker_cmd_stream", return_value=(0, "llama/8b\n\nphi/mini\n")) as stream:
            found = transfer.listing(Path("/srv/mu3lab/data/ollama/library"), 2, context="mu3lab-power-pc")
        self.assertEqual(found, ["llama/8b", "phi/mini"])
        argv = stream.call_args.args[0]
        self.assertIn("/srv/mu3lab/data/ollama:/parent:ro", argv)  # the parent, so a missing folder is never made
        self.assertIn("find . -mindepth 2 -maxdepth 2", argv[-1])
        self.assertEqual(stream.call_args.kwargs["context"], "mu3lab-power-pc")

    def test_the_comparison_is_a_checksum_dry_run_that_returns_only_differences(self):
        source, target = (transfer.Endpoint(None, Path("/a")), transfer.Endpoint(None, Path("/b")))
        output = "sending incremental file list\n>fc.t...... changed.txt\n*deleting   gone.txt\n.d..t...... ./\n"
        with patch.object(transfer.actions, "docker_cmd_stream", return_value=(0, output)) as stream:
            found = transfer.compare(source, target, no_log)
        self.assertEqual(found, [">fc.t...... changed.txt", "*deleting   gone.txt", ".d..t...... ./"])
        argv = stream.call_args.args[0]
        self.assertTrue({"--checksum", "--dry-run", "--itemize-changes", "--omit-dir-times"} <= set(argv))
        self.assertIn("/b:/to:ro", argv)  # a comparison never writes

    def test_a_checked_copy_is_compared_by_size_and_time_and_only_changed_files_are_read(self):
        source, target = (transfer.Endpoint(None, Path("/a")), transfer.Endpoint(None, Path("/b")))
        answers = iter([(0, ">f.st...... new.txt\n"), (0, ""), (0, ">fc........ damaged\n")])
        with (
            patch.object(transfer.actions, "docker_cmd_stream", side_effect=lambda *_a, **_k: next(answers)) as stream,
            patch.object(transfer, "_clock", side_effect=[1000.0, 1000.0 + 25 * 3600]),
        ):
            since = transfer.check(source, target, no_log, exclude=("/.marker",))
            found = transfer.compare(source, target, no_log, exclude=("/.marker",), since=since)
        self.assertEqual(found, [">fc........ damaged"])
        check, all_files, changed = (call.args[0] for call in stream.call_args_list)
        self.assertIn("--checksum", check)
        self.assertNotIn("--dry-run", check)  # what differs is sent again
        self.assertIn("--dry-run", all_files)
        self.assertNotIn("--checksum", all_files)
        self.assertIn("find . -type f -ctime -2 -print0", changed[-1])  # the check began 25 hours ago
        self.assertIn("--checksum --from0 --files-from=/tmp/changed", changed[-1])
        self.assertIn("--dry-run", changed[-1])
        self.assertIn("/b:/to:ro", changed)

    def test_a_damaged_copy_is_read_in_full_again(self):
        source, target = (transfer.Endpoint(None, Path("/a")), transfer.Endpoint(None, Path("/b")))
        for line in (">fc........ damaged", "[12 earlier output lines omitted]"):
            with patch.object(transfer.actions, "docker_cmd_stream", return_value=(0, line)):
                self.assertIsNone(transfer.check(source, target, no_log), line)

    def test_a_file_an_app_deletes_while_it_copies_is_no_failure_but_a_comparison_never_skips_one(self):
        source, target = (transfer.Endpoint(None, Path("/a")), transfer.Endpoint(None, Path("/b")))
        with patch.object(transfer.actions, "docker_cmd_stream", return_value=(24, "")):
            self.assertIsNotNone(transfer.check(source, target, no_log))
            with self.assertRaises(transfer.TransferError):
                transfer.compare(source, target, no_log)

    def test_between_machines_the_target_runs_a_receiver_and_the_source_the_sender(self):
        source = transfer.Endpoint(self.home, Path("/srv/mu3lab/data/mealie"))
        target = transfer.Endpoint(self.power, Path("/srv/mu3lab/data/mealie"))
        transfer.copy(source, target, no_log, final=True)

        ((receiver, receiver_env, receiver_context),) = [entry for entry in self.runs("-d")]
        self.assertEqual(receiver_context, "mu3lab-power-pc")
        for word in ("--network", "host", "--entrypoint", "sh", "-e", transfer.SECRET_ENV):
            self.assertIn(word, receiver)
        self.assertIn("/srv/mu3lab/data/mealie:/to", receiver)
        script = receiver[-1]
        for line in (
            f"port = {RSYNC_PORT}",
            f"address = {POWER_IP}",
            f"hosts allow = {HOME_IP}",
            "read only = false",
            "auth users = mu3lab",
            "path = /to",
        ):
            self.assertIn(line, script)
        self.assertIn("rsync --daemon --no-detach --config=/tmp/rsyncd.conf", script)

        senders = [entry for entry in self.runs("--network", "host") if "-d" not in entry[0]]
        ((sender, sender_env, sender_context),) = [
            entry for entry in senders if "--password-file=/tmp/rsync.pass" in entry[0][-1]
        ]
        self.assertIsNone(sender_context)  # home
        self.assertIn("/srv/mu3lab/data/mealie:/from:ro", sender)
        self.assertIn(f"rsync://mu3lab@{POWER_IP}:{RSYNC_PORT}/move/", sender[-1])
        self.assertIn("-aHAX --numeric-ids --delete", sender[-1])

        # One secret for the move, given to both containers through their environment, never in a command.
        secret = receiver_env[transfer.SECRET_ENV]
        self.assertEqual(sender_env[transfer.SECRET_ENV], secret)
        self.assertGreater(len(secret), 20)
        self.assertFalse([entry for entry in self.commands if secret in " ".join(entry[0])])
        # The receiver is stopped at the end, on the target.
        stop = self.commands[-1]
        self.assertEqual((stop[0][:2], stop[2]), (["docker", "stop"], "mu3lab-power-pc"))

    def test_the_comparison_between_machines_is_a_dry_run_into_a_writable_receiver(self):
        # rsync's server refuses a push into a read-only module even for a dry run.
        source = transfer.Endpoint(self.home, Path("/srv/mu3lab/data/mealie"))
        target = transfer.Endpoint(self.power, Path("/srv/mu3lab/data/mealie"))
        transfer.compare(source, target, no_log)
        receiver = self.runs("-d")[0][0]
        self.assertIn("read only = false", receiver[-1])
        sender = next(entry[0][-1] for entry in self.commands if "--password-file=/tmp/rsync.pass" in entry[0][-1])
        self.assertIn("--dry-run --itemize-changes --omit-dir-times --checksum", sender)

    def test_one_receiver_serves_several_copies_and_their_comparisons(self):
        """Starting and stopping one for each folder made the pause of a move home minutes long (2026-12-24)."""
        places = (Path("/srv/mu3lab/data/mealie"), "mealie_data")
        targets = [transfer.Endpoint(self.power, place) for place in places]
        with transfer.receiving(self.home, [*targets, targets[0]], no_log):
            for target in targets:
                source = transfer.Endpoint(self.home, target.place)
                transfer.copy(source, target, no_log, final=True)
                transfer.compare(source, target, no_log)
        ((receiver, _env, _context),) = self.runs("-d")
        for mount in ("/srv/mu3lab/data/mealie:/to", "mealie_data:/to1"):
            self.assertEqual(receiver.count(mount), 1)
        for line in ("[move]", "path = /to", "[move1]", "path = /to1"):
            self.assertIn(f"'{line}'" if " " in line else line, receiver[-1])
        sent = [entry[0][-1] for entry in self.commands if "--password-file=/tmp/rsync.pass" in entry[0][-1]]
        self.assertEqual(["/move1/" in line for line in sent], [False, False, True, True])
        self.assertEqual(len([entry for entry in self.commands if entry[0][:2] == ["docker", "stop"]]), 1)
        self.assertFalse([entry for entry in self.commands if "mkdir" in entry[0][-1]])  # mounting makes them
        self.assertEqual(self.commands[-1][0][:2], ["docker", "stop"])

    def test_the_receiver_is_stopped_when_the_copy_fails(self):
        self.answers["other"] = 0
        source = transfer.Endpoint(self.home, Path("/srv/mu3lab/data/mealie"))
        target = transfer.Endpoint(self.power, Path("/srv/mu3lab/data/mealie"))

        def stream(argv, _log, *, env=None, context=None, **_kwargs):
            self.commands.append((list(argv), env, context))
            return (23, "rsync error") if "--password-file=/tmp/rsync.pass" in argv[-1] else (0, "")

        with (
            patch.object(transfer.actions, "docker_cmd_stream", side_effect=stream),
            self.assertRaises(transfer.TransferError),
        ):
            transfer.copy(source, target, no_log, final=False)
        self.assertEqual(self.commands[-1][0][:2], ["docker", "stop"])

    def test_a_dropped_connection_is_tried_again_and_any_other_failure_is_not(self):
        for codes, expected, runs in (
            ((12, 30, 10, 0), 0, 4),  # dropped, silent, not back yet, done
            ((10, 24), 24, 2),
            ((23, 0), 23, 1),
            ((12,) * 30, 12, 21),  # gives up in the end
        ):
            with self.subTest(codes=codes):
                script = (
                    f"sleep() {{ :; }}; set -- {' '.join(map(str, codes))}; "
                    'send() { echo run; return "$1"; }; ' + transfer._retrying('send "$@"; rc=$?; shift; (exit "$rc")')
                )
                done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=10, check=False)
                self.assertEqual((done.returncode, done.stdout.count("run")), (expected, runs))

    def test_only_a_copy_between_machines_keeps_half_sent_files(self):
        here, there = Path("/srv/mu3lab/data/mealie"), Path("/x/b")
        transfer.copy(transfer.Endpoint(self.home, here), transfer.Endpoint(self.power, here), no_log, final=False)
        self.assertIn("--partial-dir=.rsync-partial --timeout=", self.commands[-2][0][-1])
        transfer.copy(transfer.Endpoint(None, here), transfer.Endpoint(None, there), no_log, final=False)
        self.assertNotIn("--partial-dir", " ".join(self.commands[-1][0]))

    def test_a_named_volume_is_made_on_the_target_with_the_same_name_and_mounted_on_both_sides(self):
        source = transfer.Endpoint(self.home, "mealie_data")
        target = transfer.Endpoint(self.power, "mealie_data")
        transfer.copy(source, target, no_log, final=False)
        created = [entry for entry in self.commands if entry[0][:3] == ["docker", "volume", "create"]]
        self.assertEqual([(entry[0][-1], entry[2]) for entry in created], [("mealie_data", "mu3lab-power-pc")])
        self.assertTrue(self.runs("mealie_data:/to"))
        self.assertTrue(self.runs("mealie_data:/from:ro"))

    def test_a_machine_without_a_private_address_is_refused_before_anything_starts(self):
        self.state.set_machine("power-pc", tailnet_ip="")
        target = transfer.Endpoint(registry.get("power-pc", self.paths), Path("/srv/mu3lab/data/mealie"))
        with self.assertRaises(transfer.TransferError) as caught:
            transfer.copy(transfer.Endpoint(self.home, Path("/srv/mu3lab/data/mealie")), target, no_log, final=False)
        self.assertIn("Power PC has no private address", str(caught.exception))
        self.assertFalse(self.runs("-d"))

    def test_sizes_come_from_the_parent_so_a_missing_folder_is_not_created(self):
        with patch.object(transfer.actions, "docker_cmd_stream", return_value=(0, "none\n")) as stream:
            self.assertIsNone(transfer.size(Path("/srv/mu3lab/data/gone"), no_log))
        self.assertIn("/srv/mu3lab/data:/parent:ro", stream.call_args.args[0])
        with patch.object(transfer.actions, "docker_cmd_stream", return_value=(0, "1234\n")):
            self.assertEqual(transfer.size(Path("/srv/mu3lab/data/here"), no_log), 1234)


class MoveCase(Household):
    """``move_app`` with every outside call patched, over real state, folders and job locks."""

    apps = GROUP
    source = "home"

    def setUp(self) -> None:
        super().setUp()
        self.calls: list[str] = []
        self.copies: list[tuple[str, bool]] = []
        self.differences: list[str] = []
        self.checked: dict[str, float | None] = {"radarr": 5.0}  # Sonarr's copy needs reading in full again
        self.compared_since: dict[str, float | None] = {}
        self.start_result: dict[str, tuple[bool, str]] = {}
        self.services = load()
        for app_id in self.apps:
            project = self.paths.projects / app_id
            project.mkdir()
            (project / "docker-compose.yml").write_text("old")
            self.state.set_installation(app_id, "running")
        if self.source != "home":
            for app_id in self.apps:
                self.state.place_app(app_id, self.source, None)
        self.layout = Layout(
            catalog=cached(),
            machines=(self.home, self.power),
            installed=frozenset(self.apps),
            placements={app_id: self.source for app_id in self.apps if self.source != "home"},
            libraries={},
            versions={},
        )
        self.items = tuple(
            DataItem(app_id, "folder", str(self.paths.data / app_id), f"Files in {app_id}", 10 * (index + 1))
            for index, app_id in enumerate(self.apps)
        )
        self.plan = MovePlan(
            app_id=self.apps[-1],
            target="power-pc",
            group=self.apps,
            blockers=(),
            warnings=(),
            data=self.items,
            total_bytes=sum(item.bytes for item in self.items),
            target_free_bytes=10**12,
            gpu_switch="",
            home_port_changes=("Sonarr: http://a → http://b",),
            downtime_seconds=120,
        )
        self.patch_all()

    def patch_all(self) -> None:
        def prepare(service, app, *_args, **_kwargs):
            self.calls.append(f"prepare {app.id}")
            staged = self.paths.projects / f"{app.id}.next"
            staged.mkdir()
            (staged / "docker-compose.yml").write_text("new")

        def stop(service, _root, _log):
            self.calls.append(f"stop {service.id}")

        def start(service, _root, _log):
            self.calls.append(f"start {service.id} on {self.state.app_machine(service.id)}")
            return self.start_result.get(service.id, (True, ""))

        def down(folder, _log, **kwargs):
            self.calls.append(f"down {folder.name} {kwargs.get('context', 'placed')}")
            return 0, ""

        def copy(source, target, _log, *, final, **_kwargs):
            self.calls.append(f"copy {'final' if final else 'first'} {Path(str(source.place)).name}")
            self.copies.append((Path(str(source.place)).name, final))

        def check(source, _target, _log, **_kwargs):
            self.calls.append(f"check {Path(str(source.place)).name}")
            return self.checked.get(Path(str(source.place)).name)

        def compare(source, _target, _log, *, since=None, **_kwargs):
            name = Path(str(source.place)).name
            self.calls.append(f"compare {name}")
            self.compared_since[name] = since
            return list(self.differences)

        targets = {
            "gather": ("machine_layout.gather", MagicMock(return_value=self.layout)),
            "move_plan": ("move_plan", MagicMock(return_value=self.plan)),
            "prepare": ("_prepare", MagicMock(side_effect=prepare)),
            "stop": ("app_control.stop", MagicMock(side_effect=stop)),
            "start": ("app_control.start", MagicMock(side_effect=start)),
            "create": (
                "app_control.create",
                MagicMock(side_effect=lambda service, *_a: self.calls.append(f"create {service.id}")),
            ),
            "down": ("actions.compose_down", MagicMock(side_effect=down)),
            "copy": ("transfer.copy", MagicMock(side_effect=copy)),
            "check": ("transfer.check", MagicMock(side_effect=check)),
            "compare": ("transfer.compare", MagicMock(side_effect=compare)),
            "sync": (
                "agent_client.sync_project",
                MagicMock(side_effect=lambda app, *_a, **_k: self.calls.append(f"sync {app}")),
            ),
            "sync_folder": ("agent_client.sync_folder", MagicMock()),
            "link": ("link.refresh_all", MagicMock(side_effect=lambda *_a, **_k: self.calls.append("link"))),
            "verify": (
                "_verify",
                MagicMock(side_effect=lambda _r, service, *_a: self.calls.append(f"verify {service.id}")),
            ),
            "rewire": ("rewire_consumers", MagicMock()),
            "alert": ("alert_checks.app_moved", MagicMock()),
            "state": ("ControlState.runtime", MagicMock(return_value=self.state)),
        }
        self.mocks = {}
        for key, (name, mock) in targets.items():
            patcher = patch(f"ctl.machines.moves.{name}", mock)
            self.mocks[key] = patcher.start()
            self.addCleanup(patcher.stop)

    def run_move(self) -> str:
        stages: list[str] = []
        return moves.move_app(
            self.apps[-1], "power-pc", "job-1", no_log, lambda name, _detail: stages.append(name), Path("."), self.paths
        )


class SuccessfulMove(MoveCase):
    def test_a_move_copies_twice_stops_in_reverse_and_starts_in_order(self):
        done = self.run_move()
        radarr, sonarr = (str(self.paths.data / app) for app in GROUP)
        first = [call for call in self.calls if call.startswith("copy first")]
        self.assertEqual(first, ["copy first radarr", "copy first sonarr"])
        order = [
            call for call in self.calls if call.split()[0] in {"check", "stop", "down", "compare", "start", "verify"}
        ]
        self.assertEqual(
            order,
            [
                "check radarr",
                "check sonarr",
                "stop sonarr",
                "down sonarr placed",
                "stop radarr",
                "down radarr placed",
                "compare radarr",
                "compare sonarr",
                "start radarr on power-pc",
                "start sonarr on power-pc",
                "verify radarr",
                "verify sonarr",
            ],
        )
        # Each comparison reads what changed since that copy's own check.
        self.assertEqual(self.compared_since, {"radarr": 5.0, "sonarr": None})
        # The apps are stopped before the last copy, which comes before the comparison.
        self.assertLess(self.calls.index("down radarr placed"), self.calls.index("copy final radarr"))
        self.assertLess(self.calls.index("copy final sonarr"), self.calls.index("compare radarr"))
        self.assertEqual(
            done,
            "Radarr and Sonarr now run on Power PC. The old copy stays on Home for two weeks, or until you delete it.",
        )
        self.assertTrue(radarr and sonarr)

    def test_each_app_is_placed_with_its_own_old_copy(self):
        self.run_move()
        copies = self.state.old_copies()
        for index, app_id in enumerate(GROUP):
            self.assertEqual(self.state.app_machine(app_id), "power-pc")
            record = copies[app_id]
            self.assertEqual(record["machine"], "home")
            self.assertEqual(record["bytes"], 10 * (index + 1))
            self.assertEqual(
                record["paths"], [{"kind": "folder", "place": str(self.paths.data / app_id), "bytes": 10 * (index + 1)}]
            )

    def test_the_new_project_replaces_the_old_one_and_nothing_is_left_behind(self):
        self.run_move()
        for app_id in GROUP:
            self.assertEqual((self.paths.projects / app_id / "docker-compose.yml").read_text(), "new")
            self.assertFalse((self.paths.projects / f"{app_id}.next").exists())
            self.assertFalse((self.paths.projects / f"{app_id}.previous").exists())
        self.mocks["alert"].assert_called_once()
        self.assertEqual(
            self.mocks["alert"].call_args.args[1:4], ("Sonarr", "Power PC", ("Sonarr: http://a → http://b",))
        )

    def test_the_link_is_refreshed_after_the_switch_and_before_the_start(self):
        self.run_move()
        self.assertLess(self.calls.index("sync radarr"), self.calls.index("link"))
        self.assertLess(self.calls.index("link"), self.calls.index("start radarr on power-pc"))

    def test_an_app_that_was_stopped_stays_stopped_but_still_moves(self):
        self.state.set_installation("radarr", "stopped")
        self.run_move()
        self.assertNotIn("stop radarr", self.calls)
        self.assertNotIn("start radarr on power-pc", self.calls)
        # Its containers are made, stopped, so it shows as stopped there and not as missing.
        self.assertIn("create radarr", self.calls)
        self.assertNotIn("create sonarr", self.calls)
        self.assertEqual(self.state.app_machine("radarr"), "power-pc")
        self.assertIn("start sonarr on power-pc", self.calls)

    def test_a_blocker_found_when_the_job_starts_stops_it_before_anything_changes(self):
        self.mocks["move_plan"].return_value = MovePlan(
            **{**self.plan.__dict__, "blockers": ("Power PC is asleep. Wake it first.",)}
        )
        with self.assertRaises(moves.MoveFailed) as caught:
            self.run_move()
        self.assertEqual(str(caught.exception), "Power PC is asleep. Wake it first.")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.state.app_machine("radarr"), "home")


class MoveWithLibraries(MoveCase):
    """A library goes with its app, to the drive the person picked, and is recorded at the switch."""

    apps = ("radarr",)
    GB = 10**9

    def setUp(self) -> None:
        super().setUp()
        self.movies = Library("media-movies", "Movies", self.paths.media / "movies", ("radarr",))
        for target, value in (
            ("ctl.machines.moves.libraries.catalog", MagicMock(return_value=[self.movies])),
            ("ctl.machines.moves.libraries.mark", MagicMock(return_value="marker-1")),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.choose("/mnt/big")

    def choose(self, drive: str) -> None:
        choices = (
            DriveChoice("main", "Main drive", "", 900 * self.GB, True, ""),
            DriveChoice("/mnt/big", "Big", "/mnt/big", 4000 * self.GB, True, ""),
        )
        library = LibraryMove(
            id="media-movies",
            title="Movies",
            bytes=300 * self.GB,
            apps=("radarr",),
            machine="home",
            drive_name="Main drive",
            path=str(self.movies.default),
            choices=choices,
            default="main",
            default_reason="Main drive is where Mu3Lab keeps its files.",
            drive=drive,
        )
        self.mocks["move_plan"].return_value = MovePlan(
            **{**self.plan.__dict__, "libraries": (library,), "data": self.items}
        )

    def test_the_library_is_copied_to_the_drive_with_the_apps_data_and_compared(self):
        self.run_move()
        where = self.paths.media / "movies"
        copied = [call.args for call in self.mocks["copy"].call_args_list]
        self.assertEqual(
            [(args[0].place, args[1].place, args[1].machine.id) for args in copied if args[0].place == where],
            [(where, Path("/mnt/big/mu3lab-libraries/media-movies"), "power-pc")] * 2,
        )
        for call in (*self.mocks["copy"].call_args_list, *self.mocks["compare"].call_args_list):
            if call.args[0].place == where:
                self.assertEqual(call.kwargs["exclude"], (f"/{libraries.MARKER}",))
        self.assertIn("compare movies", self.calls)

    def test_the_apps_are_prepared_for_where_the_library_will_be(self):
        self.run_move()
        self.assertEqual(
            self.mocks["prepare"].call_args.args[-1], {"media-movies": Path("/mnt/big/mu3lab-libraries/media-movies")}
        )

    def test_the_switch_records_the_new_place_and_keeps_the_old_one_as_an_old_copy(self):
        self.run_move()
        record = libraries.locations(self.paths)["media-movies"]
        self.assertEqual(
            {key: value for key, value in record.items() if key != "moved_at"},
            {
                "machine": "power-pc",
                "path": "/mnt/big/mu3lab-libraries/media-movies",
                "drive": "/mnt/big",
                "drive_name": "Big",
                "marker": "marker-1",
                "old": [
                    {
                        "path": str(self.movies.default),
                        "drive_name": "the main drive",
                        "machine": "home",
                        "moved_at": record["old"][0]["moved_at"],
                    }
                ],
            },
        )
        copy = self.state.old_copies()["radarr"]
        self.assertIn(
            {"kind": "library", "library": "media-movies", "place": str(self.movies.default), "bytes": 300 * self.GB},
            copy["paths"],
        )
        self.assertEqual(copy["bytes"], 10 + 300 * self.GB)

    def test_on_the_main_drive_it_stays_at_its_default_place_and_only_names_the_machine(self):
        self.choose("main")
        self.run_move()
        record = libraries.locations(self.paths)["media-movies"]
        self.assertEqual((record["machine"], "path" in record), ("power-pc", False))
        # A marker is only written into a folder that isn't the default one.
        self.assertFalse(libraries.mark.called)

    def test_a_failure_after_the_switch_puts_the_library_records_back(self):
        self.start_result["radarr"] = (False, "no answer")
        starts = iter([(False, "no answer"), (True, "")])
        self.mocks["start"].side_effect = lambda service, *_a: next(starts)
        with self.assertRaises(moves.MoveFailed):
            self.run_move()
        self.assertEqual(libraries.locations(self.paths), {})
        self.assertEqual(self.state.old_copies(), {})

    def test_a_copy_that_does_not_match_leaves_the_records_alone(self):
        self.differences = ["*deleting movies/a.mkv"]
        with self.assertRaises(moves.MoveFailed):
            self.run_move()
        self.assertEqual(libraries.locations(self.paths), {})


class LibrariesInThePlan(Household):
    """Which libraries go with a group, what the apps' folders leave out, and the drives to choose from."""

    def test_a_folder_leaves_out_a_library_inside_it_and_does_not_count_its_bytes(self):
        folder = self.paths.data / "immich"
        library = folder / "library"
        sizes = {"immich": 1000}
        with (
            patch(
                "ctl.machines.moves.transfer.size",
                side_effect=lambda place, _log, **_k: sizes.get(Path(str(place)).name),
            ),
            patch("ctl.machines.moves.data_directories", return_value=[folder]),
            patch("ctl.machines.moves.volumes", return_value=[]),
        ):
            (item,) = moves.data_items(load().get("immich"), self.home, self.paths, Path("."), no_log, {library: 900})
        self.assertEqual((item.bytes, item.exclude), (100, ("/library",)))

    def test_a_library_used_by_an_app_that_stays_is_named_so_the_move_can_refuse_it(self):
        shared = Library("media-movies", "Movies", self.paths.media / "movies", ("jellyfin", "radarr"))
        own = Library("radarr-posters", "Radarr: posters", self.paths.data / "radarr" / "p", ("radarr",))
        layout = MagicMock()
        with (
            patch("ctl.machines.moves.libraries.catalog", return_value=[shared, own]),
            patch("ctl.machines.moves.transfer.size", return_value=7),
        ):
            going, apart = moves._library_plan(("radarr",), self.power, layout, self.paths, no_log, measure=True)
        self.assertEqual([(library.id, held) for library, held in going], [("radarr-posters", 7)])
        self.assertEqual(apart, {"Movies": ("jellyfin",)})

    def test_a_library_already_on_the_target_is_left_where_it_is(self):
        movies = Library("media-movies", "Movies", self.paths.media / "movies", ("radarr",))
        (self.paths.state / libraries.LOCATIONS).write_text('{"media-movies": {"machine": "power-pc"}}')
        with patch("ctl.machines.moves.libraries.catalog", return_value=[movies]):
            going, apart = moves._library_plan(("radarr",), self.power, MagicMock(), self.paths, no_log, measure=False)
        self.assertEqual((going, apart), ([], {}))

    def test_an_agent_that_does_not_say_which_drive_is_main_is_read_by_where_the_data_folder_is(self):
        reported = [
            {"mount": "/", "total": 1000, "used": 400},
            {"mount": "/mnt/big", "total": 5000, "used": 1000, "fstype": "ext4"},
            {"mount": "/mnt/win", "total": 5000, "used": 1000, "fstype": "ntfs"},
        ]
        drives = drive_list.reported(self.power, reported, self.paths)
        self.assertEqual(
            [(drive.id, drive.name, drive.path, drive.free_bytes) for drive in drives[:2]],
            [("main", "Main drive", "", 600), ("/mnt/big", "big", "/mnt/big", 4000)],
        )
        self.assertIn("isn't formatted for Linux", drives[2].problem)

    def test_a_newer_agent_names_the_main_drive_and_a_drive_that_cannot_be_written(self):
        reported = [
            {"mount": "/data", "total": 10, "used": 1, "free_bytes": 9, "main": True, "writable": True},
            {"mount": "/mnt/ro", "total": 10, "used": 1, "free_bytes": 9, "main": False, "writable": False},
        ]
        drives = drive_list.reported(self.power, reported, self.paths)
        self.assertEqual([drive.id for drive in drives], ["main", "/mnt/ro"])
        self.assertEqual(drives[1].problem, "Mu3Lab can't write to /mnt/ro on Power PC.")

    def test_the_main_drive_is_usable_though_its_top_folder_cannot_be_written(self):
        reported = [{"mount": "/", "total": 10, "used": 1, "free_bytes": 9, "main": True, "writable": False}]
        (drive,) = drive_list.reported(self.power, reported, self.paths)
        self.assertEqual((drive.id, drive.problem), ("main", ""))

    def test_a_machine_that_reported_no_drive_for_the_data_folder_still_has_a_main_drive(self):
        (drive,) = drive_list.reported(self.power, [], self.paths)
        self.assertEqual((drive.id, drive.free_bytes), ("main", None))

    def test_the_layout_names_a_moved_media_library_by_its_folder_name(self):
        from ctl.engine import machine_layout

        (self.paths.state / libraries.LOCATIONS).write_text(
            json.dumps({"media-movies": {"machine": "power-pc"}, "immich-photos": {"machine": "power-pc"}})
        )
        self.assertEqual(machine_layout.gather(self.paths).libraries, {"movies": "power-pc"})

    def test_the_layout_reads_homes_own_home_network_address_when_none_is_recorded(self):
        # Without it the Move dialog said "Jellyfin: http://:8096 → http://192.168.68.71:8096".
        from ctl.engine import machine_layout
        from ctl.engine.service_state import HomeAddress

        with patch("ctl.engine.service_state.home_address", return_value=HomeAddress("192.168.1.20", "192.168.1.0/24")):
            home = machine_layout.gather(self.paths).home
        self.assertEqual((home.lan_ip, home.lan_cidr), ("192.168.1.20", "192.168.1.0/24"))

    def test_the_drives_a_job_was_queued_with_are_read_back(self):
        self.assertEqual(moves.parse_drives('{"media-movies": "/mnt/big"}'), {"media-movies": "/mnt/big"})
        self.assertEqual(
            (moves.parse_drives(""), moves.parse_drives("nonsense"), moves.parse_drives("[1]")), ({}, {}, {})
        )


class FailedMove(MoveCase):
    def assert_back_on_home(self) -> None:
        for app_id in GROUP:
            self.assertEqual(self.state.app_machine(app_id), "home")
            self.assertIsNone(self.state.placed_on(app_id))
            self.assertEqual((self.paths.projects / app_id / "docker-compose.yml").read_text(), "old")
            self.assertFalse((self.paths.projects / f"{app_id}.next").exists())
        self.assertEqual(self.state.old_copies(), {})

    def test_a_copy_that_doesnt_match_rolls_back_and_starts_the_apps_on_the_source(self):
        self.differences = [">fc.t...... movies/a.mkv"]
        with self.assertRaises(moves.MoveFailed) as caught:
            self.run_move()
        self.assertEqual(
            str(caught.exception),
            "The copy on Power PC doesn't match: >fc.t...... movies/a.mkv. Radarr and Sonarr are running on Home again.",
        )
        self.assert_back_on_home()
        # Started again on the source, first the app the other needs.
        self.assertEqual(self.calls[-2:], ["start radarr on home", "start sonarr on home"])
        self.assertEqual(self.calls.count("link"), 1)  # only the one that restores the other machine's link

    def test_a_failure_after_the_switch_also_restores_the_old_project_and_takes_the_target_down(self):
        self.start_result["sonarr"] = (False, "no answer")
        self.mocks["start"].side_effect = None
        starts = iter([(True, ""), (False, "no answer"), (True, ""), (True, "")])
        self.mocks["start"].side_effect = lambda service, *_a: (
            self.calls.append(f"start {service.id} on {self.state.app_machine(service.id)}"),
            next(starts),
        )[1]
        with self.assertRaises(moves.MoveFailed) as caught:
            self.run_move()
        self.assertEqual(
            str(caught.exception),
            "Sonarr did not start on Power PC: no answer. Radarr and Sonarr are running on Home again.",
        )
        self.assert_back_on_home()
        self.assertIn("down sonarr mu3lab-power-pc", self.calls)
        self.assertIn("down radarr mu3lab-power-pc", self.calls)
        self.assertEqual(self.calls[-2:], ["start radarr on home", "start sonarr on home"])

    def test_the_message_says_so_when_an_app_will_not_start_again(self):
        self.differences = ["*deleting x"]
        self.start_result["radarr"] = (False, "port taken")
        with self.assertRaises(moves.MoveFailed) as caught:
            self.run_move()
        self.assertTrue(
            str(caught.exception).endswith("Radarr did not start again on Home (port taken). Start it from its page.")
        )

    def test_a_failure_before_the_apps_stop_only_clears_what_was_prepared(self):
        self.mocks["copy"].side_effect = transfer.TransferError("A file step failed: no space")
        with self.assertRaises(transfer.TransferError):
            self.run_move()
        self.assertNotIn("stop sonarr", self.calls)
        self.assertFalse(any(self.calls[i].startswith("start") for i in range(len(self.calls))))
        self.assert_back_on_home()

    def test_a_cancel_after_the_stop_puts_the_apps_back_and_goes_on(self):
        self.differences = []
        self.mocks["compare"].side_effect = job_guard.JobInterrupted(job_guard.CANCELLED)
        with self.assertRaises(job_guard.JobInterrupted):
            self.run_move()
        self.assert_back_on_home()
        self.assertEqual(self.calls[-2:], ["start radarr on home", "start sonarr on home"])

    def test_a_lost_lease_leaves_everything_to_the_worker_that_owns_the_job_now(self):
        self.mocks["compare"].side_effect = job_guard.JobInterrupted(job_guard.LEASE_LOST)
        with self.assertRaises(job_guard.JobInterrupted):
            self.run_move()
        self.assertFalse([call for call in self.calls if call.startswith("start")])


class MovingBack(MoveCase):
    apps = ("radarr",)
    source = "power-pc"

    def test_moving_to_home_records_the_row_for_the_old_copy_and_a_failure_restores_the_other_machine(self):
        self.mocks["move_plan"].return_value = MovePlan(**{**self.plan.__dict__, "target": "home"})
        done = moves.move_app("radarr", "home", "job-1", no_log, lambda *_a: None, Path("."), self.paths)
        self.assertEqual(self.state.app_machine("radarr"), "home")
        self.assertEqual(self.state.old_copies()["radarr"]["machine"], "power-pc")
        self.assertIn("now runs on Home", done)

    def test_a_failed_move_home_is_placed_on_the_other_machine_again(self):
        self.mocks["move_plan"].return_value = MovePlan(**{**self.plan.__dict__, "target": "home"})
        self.differences = ["*deleting x"]
        with self.assertRaises(moves.MoveFailed) as caught:
            moves.move_app("radarr", "home", "job-1", no_log, lambda *_a: None, Path("."), self.paths)
        self.assertEqual(self.state.app_machine("radarr"), "power-pc")
        self.assertTrue(str(caught.exception).endswith("Radarr is running on Power PC again."))


class OldCopies(Household):
    def setUp(self) -> None:
        super().setUp()
        self.state.place_app("radarr", "power-pc", self.record())
        self.deleted: list[transfer.Endpoint] = []
        for target, value in (
            ("ctl.machines.moves.ControlState.runtime", MagicMock(return_value=self.state)),
            (
                "ctl.machines.moves.transfer.delete",
                MagicMock(side_effect=lambda endpoint, _log: self.deleted.append(endpoint)),
            ),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def record(self, **changes) -> dict:
        folder = str(self.paths.data / "radarr")
        return {
            "machine": "home",
            "bytes": 5,
            "moved_at": registry.now(),
            "paths": [
                {"kind": "folder", "place": folder, "bytes": 3},
                {"kind": "volume", "place": "radarr_config", "bytes": 2},
            ],
        } | changes

    def test_deleting_removes_each_folder_and_volume_on_the_old_machine_and_forgets_the_record(self):
        done = moves.delete_old_copy("radarr", no_log, self.paths)
        self.assertEqual(done, "The old copy on Home is deleted.")
        self.assertEqual(
            [(endpoint.machine.id, endpoint.place) for endpoint in self.deleted],
            [("home", self.paths.data / "radarr"), ("home", "radarr_config")],
        )
        self.assertEqual(self.state.old_copies(), {})
        self.assertEqual(self.state.app_machine("radarr"), "power-pc")  # the app itself is untouched

    def test_a_library_is_deleted_through_its_own_record_and_not_twice(self):
        library = str(self.paths.media / "movies")
        item = {"kind": "library", "library": "media-movies", "place": library, "bytes": 9}
        self.state.place_app("radarr", "power-pc", self.record(paths=[item, *self.record()["paths"]]))
        (self.paths.state / libraries.LOCATIONS).write_text(
            json.dumps({"media-movies": {"machine": "power-pc", "old": [{"path": library, "machine": "home"}]}})
        )
        with patch("ctl.machines.moves.libraries.delete_old") as delete:
            moves.delete_old_copy("radarr", no_log, self.paths)
        delete.assert_called_once_with("media-movies", library, no_log, self.paths)
        # The library's folder goes first; the app's own folder and volume after.
        self.assertEqual(len(self.deleted), 2)
        # A second old copy with the same library (already deleted from its list) is skipped.
        self.state.place_app("radarr", "power-pc", self.record(paths=[item]))
        (self.paths.state / libraries.LOCATIONS).write_text("{}")
        with patch("ctl.machines.moves.libraries.delete_old") as delete:
            moves.delete_old_copy("radarr", no_log, self.paths)
        delete.assert_not_called()

    def test_it_is_refused_once_the_app_runs_on_the_old_machine_again(self):
        self.state.place_app("radarr", "home", self.record())
        with self.assertRaises(moves.MoveFailed) as caught:
            moves.delete_old_copy("radarr", no_log, self.paths)
        self.assertIn("runs on Home again", str(caught.exception))
        self.assertEqual(self.deleted, [])
        self.assertIn("radarr", self.state.old_copies())

    def test_it_is_refused_while_the_old_machine_is_off(self):
        self.state.place_app("radarr", "power-pc", self.record(machine="power-pc"))
        self.state.place_app("radarr", "home", self.record(machine="power-pc"))
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        with self.assertRaises(moves.MoveFailed) as caught:
            moves.delete_old_copy("radarr", no_log, self.paths)
        self.assertEqual(str(caught.exception), "Power PC isn't available (asleep). Wake it first.")
        self.assertEqual(self.deleted, [])

    def test_a_folder_outside_the_data_root_is_never_deleted(self):
        bad = self.record(paths=[{"kind": "folder", "place": str(self.paths.data / ".." / "state"), "bytes": 1}])
        self.state.place_app("radarr", "power-pc", bad)
        with self.assertRaises(moves.MoveFailed):
            moves.delete_old_copy("radarr", no_log, self.paths)
        self.assertEqual(self.deleted, [])

    def test_no_record_means_nothing_to_delete(self):
        self.state.clear_old_copy("radarr")
        with self.assertRaises(moves.MoveFailed):
            moves.delete_old_copy("radarr", no_log, self.paths)


class PreviousHome(Household):
    """The old state Make home leaves on the old home (``state.previous-home``): listed and deleted like an old copy."""

    def setUp(self) -> None:
        super().setUp()
        registry.note_previous_home("power-pc", self.paths)
        self.folder = self.paths.root / "state.previous-home"
        self.deleted: list[transfer.Endpoint] = []
        for target, value in (
            ("ctl.machines.moves.transfer.size", MagicMock(return_value=4096)),
            (
                "ctl.machines.moves.transfer.delete",
                MagicMock(side_effect=lambda endpoint, _log: self.deleted.append(endpoint)),
            ),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_it_is_listed_with_its_size_for_the_machine_that_kept_it_only(self):
        found = moves.previous_home_copy(self.power, self.paths)
        assert found is not None
        self.assertEqual(found["bytes"], 4096)
        self.assertTrue(found["moved_at"])
        moves.transfer.size.assert_called_once_with(self.folder, context="mu3lab-power-pc")
        self.assertIsNone(moves.previous_home_copy(self.home, self.paths))

    def test_a_machine_that_is_off_is_listed_without_a_size_and_is_not_asked(self):
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        found = moves.previous_home_copy(registry.get("power-pc", self.paths), self.paths)
        assert found is not None
        self.assertEqual(found["bytes"], 0)
        moves.transfer.size.assert_not_called()

    def test_a_folder_that_is_gone_drops_the_note(self):
        moves.transfer.size.return_value = None
        self.assertIsNone(moves.previous_home_copy(self.power, self.paths))
        self.assertEqual(registry.previous_home_record("power-pc", self.paths), {})

    def test_deleting_removes_the_folder_on_that_machine_and_the_note(self):
        done = moves.delete_previous_home("power-pc", no_log, self.paths)
        self.assertEqual(done, "Mu3Lab's old settings on Power PC are deleted.")
        self.assertEqual([(item.machine.id, item.place) for item in self.deleted], [("power-pc", self.folder)])
        self.assertEqual(registry.previous_home_record("power-pc", self.paths), {})

    def test_deleting_is_refused_while_the_machine_is_off_or_without_a_note(self):
        self.state.set_machine_state("power-pc", "asleep", now=registry.now())
        with self.assertRaisesRegex(moves.MoveFailed, "Wake it first"):
            moves.delete_previous_home("power-pc", no_log, self.paths)
        with self.assertRaisesRegex(moves.MoveFailed, "no old copy"):
            moves.delete_previous_home("home", no_log, self.paths)
        self.assertEqual(self.deleted, [])

    def test_the_worker_runs_it_as_a_machine_job_holding_that_machine(self):
        self.assertIn("delete-previous-home", jobs.ACTIONS)
        job = {"action": "delete-previous-home", "params_json": '{"machine": "power-pc"}'}
        self.assertEqual(jobs.resources(job), ("machine:power-pc",))
        store = JobStore(db.database(self.paths))
        made = store.create(
            kind="lifecycle",
            service_id="system:machines",
            action="delete-previous-home",
            actor="owner",
            params={"machine": "power-pc"},
        )
        claimed = store.claim("worker")
        with patch.object(moves, "delete_previous_home", return_value="Done.") as delete:
            jobs.execute_claimed(store, claimed, "worker", Path("."))
        delete.assert_called_once_with("power-pc", unittest.mock.ANY)
        finished = store.get(made["id"])
        self.assertEqual((finished["state"], finished["detail"]), ("succeeded", "Done."))


class WorkerJobs(Household):
    """The two job kinds as the worker runs them: locks, dispatch, and the job's own result."""

    def test_a_move_holds_the_group_and_both_machines_and_a_deletion_the_app_and_its_machine(self):
        move = {
            "action": "move-app",
            "params_json": '{"app": "sonarr", "apps": "radarr,sonarr", "source": "home", "target": "power-pc"}',
        }
        self.assertEqual(jobs.resources(move), ("app:radarr", "app:sonarr", "machine:power-pc", "machine:home"))
        delete = {"action": "delete-old-copy", "params_json": '{"app": "radarr", "machine": "home"}'}
        self.assertEqual(jobs.resources(delete), ("app:radarr", "machine:home"))

    def test_the_worker_hands_both_jobs_to_the_moves_module(self):
        store = JobStore(db.database(self.paths))
        for action in ("move-app", "delete-old-copy"):
            job = store.create(
                kind="lifecycle", service_id="system:machines", action=action, actor="owner", params={"app": "radarr"}
            )
            claimed = store.claim("worker")
            with patch.object(jobs.moves, "execute_claimed") as execute:
                jobs.execute_claimed(store, claimed, "worker", Path("."))
            execute.assert_called_once()
            store.transition(job["id"], "failed", actor="owner", detail="done")

    def test_a_failed_move_fails_the_job_with_the_sentence_and_a_good_one_succeeds_with_the_result(self):
        store = JobStore(db.database(self.paths))
        params = {"app": "radarr", "target": "power-pc"}
        for outcome, state, detail in (
            (moves.MoveFailed("Power PC is asleep. Wake it first."), "failed", "Power PC is asleep. Wake it first."),
            ("Radarr now runs on Power PC.", "succeeded", "Radarr now runs on Power PC."),
        ):
            job = store.create(
                kind="lifecycle", service_id="system:machines", action="move-app", actor="owner", params=params
            )
            claimed = store.claim("worker")
            with patch.object(
                moves, "move_app", side_effect=outcome if isinstance(outcome, Exception) else None, return_value=outcome
            ):
                moves.execute_claimed(store, claimed, "worker", Path("."))
            finished = store.get(job["id"])
            self.assertEqual((finished["state"], finished["detail"]), (state, detail))

    def test_both_job_kinds_are_known_to_the_machine_jobs(self):
        self.assertTrue({"move-app", "delete-old-copy"} <= jobs.ACTIONS)


class WhatMoves(Household):
    """What a move counts as the app's data: its folders and named volumes, not what isn't there."""

    def setUp(self) -> None:
        super().setUp()
        self.service = load().get("radarr")
        self.sizes = {"radarr": 40, "radarr_config": 2}

        def size(place, _log, *, context=None):
            return self.sizes.get(Path(str(place)).name)

        for target, value in (
            ("ctl.machines.moves.transfer.size", MagicMock(side_effect=size)),
            (
                "ctl.machines.moves.data_directories",
                MagicMock(return_value=[self.paths.data / "radarr", self.paths.data / "gone"]),
            ),
            ("ctl.machines.moves.volumes", MagicMock(return_value=["radarr_config", "radarr_cache"])),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_folders_and_volumes_that_exist_are_listed_with_their_sizes(self):
        found = moves.data_items(self.service, self.power, self.paths, Path("."), no_log)
        self.assertEqual(
            [(item.kind, item.place, item.bytes) for item in found],
            [("folder", str(self.paths.data / "radarr"), 40), ("volume", "radarr_config", 2)],
        )

    def test_they_are_counted_on_the_machine_that_holds_them(self):
        with patch("ctl.machines.moves.transfer.size", return_value=1) as size:
            moves.data_items(self.service, self.power, self.paths, Path("."), no_log)
        self.assertEqual({call.kwargs["context"] for call in size.call_args_list}, {"mu3lab-power-pc"})


class VolumeNames(Household):
    def test_the_volumes_are_the_names_docker_gives_them_and_external_ones_are_left_alone(self):
        config = (
            '{"name": "mu3lab-radarr", "services": {}, "volumes": {"config": {"name": "mu3lab-radarr_config"},'
            ' "shared": {"name": "other_shared", "external": true}}}'
        )
        with patch("ctl.machines.moves.actions.docker_cmd", return_value=(0, "time=x warning\n" + config)) as run:
            found = moves.volumes(load().get("radarr"), self.paths.projects / "radarr", self.paths, no_log)
        self.assertEqual(found, ["mu3lab-radarr_config"])
        self.assertEqual(run.call_args.args[0][-3:], ["config", "--format", "json"])

    def test_unreadable_settings_say_so(self):
        with (
            patch("ctl.machines.moves.actions.docker_cmd", return_value=(1, "bad yaml")),
            self.assertRaises(moves.MoveFailed),
        ):
            moves.volumes(load().get("radarr"), self.paths.projects / "radarr", self.paths, no_log)
