"""What making another machine the home machine would move, leave and need (plan 14.6)."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from ctl.catalog.registry import load
from ctl.host.runtime import RuntimePaths
from ctl.machines import agent_client, core_move, make_home, placement
from ctl.machines.make_home import BackupInfo, TargetDrive
from tests.test_machine_placement import machine

GIB = 1024**3
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
OLD = machine("box", "Little Box", role="home", dns_name="little-box.tail1.ts.net")
NEW = machine("power-pc", "Power PC", dns_name="power-pc.tail1.ts.net", agent_version="v1")


def info(**changes: Any) -> BackupInfo:
    values: dict[str, Any] = {
        "installed": True,
        "folder": "/srv/mu3lab/backups",
        "drive_name": "",
        "separate": False,
        "bytes": 0,
        "choice": "",
        "drive": "",
    }
    return BackupInfo(**(values | changes))


def problems(**changes: Any) -> list[str]:
    values: dict[str, Any] = {
        "old": OLD,
        "target": NEW,
        "old_version": "v1",
        "target_version": "v1",
        "jobs": 0,
        "stale": [],
        "need_bytes": GIB,
        "free_bytes": 100 * GIB,
        "backup": info(),
        "drives": [],
        "names": ["Little Box", "little-box", "Power PC", "power-pc"],
        "address": "keep",
    }
    return make_home.blockers(**(values | changes))


class BlockerTests(unittest.TestCase):
    def test_a_machine_that_can_take_over_has_no_blockers(self) -> None:
        self.assertEqual(problems(), [])

    def test_the_machine_must_be_on_always_on_and_the_same_version(self) -> None:
        asleep = machine("power-pc", "Power PC", state="asleep", agent_version="v1")
        self.assertEqual(problems(target=asleep), ["Power PC is asleep. Wake it first."])
        sleeper = machine("power-pc", "Power PC", power="sleeps")
        self.assertIn("Always on", problems(target=sleeper)[0])
        self.assertEqual(problems(target_version="v0"), ["Power PC needs updating first."])

    def test_the_home_machine_cannot_be_made_home(self) -> None:
        self.assertEqual(problems(target=OLD), ["Little Box is the home machine already."])

    def test_a_running_job_blocks(self) -> None:
        self.assertEqual(problems(jobs=1), ["1 task is still running. Wait for them to finish first."])
        self.assertIn("2 tasks are", problems(jobs=2)[0])

    def test_a_backup_older_than_a_day_blocks_and_names_what_back_up_now_fixes(self) -> None:
        self.assertEqual(
            problems(stale=["mu3lab"]),
            ["Mu3Lab hasn't been completely backed up in the last 24 hours. Back it up first."],
        )

    def test_not_enough_room_names_the_sizes(self) -> None:
        (line,) = problems(need_bytes=90 * GIB, free_bytes=50 * GIB)
        self.assertEqual(line, "Power PC has 53.7 GB free; this needs 98.8 GB.")
        self.assertEqual(problems(need_bytes=90 * GIB, free_bytes=None), [])  # not asked: nothing to compare

    def test_a_machine_that_could_not_be_asked_says_so_instead_of_comparing(self) -> None:
        self.assertEqual(
            problems(asked="Power PC didn't answer: timed out.", free_bytes=None),
            ["Power PC didn't answer: timed out."],
        )

    def test_backups_on_their_own_drive_need_a_choice(self) -> None:
        apart = {"separate": True, "drive_name": "Archive", "bytes": 10 * GIB}
        self.assertEqual(problems(backup=info(**apart)), ["Choose where the backups go."])
        self.assertEqual(problems(backup=info(**apart, choice="new")), [])
        self.assertEqual(problems(backup=info(**apart, choice="copy")), ["Pick a drive on Power PC for the backups."])
        drive = TargetDrive("/mnt/b", "b", "/mnt/b", 5 * GIB, "")
        self.assertIn("5.4 GB free", problems(backup=info(**apart, choice="copy", drive="/mnt/b"), drives=[drive])[0])
        bad = TargetDrive("/mnt/b", "b", "/mnt/b", 50 * GIB, "/mnt/b isn't formatted for Linux.")
        self.assertEqual(
            problems(backup=info(**apart, choice="copy", drive="/mnt/b"), drives=[bad]),
            ["/mnt/b isn't formatted for Linux."],
        )
        roomy = TargetDrive("/mnt/b", "b", "/mnt/b", 50 * GIB, "")
        self.assertEqual(problems(backup=info(**apart, choice="copy", drive="/mnt/b"), drives=[roomy]), [])

    def test_no_backup_server_means_nothing_to_choose(self) -> None:
        self.assertEqual(problems(backup=info(installed=False, separate=True)), [])

    def test_a_machine_already_called_name_old_blocks_only_the_keep_choice(self) -> None:
        names = ["little-box-old", "power-pc"]
        self.assertIn("little-box-old", problems(names=names)[0])
        self.assertEqual(problems(names=names, address="target"), [])


class SmallDecisionTests(unittest.TestCase):
    def test_sources_with_no_backup_in_a_day_or_none_at_all_are_late(self) -> None:
        saved = {
            "mu3lab": (NOW - timedelta(hours=2)).isoformat(),
            "immich": (NOW - timedelta(hours=30)).isoformat(),
            "paperless-ngx": "",
            "nextcloud": "garbled",
        }
        self.assertEqual(make_home.stale_sources(saved, NOW), ["immich", "nextcloud", "paperless-ngx"])

    def test_the_two_address_choices_name_the_machines(self) -> None:
        keep, other = make_home.address_choices(OLD, NEW)
        self.assertEqual((keep.id, other.id), ("keep", "target"))
        self.assertIn("recommended", keep.title)
        self.assertIn("Power PC takes the name little-box and Little Box is renamed", keep.detail)
        self.assertIn("Power PC's address", other.title)
        self.assertIn("power-pc", other.detail)
        self.assertEqual(make_home.address_choices(OLD, NEW, "clash")[0].problem, "clash")

    def test_what_stays_is_every_installed_app_on_the_old_home_that_is_not_the_core(self) -> None:
        services = load().services
        found = make_home.stays(
            {"authentik", "ingress", "vaultwarden", "immich", "jellyfin", "ollama"},
            services,
            lambda app: app != "ollama",
        )
        self.assertEqual({app.id for app in found}, {"immich", "jellyfin"})
        self.assertEqual(next(app.name for app in found if app.id == "immich"), "Immich")


class PlanTests(unittest.TestCase):
    """``plan`` with the machines, sizes, drives and jobs given as plain data."""

    def setUp(self) -> None:
        self.paths = RuntimePaths(Path("/nonexistent/mu3lab"))
        self.sizes = {"/state": 2 * GIB, "/data/authentik": GIB}
        installed = frozenset({"authentik", "ingress", "vaultwarden", "kopia-ui", "immich", "jellyfin"})
        self.layout = placement.Layout(
            catalog=load().catalog,
            machines=(OLD, NEW),
            installed=installed,
            placements={"jellyfin": "power-pc"},
            libraries={},
            versions={"box": "v1", "power-pc": "v1"},
        )
        self.drives = [
            TargetDrive("main", "Main drive", "/", 80 * GIB, ""),
            TargetDrive("/mnt/b", "b", "/mnt/b", 500 * GIB, ""),
        ]
        self.separate: dict[str, str] | None = None
        self.server = True
        self.unreachable = False

    def target_drives(self, target, paths, live):
        if self.unreachable:
            raise agent_client.MachineUnreachable("Power PC", "timed out")
        return self.drives

    def fake_items(self, paths, services, installed, *, root, log, repository=None, **_):
        found = [
            core_move.CoreItem("state", "", "Mu3Lab's settings and accounts", Path("/state"), Path("/state.incoming")),
            core_move.CoreItem("databases", "", "Mu3Lab's databases", Path("/state"), Path("/state.incoming")),
            core_move.CoreItem(
                "folder", "authentik", "Authentik's files", Path("/data/authentik"), Path("/data/authentik")
            ),
        ]
        if repository:
            found.append(core_move.CoreItem("repository", "", "The backups", repository[0], repository[1]))
        return found

    def plan(self, **options: Any) -> make_home.MakeHomePlan:
        patches = [
            patch("ctl.machines.make_home._target_drives", self.target_drives),
            patch("ctl.machines.make_home.backup_service.installed", lambda paths=None: self.server),
            patch("ctl.machines.make_home.backup_location.drive", lambda paths=None: self.separate),
            patch("ctl.machines.make_home.backup_location.folder", lambda paths=None: Path("/srv/mu3lab/backups")),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        values: dict[str, Any] = {
            "paths": self.paths,
            "layout": self.layout,
            "size": lambda place, log=None, **kw: self.sizes.get(
                str(place), 3 * GIB if str(place).endswith("backups") else 0
            ),
            "items": self.fake_items,
            "store": SimpleNamespace(active_jobs=lambda: []),
            "now": lambda: NOW,
            "backup_times": lambda: {"mu3lab": NOW.isoformat()},
            "can_rename": lambda: False,
        }
        return make_home.plan("power-pc", **(values | options))

    def test_what_moves_with_its_size_and_what_stays_by_name(self) -> None:
        result = self.plan()
        self.assertEqual(
            [(item.kind, item.bytes) for item in result.moves],
            [("state", 2 * GIB), ("folder", GIB), ("repository", 3 * GIB)],  # the databases count with the state
        )
        self.assertEqual(result.total_bytes, 6 * GIB)
        self.assertEqual([app.name for app in result.stays], ["Immich"])  # Jellyfin is already on Power PC
        self.assertEqual((result.target, result.old_home, result.blockers), ("power-pc", "box", ()))

    def test_the_new_homes_room_and_drives_are_listed(self) -> None:
        result = self.plan()
        self.assertEqual(result.target_free_bytes, 80 * GIB)
        self.assertEqual([drive.name for drive in result.drives], ["Main drive", "b"])

    def test_backups_on_the_main_drive_move_with_the_rest_and_need_no_choice(self) -> None:
        result = self.plan()
        self.assertFalse(result.backup.separate)
        self.assertIn("repository", [item.kind for item in result.moves])

    def test_backups_on_their_own_drive_stay_unless_copied_and_ask_first(self) -> None:
        self.separate = {"mount": "/mnt/old", "name": "Archive"}
        undecided = self.plan()
        self.assertEqual(undecided.blockers, ("Choose where the backups go.",))
        self.assertNotIn("repository", [item.kind for item in undecided.moves])
        self.assertEqual((undecided.backup.drive_name, undecided.backup.separate), ("Archive", True))
        fresh = self.plan(backup="new")
        self.assertEqual(fresh.blockers, ())
        copied = self.plan(backup="copy", backup_drive="/mnt/b")
        self.assertEqual(copied.blockers, ())
        (repository,) = [item for item in copied.moves if item.kind == "repository"]
        self.assertEqual(repository.bytes, 3 * GIB)

    def test_blockers_come_with_the_plan_and_back_up_now_is_offered_for_an_old_backup(self) -> None:
        result = self.plan(backup_times=lambda: {"mu3lab": (NOW - timedelta(days=2)).isoformat()})
        self.assertTrue(result.backup_stale)
        self.assertEqual(len(result.blockers), 1)
        busy = self.plan(store=SimpleNamespace(active_jobs=lambda: [1, 2, 3]))
        self.assertIn("3 tasks are still running", busy.blockers[0])
        self.assertFalse(busy.backup_stale)

    def test_too_little_room_blocks_with_sizes(self) -> None:
        self.drives[0] = TargetDrive("main", "Main drive", "/", 4 * GIB, "")
        (line,) = self.plan().blockers
        self.assertEqual(line, "Power PC has 4.3 GB free; this needs 8.6 GB.")

    def test_the_quick_check_measures_nothing_and_asks_nothing(self) -> None:
        result = self.plan(measure=False, size=lambda *a, **k: 1 / 0, backup_times=lambda: 1 / 0)
        self.assertEqual((result.total_bytes, result.target_free_bytes, result.blockers), (0, 0, ()))

    def test_a_machine_that_does_not_answer_is_a_blocker_not_a_crash(self) -> None:
        self.unreachable = True
        result = self.plan()
        self.assertEqual(result.blockers, ("Power PC didn't answer: timed out",))
        self.assertEqual(result.drives, ())

    def test_the_address_choices_and_the_rename_permission_are_in_the_plan(self) -> None:
        result = self.plan(can_rename=lambda: True)
        self.assertEqual([choice.id for choice in result.addresses], ["keep", "target"])
        self.assertEqual((result.address, result.keep_name_default, result.can_rename), ("keep", "power-pc", True))
        self.assertFalse(self.plan().can_rename)

    def test_an_unknown_machine_is_a_lookup_error(self) -> None:
        with self.assertRaises(LookupError):
            make_home.plan("nope", paths=self.paths, layout=self.layout)
