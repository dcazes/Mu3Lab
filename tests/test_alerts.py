"""Alerts: raised once, closed when the problem clears, sent only to the right people's devices."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import patch

from fastapi.testclient import TestClient

from ctl.alerts import checks, push, store
from ctl.alerts.store import Alert
from ctl.api import create_app
from ctl.host.runtime import RuntimePaths

DISK = Alert("storage:main", "storage", "problem", "Main drive is almost full", "5 GB left.", "/settings/storage")
APPLE = "https://web.push.apple.com/QGuQyavXutnMH"


class Runtime(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir(parents=True)


class StoreTests(Runtime):
    def test_an_alert_buzzes_phones_once_while_it_lasts(self):
        self.assertTrue(store.raise_alert(DISK, self.paths))
        self.assertFalse(store.raise_alert(DISK, self.paths))
        self.assertEqual(store.open_keys("storage:", self.paths), {"storage:main"})

    def test_a_check_closes_what_cleared_and_keeps_what_lasts(self):
        other = Alert("storage:/mnt/storage", "storage", "problem", "Storage is almost full", "1 GB left.")
        store.settle("storage:", [DISK, other], self.paths)
        self.assertEqual(store.settle("storage:", [other], self.paths), [])
        self.assertEqual(store.open_keys("storage:", self.paths), {"storage:/mnt/storage"})
        listed = {item["key"]: item for item in store.visible("owner", True, self.paths)}
        self.assertTrue(listed["storage:main"]["resolved_at"])

    def test_a_problem_that_flaps_does_not_buzz_again_for_hours(self):
        start = datetime(2026, 12, 1, 9, tzinfo=UTC)
        self.assertTrue(store.raise_alert(DISK, self.paths, now=start))
        store.mark_pushed(DISK.key, self.paths)
        store.resolve([DISK.key], self.paths, now=start + timedelta(minutes=5))
        self.assertFalse(store.raise_alert(DISK, self.paths, now=start + timedelta(minutes=10)))

    def test_members_see_only_their_own_alerts(self):
        store.raise_alert(DISK, self.paths)
        mine = Alert("personal:laura:import", "personal", "info", "Photos imported", "", "", "person:laura")
        store.raise_alert(mine, self.paths)
        self.assertEqual([item["key"] for item in store.visible("laura", False, self.paths)], [mine.key])
        self.assertEqual(len(store.visible("owner", True, self.paths)), 1)

    def test_reading_marks_only_this_raising(self):
        start = datetime(2026, 12, 1, 9, tzinfo=UTC)
        store.raise_alert(DISK, self.paths, now=start)
        store.mark_read("owner", True, None, self.paths)
        self.assertTrue(store.visible("owner", True, self.paths)[0]["read"])
        store.resolve([DISK.key], self.paths, now=start + timedelta(hours=1))
        store.raise_alert(DISK, self.paths, now=start + timedelta(hours=8))
        self.assertFalse(store.visible("owner", True, self.paths)[0]["read"])

    def test_old_cleared_alerts_are_forgotten(self):
        start = datetime(2026, 10, 1, tzinfo=UTC)
        store.raise_alert(DISK, self.paths, now=start)
        store.resolve([DISK.key], self.paths, now=start)
        self.assertEqual(store.prune(self.paths, now=start + timedelta(days=31)), 1)


class PushTests(Runtime):
    def test_only_the_browsers_push_services_are_accepted(self):
        self.assertTrue(push.known_service(APPLE))
        self.assertTrue(push.known_service("https://fcm.googleapis.com/fcm/send/abc"))
        for address in (
            "https://127.0.0.1/fcm.googleapis.com",
            "https://fcm.googleapis.com.evil.example/x",
            "http://fcm.googleapis.com/x",
            "https://user@web.push.apple.com/x",
            "https://web.push.apple.com:8443/x",
        ):
            with self.subTest(address=address):
                self.assertFalse(push.known_service(address))

    def test_a_device_the_push_service_forgot_is_dropped(self):
        store.subscribe("owner", APPLE, "p" * 40, "a" * 16, "iPhone", self.paths)
        store.subscribe("owner", "https://fcm.googleapis.com/fcm/send/x", "p" * 40, "a" * 16, "Pixel", self.paths)
        calls = []

        def sender(**kwargs):
            calls.append(kwargs)
            if kwargs["subscription_info"]["endpoint"] == APPLE:
                raise push.WebPushException("gone", response=SimpleNamespace(status_code=410))

        sent = push.send(["owner"], {"title": "t"}, self.paths, sender=sender)
        self.assertEqual(sent, 1)
        self.assertEqual([device["device"] for device in store.devices(["owner"], self.paths)], ["Pixel"])
        self.assertEqual(json.loads(calls[0]["data"]), {"title": "t"})
        self.assertTrue(calls[0]["vapid_claims"]["sub"].startswith("https://"))

    def test_a_kind_someone_muted_never_reaches_their_phone(self):
        store.set_muted("owner", ["updates"], self.paths)
        with patch("ctl.alerts.push.people.operator_subjects", return_value={"owner", "dan"}):
            self.assertEqual(push.recipients(store.ADMINS, "updates", self.paths), {"dan"})
            self.assertEqual(push.recipients(store.ADMINS, "storage", self.paths), {"owner", "dan"})
        self.assertEqual(push.recipients("person:laura", "personal", self.paths), {"laura"})

    def test_the_server_key_is_made_once(self):
        first = push.public_key(self.paths)
        self.assertEqual(push.public_key(self.paths), first)
        self.assertEqual(len(push._b64(b"x" * 65)), len(first))


class CheckTests(Runtime):
    def test_a_drive_past_the_warning_level_or_under_twenty_gigabytes_is_almost_full(self):
        drives = [
            {"id": "main", "name": "Main drive", "size_bytes": 500e9, "free_bytes": 30e9, "state": "ok"},
            {"id": "/mnt/storage", "name": "Storage", "size_bytes": 100e9, "free_bytes": 19e9, "state": "ok"},
            {"id": "/mnt/new", "name": "New", "size_bytes": 100e9, "free_bytes": 1e9, "state": "ok", "new": True},
        ]
        with (
            patch("ctl.alerts.checks.storage.drives", return_value=drives),
            patch("ctl.alerts.checks.libraries.catalog", return_value=[]),
        ):
            found = checks.space(self.paths)
        self.assertEqual([alert.key for alert in found], ["storage:main", "storage:/mnt/storage"])
        self.assertIn("30 GB left of 500 GB", found[0].body)

    def test_the_household_drive_warning_level_decides_when_a_drive_is_almost_full(self):
        drives = [{"id": "main", "name": "Main drive", "size_bytes": 500e9, "free_bytes": 70e9, "state": "ok"}]  # 86%
        with (
            patch("ctl.alerts.checks.storage.drives", return_value=drives),
            patch("ctl.alerts.checks.libraries.catalog", return_value=[]),
        ):
            self.assertEqual(store.drive_warning(self.paths), 85)
            self.assertEqual(len(checks.space(self.paths)), 1)
            store.set_drive_warning(90, self.paths)
            self.assertEqual(checks.space(self.paths), [])
        with self.assertRaises(ValueError):
            store.set_drive_warning(50, self.paths)

    def test_the_tailscale_key_warns_two_weeks_ahead(self):
        def run(soon):
            expiry = (datetime.now(UTC) + soon).isoformat().replace("+00:00", "Z")
            status = {"BackendState": "Running", "Self": {"Online": True, "DNSName": "m.ts.net.", "KeyExpiry": expiry}}
            return lambda *_a, **_k: subprocess.CompletedProcess([], 0, json.dumps(status), "")

        self.assertEqual(checks.network(run(timedelta(days=40))), [])
        self.assertEqual([alert.key for alert in checks.network(run(timedelta(days=3)))], ["network:tailscale-key"])

    def test_an_app_is_reported_only_after_ten_minutes_down(self):
        control = SimpleNamespace(app_installation=lambda app_id: {"state": "installed"})
        down = {"immich": {"state": "unhealthy", "detail": "Its database is not answering"}}
        start = datetime(2026, 12, 1, 9, tzinfo=UTC)
        with (
            patch("ctl.alerts.checks.ControlState.runtime", return_value=control),
            patch("ctl.alerts.checks.snapshots.read", return_value=down),
            patch("ctl.alerts.checks.push.deliver") as deliver,
        ):
            checks.apps(self.paths, now=start)
            self.assertEqual(store.open_keys("apps:", self.paths), set())
            checks.apps(self.paths, now=start + timedelta(minutes=11))
        self.assertEqual(store.open_keys("apps:", self.paths), {"apps:immich"})
        self.assertEqual([alert.key for alert in deliver.call_args.args[0]], ["apps:immich"])

    def test_release_tags_read_as_plain_versions(self):
        self.assertEqual(checks._version("n8n@2.49.9"), "2.49.9")
        self.assertEqual(checks._version("v1.111.1"), "v1.111.1")

    def test_a_personal_message_is_sent_once_and_listed_as_done(self):
        with patch("ctl.alerts.checks.push.deliver") as deliver:
            checks.tell("laura", "import", "Photos imported", "1,200 photos are in Immich.", "", self.paths)
        self.assertEqual(deliver.call_args.args[0][0].audience, "person:laura")
        item = store.visible("laura", False, self.paths)[0]
        self.assertTrue(item["resolved_at"])


class RouteTests(unittest.TestCase):
    MEMBER: ClassVar[dict[str, str]] = {
        "x-mu3lab-proxy-token": "real-token",
        "x-authentik-username": "laura",
        "x-authentik-uid": "laura-subject",
        "x-authentik-email": "laura@example.test",
        "x-authentik-groups": "mu3lab-household",
        "host": "testserver",
        "origin": "https://testserver",
        "x-mu3lab-csrf": "bound",
    }

    def setUp(self):
        for target, value in (
            ("ctl.api.security.ingress_token", "real-token"),
            ("ctl.api.security.csrf_token", "bound"),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(create_app())

    def test_a_push_address_outside_the_push_services_is_refused(self):
        body = {"endpoint": "https://127.0.0.1:8787/api", "keys": {"p256dh": "p" * 40, "auth": "a" * 16}}
        response = self.client.post("/api/v1/alerts/devices", headers=self.MEMBER, json=body)
        self.assertEqual((response.status_code, response.json()["code"]), (422, "push_service_unknown"))
