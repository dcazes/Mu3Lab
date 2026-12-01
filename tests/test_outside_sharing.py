"""Sharing outside the household: the list of outside people, end dates, and the Tailscale rule check."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

from ctl.host.runtime import RuntimePaths
from ctl.sharing import nextcloud_shares, outside_sharing, tailscale_share
from ctl.sharing.nextcloud_shares import SharingError
from ctl.store import records


class OutsidePeopleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.paths = RuntimePaths(Path(temporary.name))
        self.paths.state.mkdir(parents=True, exist_ok=True)
        patcher = patch.object(tailscale_share, "connected", return_value=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_adding_needs_a_name_and_an_offered_length(self):
        with self.assertRaises(SharingError):
            outside_sharing.add_person("  ", 7, "owner", self.paths)
        with self.assertRaises(SharingError):
            outside_sharing.add_person("Sam", 3, "owner", self.paths)

    def test_adding_needs_tailscale_connected(self):
        with patch.object(tailscale_share, "connected", return_value=False), self.assertRaises(SharingError):
            outside_sharing.add_person("Sam", 7, "owner", self.paths)

    def test_a_new_person_waits_for_their_invite_then_shows_its_state(self):
        person = outside_sharing.add_person("Sam  Lee", 7, "owner", self.paths)
        self.assertEqual(person["name"], "Sam Lee")
        listed = outside_sharing.list_people("uid-1", False, self.paths, refresh=False)
        self.assertEqual([item["state"] for item in listed], ["needs_invite"])
        self.assertNotIn("links_total", listed[0])
        invite = {"id": "12", "url": "https://login.tailscale.com/admin/invite/x", "accepted_by": "", "created": ""}
        with patch.object(tailscale_share, "newest_unclaimed", return_value=invite) as newest:
            self.assertEqual(outside_sharing.find_invite(person["id"], self.paths), invite)
        self.assertEqual(newest.call_args.kwargs["after"], person["created"])
        listed = outside_sharing.list_people("uid-1", True, self.paths, refresh=False)
        self.assertEqual(listed[0]["state"], "waiting")
        self.assertEqual(listed[0]["invite_url"], invite["url"])
        self.assertEqual(listed[0]["links_total"], 0)

    def test_no_end_date_never_expires(self):
        person = outside_sharing.add_person("Sam", 0, "owner", self.paths)
        self.assertEqual(person["expires_at"], "")
        self.assertFalse(outside_sharing.expired(person))

    def test_expiry_withdraws_the_share_and_stops_their_links_only(self):
        person = outside_sharing.add_person("Sam", 1, "owner", self.paths)
        other = outside_sharing.add_person("Alex", 7, "owner", self.paths)
        people = records.get(outside_sharing.SCOPE, outside_sharing.PEOPLE, self.paths)
        people[person["id"]]["expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        people[person["id"]]["invite"] = {"id": "12", "url": "u", "accepted_by": "sam@example.com", "created": ""}
        records.put(outside_sharing.SCOPE, outside_sharing.PEOPLE, people, self.paths)
        links = {
            "uid-1:5": {
                "id": "5",
                "owner_uid": "uid-1",
                "owner_username": "dak",
                "person_id": person["id"],
                "name": "a",
            },
            "uid-1:6": {
                "id": "6",
                "owner_uid": "uid-1",
                "owner_username": "dak",
                "person_id": other["id"],
                "name": "b",
            },
        }
        records.put(outside_sharing.SCOPE, outside_sharing.LINKS, links, self.paths)

        class Session:
            deleted: ClassVar[list[str]] = []

            def __init__(self, *_args):
                pass

            def delete_link(self, share_id):
                Session.deleted.append(share_id)

        with (
            patch.object(tailscale_share, "withdraw") as withdraw,
            patch.object(nextcloud_shares, "Session", Session),
        ):
            self.assertEqual(outside_sharing.expire(lambda _line: None, self.paths), 1)
        withdraw.assert_called_once_with("12")
        self.assertEqual(Session.deleted, ["5"])
        self.assertEqual(list(records.get(outside_sharing.SCOPE, outside_sharing.LINKS, self.paths)), ["uid-1:6"])
        left = records.get(outside_sharing.SCOPE, outside_sharing.PEOPLE, self.paths)
        self.assertEqual(list(left), [other["id"]])

    def test_link_end_date_covers_the_whole_last_day(self):
        self.assertEqual(outside_sharing._link_date("2026-12-05T14:00:00+00:00"), "2026-12-06")
        self.assertEqual(outside_sharing._link_date(""), "")


class PathTests(unittest.TestCase):
    def test_paths_stay_inside_the_persons_files(self):
        self.assertEqual(nextcloud_shares.clean_path("/Photos/2026/"), "Photos/2026")
        self.assertEqual(nextcloud_shares.clean_path(""), "")
        for bad in ("../etc", "Photos/../../x", "a//b", "a/./b"):
            with self.assertRaises(SharingError):
                nextcloud_shares.clean_path(bad)


class UploadNameTests(unittest.TestCase):
    def test_a_name_already_in_the_folder_gets_a_number(self) -> None:
        taken = ["Report.pdf", "report (2).pdf", "notes"]
        self.assertEqual(nextcloud_shares.free_name(taken, "photo.jpg"), "photo.jpg")
        self.assertEqual(nextcloud_shares.free_name(taken, "report.PDF"), "report (3).PDF")
        self.assertEqual(nextcloud_shares.free_name(taken, "notes"), "notes (2)")
        self.assertEqual(nextcloud_shares.free_name([".env"], ".env"), ".env (2)")

    def test_names_nextcloud_cannot_save_are_refused(self) -> None:
        self.assertEqual(nextcloud_shares.clean_name("  plan.txt "), "plan.txt")
        for name in ("", "..", "a/b.txt", "a\\b.txt", "tab\there", "x" * 251):
            with self.subTest(name=name), self.assertRaises(SharingError):
                nextcloud_shares.clean_name(name)


class TailscaleRuleTests(unittest.TestCase):
    ADDRESS = "100.64.0.5"
    NEEDED: ClassVar[list[str]] = ["tcp:8453"]

    def test_default_policy_lets_shared_users_reach_everything(self):
        policy = {"grants": [{"src": ["*"], "dst": ["*"], "ip": ["*"]}]}
        self.assertEqual(tailscale_share.evaluate(policy, self.ADDRESS, self.NEEDED)["state"], "open")

    def test_the_suggested_rule_limits_them_to_nextcloud(self):
        rule = {"src": ["autogroup:shared"], "dst": [self.ADDRESS], "ip": self.NEEDED}
        policy = {"grants": [rule, {"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]}]}
        self.assertEqual(tailscale_share.evaluate(policy, self.ADDRESS, self.NEEDED)["state"], "limited")

    def test_no_rule_for_shared_users_means_nextcloud_is_missing(self):
        policy = {"grants": [{"src": ["autogroup:member"], "dst": ["*"], "ip": ["*"]}]}
        result = tailscale_share.evaluate(policy, self.ADDRESS, self.NEEDED)
        self.assertEqual((result["state"], result["missing"]), ("missing", ["tcp:8453"]))

    def test_only_links_made_since_the_person_was_added_count(self):
        self.assertTrue(tailscale_share._not_before("2026-11-28T10:00:00Z", "2026-11-28T10:00:30+00:00"))
        self.assertFalse(tailscale_share._not_before("2026-11-28T09:00:00Z", "2026-11-28T10:00:00+00:00"))
        self.assertTrue(tailscale_share._not_before("anything", ""))


if __name__ == "__main__":
    unittest.main()
