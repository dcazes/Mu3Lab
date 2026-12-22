"""Settings > Storage and Settings > Ports for the machine selected (docs/multi-machine-plan.md, 11.3)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ctl.drives import libraries
from ctl.drives.libraries import Library
from ctl.host.runtime import RuntimePaths
from ctl.machines import placement, registry
from ctl.status import ports
from tests.test_machine_api import GET, HOME, OPERATOR, WRITE, MachineRoutesCase

DRIVES = [
    placement.Drive("main", "Main drive", "", 40 * 10**9, "", "/", 100 * 10**9, "ext4"),
    placement.Drive("/mnt/big", "big", "/mnt/big", 900 * 10**9, "", "/mnt/big", 1000 * 10**9, "ext4"),
    placement.Drive(
        "/mnt/win", "win", "/mnt/win", 5, "/mnt/win on Box isn't formatted for Linux.", "/mnt/win", 9, "ntfs"
    ),
]


class StorageRoutesTests(MachineRoutesCase):
    def setUp(self) -> None:
        super().setUp()
        self.state.set_machine("box", lan_ip="192.168.1.20")
        self.state.set_machine_state("box", "on", now=registry.now())
        for item in (
            patch("ctl.machines.drive_list.of_machine", lambda machine, paths, live: DRIVES),
            patch("ctl.drives.libraries.locations", lambda paths=None: self.places),
            patch("ctl.drives.libraries.catalog", lambda paths=None: [self.movies, self.photos]),
            patch("ctl.drives.libraries.sizes", lambda *a, **k: {}),
            patch("ctl.api.routes.storage.storage_sizes_fresh", lambda paths: True),
            patch("ctl.api.routes.storage.runtime.job_store", lambda: None),
            patch("ctl.drives.libraries.machine_registry.home", lambda paths=None: HOME(self.paths)),
            patch("ctl.drives.libraries.machine_registry.get", lambda i, paths=None: GET(i, self.paths)),
            patch("ctl.catalog.registry.load", lambda: SimpleNamespace(services=[])),
        ):
            item.start()
            self.addCleanup(item.stop)
        self.movies = Library("media-movies", "Movies", Path("/srv/mu3lab/media/movies"), ("jellyfin",))
        self.photos = Library("immich-photos", "Photos", Path("/srv/mu3lab/data/immich/library"), ("immich",))
        self.places = {"media-movies": {"machine": "box", "path": "/mnt/big/mu3lab-libraries/media-movies"}}

    def test_another_machines_storage_is_its_drives_and_nothing_of_the_households(self) -> None:
        response = self.client.get("/api/v1/system/storage?machine=box", headers=OPERATOR)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual([drive["id"] for drive in body["drives"]], ["main", "/mnt/big", "/mnt/win"])
        self.assertEqual([drive["state"] for drive in body["drives"]], ["ok", "ok", "problem"])
        self.assertEqual((body["folders"], body["people"], body["files_app"]), ([], [], False))

    def test_an_unknown_machine_is_a_404(self) -> None:
        for path in ("system/storage", "system/storage/libraries", "ports"):
            response = self.client.get(f"/api/v1/{path}?machine=nope", headers=OPERATOR)
            self.assertEqual(response.status_code, 404, path)

    def test_the_libraries_listed_are_the_ones_on_that_machine_with_its_usable_drives(self) -> None:
        body = self.client.get("/api/v1/system/storage/libraries?machine=box", headers=OPERATOR).json()
        self.assertEqual([item["id"] for item in body["libraries"]], ["media-movies"])
        self.assertEqual([drive["id"] for drive in body["drives"]], ["main", "/mnt/big"])
        self.assertEqual(body["drives"][1]["size_bytes"], 1000 * 10**9)
        home = self.client.get("/api/v1/system/storage/libraries", headers=OPERATOR)
        self.assertEqual([item["id"] for item in home.json()["libraries"]], ["immich-photos"])

    def test_a_library_on_a_sleeping_machine_is_not_queued_for_a_move(self) -> None:
        self.state.set_machine_state("box", "asleep", now=registry.now())
        response = self.client.post(
            "/api/v1/system/storage/libraries/media-movies/move", headers=WRITE, json={"drive": "main"}
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["message"], "Box isn't available (asleep). Wake it first.")


class PortsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        from ctl.store.control_state import ControlState

        state = ControlState(self.paths.state / "mu3lab.db")
        state.ensure_home_machine("Home", "home")
        state.add_machine("box", "Box", "2026-12-03T00:00:00Z", node_id="n1", facts_json="{}")
        state.set_machine("box", lan_ip="192.168.1.20", tailnet_ip="100.64.0.9")
        state.place_app("jellyfin", "box", None)
        service = SimpleNamespace(
            home_port=8096,
            local_port=18096,
            extra_ports=[SimpleNamespace(listen="tailnet", port=7882, protocol="udp", purpose="Media")],
        )
        route = SimpleNamespace(https_port=8448)
        manifest = SimpleNamespace(name="Jellyfin", route=route, extra_routes=[], service=service)
        other = SimpleNamespace(
            name="Notes",
            route=None,
            extra_routes=[],
            service=SimpleNamespace(home_port=None, local_port=3000, extra_ports=[]),
        )
        catalog = SimpleNamespace(
            apps=[SimpleNamespace(id="jellyfin", manifest=manifest), SimpleNamespace(id="notes", manifest=other)]
        )
        for item in (
            patch("ctl.status.ports.cached", lambda: catalog),
            patch("ctl.status.ports._installed", lambda state, app_id: True),
            patch("ctl.status.ports.ControlState.runtime", lambda paths=None: state),
            patch("ctl.status.ports.registry.get", lambda i: GET(i, self.paths)),
            patch("ctl.status.ports.registry.home", lambda: HOME(self.paths)),
            patch("ctl.status.ports.tailnet_dns_name", lambda: "home.ts.net"),
            patch("ctl.status.ports.tailnet_ip", lambda: "100.64.0.1"),
            patch("ctl.status.ports.home_address", lambda: SimpleNamespace(ip="192.168.1.5")),
        ):
            item.start()
            self.addCleanup(item.stop)

    def test_home_lists_only_its_own_apps_on_its_own_addresses(self) -> None:
        report = ports.report(Path("/nonexistent"))
        self.assertEqual([app["id"] for app in report["apps"]], ["notes"])
        self.assertEqual(report["home_ip"], "192.168.1.5")

    def test_another_machine_lists_its_apps_with_home_front_door_and_its_own_addresses(self) -> None:
        report = ports.report(Path("/nonexistent"), "box")
        self.assertEqual(report["home_ip"], "192.168.1.20")
        (app,) = report["apps"]
        addresses = {(entry["kind"], entry["port"]): entry["address"] for entry in app["entries"]}
        self.assertEqual(addresses[("tailnet", 8448)], "https://home.ts.net:8448")  # through home's front door
        self.assertEqual(addresses[("home", 8096)], "http://192.168.1.20:8096")
        self.assertEqual(addresses[("tailnet", 7882)], "100.64.0.9:7882")  # the machine's own tailnet address
        self.assertEqual(addresses[("loopback", 18096)], "http://127.0.0.1:18096")

    def test_an_unknown_machine_is_refused(self) -> None:
        with self.assertRaises(LookupError):
            ports.report(Path("/nonexistent"), "nope")


class MoveBetweenDrivesTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir(parents=True)
        self.movies = Library("media-movies", "Movies", self.paths.media / "movies", ("jellyfin",))
        (self.paths.state / libraries.LOCATIONS).write_text(json.dumps({self.movies.id: {"machine": "power"}}))
        self.power = MagicMock(id="power", is_home=False, state="on")
        self.power.name = "Power PC"

    def move(self, **patches):
        with (
            patch("ctl.drives.libraries.catalog", return_value=[self.movies]),
            patch("ctl.drives.libraries._machine", return_value=self.power),
            patch("ctl.drives.libraries._home_id", return_value="home"),
            patch("ctl.drives.libraries.drive_list.of_machine", return_value=DRIVES),
            patch("ctl.drives.libraries.transfer") as transfer,
            patch("ctl.drives.libraries.size", return_value=10**6),
            patch("ctl.drives.libraries.mark", return_value="m1"),
            patch("ctl.drives.libraries.users", return_value=[]),
            patch("ctl.drives.libraries.write_all") as write_all,
            patch("ctl.catalog.registry.load", return_value=SimpleNamespace(catalog={})),
        ):
            transfer.compare.return_value = []
            transfer.context_of.return_value = "mu3lab-power"
            result = libraries.move(self.movies.id, "/mnt/big", Path("."), lambda _line: None, self.paths)
            return result, transfer, write_all

    def test_a_library_moves_between_drives_of_the_machine_it_is_on(self) -> None:
        result, transfer, write_all = self.move()
        self.assertEqual(result["path"], "/mnt/big/mu3lab-libraries/media-movies")
        record = libraries.locations(self.paths)[self.movies.id]
        self.assertEqual((record["machine"], record["drive"], record["marker"]), ("power", "/mnt/big", "m1"))
        self.assertEqual(record["old"][0]["path"], str(self.movies.default))
        self.assertEqual(transfer.Endpoint.call_args_list[0].args[0], self.power)  # copied on that machine, not home
        write_all.assert_called()

    def test_a_drive_the_machine_does_not_have_or_cannot_use_is_refused(self) -> None:
        for drive, message in (
            ("/mnt/none", "That drive is not connected."),
            ("/mnt/win", "isn't formatted for Linux"),
        ):
            with (
                patch("ctl.drives.libraries.catalog", return_value=[self.movies]),
                patch("ctl.drives.libraries._machine", return_value=self.power),
                patch("ctl.drives.libraries._home_id", return_value="home"),
                patch("ctl.drives.libraries.drive_list.of_machine", return_value=DRIVES),
                self.assertRaises(libraries.LibraryError) as caught,
            ):
                libraries.move(self.movies.id, drive, Path("."), lambda _line: None, self.paths)
            self.assertIn(message, str(caught.exception))

    def test_a_machine_that_is_not_on_is_not_asked(self) -> None:
        self.power.state = "asleep"
        with (
            patch("ctl.drives.libraries.catalog", return_value=[self.movies]),
            patch("ctl.drives.libraries._machine", return_value=self.power),
            patch("ctl.drives.libraries._home_id", return_value="home"),
            self.assertRaises(libraries.LibraryError) as caught,
        ):
            libraries.move(self.movies.id, "main", Path("."), lambda _line: None, self.paths)
        self.assertIn("Power PC isn't available (asleep). Wake it first.", str(caught.exception))


if __name__ == "__main__":
    unittest.main()


class NextcloudOnAnotherMachineTests(unittest.TestCase):
    """Settings > Storage is home's drives: Nextcloud on another machine doesn't get them or its folders."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.machine = SimpleNamespace(is_home=True, name="Box")
        for item in (
            patch("ctl.drives.storage._nextcloud", lambda: SimpleNamespace(id="nextcloud")),
            patch("ctl.machines.registry.machine_of", lambda app_id, paths=None: self.machine),
            patch("ctl.drives.storage._drives_in_use", lambda settings: ["main"]),
        ):
            item.start()
            self.addCleanup(item.stop)

    def test_it_gets_only_its_own_media_root_while_home_s_drives_stay_home_s(self) -> None:
        from ctl.drives import storage

        at_home = storage.nextcloud_volumes(self.paths)
        self.machine = SimpleNamespace(is_home=False, name="Box")
        elsewhere = storage.nextcloud_volumes(self.paths)
        self.assertEqual(elsewhere, [f"{self.paths.media}:{storage.MEDIA_RO}:ro"])
        self.assertEqual(at_home[0], elsewhere[0])
        self.assertTrue(any(storage.DRIVES_RW in volume for volume in at_home))

    def test_backup_files_are_opened_once_per_backup_and_again_until_it_worked(self) -> None:
        from ctl.backup import backups
        from ctl.drives import storage

        shared = [{"kind": "backups", "access": {"everyone": "view", "people": {}}}]
        with (
            patch("ctl.drives.storage.drives", lambda paths: []),
            patch("ctl.drives.storage._people_for", lambda paths: []),
            patch("ctl.drives.storage.folders", lambda people, paths: shared),
            patch("ctl.catalog.registry.load", side_effect=RuntimeError),
            patch("ctl.drives.storage._backups_readable", side_effect=[False, True, True, True]) as opened,
        ):
            counts = []
            for finished in ("2026-12-01T03:30:00Z", "", "", "2026-12-08T03:30:00Z", ""):
                if finished:
                    backups.record_backup("mealie", finished, self.paths)
                storage.reconcile(Path("."), lambda _line: None, self.paths)
                counts.append(opened.call_count)
            storage.reconcile(Path("."), lambda _line: None, self.paths, changed=True)
        self.assertEqual(counts, [1, 2, 2, 3, 3])
        self.assertEqual(opened.call_count, 4)

    def test_the_shared_folders_are_not_pushed_into_it(self) -> None:
        from ctl.drives import storage

        project = self.paths.projects / "nextcloud"
        project.mkdir(parents=True)
        (project / "docker-compose.yml").write_text("services: {}\n")
        self.machine = SimpleNamespace(is_home=False, name="Box")
        with (
            patch("ctl.drives.storage.drives", lambda paths: []),
            patch("ctl.drives.storage._people_for", lambda paths: []),
            patch(
                "ctl.drives.storage.folders",
                lambda people, paths: [{"kind": "backups", "access": {"everyone": "none", "people": {}}}],
            ),
            patch("ctl.catalog.registry.load", lambda: SimpleNamespace(get=lambda app_id: SimpleNamespace(id=app_id))),
            patch("ctl.engine.runtime.render_service") as render,
        ):
            said = storage.reconcile(Path("."), lambda _line: None, self.paths)
        self.assertIn("runs on Box", said)
        render.assert_not_called()
