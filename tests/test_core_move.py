"""Moving Mu3Lab's core: the databases are saved, never copied as files; only the core stops (plan 14.6)."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from ctl import power
from ctl.host.runtime import RuntimePaths
from ctl.machines import core_move

HEADER = b"SQLite format 3\x00"


def service(app_id: str, *, home_only: bool = True):
    return SimpleNamespace(
        id=app_id,
        name=app_id.capitalize(),
        stage="foundation",
        manifest=SimpleNamespace(home_only=home_only),
        compose_path=lambda root: root / "apps" / app_id,
    )


class StateCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.paths.projects.mkdir()


class DatabaseCopyTests(StateCase):
    def live_database(self, name: str = "mu3lab.db") -> sqlite3.Connection:
        """A database in WAL mode whose newest rows are still only in the write-ahead log."""
        connection = sqlite3.connect(self.paths.state / name)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA wal_autocheckpoint=0")
        connection.execute("CREATE TABLE t (n INTEGER)")
        connection.executemany("INSERT INTO t VALUES (?)", [(n,) for n in range(50)])
        connection.commit()
        self.addCleanup(connection.close)
        return connection

    def test_copy_state_uses_the_backup_api_so_the_log_is_included(self) -> None:
        self.live_database()
        self.assertTrue((self.paths.state / "mu3lab.db-wal").stat().st_size > 0)
        scratch = self.paths.root / core_move.SCRATCH
        self.assertEqual(core_move.copy_state(self.paths.state, scratch), ["mu3lab.db"])
        saved = sqlite3.connect(scratch / "mu3lab.db")
        self.assertEqual(saved.execute("SELECT COUNT(*) FROM t").fetchone()[0], 50)
        saved.close()
        # Copying the file would have lost them: that is why it is never done.
        raw = self.paths.root / "raw.db"
        raw.write_bytes((self.paths.state / "mu3lab.db").read_bytes())
        with self.assertRaises(sqlite3.DatabaseError):
            sqlite3.connect(raw).execute("SELECT COUNT(*) FROM t").fetchone()
        self.assertEqual((scratch / "mu3lab.db").stat().st_mode & 0o777, 0o600)
        self.assertEqual(sorted(path.name for path in scratch.iterdir()), ["mu3lab.db"])

    def test_databases_are_found_by_their_header_and_a_damaged_copy_is_left_out(self) -> None:
        state = self.paths.state
        (state / "mu3lab.db").write_bytes(HEADER + b"x" * 100)
        (state / "jobs.sqlite3").write_bytes(HEADER)
        (state / "mu3lab.db.damaged-2026-11-26").write_bytes(HEADER)
        (state / "agent.json").write_text("{}")
        self.assertEqual(core_move.databases(state), ["jobs.sqlite3", "mu3lab.db"])


class ItemTests(StateCase):
    def items(self, **options):
        services = [service("authentik"), service("kopia-ui"), service("immich", home_only=False)]
        (self.paths.state / "mu3lab.db").write_bytes(HEADER)
        (self.paths.projects / "authentik").mkdir(exist_ok=True)
        with (
            patch("ctl.machines.core_move.data_directories", lambda svc, root, paths=None: [self.paths.data / svc.id]),
        ):
            return core_move.core_items(
                self.paths,
                services,
                {"authentik", "kopia-ui", "immich"},
                volumes=lambda svc, project, paths, log: [f"mu3lab-{svc.id}_data"],
                **options,
            )

    def test_the_core_apps_move_and_the_others_stay(self) -> None:
        items = self.items()
        self.assertEqual([item.kind for item in items[:2]], ["state", "databases"])
        by_app = {(item.app_id, item.kind) for item in items}
        self.assertIn(("authentik", "folder"), by_app)
        self.assertIn(("authentik", "volume"), by_app)
        self.assertIn(("authentik", "project"), by_app)
        self.assertNotIn(("kopia-ui", "project"), by_app)  # never rendered here, so there is no folder
        self.assertFalse([item for item in items if item.app_id == "immich"])

    def test_the_state_goes_to_state_incoming_and_never_copies_a_database_or_the_agents_files(self) -> None:
        state, databases = self.items()[:2]
        self.assertEqual(state.destination, self.paths.root / "state.incoming")
        self.assertEqual(databases.destination, state.destination)
        for name in ("mu3lab.db", "worker.sock", "agent.json", "agent.token", "become-home.json"):
            self.assertIn(f"/{name}", state.exclude)

    def test_the_backups_cache_and_logs_stay_and_their_settings_go(self) -> None:
        """6 GB of them were copied and compared on every move, while Mu3Lab was paused (2026-12-24)."""
        exclude = self.items()[0].exclude
        for made_again in ("/kopia/cache", "/kopia/logs", "/kopia-server/*"):
            self.assertIn(made_again, exclude)
        self.assertFalse({"/kopia", "/kopia/repository.config"} & set(exclude))

    def test_the_repository_is_an_item_only_when_it_is_given(self) -> None:
        self.assertNotIn("repository", [item.kind for item in self.items()])
        here, there = self.paths.backups, Path("/mnt/b/mu3lab-backups")
        last = self.items(repository=(here, there))[-1]
        self.assertEqual((last.kind, last.source, last.destination), ("repository", here, there))


class CopyTests(StateCase):
    def setUp(self) -> None:
        super().setUp()
        sqlite3.connect(self.paths.state / "mu3lab.db").execute("CREATE TABLE t (n)").connection.close()
        (self.paths.state / "keys.txt").write_text("k")
        self.target = SimpleNamespace(id="small", is_home=False, context="mu3lab-small")
        self.copies: list[tuple] = []
        for item in (
            patch("ctl.drives.transfer.copy", self.copy),
            patch("ctl.drives.transfer.compare", self.compare),
        ):
            item.start()
            self.addCleanup(item.stop)

    def copy(self, source, target, log, *, final, exclude=()):
        self.copies.append((source.place, target.place, final, tuple(exclude)))

    def compare(self, source, target, log, *, exclude=()):
        self.copies.append(("compare", source.place, tuple(exclude)))
        return [">fc......... mu3lab.db"] if "bad" in str(source.place) else []

    def items(self):
        with patch("ctl.machines.core_move.data_directories", lambda *a, **k: []):
            return core_move.core_items(self.paths, [], set(), volumes=lambda *a: [])

    def test_state_files_and_databases_are_sent_separately_into_the_same_folder(self) -> None:
        core_move.copy_core(self.items(), self.target, lambda _line: None, final=False)
        (state, files), (scratch, db) = [(c[0], c) for c in self.copies]
        self.assertEqual(state, self.paths.state)
        self.assertIn("/mu3lab.db", files[3])
        self.assertEqual(scratch, self.paths.root / core_move.SCRATCH)
        self.assertEqual(sorted(path.name for path in scratch.iterdir()), ["mu3lab.db"])
        # The second copy must not delete what the first sent, so it protects every other name.
        self.assertIn("/keys.txt", db[3])
        self.assertNotIn("/mu3lab.db", db[3])

    def test_compare_reads_the_saved_databases_and_names_what_differs(self) -> None:
        items = self.items()
        core_move.copy_core(items, self.target, lambda _line: None, final=True)
        self.copies.clear()
        self.assertEqual(core_move.compare_core(items, self.target, lambda _line: None), [])
        self.assertEqual(self.copies[1][1], self.paths.root / core_move.SCRATCH)
        core_move.clean_scratch(self.paths)
        found = core_move.compare_core(items, self.target, lambda _line: None)
        self.assertEqual(found, ["Mu3Lab's databases were not copied."])


class StopAndStartTests(StateCase):
    CONTAINERS: ClassVar[list[dict]] = [
        {"name": "photos", "project": "mu3lab-immich", "rank": power.APPS, "level": 0},
        {"name": "kopia", "project": "mu3lab-kopia-ui", "rank": power.APPS, "level": 0},
        {"name": "vault", "project": "mu3lab-vaultwarden", "rank": power.FOUNDATION, "level": 0},
        {"name": "auth", "project": "mu3lab-authentik", "rank": power.IDENTITY, "level": 0},
        {"name": "ing", "project": "mu3lab-ingress", "rank": power.PROXY, "level": 0},
    ]

    def run_with_fakes(self, call):
        events: list[str] = []
        services = [service(name) for name in ("ingress", "authentik", "vaultwarden", "kopia-ui")]
        services.append(service("immich", home_only=False))
        with (
            patch("ctl.power.running_containers", lambda: list(self.CONTAINERS)),
            patch("ctl.power._systemctl", lambda *argv, log: events.append("systemctl " + " ".join(argv)) or True),
            patch(
                "ctl.power.actions.docker_cmd",
                lambda argv, log, **kw: (
                    events.append("docker " + (f"stop {argv[-1]}" if argv[1] == "stop" else " ".join(argv[1:])))
                    or (0, "")
                ),
            ),
            patch("ctl.power.wait_core_healthy", lambda *a: events.append("wait healthy")),
            patch("ctl.power._wait_until", lambda *a: True),
        ):
            call(services, events)
        return events

    def test_only_the_core_stops_the_dashboard_goes_before_sign_in_and_caddy_is_last(self) -> None:
        def call(services, events):
            core_move.stop_core(lambda _line: None, self.paths, services=services)

        events = self.run_with_fakes(call)
        self.assertEqual(
            events,
            [
                "systemctl stop mu3lab-worker.service",
                "docker stop kopia",
                "docker stop vault",
                "systemctl disable --now mu3lab-ctl.service mu3lab-worker.service",
                "docker stop auth",
                "docker stop ing",
            ],
        )
        self.assertNotIn("docker stop photos", events)  # an app that stays keeps running
        self.assertTrue((self.paths.state / core_move.STOPPED).is_file())

    def test_start_starts_exactly_what_stopped_in_the_opposite_order(self) -> None:
        def call(services, events):
            core_move.stop_core(lambda _line: None, self.paths, services=services)
            events.clear()
            core_move.start_core(lambda _line: None, self.paths, services=services)

        events = self.run_with_fakes(call)
        self.assertEqual(
            events,
            [
                "docker start auth vault",  # sign-in and the vault together, then wait for them
                "wait healthy",
                "docker start kopia",
                "systemctl enable mu3lab-ctl.service mu3lab-worker.service",
                "systemctl start mu3lab-ctl.service mu3lab-worker.service",
                "docker start ing",
            ],
        )
        self.assertFalse((self.paths.state / core_move.STOPPED).exists())

    def test_a_core_apps_chat_connector_stops_and_starts_with_it(self) -> None:
        connector = {"name": "reader", "project": "mu3lab-mcp-kopia-reader", "rank": power.CONNECTORS, "level": 0}
        other = {"name": "photos-mcp", "project": "mu3lab-mcp-immich", "rank": power.CONNECTORS, "level": 0}

        def call(services, events):
            core_move.stop_core(lambda _line: None, self.paths, services=services)
            core_move.start_core(lambda _line: None, self.paths, services=services)

        with patch.object(StopAndStartTests, "CONTAINERS", [connector, other, *self.CONTAINERS]):
            events = self.run_with_fakes(call)
        self.assertLess(events.index("docker stop reader"), events.index("docker stop kopia"))
        self.assertGreater(events.index("docker start reader"), events.index("docker start kopia"))
        self.assertNotIn("photos-mcp", " ".join(events))

    def test_start_with_nothing_stopped_does_nothing(self) -> None:
        lines: list[str] = []
        core_move.start_core(lines.append, self.paths, services=[])
        self.assertEqual(lines, ["Nothing was stopped, so there is nothing to start."])
