"""The copy of the backups on another machine: chosen, due after backups, made and checked, and late."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from ctl.backup import backups, second_copy
from ctl.machines import placement
from ctl.store import records
from tests.test_remote_backups import RemoteCase

MAIN = placement.Drive(id=placement.MAIN, name="Main drive", path="", free_bytes=10**12)


class CopyCase(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = patch.object(second_copy.drive_list, "of_machine", return_value=[MAIN])
        patcher.start()
        self.addCleanup(patcher.stop)

    def backed_up(self, when: str) -> None:
        backups.record_backup("mealie", when, self.paths)


class ChoiceTests(CopyCase):
    def test_it_goes_beside_mu3labs_folders_on_the_machines_main_drive(self) -> None:
        chosen = second_copy.choose("power-pc", "", self.paths)
        self.assertEqual(chosen["path"], str(self.paths.root / "backups-copy"))
        self.assertEqual(second_copy.status(self.paths)["machine"], "Power PC")

    def test_home_itself_and_unknown_machines_are_refused(self) -> None:
        with self.assertRaisesRegex(second_copy.CopyError, "another machine"):
            second_copy.choose("home", "", self.paths)
        with self.assertRaisesRegex(second_copy.CopyError, "no such machine"):
            second_copy.choose("nowhere", "", self.paths)

    def test_no_machine_turns_it_off(self) -> None:
        second_copy.choose("power-pc", "", self.paths)
        second_copy.choose("", "", self.paths)
        self.assertEqual(second_copy.status(self.paths), {"machine_id": ""})


class RunTests(CopyCase):
    def setUp(self) -> None:
        super().setUp()
        second_copy.choose("power-pc", "", self.paths)
        repository = self.paths.backups / "kopia"
        repository.mkdir(parents=True)
        (repository / backups.REPOSITORY_MARKER).write_text("{}")
        for target, value in (("_uploading", False), ("_verify", 3)):
            patcher = patch.object(second_copy, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.copied: list[tuple] = []

    def run_copy(self) -> str:
        with (
            patch.object(second_copy, "_send", lambda machine, target, *_a: self.copied.append((machine.id, target))),
            patch.object(second_copy.transfer, "size", return_value=5 * 10**9),
        ):
            return second_copy.run(lambda _line: None, self.paths)

    def test_a_finished_backup_makes_it_due_and_the_copy_records_it(self) -> None:
        self.assertFalse(second_copy.due(self.paths))  # nothing backed up yet
        self.backed_up("2026-12-06T03:40:00Z")
        self.assertTrue(second_copy.due(self.paths))
        self.assertIn("3 backups, 5.0 GB", self.run_copy())
        self.assertEqual(self.copied, [("power-pc", self.paths.root / "backups-copy" / "kopia")])
        self.assertFalse(second_copy.due(self.paths))  # until the next backup
        self.assertTrue(second_copy.off_device(self.paths))
        self.backed_up("2026-12-07T03:40:00Z")
        self.assertTrue(second_copy.due(self.paths))

    def test_nothing_is_copied_while_a_backup_runs_or_the_machine_is_off(self) -> None:
        self.backed_up("2026-12-06T03:40:00Z")
        with patch.object(second_copy, "_uploading", return_value=True):
            self.assertFalse(second_copy.due(self.paths))
        self.set_state("asleep")
        self.assertFalse(second_copy.due(self.paths))
        with self.assertRaisesRegex(second_copy.CopyError, "isn't on"):
            self.run_copy()

    def test_damaged_backups_never_replace_a_good_copy(self) -> None:
        self.backed_up("2026-12-06T03:40:00Z")
        records.put("backup", "repository", {"ok": False}, self.paths)
        self.assertFalse(second_copy.due(self.paths))
        with self.assertRaisesRegex(second_copy.CopyError, "is left as it is"):
            self.run_copy()
        self.assertEqual(self.copied, [])

    def test_it_waits_while_its_machine_is_home(self) -> None:
        self.backed_up("2026-12-06T03:40:00Z")
        chosen = second_copy.settings(self.paths)
        records.put(*second_copy.RECORD, {**chosen, "machine": "home"}, self.paths)
        self.assertFalse(second_copy.due(self.paths))
        with self.assertRaisesRegex(second_copy.CopyError, "is the home machine now"):
            self.run_copy()

    def test_a_copy_a_week_behind_the_backups_is_late(self) -> None:
        self.backed_up("2026-12-01T03:40:00Z")
        self.run_copy()
        self.assertEqual(second_copy.behind(self.paths), "")
        self.backed_up("2026-12-10T03:40:00Z")
        self.assertEqual(second_copy.behind(self.paths), "Power PC")
        self.assertFalse(second_copy.off_device(self.paths))

    def test_a_failed_copy_is_noted_and_the_last_one_kept(self) -> None:
        self.backed_up("2026-12-06T03:40:00Z")
        self.run_copy()
        second_copy.failed("The copy stopped.", self.paths)
        status = second_copy.status(self.paths)
        self.assertEqual((status["last_ok"], status["detail"], status["backups"]), (False, "The copy stopped.", 3))


class SendTests(CopyCase):
    """Kopia sends; Mu3Lab opens a receiver on the other machine and always closes it."""

    def setUp(self) -> None:
        super().setUp()
        self.commands: list[tuple[list[str], dict]] = []
        self.sent: list[bool] = []
        self.results: list[int] = []
        for target, value in (
            ("actions.docker_cmd", self.docker),
            ("backups.sync_to", self.sync),
            ("time.sleep", lambda _s: None),
        ):
            patcher = patch(f"ctl.backup.second_copy.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def docker(self, argv, _log, **options):
        self.commands.append((argv, options))
        return 0, ""

    def sync(self, url, _user, _secret, _log, *, delete, paths):
        self.assertEqual(url, "http://100.64.0.7:7733")
        self.sent.append(delete)
        return (self.results.pop(0) if self.results else 0), "connection reset"

    def send(self) -> None:
        second_copy._send(self.machine(), Path("/srv/mu3lab/backups-copy/kopia"), lambda _l: None, self.paths)

    def test_new_backups_arrive_before_old_ones_go_and_the_password_stays_private(self) -> None:
        self.send()
        self.assertEqual(self.sent, [False, True])
        (start, options), (stop, _options) = self.commands
        self.assertIn("100.64.0.7:7733", start)
        self.assertNotIn(options["env"]["RCLONE_PASS"], " ".join(start))
        self.assertEqual((stop[:2], stop[-1]), (["docker", "stop"], start[start.index("--name") + 1]))

    def test_a_lost_connection_is_tried_again_and_nothing_is_deleted_until_all_arrived(self) -> None:
        self.results = [1, 1, 0, 0]
        self.send()
        self.assertEqual(self.sent, [False, False, False, True])
        self.sent, self.commands, self.results = [], [], [1] * 9
        with self.assertRaisesRegex(second_copy.CopyError, "connection reset"):
            self.send()
        self.assertEqual(self.sent, [False] * second_copy.ATTEMPTS)
        self.assertEqual(self.commands[-1][0][:2], ["docker", "stop"])


class VerifyTests(CopyCase):
    def test_the_copy_is_opened_read_only_on_its_machine_with_the_password_off_the_command_line(self) -> None:
        sent = {}

        def docker(argv, _log, **options):
            sent.update(argv=argv, **options)
            return 0, '[{"id": "a"}, {"id": "b"}]'

        with (
            patch.object(second_copy.actions, "docker_cmd", docker),
            patch.object(backups, "repository_password", return_value="secret-pw"),
        ):
            count = second_copy._verify(
                self.machine(), Path("/srv/mu3lab/backups-copy/kopia"), lambda _l: None, self.paths
            )
        self.assertEqual(count, 2)
        self.assertEqual(sent["context"], "mu3lab-power-pc")
        self.assertIn("/srv/mu3lab/backups-copy/kopia:/repo:ro", sent["argv"])
        self.assertNotIn("secret-pw", " ".join(sent["argv"]))
        self.assertEqual(sent["env"]["KOPIA_PASSWORD"], "secret-pw")
