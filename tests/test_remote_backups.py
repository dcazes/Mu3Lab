"""Backups of apps on other machines (docs/multi-machine-plan.md, 15.1).

Plain data and fakes: Docker, the agent and Kopia are never run. What is checked is what Mu3Lab
decides and writes: the backup client's configuration, the Kopia user commands, when machines are woken,
what keeps one awake, where a restore goes, and the alert for a late backup.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import yaml

from ctl.alerts import checks
from ctl.backup import backup_service, backups, rebuild, remote
from ctl.host.runtime import RuntimePaths
from ctl.lifecycle import restore
from ctl.machines import power, registry, upkeep
from ctl.store import records
from ctl.store.control_state import ControlState
from ctl.store.secrets import SecretStore
from ctl.tasks.jobs import JobStore

ROOT = Path(__file__).resolve().parents[1]
SUNDAY_HALF_PAST_THREE = datetime(2026, 12, 6, 3, 30, tzinfo=UTC)  # the default schedule: weekly, Sunday 03:30
FINGERPRINT = "ab" * 32


class RemoteCase(unittest.TestCase):
    """Home and "Power PC" (100.64.0.7), with Mealie placed on Power PC."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.paths.runtime.mkdir(parents=True, exist_ok=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Home", "home")
        self.state.set_machine("home", tailnet_ip="100.64.0.1")
        self.state.add_machine("power-pc", "Power PC", registry.now(), node_id="n1", tailnet_ip="100.64.0.7")
        self.state.set_machine("power-pc", power="sleeps")
        self.state.set_machine_state("power-pc", "on", now=registry.now())
        (self.paths.projects / "mealie").mkdir(parents=True)
        (self.paths.projects / "mealie" / "docker-compose.yml").write_text("services: {}\n")
        self.state.place_app("mealie", "power-pc", None)
        SecretStore(self.paths).put("platform", "backup-password", "repository-password")
        for target in ("ctl.alerts.checks.push.deliver", "ctl.backup.remote.refresh_server"):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def machine(self) -> registry.Machine:
        return registry.get("power-pc", self.paths)

    def set_state(self, state: str) -> None:
        self.state.set_machine_state("power-pc", state, now=registry.now())


class IdentityTests(RemoteCase):
    def test_a_machine_backs_up_as_its_own_kopia_user_and_host(self) -> None:
        self.assertEqual(remote.user_name("power-pc"), "mu3lab@machine-power-pc")
        self.assertEqual(backups.machine_of_host("machine-power-pc"), "power-pc")
        self.assertEqual(backups.machine_of_host("mu3lab"), "")
        self.assertIsNone(backups.machine_of_host("somebody-else"))

    def test_the_snapshots_of_every_machine_an_app_ran_on_are_one_history(self) -> None:
        def item(snapshot_id: str, host: str, when: str) -> dict:
            return {
                "id": snapshot_id,
                "source": {"host": host, "userName": "mu3lab", "path": "/data/mealie"},
                "startTime": when,
                "rootEntry": {"obj": f"k{snapshot_id}", "summ": {"size": 3}},
            }

        listing = json.dumps(
            [
                item("a" * 32, "mu3lab", "2026-12-01T00:00:00Z"),
                item("b" * 32, "machine-power-pc", "2026-12-05T00:00:00Z"),
                item("c" * 32, "somebody-else", "2026-12-06T00:00:00Z"),
            ]
        )
        with (
            patch("ctl.backup.backups.repository_present", return_value=True),
            patch("ctl.backup.backups._connect"),
            patch("ctl.backup.backups._kopia", return_value=(0, listing)) as kopia,
        ):
            listed = backups.snapshots("mealie", paths=self.paths)
        self.assertEqual(kopia.call_args.args[0], ["snapshot", "list", "--all", "--json"])
        self.assertEqual([(snap["machine_id"], snap["root"][:2]) for snap in listed], [("power-pc", "kb"), ("", "ka")])


class CertificateTests(RemoteCase):
    def test_the_certificate_is_made_once_and_its_fingerprint_kept_for_the_clients(self) -> None:
        first = remote.ensure_certificate(self.paths)
        self.assertEqual(remote.ensure_certificate(self.paths), first)
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(SecretStore(self.paths).get("backups", "server_fingerprint"), first)
        key = remote.server_folder(self.paths) / "key.pem"
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def test_the_server_is_only_asked_for_once_another_machine_has_joined_and_the_certificate_exists(self) -> None:
        self.assertEqual(remote.server_env(self.paths), {})
        remote.ensure_certificate(self.paths)
        self.assertEqual(
            remote.server_env(self.paths),
            {"COMPOSE_PROFILES": "machines", "MU3LAB_BACKUP_SERVER_ADDRESS": "100.64.0.1"},
        )
        with patch("ctl.backup.remote.others", return_value=[]):
            self.assertEqual(remote.server_env(self.paths), {})


class UserCommandTests(RemoteCase):
    def run_user(self, call, outputs: list[tuple[int, str]] | None = None) -> list[tuple[list[str], dict]]:
        seen: list[tuple[list[str], dict]] = []
        answers = list(outputs or [])

        def kopia(args, _log, **options):
            seen.append((args, options))
            return answers.pop(0) if answers else (0, "")

        with (
            patch("ctl.backup.remote.backups._kopia", kopia),
            patch("ctl.backup.remote.backups.ensure_repository"),
            patch("ctl.backup.remote.backups.repository_present", return_value=True),
        ):
            call()
        return seen

    def test_adding_a_user_keeps_the_password_off_every_argument(self) -> None:
        (args, options), *_ = self.run_user(lambda: remote.add_machine_user(self.machine(), paths=self.paths))
        secret = SecretStore(self.paths).get("machine:power-pc", "kopia_password")
        self.assertEqual(args, ["add", "mu3lab@machine-power-pc"])
        self.assertEqual(options["env"], {"MU3LAB_USER_PASSWORD": secret})
        self.assertNotIn(secret, " ".join(args) + options["shell"])
        self.assertIn("--user-password=", options["shell"])

    def test_a_user_that_exists_has_its_password_set_again(self) -> None:
        seen = self.run_user(
            lambda: remote.add_machine_user(self.machine(), paths=self.paths), [(1, "user already exists"), (0, "")]
        )
        self.assertEqual([args[0] for args, _options in seen], ["add", "set"])

    def test_removing_a_user_deletes_it_and_its_password(self) -> None:
        remote.password("power-pc", self.paths)
        records.put("backup", "remote-users", {"power-pc": True}, self.paths)
        (args, _options), *_ = self.run_user(lambda: remote.remove_machine_user("power-pc", paths=self.paths))
        self.assertEqual(args, ["server", "users", "delete", "mu3lab@machine-power-pc"])
        self.assertEqual(SecretStore(self.paths).get("machine:power-pc", "kopia_password"), None)
        self.assertEqual(records.get("backup", "remote-users", self.paths), {})

    def test_removing_a_user_that_was_never_made_is_fine(self) -> None:
        self.run_user(lambda: remote.remove_machine_user("power-pc", paths=self.paths), [(1, "user not found")])

    def test_each_machine_without_a_user_gets_one_when_the_backups_are_kept_in_step(self) -> None:
        seen = self.run_user(lambda: remote.ensure_users(lambda _line: None, self.paths))
        self.assertEqual([args for args, _options in seen], [["add", "mu3lab@machine-power-pc"]])
        self.assertEqual(self.run_user(lambda: remote.ensure_users(lambda _line: None, self.paths)), [])


class ClientConfigTests(RemoteCase):
    def render(self, sources: dict | None = None) -> remote.ClientPlan:
        found = {"mealie": [("mealie", self.paths.data / "mealie")]} if sources is None else sources
        return remote.render_client(
            self.machine(), "100.64.0.1", FINGERPRINT, found, secret="user-password", hook_token="hook-token"
        )

    def test_it_mounts_each_apps_folders_read_only_where_home_backs_them_up(self) -> None:
        plan = self.render({"mealie": [("mealie", self.paths.data / "mealie")], "media": [("movies", Path("/mnt/m"))]})
        service = yaml.safe_load(plan.override)["services"]["kopia"]
        self.assertEqual(
            service["volumes"], ["/mnt/m:/data/media/movies:ro", f"{self.paths.data}/mealie:/data/mealie/mealie:ro"]
        )
        self.assertTrue(plan.runs)
        self.assertFalse(self.render({}).runs)

    def test_it_pins_the_servers_certificate_and_backs_up_under_the_machines_own_host(self) -> None:
        environment = yaml.safe_load(self.render().override)["services"]["kopia"]["environment"]
        self.assertEqual(environment["MU3LAB_BACKUP_SERVER"], "https://100.64.0.1:51516")
        self.assertEqual(environment["MU3LAB_BACKUP_FINGERPRINT"], FINGERPRINT)
        self.assertEqual(environment["MU3LAB_BACKUP_HOST"], "machine-power-pc")

    def test_its_actions_call_homes_backup_hooks_through_the_link(self) -> None:
        environment = yaml.safe_load(self.render().override)["services"]["kopia"]["environment"]
        self.assertEqual(environment["MU3LAB_BACKUP_HOOK_URL"], "http://mu3lab-hooks:7732")
        script = (ROOT / "apps" / backup_service.service_id() / "backup-hook.sh").read_text()
        self.assertIn("${MU3LAB_BACKUP_HOOK_URL:-http://127.0.0.1:8787}/api/v1/backup-hooks/", script)

    def test_the_compose_file_uses_the_kopia_apps_image_and_takes_both_passwords_from_the_environment(self) -> None:
        text = (ROOT / "platform" / "backup-client" / "docker-compose.yml").read_text()
        kopia = (ROOT / "apps" / backup_service.service_id() / "docker-compose.yml").read_text()
        self.assertIn(backups.KOPIA_IMAGE, text)
        self.assertEqual(kopia.count(backups.KOPIA_IMAGE), 2)  # the server, and the one that serves other machines
        self.assertIn("${KOPIA_PASSWORD:?", text)
        self.assertIn("${MU3LAB_BACKUP_HOOK_TOKEN:?", text)
        self.assertNotIn("user-password", text)
        # mu3lab_backend is internal: without a second network the client can't reach home's server.
        self.assertIn("networks: [mu3lab_backend, mu3lab_frontend]", text)

    def test_deploying_sends_the_project_and_keeps_both_secrets_off_every_file_and_command_line(self) -> None:
        calls: dict[str, list] = {"up": [], "sent": []}

        def up(projdir, _log, **options):
            calls["up"].append((projdir, options))
            return 0, ""

        remote.ensure_certificate(self.paths)
        folder = self.paths.projects / "backup-client-power-pc"
        with (
            patch("ctl.backup.remote.actions.compose_up", up),
            patch(
                "ctl.backup.remote.agent_client.sync_folder",
                lambda machine, name, paths, **_: calls["sent"].append(name),
            ),
            patch("ctl.backup.backup_service.hook_token", return_value="hook-token"),
        ):
            remote.deploy_client(
                self.machine(), {"mealie": [("mealie", self.paths.data / "mealie")]}, print, self.paths
            )
        (projdir, options), *_ = calls["up"]
        secret = SecretStore(self.paths).get("machine:power-pc", "kopia_password")
        self.assertEqual((projdir, calls["sent"]), (folder, ["backup-client-power-pc"]))
        self.assertEqual(options["env"], {"KOPIA_PASSWORD": secret, "MU3LAB_BACKUP_HOOK_TOKEN": "hook-token"})
        self.assertEqual(options["extra_files"], [folder / "docker-compose.client.yml"])
        for path in folder.iterdir():
            self.assertNotIn(secret, path.read_text())
            self.assertNotIn("hook-token", path.read_text())
        self.assertEqual(registry.context_for_project(folder, self.paths), "mu3lab-power-pc")

    def test_with_nothing_left_to_back_up_there_the_client_is_taken_down(self) -> None:
        down = []
        with (
            patch("ctl.backup.remote.actions.compose_down", lambda projdir, _log, **_: down.append(projdir) or (0, "")),
            patch("ctl.backup.remote.agent_client.sync_folder"),
            patch("ctl.backup.backup_service.hook_token", return_value="hook-token"),
        ):
            remote.deploy_client(self.machine(), {}, print, self.paths)
        self.assertEqual(down, [self.paths.projects / "backup-client-power-pc"])


class ReconcileTests(RemoteCase):
    """One pass: the client is sent once, each source gets home's own policy, and its backups are noted."""

    def setUp(self) -> None:
        super().setUp()
        stack = [
            patch("ctl.backup.remote.backups.repository_present", return_value=True),
            patch("ctl.backup.remote.ensure_server", return_value=False),
            patch("ctl.backup.remote.ensure_users"),
            patch("ctl.backup.remote._sources", return_value={"mealie": [("mealie", self.paths.data / "mealie")]}),
            patch("ctl.backup.remote._client_container", return_value="client-1"),
            patch("ctl.backup.remote.refresh_client"),
            patch("ctl.backup.remote.client_status", side_effect=lambda *_: dict(self.status)),
            patch("ctl.backup.backup_service.hook_token", return_value="hook-token"),
        ]
        self.deployed: list[dict] = []
        stack.append(
            patch(
                "ctl.backup.remote.deploy_client", lambda machine, found, log, paths, **_: self.deployed.append(found)
            )
        )
        for item in stack:
            item.start()
            self.addCleanup(item.stop)
        self.status = {
            "mealie": {"status": "IDLE", "lastSnapshot": {"endTime": "2026-12-06T03:40:00Z"}},
        }
        self.applied: list[tuple[str, str, list[str]]] = []

    def reconcile(self) -> dict:
        return remote.reconcile(
            ROOT,
            print,
            self.paths,
            home_container="home-1",
            apply_policy=lambda host, source, wanted: self.applied.append((host, source, wanted)),
            policy=lambda source, item: backup_service._wanted_policy(source, item, ROOT),
        )

    def test_a_source_gets_the_same_actions_and_schedule_as_home_and_is_not_set_twice(self) -> None:
        self.reconcile()
        ((host, source, wanted),) = self.applied
        self.assertEqual((host, source), ("machine-power-pc", "mealie"))
        self.assertIn("--before-snapshot-root-action=/hooks/backup-hook.sh", wanted)
        self.assertIn("--after-snapshot-root-action=/hooks/backup-hook.sh", wanted)
        self.assertIn("--snapshot-time-crontab=inherit", wanted)  # the household's schedule is the global policy
        self.reconcile()
        self.assertEqual(len(self.applied), 1)
        self.assertEqual(len(self.deployed), 1)

    def test_its_newest_backup_is_noted_like_homes(self) -> None:
        self.reconcile()
        self.assertEqual(backups.protection("mealie", self.paths)["completed_at"], "2026-12-06T03:40:00Z")

    def test_the_hooks_find_the_folders_the_client_mounts(self) -> None:
        self.reconcile()
        self.assertEqual(remote.folders_of("mealie", "power-pc", self.paths), ["mealie"])
        self.assertTrue(backup_service.available("mealie", ROOT, self.paths))

    def test_a_machine_that_is_asleep_is_left_alone(self) -> None:
        self.set_state("asleep")
        self.assertEqual(self.reconcile(), {})
        self.assertEqual((self.applied, self.deployed), ([], []))

    def test_a_restore_makes_the_client_start_again_to_see_the_new_folders(self) -> None:
        self.reconcile()
        remote.mark_stale("power-pc", self.paths)
        self.reconcile()
        self.assertEqual(len(self.deployed), 2)

    def test_a_new_release_of_the_client_files_is_sent_again(self) -> None:
        self.reconcile()
        self.reconcile()
        self.assertEqual(len(self.deployed), 1)
        changed = remote.SOURCE.joinpath("docker-compose.yml").read_text() + "# changed\n"
        real = Path.read_text
        with patch.object(
            Path,
            "read_text",
            lambda path, *a, **k: (
                changed if path.name == "docker-compose.yml" and path.parent == remote.SOURCE else real(path, *a, **k)
            ),
        ):
            self.reconcile()
        self.assertEqual(len(self.deployed), 2)

    def test_home_does_not_back_up_an_app_that_runs_elsewhere(self) -> None:
        self.assertIn("mealie", backup_service.elsewhere(self.paths))
        self.assertNotIn("mealie", backup_service.sources(ROOT, self.paths))


class LibrarySourceTests(RemoteCase):
    def test_a_library_moved_to_the_machines_main_drive_is_backed_up_there(self) -> None:
        # Its record has no path: it keeps the default folder, there.
        from ctl.drives import libraries

        default = self.paths.media / "audiobooks"
        library = libraries.Library("media-audiobooks", "Audiobooks", default, ("audiobookshelf",))
        libraries.save({"media-audiobooks": {"machine": "power-pc"}}, self.paths)
        with (
            patch.object(libraries, "catalog", return_value=[library]),
            patch.object(remote, "_listing", return_value=set()),
        ):
            found = remote._sources(self.machine(), ROOT, self.paths, lambda _line: None)
        self.assertEqual(found[backups.MEDIA_SOURCE], [("audiobooks", default)])


class TriggerTests(RemoteCase):
    """Back up now on another machine: Kopia's answer decides, not curl's exit code."""

    STARTED = '{"sources": {"mu3lab@machine-power-pc:/data/mealie": {"success": true}}}'
    UNKNOWN = '{"code": "NOT_FOUND", "error": "no source matching the provided filters"}'

    def trigger(self, *answers: str) -> list[list[str]]:
        sent: list[list[str]] = []
        replies = iter(answers)

        def docker(argv, _log, **_options):
            sent.append(argv)
            return 0, "" if "control/refresh" in argv[-1] else next(replies)

        with (
            patch("ctl.backup.remote._client_container", return_value="client-1"),
            patch.object(remote.actions, "docker_cmd", docker),
        ):
            remote.trigger(self.machine(), "mealie")
        return sent

    def test_a_started_snapshot_is_asked_for_once(self) -> None:
        self.assertEqual(len(self.trigger(self.STARTED)), 1)

    def test_a_client_that_doesnt_know_the_source_yet_reads_its_sources_and_is_asked_again(self) -> None:
        sent = self.trigger(self.UNKNOWN, self.STARTED)
        self.assertEqual(len(sent), 3)
        self.assertIn("control/refresh", sent[1][-1])

    def test_a_source_still_unknown_is_an_error_not_a_backup(self) -> None:
        with self.assertRaisesRegex(OSError, "doesn't know mealie yet"):
            self.trigger(self.UNKNOWN, self.UNKNOWN)


class HookTests(RemoteCase):
    def test_the_before_action_of_an_app_on_another_machine_looks_at_what_its_client_mounts(self) -> None:
        with self.assertRaisesRegex(backup_service.HookRefused, "has no data to back up here"):
            backup_service.before("mealie", JobStore.runtime(self.paths), ROOT, self.paths)
        records.put("backup", "client:power-pc", {"sources": {"mealie": ["mealie"]}}, self.paths)
        self.assertEqual(remote.folders_of("mealie", "power-pc", self.paths), ["mealie"])

    def test_the_database_helpers_of_such_an_app_run_in_its_machines_docker(self) -> None:
        from ctl.backup import database_dumps
        from ctl.catalog.registry import load

        service = load().get("mealie")
        self.assertEqual(database_dumps._context(service, self.paths), "mu3lab-power-pc")
        self.assertEqual(
            database_dumps._helper(Path("/f"), "x", context="mu3lab-power-pc")[:3],
            ["docker", "--context", "mu3lab-power-pc"],
        )
        self.assertNotIn("--context", database_dumps._helper(Path("/f"), "x"))
        self.assertFalse(database_dumps._present(service, "mealie", self.paths, "mu3lab-power-pc"))
        records.put("backup", "client:power-pc", {"sources": {"mealie": ["mealie"]}}, self.paths)
        self.assertTrue(database_dumps._present(service, "mealie", self.paths, "mu3lab-power-pc"))


class WakeForBackupsTests(RemoteCase):
    def setUp(self) -> None:
        super().setUp()
        self.set_state("asleep")
        self.jobs = JobStore.runtime(self.paths)
        patcher = patch("ctl.machines.upkeep.JobStore.runtime", lambda paths=None: self.jobs)
        patcher.start()
        self.addCleanup(patcher.stop)

    def wake(self, minutes_before: float) -> list[str]:
        return upkeep.wake_for_backups(self.paths, now=SUNDAY_HALF_PAST_THREE - timedelta(minutes=minutes_before))

    def test_the_next_run_follows_the_schedule(self) -> None:
        saturday = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
        self.assertEqual(backup_service.next_run(backup_service.DEFAULTS, saturday), SUNDAY_HALF_PAST_THREE)
        self.assertEqual(
            backup_service.next_run({"frequency": "daily", "weekday": 0, "time": "03:30"}, saturday),
            datetime(2026, 12, 6, 3, 30, tzinfo=UTC),
        )
        self.assertIsNone(backup_service.next_run({**backup_service.DEFAULTS, "frequency": "off"}, saturday))

    def test_a_sleeping_machine_is_woken_two_minutes_before_the_run(self) -> None:
        self.assertEqual(self.wake(2), ["power-pc"])
        (job,) = self.jobs.active_jobs()
        self.assertEqual((job["action"], json.loads(job["params_json"])), ("wake", {"machine": "power-pc"}))

    def test_not_earlier_and_not_after_the_run_has_started(self) -> None:
        self.assertEqual(self.wake(3), [])
        self.assertEqual(self.wake(-1), [])
        self.assertEqual(self.jobs.active_jobs(), [])

    def test_a_pass_that_comes_again_inside_the_window_does_not_queue_a_second_wake(self) -> None:
        self.wake(2)
        self.assertEqual(self.wake(1.5), [])
        self.assertEqual(len(self.jobs.active_jobs()), 1)

    def test_only_machines_that_are_asleep_allow_it_and_have_apps_are_woken(self) -> None:
        self.set_state("on")
        self.assertEqual(self.wake(2), [])
        self.set_state("asleep")
        self.state.set_machine("power-pc", wake_for_backups=0)
        self.assertEqual(self.wake(2), [])
        self.state.set_machine("power-pc", wake_for_backups=1)
        self.state.unplace_app("mealie")
        self.assertEqual(self.wake(2), [])


class BusyWhileBackingUpTests(RemoteCase):
    def agent(self, machine: registry.Machine) -> object:
        class Agent:
            def idle(self) -> dict:
                return {"busy_reasons": [], "since_activity_seconds": 99999}

        return Agent()

    def reasons(self) -> tuple[str, ...]:
        return power.idle_report(self.machine(), self.paths, client=self.agent).busy_reasons  # type: ignore[arg-type]

    def test_a_machine_that_is_idle_has_no_reason_to_stay_awake(self) -> None:
        self.assertEqual(self.reasons(), ())

    def test_a_client_that_is_uploading_keeps_the_machine_awake(self) -> None:
        records.put(
            "backup",
            "client:power-pc",
            {"uploading": True, "checked_at": datetime.now(UTC).isoformat(timespec="seconds")},
            self.paths,
        )
        self.assertEqual(self.reasons(), ("a backup is running",))
        decided, why = power.should_sleep(
            self.machine(),
            power.idle_report(self.machine(), self.paths, client=self.agent),
            datetime.now(UTC),  # type: ignore[arg-type]
        )
        self.assertFalse(decided)
        self.assertIn("a backup is running", why)

    def test_an_old_answer_is_not_believed(self) -> None:
        old = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
        records.put("backup", "client:power-pc", {"uploading": True, "checked_at": old}, self.paths)
        self.assertEqual(self.reasons(), ())

    def test_an_app_held_for_its_backup_keeps_the_machine_awake(self) -> None:
        records.put(
            backup_service.HOLDS, "mealie", {"since": "2026-12-06T03:30:00+00:00", "machine": "power-pc"}, self.paths
        )
        self.assertEqual(self.reasons(), ("a backup is running",))


class RestoreOntoTheAppsMachineTests(RemoteCase):
    def test_the_data_of_an_app_on_another_machine_is_unpacked_there_from_the_snapshots_content_id(self) -> None:
        data = restore.Data(self.machine(), self.paths)
        chosen = {"id": "a" * 32, "root": "k" + "1" * 32}
        with (
            patch("ctl.lifecycle.restore.remote.restore_folder") as unpack,
            patch.object(restore.Data, "is_dir", return_value=True),
            patch("ctl.lifecycle.restore.backups.restore_folder") as here,
        ):
            data.restore_folder(chosen, "mealie", ".mealie.restoring", print)
        unpack.assert_called_once_with(
            self.machine(), "k" + "1" * 32, "mealie", self.paths.data / ".mealie.restoring", print, self.paths
        )
        here.assert_not_called()

    def test_an_app_on_home_is_unpacked_from_its_snapshot_as_before(self) -> None:
        data = restore.Data(registry.home(self.paths), self.paths)
        with patch("ctl.lifecycle.restore.backups.restore_folder") as here:
            data.restore_folder({"id": "a" * 32}, "mealie", ".mealie.restoring", print)
        here.assert_called_once_with("a" * 32, "mealie", self.paths.data / ".mealie.restoring", print, self.paths)

    def test_the_one_off_kopia_runs_in_that_machines_docker_and_keeps_its_password_off_the_command_line(self) -> None:
        remote.ensure_certificate(self.paths)
        secret = remote.password("power-pc", self.paths)
        seen: dict = {}

        def docker(argv, _log, timeout=300, **options):
            seen["argv"], seen["context"] = argv, options.get("context")
            seen["env"] = Path(argv[argv.index("--env-file") + 1]).read_text()
            return 0, ""

        with patch("ctl.backup.remote.actions.docker_cmd", docker):
            remote.restore_folder(
                self.machine(), "k" + "2" * 32, "mealie", self.paths.data / ".mealie.restoring", print, self.paths
            )
        self.assertEqual(seen["context"], "mu3lab-power-pc")
        self.assertEqual(seen["env"], f"KOPIA_PASSWORD={secret}\n")
        self.assertNotIn(secret, " ".join(seen["argv"]))
        self.assertEqual(seen["argv"][-2:], ["k" + "2" * 32, "mealie"])
        self.assertIn("HOST=machine-power-pc", seen["argv"])
        self.assertIn(f"URL=https://100.64.0.1:{remote.SERVER_PORT}", seen["argv"])

    def test_the_pre_update_backup_is_made_in_that_machines_docker_under_its_own_identity(self) -> None:
        remote.ensure_certificate(self.paths)
        remote.password("power-pc", self.paths)
        seen: dict = {}

        def docker(argv, _log, timeout=300, **options):
            seen["argv"], seen["context"] = argv, options.get("context")
            return 0, '{"id": "' + "b" * 32 + '", "rootEntry": {"summ": {"files": 7, "numFailed": 0}}}'

        with patch("ctl.backup.remote.actions.docker_cmd", docker):
            saved = remote.snapshot(
                self.machine(), "mealie", ["mealie"], "pre-update", print, version="1.2", paths=self.paths
            )
        self.assertEqual(saved, {"snapshot_id": "b" * 32, "files": 7})
        self.assertEqual(seen["context"], "mu3lab-power-pc")
        argv = seen["argv"]
        self.assertIn("HOST=machine-power-pc", argv)
        self.assertIn(f"{self.paths.data / 'mealie'}:/data/mealie/mealie:ro", argv)
        self.assertIn("--tags=app:mealie", argv)
        self.assertIn("--tags=version:1.2", argv)
        self.assertIn("/data/mealie", argv)

    def test_a_pre_update_backup_that_skipped_files_is_not_a_backup(self) -> None:
        remote.ensure_certificate(self.paths)
        remote.password("power-pc", self.paths)
        failed = '{"id": "' + "b" * 32 + '", "rootEntry": {"summ": {"numFailed": 2}}}'
        with (
            patch("ctl.backup.remote.actions.docker_cmd", return_value=(0, failed)),
            self.assertRaisesRegex(backups.BackupError, "unreadable"),
        ):
            remote.snapshot(self.machine(), "mealie", ["mealie"], "pre-update", print, paths=self.paths)

    def test_only_a_content_id_of_the_right_shape_is_restored(self) -> None:
        with self.assertRaises(backups.BackupError):
            remote.restore_folder(self.machine(), "../x", "mealie", self.paths.data / ".m", print, self.paths)

    def test_a_restore_waits_for_a_machine_that_is_not_on(self) -> None:
        from ctl.catalog.registry import load

        self.set_state("asleep")
        with self.assertRaisesRegex(restore.RestoreFailed, "Power PC isn't on"):
            restore.restore(
                load().get("mealie"), ROOT, "a" * 32, print, print, job_id="j", running=True, paths=self.paths
            )


class LateBackupAlertTests(RemoteCase):
    def alerts(self) -> list:
        return checks.machine_backups(self.paths)

    def test_a_backup_older_than_the_schedule_allows_is_reported_naming_the_machine(self) -> None:
        old = (datetime.now(UTC) - timedelta(days=9)).isoformat(timespec="seconds")
        backups.record_backup("mealie", old, self.paths)
        (alert,) = self.alerts()
        self.assertEqual(alert.key, "machine:backup-late:power-pc")
        self.assertIn("Power PC", alert.title)
        self.assertIn("Mealie", alert.body)
        self.assertEqual(alert.link, "/settings/machine/power-pc")

    def test_a_recent_backup_and_an_app_never_backed_up_yet_are_not_late(self) -> None:
        self.assertEqual(self.alerts(), [])
        backups.record_backup("mealie", datetime.now(UTC).isoformat(timespec="seconds"), self.paths)
        self.assertEqual(self.alerts(), [])

    def test_an_app_on_home_is_not_this_alerts_business(self) -> None:
        self.state.unplace_app("mealie")
        backups.record_backup("mealie", "2020-01-01T00:00:00+00:00", self.paths)
        self.assertEqual(self.alerts(), [])

    def test_the_alert_is_raised_and_cleared_by_the_servers_checks(self) -> None:
        from ctl.alerts import store

        quiet = [
            patch(f"ctl.alerts.checks.{name}", return_value=[]) for name in ("backups", "space", "updates", "network")
        ]
        for item in quiet:
            item.start()
            self.addCleanup(item.stop)
        backups.record_backup("mealie", "2020-01-01T00:00:00+00:00", self.paths)
        checks.server(self.paths)
        self.assertIn("machine:backup-late:power-pc", store.open_keys("machine:backup-late:", self.paths))
        backups.record_backup("mealie", datetime.now(UTC).isoformat(timespec="seconds"), self.paths)
        checks.server(self.paths)
        self.assertEqual(store.open_keys("machine:backup-late:", self.paths), set())


class RebuildTests(RemoteCase):
    def test_a_rebuilt_home_marks_the_old_machines_offline_and_names_their_apps(self) -> None:
        database = self.paths.state / "mu3lab.db"
        self.assertEqual(rebuild.lost_apps(database), {"mealie": "power-pc"})
        rebuild.prepare_database(database)
        self.assertEqual(registry.get("power-pc", self.paths).state, "offline")
        self.assertEqual(registry.home(self.paths).state, "on")

    def test_only_homes_own_backups_count_for_mu3lab_itself_and_the_media(self) -> None:
        def item(app: str, host: str, when: str) -> dict:
            return {"id": app + host, "source": {"host": host, "path": f"/data/{app}"}, "startTime": when, "tags": {}}

        newest = rebuild.latest_backups(
            [
                item("mu3lab", "machine-power-pc", "2026-12-06T00:00:00Z"),
                item("mu3lab", "mu3lab", "2026-12-01T00:00:00Z"),
                item("mealie", "machine-power-pc", "2026-12-06T00:00:00Z"),
                item("mealie", "mu3lab", "2026-12-01T00:00:00Z"),
            ]
        )
        self.assertEqual(newest["mu3lab"]["id"], "mu3labmu3lab")
        self.assertEqual(newest["mealie"]["id"], "mealiemachine-power-pc")  # one history, the newest wins


if __name__ == "__main__":
    unittest.main()
