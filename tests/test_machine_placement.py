"""Which machine an app may run on, and what moving it would take (docs/multi-machine-plan.md §5.3, §6).

The catalog checks run on small app folders written here, and the placement rules on plain data:
machine records, a catalog built in memory, sizes and jobs.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ctl.machines import STATES, placement
from ctl.machines.placement import (
    Drive,
    DriveChoice,
    Layout,
    LibraryMove,
    allowed,
    drive_choices,
    group_of,
    plan_move,
    suggest_drives,
    suggest_machine,
)
from ctl.machines.registry import Machine
from ctl.manifest import catalog
from ctl.manifest.catalog import App, Catalog, CatalogError
from ctl.manifest.models import AppManifest

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-02T10:00:00+00:00"
DIGEST = "sha256:" + "0" * 64
GIB = 1024**3


def manifest(app_id: str, name: str = "", port: int = 10000, **fields: Any) -> dict[str, Any]:
    """The smallest valid app.yaml, plus ``fields``."""
    return {
        "id": app_id,
        "name": name or app_id.capitalize(),
        "tier": "optional",
        "group": "apps",
        "category": "media",
        "tagline": "A test app",
        "summary": "A test app.",
        "version": "1.0",
        "upstream": "example/example",
        "service": {"local_port": port},
        "sign_in": {"method": "none"},
    } | fields


def machine(machine_id: str, name: str, *, role: str = "helper", state: str = "on", **values: Any) -> Machine:
    facts = values.pop("facts", {})
    columns: dict[str, Any] = {
        "icon": "server",
        "power": "always_on",
        "idle_minutes": 60,
        "wake_for_backups": True,
        "keep_awake_until": None,
        "node_id": "",
        "tailnet_ip": "",
        "dns_name": "",
        "ssh_user": "",
        "lan_ip": "",
        "lan_mac": "",
        "lan_iface": "",
        "lan_cidr": "",
        "agent_version": "",
        "state_since": NOW,
        "last_seen": None,
        "last_wake_seconds": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    return Machine(id=machine_id, name=name, role=role, state=state, facts_json=json.dumps(facts), **(columns | values))


class CatalogPlacementTests(unittest.TestCase):
    """The catalog reads placement from real app folders, the way ``catalog.load`` sees them."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.apps = Path(folder.name) / "apps"
        (self.apps.parent / "platform").mkdir()
        self.ports = iter(range(10001, 10100))

    def add(self, app_id: str, networks: dict[str, Any] | None = None, **fields: Any) -> None:
        """An app folder whose compose file joins ``networks`` (by key) and declares them."""
        port = next(self.ports)
        folder = self.apps / app_id
        folder.mkdir(parents=True)
        (folder / "app.yaml").write_text(yaml.safe_dump(manifest(app_id, port=port, **fields)))
        service: dict[str, Any] = {"image": f"example/{app_id}:1@{DIGEST}", "ports": [f"127.0.0.1:{port}:80"]}
        compose: dict[str, Any] = {"name": f"mu3lab-{app_id}", "services": {app_id: service}}
        if networks:
            service["networks"] = {"default": {}, **{name: {} for name in networks}}
            compose["networks"] = {"default": {}, **networks}
        (folder / "docker-compose.yml").write_text(yaml.safe_dump(compose))

    def media_pair(self, *, linked: bool) -> None:
        """Seerr joins Jellyfin's private network, as the real compose files do."""
        self.add("jellyfin")
        private = {"jellyfin": {"external": True, "name": "mu3lab-jellyfin_jellyfin"}}
        self.add("seerr", private, placement={"with_apps": ["jellyfin"]} if linked else {})

    def test_an_app_joining_another_apps_private_network_must_list_it(self):
        self.media_pair(linked=True)
        self.assertEqual(catalog.load(self.apps).group("jellyfin"), {"jellyfin", "seerr"})

    def test_an_app_joining_another_apps_private_network_without_listing_it_is_refused(self):
        self.media_pair(linked=False)
        with self.assertRaisesRegex(CatalogError, "list jellyfin in seerr's placement.with_apps"):
            catalog.load(self.apps)

    def test_a_private_network_of_no_app_is_refused(self):
        self.add("seerr", {"other": {"external": True, "name": "mu3lab-nothing_default"}})
        with self.assertRaisesRegex(CatalogError, "private network of 'nothing', which is not an app"):
            catalog.load(self.apps)

    def test_shared_networks_tie_no_apps_together(self):
        self.add("prowlarr", {"mu3lab_media": {"external": True}})
        self.add("sonarr", {"mu3lab_media": {"external": True}, "mu3lab_backend": {"external": True}})
        self.assertEqual(catalog.load(self.apps).group("sonarr"), {"sonarr"})

    def test_the_real_connectors_join_only_their_own_apps_networks(self):
        adapter = ROOT / "apps/jellyfin/connectors/jellyfin-adapter/docker-compose.yml"
        self.assertEqual(catalog._private_networks(adapter), {"jellyfin"})
        self.assertEqual(catalog._private_networks(ROOT / "apps/prowlarr/docker-compose.yml"), set())

    def test_with_apps_must_name_known_apps(self):
        self.add("sonarr", placement={"with_apps": ["missing"]})
        with self.assertRaisesRegex(CatalogError, r"placement.with_apps names unknown apps \['missing'\]"):
            catalog.load(self.apps)

    def test_groups_are_symmetric_and_transitive(self):
        self.add("qbittorrent")
        self.add("sonarr", placement={"with_apps": ["qbittorrent"]})
        self.add("prowlarr", placement={"with_apps": ["sonarr"]})
        self.add("notes")
        loaded = catalog.load(self.apps)
        everyone = {"qbittorrent", "sonarr", "prowlarr"}
        self.assertEqual({app_id: loaded.group(app_id) for app_id in everyone}, dict.fromkeys(everyone, everyone))
        self.assertEqual(loaded.group("notes"), {"notes"})

    def test_a_group_may_not_mix_home_apps_with_apps_that_move(self):
        self.add("kopia", placement={"machine": "home"})
        self.add("notes", placement={"with_apps": ["kopia"]})
        with self.assertRaisesRegex(CatalogError, r"\['kopia'\] stay on the home machine and \['notes'\] may move"):
            catalog.load(self.apps)

    def test_a_group_of_home_apps_is_accepted(self):
        self.add("kopia", placement={"machine": "home"})
        self.add("notes", placement={"machine": "home", "with_apps": ["kopia"]})
        self.assertEqual(catalog.load(self.apps).group("kopia"), {"kopia", "notes"})


class ManifestPlacementTests(unittest.TestCase):
    def test_placement_defaults_to_any_machine_alone(self):
        placed = AppManifest.model_validate(manifest("notes")).placement
        self.assertEqual((placed.machine, placed.with_apps, placed.move_note), ("any", (), ""))

    def test_foundation_apps_stay_home_without_saying_so(self):
        self.assertTrue(AppManifest.model_validate(manifest("ingress", tier="foundation")).home_only)
        self.assertTrue(AppManifest.model_validate(manifest("kopia", placement={"machine": "home"})).home_only)
        self.assertFalse(AppManifest.model_validate(manifest("notes")).home_only)

    def test_a_foundation_app_may_not_ask_to_move(self):
        with self.assertRaisesRegex(ValidationError, "a foundation app stays on the home machine"):
            AppManifest.model_validate(manifest("ingress", tier="foundation", placement={"machine": "any"}))

    def test_an_app_may_not_list_itself(self):
        with self.assertRaisesRegex(ValidationError, "not the app itself"):
            AppManifest.model_validate(manifest("sonarr", placement={"with_apps": ["sonarr"]}))

    def test_with_apps_holds_app_ids(self):
        with self.assertRaisesRegex(ValidationError, "with_apps holds app ids, not Sonarr"):
            AppManifest.model_validate(manifest("radarr", placement={"with_apps": ["Sonarr"]}))


class PlacementRulesTests(unittest.TestCase):
    """The rules on a media group like the real one, a home-only app and some GPU apps."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        home_port = {"local_port": 8096, "extra_ports": [{"port": 8096, "purpose": "TVs", "listen": "home"}]}
        apps = [
            manifest("qbittorrent", "qBittorrent", 8080, media=[{"name": "downloads", "purpose": "Downloads"}]),
            manifest(
                "sonarr",
                port=8989,
                depends_on=["qbittorrent"],
                media=[{"name": "shows", "purpose": "Shows"}],
                placement={"with_apps": ["qbittorrent", "prowlarr", "seerr", "cleanuparr"]},
            ),
            manifest(
                "radarr",
                port=7878,
                depends_on=["qbittorrent"],
                media=[{"name": "movies", "purpose": "Films"}],
                placement={"with_apps": ["qbittorrent", "prowlarr", "seerr", "cleanuparr"]},
            ),
            manifest("prowlarr", port=9696, placement={"with_apps": ["sonarr", "radarr"]}),
            manifest("seerr", port=5056, depends_on=["jellyfin"], placement={"with_apps": ["jellyfin"]}),
            manifest("cleanuparr", port=11011, depends_on=["qbittorrent"], placement={"with_apps": ["qbittorrent"]}),
            manifest(
                "jellyfin",
                service={**home_port, "uses_gpu": True},
                sign_in={"method": "local"},
                media=[{"name": "movies", "purpose": "Films"}, {"name": "shows", "purpose": "Shows"}],
                placement={"move_note": "Set the new address on each TV."},
            ),
            manifest("kopia", port=51515, placement={"machine": "home"}),
            manifest("ollama", port=11434, service={"local_port": 11434, "uses_gpu": True}),
            manifest("speaches", port=8092, service={"local_port": 8092, "uses_gpu": True}),
            manifest("notes", port=3000),
            manifest("nextcloud", port=8085, placement={"shows_media": True}),
        ]
        self.catalog = Catalog(
            apps=tuple(App(AppManifest.model_validate(item), self.app_folder(item)) for item in apps)
        )
        for app_id, kinds in {"jellyfin": ["nvidia"], "ollama": ["nvidia", "amd"], "speaches": ["nvidia"]}.items():
            for kind in kinds:
                (self.folder / app_id / f"docker-compose.{kind}.yml").write_text("services: {}\n")
        self.home = machine("box", "Little Box", role="home", lan_ip="192.168.1.20")
        self.power = machine(
            "power-pc", "Power PC", lan_ip="192.168.1.50", facts={"gpu_kind": "nvidia", "gpu_memory_bytes": 8 * GIB}
        )
        self.radeon = machine("radeon", "Radeon Box", facts={"gpu_kind": "amd", "gpu_memory_bytes": 16 * GIB})
        self.media = ("qbittorrent", "sonarr", "radarr", "prowlarr", "seerr", "cleanuparr", "jellyfin")

    def app_folder(self, item: dict[str, Any]) -> Path:
        folder = self.folder / item["id"]
        folder.mkdir()
        return folder

    def layout(self, **changes: Any) -> Layout:
        values: dict[str, Any] = {
            "catalog": self.catalog,
            "machines": (self.home, self.power, self.radeon),
            "installed": frozenset({*self.media, "kopia", "notes"}),
            "placements": {},
            "libraries": {"movies": "power-pc", "shows": "power-pc", "downloads": "power-pc"},
            "versions": {"box": "v1", "power-pc": "v1", "radeon": "v1"},
        }
        return Layout(**(values | changes))

    def plan(self, app_id: str = "sonarr", target: str = "power-pc", layout: Layout | None = None, **inputs: Any):
        values: dict[str, Any] = {"sizes": {}, "free_bytes": 100 * GIB, "busy": {}, "builds": {}}
        return plan_move(app_id, target, layout or self.layout(), **(values | inputs))

    # ------------------------------------------------------------ groups

    def test_group_of_lists_the_whole_group_after_what_each_depends_on(self):
        group = group_of("prowlarr", self.catalog)
        self.assertEqual(group, ("qbittorrent", "cleanuparr", "jellyfin", "prowlarr", "radarr", "seerr", "sonarr"))
        for app_id in group:
            for dependency in self.catalog.get(app_id).manifest.depends_on:
                self.assertLess(group.index(dependency), group.index(app_id))
        self.assertEqual(group_of("notes", self.catalog), ("notes",))

    def test_group_of_orders_through_dependencies_outside_the_group(self):
        apps = [
            manifest("app-a", depends_on=["outside"], placement={"with_apps": ["app-b"]}),
            manifest("outside", depends_on=["app-b"]),
            manifest("app-b"),
        ]
        small = Catalog(apps=tuple(App(AppManifest.model_validate(item), self.folder) for item in apps))
        self.assertEqual(group_of("app-a", small), ("app-b", "app-a"))

    # ------------------------------------------------------------ a move that may go ahead

    def test_a_clear_move_has_no_blockers_and_says_what_comes_along(self):
        plan = self.plan(sizes={"sonarr": 2 * GIB, "jellyfin": 3 * GIB, "notes": 50 * GIB})
        self.assertEqual(plan.blockers, ())
        self.assertEqual(plan.group, group_of("sonarr", self.catalog))
        self.assertEqual((plan.app_id, plan.target), ("sonarr", "power-pc"))
        self.assertEqual((plan.total_bytes, plan.target_free_bytes), (5 * GIB, 100 * GIB))
        self.assertEqual(plan.gpu_switch, "")
        self.assertEqual(plan.home_port_changes, ("Jellyfin: http://192.168.1.20:8096 → http://192.168.1.50:8096",))
        self.assertEqual(
            plan.warnings,
            (
                "qBittorrent, Cleanuparr, Jellyfin, Prowlarr, Radarr and Seerr move with it.",
                "Set the new address on each TV.",
                "Jellyfin: http://192.168.1.20:8096 → http://192.168.1.50:8096",
                "Nothing on Little Box is deleted. The old copy stays for two weeks, or until you delete it.",
            ),
        )

    def test_only_installed_group_apps_move(self):
        layout = self.layout(installed=frozenset({"sonarr", "qbittorrent", "notes"}))
        plan = self.plan(layout=layout)
        self.assertEqual(plan.group, ("qbittorrent", "sonarr"))
        self.assertEqual(plan.warnings[0], "qBittorrent moves with it.")
        self.assertEqual(plan.home_port_changes, ())

    def test_an_app_alone_has_no_group_sentence_and_names_its_old_machine(self):
        layout = self.layout(placements={"notes": "power-pc"})
        plan = self.plan("notes", "box", layout)
        self.assertEqual(plan.group, ("notes",))
        self.assertEqual(
            plan.warnings,
            ("Nothing on Power PC is deleted. The old copy stays for two weeks, or until you delete it.",),
        )

    def test_a_gpu_build_without_a_matching_card_becomes_the_cpu_build(self):
        libraries = {"movies": "radeon", "shows": "radeon", "downloads": "radeon"}
        plan = self.plan(target="radeon", layout=self.layout(libraries=libraries), builds={"jellyfin": "nvidia"})
        self.assertEqual(plan.blockers, ())
        self.assertEqual(plan.gpu_switch, "cpu")
        self.assertIn(
            "Radeon Box has no NVIDIA graphics card, so Jellyfin will run its CPU version there.", plan.warnings
        )

    def test_an_nvidia_build_moving_to_an_amd_card_takes_the_amd_build(self):
        plan = self.plan("ollama", "radeon", builds={"ollama": "nvidia"})
        self.assertEqual(plan.gpu_switch, "amd")
        self.assertIn(
            "Radeon Box has an AMD graphics card, so Ollama will run its AMD version there instead of its NVIDIA one.",
            plan.warnings,
        )

    def test_a_matching_card_or_a_cpu_build_needs_no_switch(self):
        self.assertEqual(self.plan(builds={"jellyfin": "nvidia"}).gpu_switch, "")
        layout = self.layout(libraries={"movies": "radeon", "shows": "radeon", "downloads": "radeon"})
        self.assertEqual(self.plan(target="radeon", layout=layout).gpu_switch, "")

    # ------------------------------------------------------------ blockers

    def test_a_home_app_stays_home(self):
        self.assertEqual(
            self.plan("kopia").blockers, ("Kopia stays on the home machine: everything else relies on it.",)
        )
        layout = self.layout(placements={"kopia": "power-pc"})
        self.assertEqual(self.plan("kopia", "box", layout).blockers, ())

    def test_the_target_must_be_on(self):
        sentences = {
            state: self.plan(
                layout=self.layout(machines=(self.home, machine("power-pc", "Power PC", state=state)))
            ).blockers
            for state in STATES
        }
        self.assertEqual(sentences["on"], ())
        for state in ("asleep", "going_to_sleep"):
            self.assertEqual(sentences[state], ("Power PC is asleep. Wake it first.",))
        self.assertEqual(sentences["waking"], ("Power PC is waking up. Try again in a moment.",))
        self.assertEqual(sentences["offline"], ("Power PC isn't answering.",))
        self.assertTrue(all(sentences[state] for state in STATES if state != "on"))

    def test_every_state_but_on_has_a_sentence(self):
        self.assertEqual(set(placement._NOT_ON) | {"on"}, set(STATES))

    def test_the_target_needs_room_for_the_data_and_some_to_spare(self):
        sizes = {"sonarr": 10**9}
        self.assertEqual(self.plan(sizes=sizes, free_bytes=10**9 + 2 * GIB).blockers, ())
        self.assertEqual(
            self.plan(sizes=sizes, free_bytes=2 * 10**9).blockers, ("Power PC has 2.0 GB free; this needs 3.1 GB.",)
        )

    def test_an_unknown_free_size_is_not_a_blocker_and_the_downtime_counts_the_check(self):
        plan = self.plan(sizes={"sonarr": 600 * 10**9}, free_bytes=None)
        self.assertEqual((plan.blockers, plan.target_free_bytes), ((), 0))
        # A minute to stop and start each of the seven apps, and reading the apps' own data at 300 MB/s.
        self.assertEqual(plan.downtime_seconds, 7 * 60 + 2000)

    def test_the_move_lists_each_apps_folders_and_volumes(self):
        item = placement.DataItem("sonarr", "volume", "sonarr_config", "Stored data sonarr_config", 5)
        plan = self.plan(items={"sonarr": (item,), "notes": (item,)})
        self.assertEqual(plan.data, (item,))  # notes isn't in the group

    def test_an_old_copy_must_be_deleted_before_moving_somewhere_else(self):
        plan = self.plan(old_copies={"sonarr": "box", "notes": "box"})
        self.assertEqual(
            plan.blockers, ("Sonarr still has an old copy on Little Box. Delete it before moving somewhere else.",)
        )

    def test_moving_back_to_the_old_copy_reuses_it(self):
        plan = self.plan(old_copies={"sonarr": "power-pc"})
        self.assertEqual(plan.blockers, ())
        self.assertIn(
            "The old copy of Sonarr on Power PC is brought up to date and used again, so moving back is quick.",
            plan.warnings,
        )

    def test_the_machine_the_app_runs_on_must_be_on_too(self):
        layout = self.layout(
            placements={"notes": "radeon"},
            machines=(self.home, self.power, self.radeon.__class__(**{**self.radeon.__dict__, "state": "asleep"})),
        )
        plan = self.plan("notes", "power-pc", layout)
        self.assertEqual(plan.blockers, ("Radeon Box is asleep. Wake it first.",))

    def test_a_new_install_needs_the_media_libraries_on_the_target_first(self):
        layout = self.layout(libraries={"downloads": "power-pc"}, placements=dict.fromkeys(self.media, "power-pc"))
        self.assertEqual(
            allowed("jellyfin", "power-pc", layout),
            (False, "Move the Movies library to Power PC first (Settings → Storage on Power PC)."),
        )
        # A move carries its libraries instead (see the library tests).
        self.assertEqual(self.plan(layout=self.layout(libraries={"downloads": "power-pc"})).blockers, ())

    def test_an_app_cannot_move_to_the_machine_it_is_on(self):
        self.assertEqual(self.plan("notes", "box").blockers, ("Notes already runs on Little Box.",))

    def test_a_running_job_blocks_its_group(self):
        self.assertEqual(
            self.plan(busy={"radarr": "Updating", "notes": "Backing up"}).blockers,
            ("Radarr is busy: Updating. Try again when it finishes.",),
        )

    def test_the_target_must_run_homes_version(self):
        layout = self.layout(versions={"box": "v2", "power-pc": "v1"})
        self.assertEqual(
            self.plan(layout=layout).blockers, ("Power PC is being brought up to date. Try again in a few minutes.",)
        )

    def test_a_failed_update_says_so_instead_of_asking_to_wait(self):
        layout = replace(self.layout(versions={"box": "v2", "power-pc": "v1"}), update_failed=frozenset({"power-pc"}))
        self.assertIn("Power PC couldn't be updated", self.plan(layout=layout).blockers[0])

    # ------------------------------------------------------------ libraries that go with the group

    DRIVES = (
        Drive("main", "Main drive", "", 500 * GIB),
        Drive("/mnt/big", "Big", "/mnt/big", 4000 * GIB),
        Drive("/media/usb", "Usb", "/media/usb", 900 * GIB, "Connected only while someone is signed in."),
    )

    def libplan(self, app_id: str = "radarr", **inputs: Any):
        return self.plan(app_id, **({"free_bytes": 1000 * GIB} | inputs))

    def library(self, library_id: str = "media-movies", size: int = 100 * GIB, **changes: Any) -> LibraryMove:
        default, why = suggest_drives({library_id: size}, self.DRIVES, 0)[library_id]
        values: dict[str, Any] = {
            "id": library_id,
            "title": "Movies",
            "bytes": size,
            "apps": ("radarr",),
            "machine": "box",
            "drive_name": "Main drive",
            "path": "/srv/mu3lab/media/movies",
            "choices": drive_choices(size, self.DRIVES),
            "default": default,
            "default_reason": why,
        }
        return LibraryMove(**(values | changes))

    def test_a_library_goes_to_the_drive_with_mu3labs_files_when_it_fits(self):
        picked = suggest_drives({"media-movies": 100 * GIB}, self.DRIVES, 10 * GIB)
        self.assertEqual(picked, {"media-movies": ("main", "Main drive is where Mu3Lab keeps its files.")})

    def test_a_library_that_does_not_fit_there_goes_to_the_drive_with_most_room(self):
        picked = suggest_drives({"media-movies": 600 * GIB}, self.DRIVES, 0)
        self.assertEqual(
            picked["media-movies"],
            ("/mnt/big", "Main drive has no room for it, so Big, the drive with the most free space, is suggested."),
        )

    def test_the_biggest_library_is_placed_first_and_what_is_placed_counts_against_the_room(self):
        picked = suggest_drives({"a": 300 * GIB, "b": 250 * GIB}, self.DRIVES, 0)
        self.assertEqual((picked["a"][0], picked["b"][0]), ("main", "/mnt/big"))

    def test_with_no_room_anywhere_the_plan_says_so(self):
        picked = suggest_drives({"a": 9000 * GIB}, self.DRIVES, 0)
        self.assertEqual(picked["a"], ("main", "No drive has room for it."))

    def test_a_machine_that_reported_no_drives_still_gets_a_suggestion(self):
        self.assertEqual(suggest_drives({"a": GIB}, (), 0), {"a": ("main", "No drive has room for it.")})

    def test_each_drive_says_whether_a_library_fits_and_why_not(self):
        choices = {choice.id: choice for choice in drive_choices(600 * GIB, self.DRIVES)}
        self.assertEqual(
            (choices["main"].allowed, choices["/mnt/big"].allowed, choices["/media/usb"].allowed), (False, True, False)
        )
        self.assertEqual(choices["main"].reason, "Main drive has 536.9 GB free; this needs 646.4 GB.")
        self.assertEqual(choices["/media/usb"].reason, "Connected only while someone is signed in.")

    def test_the_plan_carries_the_libraries_with_the_drive_picked_and_counts_their_bytes(self):
        library = self.library(apps=("radarr",))
        plan = self.libplan("radarr", libraries=[library], sizes={"radarr": 5 * GIB, "sonarr": 0})
        self.assertEqual(plan.blockers, ())
        self.assertEqual([(item.id, item.drive) for item in plan.libraries], [("media-movies", "main")])
        self.assertEqual(plan.total_bytes, 105 * GIB)
        picked = self.libplan("radarr", libraries=[library], library_drives={"media-movies": "/mnt/big"})
        self.assertEqual(picked.libraries[0].drive, "/mnt/big")

    def test_a_drive_that_is_not_there_or_cannot_take_the_library_stops_the_move(self):
        library = self.library()
        unknown = self.libplan("radarr", libraries=[library], library_drives={"media-movies": "/mnt/gone"})
        self.assertEqual(unknown.blockers, ("Movies: Power PC has no such drive.",))
        usb = self.libplan("radarr", libraries=[library], library_drives={"media-movies": "/media/usb"})
        self.assertEqual(usb.blockers, ("Movies can't go to Usb. Connected only while someone is signed in.",))

    def test_libraries_on_one_drive_must_fit_together(self):
        movies, shows = self.library(size=300 * GIB), self.library("media-shows", 300 * GIB, title="Shows")
        plan = self.plan(
            "radarr",
            libraries=[movies, shows],
            library_drives={"media-movies": "/mnt/big", "media-shows": "/mnt/big"},
            sizes={"radarr": 0},
        )
        self.assertEqual(plan.blockers, ())
        big = tuple(
            DriveChoice(c.id, c.name, c.path, 500 * GIB if c.id == "/mnt/big" else c.free_bytes, True, "")
            for c in movies.choices
        )
        tight = [replace(movies, choices=big), replace(shows, choices=big)]
        plan = self.plan(
            "radarr", libraries=tight, library_drives={"media-movies": "/mnt/big", "media-shows": "/mnt/big"}
        )
        self.assertEqual(
            plan.blockers, ("Big on Power PC has 536.9 GB free; Movies and Shows need 646.4 GB together.",)
        )

    def test_the_libraries_on_the_main_drive_count_with_the_apps_own_data(self):
        library = self.library(size=400 * GIB)
        plan = self.libplan("radarr", libraries=[library], sizes={"radarr": 150 * GIB}, free_bytes=500 * GIB)
        self.assertEqual(len(plan.blockers), 1)
        self.assertTrue(plan.blockers[0].startswith("Power PC has 536.9 GB free; this needs"), plan.blockers)

    def test_a_library_shared_with_an_app_that_stays_cannot_follow(self):
        plan = self.libplan("radarr", libraries_apart={"Movies": ("notes",)})
        self.assertEqual(
            plan.blockers,
            (
                "The Movies library is also used by Notes, which doesn't move with Radarr, so it can't follow. "
                "A library moves only when all the apps that use it do.",
            ),
        )

    def test_a_media_library_leaving_nextcloud_is_said_to_disappear_there(self):
        nextcloud = replace(self.library(), apps=("radarr",))
        plan = self.plan(
            "radarr", libraries=[nextcloud], layout=self.layout(installed=frozenset({*self.media, "nextcloud"}))
        )
        self.assertTrue(
            any("Nextcloud only shows libraries on its own machine" in line for line in plan.warnings), plan.warnings
        )

    # ------------------------------------------------------------ allowed and suggest_machine

    def test_allowed_gives_the_first_reason_and_ignores_sizes_and_jobs(self):
        self.assertEqual(allowed("notes", "power-pc", self.layout()), (True, ""))
        self.assertEqual(
            allowed("kopia", "power-pc", self.layout()),
            (False, "Kopia stays on the home machine: everything else relies on it."),
        )
        asleep = self.layout(machines=(self.home, machine("power-pc", "Power PC", state="asleep")))
        self.assertEqual(allowed("notes", "power-pc", asleep), (False, "Power PC is asleep. Wake it first."))
        self.assertEqual(
            allowed("radarr", "radeon", self.layout(installed=frozenset())),
            (False, "Move the Movies library to Radeon Box first (Settings → Storage on Radeon Box)."),
        )

    def test_a_new_install_joins_its_groups_machine(self):
        layout = self.layout(installed=frozenset({"jellyfin"}), placements={"jellyfin": "power-pc"})
        self.assertEqual(
            allowed("seerr", "box", layout),
            (False, "Seerr runs on the same machine as Jellyfin, which is on Power PC."),
        )
        self.assertEqual(allowed("seerr", "power-pc", layout), (True, ""))
        self.assertEqual(suggest_machine("seerr", layout, selected="box"), "power-pc")

    def test_a_home_app_is_suggested_home(self):
        self.assertEqual(suggest_machine("kopia", self.layout(), selected="power-pc"), "box")

    def test_an_app_still_placed_but_not_installed_goes_back_to_its_machine(self):
        # Its install failed there, or it was removed with its data kept there.
        layout = self.layout(placements={"ollama": "power-pc"})
        self.assertEqual(suggest_machine("ollama", layout, selected="box"), "power-pc")

    def test_a_gpu_app_goes_to_the_matching_card_with_the_most_memory(self):
        self.assertEqual(suggest_machine("ollama", self.layout(), selected="box"), "radeon")
        self.assertEqual(suggest_machine("speaches", self.layout(), selected="radeon"), "power-pc")
        asleep = machine("power-pc", "Power PC", state="asleep", facts={"gpu_kind": "nvidia"})
        self.assertEqual(
            suggest_machine("speaches", self.layout(machines=(self.home, asleep)), selected="box"), "power-pc"
        )

    def test_otherwise_the_selected_machine_when_allowed_else_home(self):
        cpu_only = self.layout(machines=(self.home, machine("small", "Small")), versions={})
        self.assertEqual(suggest_machine("speaches", cpu_only, selected="small"), "small")
        self.assertEqual(suggest_machine("notes", self.layout(), selected="power-pc"), "power-pc")
        asleep = self.layout(machines=(self.home, machine("power-pc", "Power PC", state="asleep")))
        self.assertEqual(suggest_machine("notes", asleep, selected="power-pc"), "box")


if __name__ == "__main__":
    unittest.main()


class UnpublishedServiceTests(unittest.TestCase):
    """Apps that call each other by Docker name can't be split when the called one publishes no port (9.1)."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.home = machine("box", "Little Box", role="home")
        self.power = machine("power-pc", "Power PC")

    def catalog(self, services: dict[str, dict], *, brain: dict[str, Any] | None = None) -> Catalog:
        """ "brain" runs ``services`` and "client" depends on it."""
        apps = []
        for item, compose in (
            (manifest("brain", "Brain", 10001, **(brain or {})), {"services": services}),
            (manifest("client", "Client", 10002, depends_on=["brain"]), {"services": {"client": {}}}),
        ):
            directory = self.folder / item["id"]
            directory.mkdir()
            (directory / "docker-compose.yml").write_text(json.dumps(compose))  # JSON is YAML
            apps.append(App(AppManifest.model_validate(item), directory))
        return Catalog(apps=tuple(apps))

    def layout(self, catalog: Catalog, installed: set[str], placements: dict[str, str] | None = None) -> Layout:
        return Layout(
            catalog=catalog,
            machines=(self.home, self.power),
            installed=frozenset(installed),
            placements=placements or {},
            libraries={},
            versions={"box": "v1", "power-pc": "v1"},
        )

    @staticmethod
    def silent() -> dict[str, dict]:
        return {"brain": {"networks": ["mu3lab_backend"]}}

    @staticmethod
    def published() -> dict[str, dict]:
        return {"brain": {"networks": ["mu3lab_backend"], "ports": ["127.0.0.1:10001:80"]}}

    SENTENCE = (
        "Brain is reached by Client inside Docker without a published port, so they must stay on the same machine."
    )

    def test_a_new_install_is_refused_on_another_machine_than_its_caller(self):
        layout = self.layout(self.catalog(self.silent()), {"client"})
        self.assertEqual(allowed("brain", "power-pc", layout), (False, self.SENTENCE))
        self.assertEqual(allowed("brain", "box", layout), (True, ""))

    def test_the_caller_is_refused_on_another_machine_than_the_unpublished_app(self):
        layout = self.layout(self.catalog(self.silent()), {"brain"})
        self.assertEqual(allowed("client", "power-pc", layout), (False, self.SENTENCE))
        self.assertTrue(allowed("client", "box", layout)[0])

    def test_following_the_app_it_calls_is_allowed(self):
        layout = self.layout(self.catalog(self.silent()), {"client"}, {"client": "power-pc"})
        self.assertEqual(allowed("brain", "power-pc", layout), (True, ""))

    def test_a_move_names_the_same_blocker(self):
        catalog = self.catalog(self.silent())
        layout = self.layout(catalog, {"brain", "client"})
        moved = plan_move("brain", "power-pc", layout, sizes={}, free_bytes=100 * GIB, busy={}, builds={})
        self.assertEqual(moved.blockers, (self.SENTENCE,))
        # Once the caller is there too, they are on one machine.
        both = self.layout(catalog, {"brain", "client"}, {"client": "power-pc"})
        self.assertEqual(
            plan_move("brain", "power-pc", both, sizes={}, free_bytes=100 * GIB, busy={}, builds={}).blockers, ()
        )

    def test_a_published_port_lets_them_be_split(self):
        layout = self.layout(self.catalog(self.published()), {"client"})
        self.assertEqual(allowed("brain", "power-pc", layout), (True, ""))

    def test_a_service_on_a_private_network_only_never_matters(self):
        layout = self.layout(self.catalog({"brain": {"networks": ["brain_private"]}}), {"client"})
        self.assertTrue(allowed("brain", "power-pc", layout)[0])

    def test_an_app_that_stays_home_is_left_out_because_others_reach_it_by_its_private_name(self):
        layout = self.layout(self.catalog(self.silent(), brain={"placement": {"machine": "home"}}), {"brain"})
        self.assertTrue(allowed("client", "power-pc", layout)[0])

    def test_the_real_catalog_has_no_such_pair_unless_it_is_listed_here(self):
        from ctl.manifest.catalog import load

        real = load()
        pairs = {
            (callee, app.id)
            for app in real.apps
            for callee in app.manifest.depends_on
            if not real.get(callee).manifest.home_only
            and any(not s.published for s in catalog.shared_services(real.get(callee).folder / "docker-compose.yml"))
        }
        self.assertEqual(pairs, set())
