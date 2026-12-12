from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

import httpx

from ctl.calendars import local_calendar
from ctl.calendars.nextcloud_calendar import (
    CalendarError,
    auto_connect,
    cancel_authorization,
    create_event,
    delete_event,
    disconnect,
    discover,
    events,
    poll_authorization,
    start_authorization,
    update_event,
)
from ctl.host.runtime import RuntimePaths
from ctl.store import calendars as calendar_secrets
from ctl.store.control_state import ControlState


class CalendarSecretTests(unittest.TestCase):
    def test_credentials_are_encrypted_and_owner_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            calendar_secrets.save("owner-a", "alice", "private-password", paths)
            self.assertEqual(calendar_secrets.get("owner-a", paths)["username"], "alice")
            self.assertIsNone(calendar_secrets.get("owner-b", paths))
            ciphertext = (paths.state / "mu3lab.db").read_bytes()
            self.assertNotIn(b"private-password", ciphertext)
            calendar_secrets.delete("owner-a", paths)
            self.assertIsNone(calendar_secrets.get("owner-a", paths))


class CalDavTests(unittest.TestCase):
    @staticmethod
    def principal_response(username: str = "alice") -> httpx.Response:
        xml = f"""<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:propstat><d:prop><c:calendar-home-set><d:href>/remote.php/dav/calendars/{username}/</d:href></c:calendar-home-set></d:prop></d:propstat></d:response></d:multistatus>""".encode()
        return httpx.Response(207, content=xml)

    def test_discovery_rejects_href_outside_users_calendar_home(self):
        xml = b"""<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>/remote.php/dav/calendars/bob/private/</d:href><d:propstat><d:prop><d:displayname>Private</d:displayname><d:resourcetype><d:collection/><c:calendar/></d:resourcetype></d:prop></d:propstat></d:response></d:multistatus>"""
        response = httpx.Response(207, content=xml)
        with (
            patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=[self.principal_response(), response]),
            self.assertRaises(CalendarError),
        ):
            discover("alice", "secret")

    def test_event_projection_omits_sensitive_fields_and_limits_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            state = ControlState(paths.runtime / "mu3lab.db")
            href = "/remote.php/dav/calendars/alice/personal/"
            calendars = [{"id": "calendar-a", "name": "Personal", "href": href}]
            state.set_calendar_connection("owner", "al•••e", calendars, "calendar-a")
            calendar_secrets.save("owner", "alice", "secret", paths)
            start = datetime.now(UTC) + timedelta(days=1)
            ics = "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "UID:private-id",
                    f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTEND:{(start + timedelta(hours=1)).strftime('%Y%m%dT%H%M%SZ')}",
                    "SUMMARY:Planning",
                    "DESCRIPTION:must not leave backend",
                    "ATTENDEE:mailto:a@example.com",
                    "END:VEVENT",
                    "END:VCALENDAR",
                    "",
                ]
            )
            xml = f"""<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>{href}private-id.ics</d:href><d:propstat><d:prop><d:getetag>"event-one"</d:getetag><c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat></d:response></d:multistatus>""".encode()
            response = httpx.Response(207, content=xml)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=response):
                result = events("owner", paths)
            self.assertEqual(result["events"][0]["title"], "Planning")
            self.assertTrue(result["events"][0]["revision"])
            self.assertNotEqual(result["events"][0]["revision"], '"event-one"')
            self.assertNotIn("description", result["events"][0])
            self.assertNotIn("attendees", result["events"][0])

    def test_event_projection_uses_the_requested_calendar_view_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            state = ControlState(paths.runtime / "mu3lab.db")
            href = "/remote.php/dav/calendars/alice/personal/"
            state.set_calendar_connection(
                "range-owner", "al•••e", [{"id": "calendar-range", "name": "Personal", "href": href}], "calendar-range"
            )
            calendar_secrets.save("range-owner", "alice", "secret", paths)
            start = datetime(2026, 11, 1, tzinfo=UTC)
            end = start + timedelta(days=31)
            ics = "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "UID:range-event",
                    "DTSTART:20261102T100000Z",
                    "DTEND:20261102T110000Z",
                    "SUMMARY:Visible",
                    "END:VEVENT",
                    "END:VCALENDAR",
                    "",
                ]
            )
            xml = f"""<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>{href}range-event.ics</d:href><d:propstat><d:prop><d:getetag>"range-one"</d:getetag><c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat></d:response></d:multistatus>""".encode()
            with patch(
                "ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(207, content=xml)
            ) as request:
                result = events("range-owner", paths, start=start, end=end, limit=100)
            self.assertEqual([item["title"] for item in result["events"]], ["Visible"])
            # The first request reads the range; the second keeps the copy shown while Nextcloud is off.
            query = request.call_args_list[0].kwargs["content"]
            self.assertIn("20261101T000000Z", query)
            self.assertIn("20261202T000000Z", query)

    def test_every_event_resource_is_expanded_with_the_requested_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            state = ControlState(paths.runtime / "mu3lab.db")
            href = "/remote.php/dav/calendars/alice/personal/"
            state.set_calendar_connection(
                "multi-owner", "al•••e", [{"id": "calendar-multi", "name": "Personal", "href": href}], "calendar-multi"
            )
            calendar_secrets.save("multi-owner", "alice", "secret", paths)
            start = datetime(2026, 11, 1, tzinfo=UTC)

            def resource(uid: str, day: int) -> str:
                ics = "\r\n".join(
                    [
                        "BEGIN:VCALENDAR",
                        "VERSION:2.0",
                        "BEGIN:VEVENT",
                        f"UID:{uid}",
                        f"DTSTART:202611{day:02d}T100000Z",
                        f"DTEND:202611{day:02d}T110000Z",
                        f"SUMMARY:{uid}",
                        "END:VEVENT",
                        "END:VCALENDAR",
                        "",
                    ]
                )
                return f"""<d:response><d:href>{href}{uid}.ics</d:href><d:propstat><d:prop><d:getetag>"{uid}"</d:getetag><c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat></d:response>"""

            xml = (
                '<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                + resource("second-event", 20)
                + resource("first-event", 2)
                + "</d:multistatus>"
            ).encode()
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(207, content=xml)):
                result = events("multi-owner", paths, start=start, end=start + timedelta(days=30), limit=100)
            self.assertEqual([item["title"] for item in result["events"]], ["first-event", "second-event"])

    def test_event_mutations_use_the_selected_owner_calendar(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            state = ControlState(paths.runtime / "mu3lab.db")
            href = "/remote.php/dav/calendars/alice/personal/"
            state.set_calendar_connection(
                "owner-write", "al•••e", [{"id": "calendar-write", "name": "Personal", "href": href}], "calendar-write"
            )
            calendar_secrets.save("owner-write", "alice", "secret", paths)
            payload = {
                "title": "Private meeting",
                "start": "2026-10-01T10:00:00+00:00",
                "end": "2026-10-01T11:00:00+00:00",
            }
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(201)) as request:
                created = create_event("owner-write", payload, paths)
            self.assertTrue(created["ok"])
            self.assertEqual(request.call_args.args[0], "PUT")
            self.assertIn("/remote.php/dav/calendars/alice/personal/", request.call_args.args[1])

    def test_event_update_and_delete_reject_stale_revisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            state = ControlState(paths.runtime / "mu3lab.db")
            href = "/remote.php/dav/calendars/alice/personal/"
            state.set_calendar_connection(
                "owner-revision",
                "al•••e",
                [{"id": "calendar-revision", "name": "Personal", "href": href}],
                "calendar-revision",
            )
            calendar_secrets.save("owner-revision", "alice", "secret", paths)
            start = datetime.now(UTC) + timedelta(days=1)
            ics = "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "UID:revision-id",
                    f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTEND:{(start + timedelta(hours=1)).strftime('%Y%m%dT%H%M%SZ')}",
                    "SUMMARY:Original",
                    "END:VEVENT",
                    "END:VCALENDAR",
                    "",
                ]
            )
            xml = f"""<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>{href}revision-id.ics</d:href><d:propstat><d:prop><d:getetag>"revision-one"</d:getetag><c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat></d:response></d:multistatus>""".encode()
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(207, content=xml)):
                event_id = events("owner-revision", paths)["events"][0]["id"]
            stale = {
                "title": "Changed",
                "start": start.isoformat(),
                "end": (start + timedelta(hours=1)).isoformat(),
                "revision": "wrong",
            }
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(207, content=xml)):
                with self.assertRaisesRegex(CalendarError, "changed in another"):
                    update_event("owner-revision", event_id, stale, paths)
                with self.assertRaisesRegex(CalendarError, "changed in another"):
                    delete_event("owner-revision", event_id, "wrong", paths)

    def test_all_day_recurrence_preserves_dates_and_applies_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            state = ControlState(paths.runtime / "mu3lab.db")
            href = "/remote.php/dav/calendars/alice/personal/"
            calendars = [{"id": "calendar-b", "name": "Personal", "href": href}]
            state.set_calendar_connection("recurring-owner", "al•••e", calendars, "calendar-b")
            calendar_secrets.save("recurring-owner", "alice", "secret", paths)
            start = (datetime.now(UTC) + timedelta(days=2)).date()
            excluded = start + timedelta(days=1)
            ics = "\r\n".join(
                [
                    "BEGIN:VCALENDAR",
                    "VERSION:2.0",
                    "BEGIN:VEVENT",
                    "UID:all-day-series",
                    f"DTSTART;VALUE=DATE:{start.strftime('%Y%m%d')}",
                    f"DTEND;VALUE=DATE:{(start + timedelta(days=1)).strftime('%Y%m%d')}",
                    "RRULE:FREQ=DAILY;COUNT=3",
                    f"EXDATE;VALUE=DATE:{excluded.strftime('%Y%m%d')}",
                    "SUMMARY:Private day",
                    "DESCRIPTION:hidden",
                    "END:VEVENT",
                    "END:VCALENDAR",
                    "",
                ]
            )
            xml = f"""<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response><d:href>{href}all-day-series.ics</d:href><d:propstat><d:prop><d:getetag>"event-two"</d:getetag><c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat></d:response></d:multistatus>""".encode()
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(207, content=xml)):
                result = events("recurring-owner", paths)
            self.assertEqual(len(result["events"]), 2)
            self.assertTrue(all(item["all_day"] for item in result["events"]))
            self.assertTrue(all("T" not in item["start"] for item in result["events"]))
            self.assertNotIn(excluded.isoformat(), {item["start"] for item in result["events"]})

    def test_login_flow_connects_without_returning_or_logging_app_password(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            project = paths.projects / "nextcloud"
            project.mkdir(parents=True)
            (project / ".env").write_text(
                "NEXTCLOUD_OVERWRITECLIURL=https://mu3lab.example.ts.net:8453\n", encoding="utf-8"
            )
            start_response = httpx.Response(
                200,
                json={
                    "login": "https://mu3lab.example.ts.net:8453/index.php/login/v2/flow",
                    "poll": {
                        "endpoint": "https://mu3lab.example.ts.net:8453/index.php/login/v2/poll",
                        "token": "private-token",
                    },
                },
            )
            with patch("ctl.calendars.nextcloud_calendar.httpx.post", return_value=start_response):
                started = start_authorization("owner", paths)
            self.assertEqual(started["state"], "awaiting_user")
            self.assertNotIn("private-token", str(started))
            completed = httpx.Response(
                200,
                json={
                    "server": "https://mu3lab.example.ts.net:8453",
                    "loginName": "display-name",
                    "appPassword": "private-password",
                },
            )
            calendars = [{"id": "calendar", "name": "Personal", "href": "/remote.php/dav/calendars/alice/personal/"}]
            with (
                patch("ctl.calendars.nextcloud_calendar.httpx.post", return_value=completed),
                patch("ctl.calendars.nextcloud_calendar._canonical_username", return_value="alice"),
                patch("ctl.calendars.nextcloud_calendar.discover", return_value=calendars),
            ):
                result = poll_authorization("owner", str(started["authorization_id"]), paths)
            self.assertEqual(result["state"], "connected")
            self.assertNotIn("private-password", str(result))
            self.assertEqual(calendar_secrets.get("owner", paths)["username"], "alice")
            with self.assertRaises(CalendarError):
                cancel_authorization("owner", str(started["authorization_id"]))

    def test_login_flow_pending_response_keeps_opaque_authorization_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            project = paths.projects / "nextcloud"
            project.mkdir(parents=True)
            (project / ".env").write_text(
                "NEXTCLOUD_OVERWRITECLIURL=https://mu3lab.example.ts.net:8453\n", encoding="utf-8"
            )
            start_response = httpx.Response(
                200,
                json={
                    "login": "https://mu3lab.example.ts.net:8453/index.php/login/v2/flow",
                    "poll": {
                        "endpoint": "https://mu3lab.example.ts.net:8453/index.php/login/v2/poll",
                        "token": "private-token",
                    },
                },
            )
            with patch("ctl.calendars.nextcloud_calendar.httpx.post", return_value=start_response):
                started = start_authorization("owner", paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.post", return_value=httpx.Response(404)):
                pending = poll_authorization("owner", str(started["authorization_id"]), paths)
            self.assertEqual(pending["state"], "pending")
            self.assertEqual(pending["authorization_id"], started["authorization_id"])
            self.assertNotIn("private-token", str(pending))

    def test_auto_connect_stores_cli_token_without_returning_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            project = paths.projects / "nextcloud"
            project.mkdir(parents=True)
            (project / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            calendars = [{"id": "calendar", "name": "Personal", "href": "/remote.php/dav/calendars/akadmin/personal/"}]
            with (
                patch(
                    "ctl.host.actions.compose_exec",
                    return_value=(0, "No password provided.\napp password:\ncli-generated-secret-1234567890"),
                ),
                patch("ctl.calendars.nextcloud_calendar.discover", return_value=calendars),
            ):
                result = auto_connect("owner", "akadmin", paths)
            self.assertEqual(result["state"], "connected")
            self.assertNotIn("cli-generated-secret", str(result))
            self.assertEqual(calendar_secrets.get("owner", paths)["username"], "akadmin")


def _connected(tmp: str, owner: str) -> tuple[RuntimePaths, str]:
    paths = RuntimePaths(Path(tmp))
    state = ControlState(paths.runtime / "mu3lab.db")
    href = "/remote.php/dav/calendars/alice/personal/"
    state.set_calendar_connection(owner, "al•••e", [{"id": "cal", "name": "Personal", "href": href}], "cal")
    calendar_secrets.save(owner, "alice", "secret", paths)
    return paths, href


def _multistatus(href: str, uid: str, ics: str, etag: str = '"one"') -> bytes:
    return (
        f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:response>'
        f"<d:href>{href}{uid}.ics</d:href><d:propstat><d:prop><d:getetag>{etag}</d:getetag>"
        f"<c:calendar-data><![CDATA[{ics}]]></c:calendar-data></d:prop></d:propstat></d:response></d:multistatus>"
    ).encode()


def _event_ics(uid: str, start: datetime, extra: list[str] | None = None) -> str:
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VTIMEZONE",
            "TZID:Europe/Paris",
            "BEGIN:STANDARD",
            "DTSTART:19701025T030000",
            "TZOFFSETFROM:+0200",
            "TZOFFSETTO:+0100",
            "END:STANDARD",
            "END:VTIMEZONE",
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}",
            f"DTEND:{(start + timedelta(hours=1)).strftime('%Y%m%dT%H%M%SZ')}",
            "SUMMARY:Dentist",
            *(extra or []),
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


class CalendarEditPreservationTests(unittest.TestCase):
    def test_title_edit_keeps_notes_location_reminders_attendees_and_timezones(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, href = _connected(tmp, "owner-keep")
            start = datetime.now(UTC).replace(microsecond=0) + timedelta(days=2)
            ics = _event_ics(
                "keep-id",
                start,
                [
                    "DESCRIPTION:Bring the insurance card",
                    "LOCATION:12 Main Street",
                    "ORGANIZER:mailto:alice@example.test",
                    "ATTENDEE;CN=Bob:mailto:bob@example.test",
                    "X-CUSTOM:kept",
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    "DESCRIPTION:Reminder",
                    "TRIGGER:-PT30M",
                    "END:VALARM",
                ],
            )
            with patch(
                "ctl.calendars.nextcloud_calendar.httpx.request",
                return_value=httpx.Response(207, content=_multistatus(href, "keep-id", ics)),
            ):
                listed = events("owner-keep", paths)["events"][0]
            replies = [
                httpx.Response(200, content=ics.encode(), headers={"ETag": '"one"'}),
                httpx.Response(204),
            ]
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=replies) as request:
                update_event(
                    "owner-keep",
                    listed["id"],
                    {
                        "title": "Dentist (moved)",
                        "start": (start + timedelta(hours=2)).isoformat(),
                        "end": (start + timedelta(hours=3)).isoformat(),
                        "all_day": False,
                        "revision": listed["revision"],
                    },
                    paths,
                )
            put = request.call_args_list[1]
            body = put.kwargs["content"].decode()
            self.assertEqual(put.kwargs["headers"]["If-Match"], '"one"')
            for kept in (
                "Bring the insurance card",
                "12 Main Street",
                "ATTENDEE;CN=Bob",
                "ORGANIZER",
                "BEGIN:VALARM",
                "TRIGGER:-PT30M",
                "BEGIN:VTIMEZONE",
                "X-CUSTOM:kept",
            ):
                self.assertIn(kept, body)
            self.assertIn("SUMMARY:Dentist (moved)", body)
            self.assertIn("SEQUENCE:1", body)
            self.assertEqual(body.count("SUMMARY:"), 1)

    def test_edit_refuses_when_the_event_changed_since_it_was_shown(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, href = _connected(tmp, "owner-race")
            start = datetime.now(UTC) + timedelta(days=2)
            ics = _event_ics("race-id", start)
            with patch(
                "ctl.calendars.nextcloud_calendar.httpx.request",
                return_value=httpx.Response(207, content=_multistatus(href, "race-id", ics)),
            ):
                listed = events("owner-race", paths)["events"][0]
            newer = httpx.Response(200, content=ics.encode(), headers={"ETag": '"two"'})
            with (
                patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=newer) as request,
                self.assertRaisesRegex(CalendarError, "changed in another"),
            ):
                update_event(
                    "owner-race",
                    listed["id"],
                    {
                        "title": "x",
                        "start": start.isoformat(),
                        "end": (start + timedelta(hours=1)).isoformat(),
                        "revision": listed["revision"],
                    },
                    paths,
                )
            self.assertEqual([call.args[0] for call in request.call_args_list], ["GET"])


class CalendarCacheTests(unittest.TestCase):
    def test_home_preview_does_not_hide_month_events_from_editing(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, href = _connected(tmp, "owner-views")
            far = datetime.now(UTC).replace(microsecond=0) + timedelta(days=45)
            far_ics = _event_ics("far-id", far)
            month_start = far - timedelta(days=10)
            with patch(
                "ctl.calendars.nextcloud_calendar.httpx.request",
                return_value=httpx.Response(207, content=_multistatus(href, "far-id", far_ics)),
            ):
                month = events("owner-views", paths, start=month_start, end=month_start + timedelta(days=30), limit=100)
            empty = b'<d:multistatus xmlns:d="DAV:"></d:multistatus>'
            with patch(
                "ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(207, content=empty)
            ):
                events("owner-views", paths)  # Home preview: next 30 days only
            # The month view is served from cache again; its event must still be editable.
            events("owner-views", paths, start=month_start, end=month_start + timedelta(days=30), limit=100)
            listed = month["events"][0]
            replies = [httpx.Response(200, content=far_ics.encode(), headers={"ETag": '"one"'}), httpx.Response(204)]
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=replies):
                result = update_event(
                    "owner-views",
                    listed["id"],
                    {
                        "title": "Later",
                        "start": far.isoformat(),
                        "end": (far + timedelta(hours=1)).isoformat(),
                        "revision": listed["revision"],
                    },
                    paths,
                )
        self.assertTrue(result["ok"])

    def test_expired_and_excess_ranges_are_evicted(self):
        from ctl.calendars import nextcloud_calendar

        now = datetime.now(UTC)
        nextcloud_calendar._CACHE.clear()
        for index in range(nextcloud_calendar._MAX_RANGES + 10):
            nextcloud_calendar._CACHE[f"o:{index}"] = (now - timedelta(seconds=index), {}, {})
        nextcloud_calendar._CACHE["o:old"] = (now - timedelta(hours=1), {}, {})
        nextcloud_calendar._prune_ranges(now)
        self.assertLessEqual(len(nextcloud_calendar._CACHE), nextcloud_calendar._MAX_RANGES)
        self.assertNotIn("o:old", nextcloud_calendar._CACHE)
        self.assertIn("o:0", nextcloud_calendar._CACHE)
        nextcloud_calendar._CACHE.clear()


if __name__ == "__main__":
    unittest.main()


TIMED = {"title": "Dentist", "start": "2026-10-05T15:00:00+00:00", "end": "2026-10-05T16:00:00+00:00"}
HREF = "/remote.php/dav/calendars/alice/personal/"


def _connect_owner(owner: str, paths: RuntimePaths) -> None:
    state = ControlState(paths.runtime / "mu3lab.db")
    state.set_calendar_connection(owner, "al•••e", [{"id": "c", "name": "Personal", "href": HREF}], "c")
    calendar_secrets.save(owner, "alice", "secret", paths)


def _export_response(*items: tuple[str, str]) -> httpx.Response:
    body = "".join(
        f"<d:response><d:href>{HREF}{name}</d:href><d:propstat><d:prop><c:calendar-data>{ics}</c:calendar-data></d:prop></d:propstat></d:response>"
        for name, ics in items
    )
    xml = f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">{body}</d:multistatus>'
    return httpx.Response(207, content=xml.encode())


PHONE_EVENT = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:phone-1
SUMMARY:Piano lesson
DTSTART:20261007T220000Z
DTEND:20261007T230000Z
DESCRIPTION:Bring the blue book
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
END:VALARM
END:VEVENT
END:VCALENDAR
"""

WEEKLY = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:weekly-1
SUMMARY:Bins out
DTSTART:20261001T190000Z
DTEND:20261001T191500Z
RRULE:FREQ=WEEKLY
END:VEVENT
END:VCALENDAR
"""


class LocalCalendarTests(unittest.TestCase):
    RANGE = (datetime(2026, 10, 1, tzinfo=UTC), datetime(2026, 11, 1, tzinfo=UTC))

    def test_events_are_encrypted_owner_scoped_and_filtered_by_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            created = local_calendar.create_event("owner-a", TIMED, paths)
            self.assertTrue(created["id"].startswith(local_calendar.ID_PREFIX))
            holiday = {"title": "Holiday", "start": "2026-12-24", "end": "2026-12-26", "all_day": True}
            local_calendar.create_event("owner-a", holiday, paths)
            self.assertNotIn(b"Dentist", (paths.state / "mu3lab.db").read_bytes())
            rows = local_calendar.list_events("owner-a", *self.RANGE, 100, paths)
            self.assertEqual([row["title"] for row in rows], ["Dentist"])
            self.assertTrue(rows[0]["editable"])
            self.assertEqual(local_calendar.list_events("owner-b", *self.RANGE, 100, paths), [])
            result = local_calendar.events(
                "owner-a", start=self.RANGE[0], end=self.RANGE[1], limit=5, nextcloud_ready=False, paths=paths
            )
            self.assertEqual(result["state"], "local")

    def test_update_and_delete_require_the_current_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            event_id = local_calendar.create_event("owner", TIMED | {"notes": "Bring forms"}, paths)["id"]
            revision = local_calendar.list_events("owner", *self.RANGE, 100, paths)[0]["revision"]
            with self.assertRaises(CalendarError) as stale:
                local_calendar.update_event("owner", event_id, TIMED | {"revision": "old"}, paths)
            self.assertEqual(stale.exception.state, "event_changed")
            moved = TIMED | {"title": "Dentist (moved)", "revision": revision}
            local_calendar.update_event("owner", event_id, moved, paths)
            row = local_calendar.list_events("owner", *self.RANGE, 100, paths)[0]
            self.assertEqual(row["title"], "Dentist (moved)")
            with self.assertRaises(CalendarError):
                local_calendar.delete_event("owner", event_id, revision, paths)
            local_calendar.delete_event("owner", event_id, row["revision"], paths)
            self.assertFalse(local_calendar.has_events("owner", paths))

    def test_connecting_nextcloud_moves_local_events_without_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            _connect_owner("owner", paths)
            for title in ("First", "Second", "Third"):
                local_calendar.create_event("owner", TIMED | {"title": title}, paths)
            # One upload already landed earlier (412, and Nextcloud holds that exact version); the third fails.
            responses = iter([412, 201, 503])
            sent: list[bytes] = []

            def dav(method, _url, **kwargs):
                if method == "GET":
                    return httpx.Response(200, content=sent[0], headers={"ETag": '"v1"'})
                sent.append(kwargs["content"])
                return httpx.Response(next(responses))

            with patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=dav) as request:
                self.assertEqual(local_calendar.push_to_nextcloud("owner", paths)["moved"], 2)
            first = request.call_args_list[0]
            self.assertEqual(first.args[0], "PUT")
            self.assertIn(HREF, first.args[1])
            self.assertEqual(first.kwargs["headers"]["If-None-Match"], "*")
            self.assertEqual(request.call_args_list[1].args[0], "GET")
            failed = sent[2]
            remaining = local_calendar.list_events("owner", *self.RANGE, 100, paths)
            self.assertEqual(len(remaining), 1)
            self.assertIn(f"SUMMARY:{remaining[0]['title']}".encode(), failed)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(201)):
                self.assertEqual(local_calendar.push_to_nextcloud("owner", paths)["moved"], 1)
            self.assertFalse(local_calendar.has_events("owner", paths))

    def test_an_edit_made_after_a_lost_upload_is_kept_as_a_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            _connect_owner("owner", paths)
            event_id = local_calendar.create_event("owner", TIMED, paths)["id"]
            first = local_calendar._load("owner", paths)["events"][event_id]["ics"].encode()
            revision = local_calendar.list_events("owner", *self.RANGE, 100, paths)[0]["revision"]
            local_calendar.update_event(
                "owner", event_id, TIMED | {"title": "Dentist (moved)", "revision": revision}, paths
            )

            def dav(method, _url, **_kwargs):
                # Nextcloud took the first upload, but its answer never arrived.
                return (
                    httpx.Response(200, content=first, headers={"ETag": '"v1"'})
                    if method == "GET"
                    else httpx.Response(412)
                )

            with patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=dav):
                report = local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual((report["moved"], report["conflicts"]), (0, ["Dentist (moved)"]))
            kept = local_calendar._load("owner", paths)["events"][event_id]
            self.assertIn("SUMMARY:Dentist (moved)", kept["ics"])
            self.assertEqual((kept["conflict"], kept["etag"]), (local_calendar.UPLOAD_UNCONFIRMED, '"v1"'))

    def test_disconnecting_copies_events_back_to_mu3lab(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            _connect_owner("owner", paths)
            export = _export_response(("phone-1.ics", PHONE_EVENT), ("weekly-1.ics", WEEKLY))
            with (
                patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=export) as report,
                patch("ctl.calendars.nextcloud_calendar.httpx.delete", return_value=httpx.Response(200)),
            ):
                result = disconnect("owner", paths)
            self.assertEqual(result["warning"], "")
            self.assertEqual(report.call_args.args[0], "REPORT")
            self.assertIsNone(ControlState(paths.runtime / "mu3lab.db").calendar_connection("owner"))
            rows = local_calendar.list_events("owner", *self.RANGE, 100, paths)
            self.assertEqual([row["title"] for row in rows if row["title"] == "Bins out"], ["Bins out"] * 5)
            piano = next(row for row in rows if row["title"] == "Piano lesson")
            self.assertTrue(piano["editable"])
            self.assertFalse(next(row for row in rows if row["title"] == "Bins out")["editable"])

    def test_disconnecting_while_nextcloud_is_down_still_disconnects_with_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            _connect_owner("owner", paths)
            with (
                patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=httpx.ConnectError("down")),
                patch("ctl.calendars.nextcloud_calendar.httpx.delete", side_effect=httpx.ConnectError("down")),
            ):
                result = disconnect("owner", paths)
            self.assertIn("could not be copied", result["warning"])
            self.assertIsNone(ControlState(paths.runtime / "mu3lab.db").calendar_connection("owner"))

    def test_copied_events_go_back_unchanged_and_local_edits_and_deletes_follow(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            local_calendar.import_from_nextcloud(
                "owner",
                [
                    {"href": "phone-1.ics", "ics": PHONE_EVENT, "etag": '"v1"'},
                    {"href": "weekly-1.ics", "ics": WEEKLY},
                    {
                        "href": "gone.ics",
                        "ics": PHONE_EVENT.replace("phone-1", "gone").replace("Piano", "Old"),
                        "etag": '"v1"',
                    },
                ],
                paths,
            )
            rows = local_calendar.list_events("owner", *self.RANGE, 100, paths)
            piano = next(row for row in rows if row["title"] == "Piano lesson")
            old = next(row for row in rows if row["title"] == "Old lesson")
            edit = {"title": "Piano (moved)", "start": "2026-10-08T22:00:00Z", "end": "2026-10-08T23:00:00Z"}
            local_calendar.update_event("owner", piano["id"], edit | {"revision": piano["revision"]}, paths)
            local_calendar.delete_event("owner", old["id"], old["revision"], paths)
            with self.assertRaises(CalendarError):
                bins = next(row for row in rows if row["title"] == "Bins out")
                local_calendar.update_event("owner", bins["id"], edit | {"revision": "x"}, paths)
            _connect_owner("owner", paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(204)) as request:
                self.assertEqual(local_calendar.push_to_nextcloud("owner", paths)["moved"], 3)
            calls = {call.args[1].rsplit("/", 1)[-1]: call for call in request.call_args_list}
            self.assertEqual(calls["gone.ics"].args[0], "DELETE")
            moved = calls["phone-1.ics"]
            self.assertNotIn("If-None-Match", moved.kwargs["headers"])
            self.assertIn(b"SUMMARY:Piano (moved)", moved.kwargs["content"])
            # The edit keeps the notes and reminder that came from the phone.
            self.assertIn(b"Bring the blue book", moved.kwargs["content"])
            self.assertIn(b"BEGIN:VALARM", moved.kwargs["content"])
            self.assertEqual(calls["weekly-1.ics"].kwargs["headers"]["If-None-Match"], "*")
            self.assertIn(b"RRULE:FREQ=WEEKLY", calls["weekly-1.ics"].kwargs["content"])
            self.assertFalse(local_calendar.has_events("owner", paths))


def _export_with_versions(*items: tuple[str, str, str]) -> httpx.Response:
    body = "".join(
        f"<d:response><d:href>{HREF}{name}</d:href><d:propstat><d:prop><d:getetag>{etag}</d:getetag>"
        f"<c:calendar-data>{ics}</c:calendar-data></d:prop></d:propstat></d:response>"
        for name, ics, etag in items
    )
    xml = f'<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">{body}</d:multistatus>'
    return httpx.Response(207, content=xml.encode())


class SyncSafetyTests(unittest.TestCase):
    """R19: syncing never overwrites or deletes what someone changed in Nextcloud."""

    RANGE = LocalCalendarTests.RANGE

    def copied(self, paths: RuntimePaths) -> dict:
        """Disconnect with the phone's event copied (version "v1"), then reconnect."""
        _connect_owner("owner", paths)
        with (
            patch(
                "ctl.calendars.nextcloud_calendar.httpx.request",
                return_value=_export_with_versions(("phone-1.ics", PHONE_EVENT, '"v1"')),
            ),
            patch("ctl.calendars.nextcloud_calendar.httpx.delete", return_value=httpx.Response(200)),
        ):
            disconnect("owner", paths)
        row = local_calendar.list_events("owner", *self.RANGE, 100, paths)[0]
        _connect_owner("owner", paths)
        return row

    def test_a_legacy_edit_without_an_etag_cannot_overwrite_nextcloud(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            row = self.copied(paths)
            bucket = local_calendar._load("owner", paths)
            bucket["events"][row["id"]]["etag"] = ""
            bucket["events"][row["id"]]["modified"] = True
            local_calendar._save("owner", bucket, paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request") as request:
                report = local_calendar.push_to_nextcloud("owner", paths)
            request.assert_not_called()
            self.assertTrue(report["conflicts"])
            self.assertTrue(local_calendar.has_events("owner", paths))

    def test_conflict_resolution_preserves_local_edit_when_remote_changes_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            row = self.copied(paths)
            bucket = local_calendar._load("owner", paths)
            bucket["events"][row["id"]]["conflict"] = local_calendar.CHANGED_IN_NEXTCLOUD
            local_calendar._save("owner", bucket, paths)
            with (
                patch(
                    "ctl.calendars.nextcloud_calendar.httpx.request",
                    side_effect=[httpx.Response(200, headers={"ETag": '"latest"'}), httpx.Response(412)],
                ) as request,
                self.assertRaises(CalendarError),
            ):
                local_calendar.resolve_conflict("owner", row["id"], "mine", paths)
            self.assertEqual(request.call_args.kwargs["headers"]["If-Match"], '"latest"')
            self.assertTrue(local_calendar.has_events("owner", paths))

    def test_the_copy_keeps_each_events_nextcloud_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            row = self.copied(paths)
            edit = {"title": "Piano (moved)", "start": "2026-10-08T22:00:00Z", "end": "2026-10-08T23:00:00Z"}
            local_calendar.update_event("owner", row["id"], edit | {"revision": row["revision"]}, paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(204)) as request:
                report = local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual(report, {"moved": 1, "conflicts": [], "kept": []})
            self.assertEqual(request.call_args.kwargs["headers"]["If-Match"], '"v1"')

    def test_an_edit_that_meets_a_change_in_nextcloud_is_kept_as_a_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            row = self.copied(paths)
            edit = {"title": "Piano (moved)", "start": "2026-10-08T22:00:00Z", "end": "2026-10-08T23:00:00Z"}
            local_calendar.update_event("owner", row["id"], edit | {"revision": row["revision"]}, paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(412)):
                report = local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual(report["conflicts"], ["Piano (moved)"])
            kept = local_calendar.list_events("owner", *self.RANGE, 100, paths)[0]
            self.assertIn("also changed in Nextcloud", kept["conflict"])
            # It waits for the person's choice: later syncs leave it alone.
            self.assertFalse(local_calendar.pending_upload("owner", paths))
            with patch("ctl.calendars.nextcloud_calendar.httpx.request") as request:
                local_calendar.push_to_nextcloud("owner", paths)
            request.assert_not_called()
            # Keep mine: use the current remote version, refusing a concurrent change.
            with patch(
                "ctl.calendars.nextcloud_calendar.httpx.request",
                side_effect=[httpx.Response(200, headers={"ETag": '"v2"'}), httpx.Response(204)],
            ) as request:
                local_calendar.resolve_conflict("owner", kept["id"], "mine", paths)
            self.assertEqual(request.call_args.kwargs["headers"]["If-Match"], '"v2"')
            self.assertIn(b"SUMMARY:Piano (moved)", request.call_args.kwargs["content"])
            self.assertFalse(local_calendar.has_events("owner", paths))

    def test_choosing_nextclouds_version_drops_the_local_edit_without_sending_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            row = self.copied(paths)
            edit = {"title": "Mine", "start": "2026-10-08T22:00:00Z", "end": "2026-10-08T23:00:00Z"}
            local_calendar.update_event("owner", row["id"], edit | {"revision": row["revision"]}, paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(404)):
                report = local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual(report["conflicts"], ["Mine"])
            conflict = local_calendar.list_events("owner", *self.RANGE, 100, paths)[0]["conflict"]
            self.assertIn("deleted in Nextcloud", conflict)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request") as request:
                local_calendar.resolve_conflict("owner", row["id"], "server", paths)
            request.assert_not_called()
            self.assertFalse(local_calendar.has_events("owner", paths))

    def test_a_deletion_never_removes_an_event_changed_in_nextcloud_since(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            row = self.copied(paths)
            local_calendar.delete_event("owner", row["id"], row["revision"], paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(412)) as request:
                report = local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual(request.call_args.args[0], "DELETE")
            self.assertEqual(request.call_args.kwargs["headers"]["If-Match"], '"v1"')
            self.assertEqual(report, {"moved": 0, "conflicts": [], "kept": ["Piano lesson"]})
            self.assertFalse(local_calendar.has_events("owner", paths))

    def test_a_failed_sync_keeps_everything_for_the_next_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            _connect_owner("owner", paths)
            local_calendar.create_event("owner", TIMED, paths)
            with (
                patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=httpx.ConnectError("down")),
                self.assertRaises(CalendarError),
            ):
                local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual(len(local_calendar.list_events("owner", *self.RANGE, 100, paths)), 1)

    def test_one_persons_sync_never_holds_up_anothers_calendar(self):
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            _connect_owner("slow", paths)
            local_calendar.create_event("slow", TIMED, paths)
            started, release = threading.Event(), threading.Event()

            def hanging(*_args, **_kwargs):
                started.set()
                release.wait(10)
                return httpx.Response(201)

            with patch("ctl.calendars.nextcloud_calendar.httpx.request", side_effect=hanging):
                worker = threading.Thread(target=local_calendar.push_to_nextcloud, args=("slow", paths))
                worker.start()
                self.assertTrue(started.wait(5))
                finished = threading.Event()

                def other():
                    local_calendar.create_event("other", TIMED, paths)
                    finished.set()

                threading.Thread(target=other).start()
                self.assertTrue(finished.wait(5), "another person's calendar waited on a slow sync")
                release.set()
                worker.join(5)

    def test_older_stores_with_bare_deletions_preserve_remote_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            from ctl.store.secrets import SecretStore

            SecretStore(paths).put("local-calendar", "owner", {"events": {}, "deleted": ["old.ics"]})
            _connect_owner("owner", paths)
            with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(204)) as request:
                report = local_calendar.push_to_nextcloud("owner", paths)
            self.assertEqual(report["moved"], 0)
            self.assertEqual(report["kept"], ["old.ics"])
            request.assert_not_called()


class CalendarApiTests(unittest.TestCase):
    """Reading the calendar makes no change anywhere; syncing is an explicit, protected request."""

    MUTATION: ClassVar[dict[str, str]] = {
        "host": "host.ts.net",
        "origin": "https://host.ts.net",
        "x-mu3lab-csrf": "bound-token",
    }

    def setUp(self):
        from fastapi.testclient import TestClient

        from ctl.api import create_app
        from tests.test_app_security import OPERATOR, PROXY_TOKEN

        for target, value in (
            ("ctl.api.security.ingress_token", PROXY_TOKEN),
            ("ctl.api.security.csrf_token", "bound-token"),
            ("ctl.api.routes.calendar.readiness", "ready"),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.headers = OPERATOR
        self.client = TestClient(create_app(), base_url="https://host.ts.net")
        self.paths = RuntimePaths()
        self.owner = OPERATOR["x-authentik-uid"]
        self.addCleanup(lambda: SecretStoreCleanup.clear(self.owner, self.paths))
        _connect_owner(self.owner, self.paths)
        local_calendar.create_event(self.owner, TIMED | {"start": "2026-10-05T15:00:00+00:00"}, self.paths)

    def connected(self):
        return patch(
            "ctl.api.routes.calendar.calendar.events",
            return_value={"ok": True, "state": "connected", "events": []},
        )

    def test_reading_the_calendar_sends_nothing_to_nextcloud(self):
        with self.connected(), patch("ctl.calendars.nextcloud_calendar.httpx.request") as dav:
            response = self.client.get(
                "/api/v1/calendar/events",
                params={"start": "2026-10-01T00:00:00Z", "end": "2026-11-01T00:00:00Z"},
                headers=self.headers,
            )
        self.assertEqual(response.status_code, 200, response.text)
        dav.assert_not_called()
        body = response.json()
        self.assertTrue(body["pending_upload"])
        self.assertEqual([event["title"] for event in body["events"]], ["Dentist"])
        self.assertTrue(local_calendar.has_events(self.owner, self.paths))

    def test_syncing_sends_the_events_and_needs_the_same_site_check(self):
        refused = self.client.post("/api/v1/calendar/sync", headers=self.headers)
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(refused.json().get("code"), "csrf_failed")
        with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=httpx.Response(201)):
            response = self.client.post("/api/v1/calendar/sync", headers=self.headers | self.MUTATION)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["moved"], 1)
        self.assertFalse(local_calendar.has_events(self.owner, self.paths))


class OfflineCopyTests(unittest.TestCase):
    """While Nextcloud is off, the calendar shows its last copy and takes new events for later."""

    def read_once(self, owner: str, tmp: str) -> tuple[RuntimePaths, datetime]:
        paths, href = _connected(tmp, owner)
        when = datetime.now(UTC).replace(microsecond=0) + timedelta(days=2)
        reply = httpx.Response(207, content=_multistatus(href, "kept-id", _event_ics("kept-id", when)))
        with patch("ctl.calendars.nextcloud_calendar.httpx.request", return_value=reply) as request:
            events(owner, paths, limit=10)
            events(owner, paths, start=when - timedelta(days=1), end=when + timedelta(days=1), limit=10)
        # One read of each range, and one copy: the second read is within 15 minutes of the first.
        self.assertEqual(request.call_count, 3)
        return paths, when

    def test_a_read_keeps_a_copy_that_shows_while_nextcloud_is_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, _when = self.read_once("offline-read", tmp)
            shown = local_calendar.offline_events("offline-read", start=None, end=None, limit=10, paths=paths)
        assert shown is not None
        self.assertEqual(shown["state"], "offline")
        self.assertEqual(shown["calendar"]["name"], "Personal")
        self.assertEqual([(item["title"], item["editable"]) for item in shown["events"]], [("Dentist", False)])

    def test_an_event_added_while_off_shows_beside_the_copy_and_waits_to_be_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, when = self.read_once("offline-add", tmp)
            later = when + timedelta(hours=3)
            local_calendar.create_event(
                "offline-add",
                {"title": "Haircut", "start": later.isoformat(), "end": (later + timedelta(hours=1)).isoformat()},
                paths,
            )
            shown = local_calendar.offline_events("offline-add", start=None, end=None, limit=10, paths=paths)
            waiting = local_calendar.pending_upload("offline-add", paths)
        assert shown is not None
        self.assertEqual(
            [(item["title"], item["editable"]) for item in shown["events"]], [("Dentist", False), ("Haircut", True)]
        )
        self.assertTrue(waiting)

    def test_no_copy_until_a_read_has_reached_nextcloud(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, _href = _connected(tmp, "offline-none")
            self.assertIsNone(
                local_calendar.offline_events("offline-none", start=None, end=None, limit=10, paths=paths)
            )

    def test_deleting_someone_for_good_forgets_their_calendar_on_mu3lab(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, _when = self.read_once("offline-gone", tmp)
            local_calendar.create_event("offline-gone", TIMED, paths)
            local_calendar.forget("offline-gone", paths)
            self.assertIsNone(
                local_calendar.offline_events("offline-gone", start=None, end=None, limit=10, paths=paths)
            )
            self.assertFalse(local_calendar.has_events("offline-gone", paths))
            self.assertIsNone(calendar_secrets.get("offline-gone", paths))
            self.assertIsNone(ControlState(paths.runtime / "mu3lab.db").calendar_connection("offline-gone"))


class SecretStoreCleanup:
    @staticmethod
    def clear(owner: str, paths: RuntimePaths) -> None:
        from ctl.store.secrets import SecretStore

        SecretStore(paths).delete("local-calendar", owner)
        local_calendar.forget_mirror(owner, paths)
        state = ControlState(paths.runtime / "mu3lab.db")
        state.delete_calendar_connection(owner)
        calendar_secrets.delete(owner, paths)
