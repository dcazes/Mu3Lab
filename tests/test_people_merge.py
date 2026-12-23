"""Sign-in's people from two machines that changed apart (plan 16.16)."""

from __future__ import annotations

import copy
import unittest
from typing import Any

from ctl.machines import people_merge
from ctl.machines.people_merge import STATIC

TOTP = "authentik_stages_authenticator_totp_totpdevice"
START, EARLY, LATE = "2026-12-01T10:00:00", "2026-12-02T10:00:00", "2026-12-03T10:00:00"


def person(number: int, name: str, **values: Any) -> dict[str, Any]:
    return {
        "id": number,
        "uuid": f"uuid-{name}",
        "username": name,
        "name": name.title(),
        "email": f"{name}@example.test",
        "password": "start",
        "password_change_date": START,
        "last_updated": START,
        "is_active": True,
        "type": "internal",
        **values,
    }


def document(*users: dict[str, Any], members: tuple[tuple[int, str], ...] = ()) -> dict[str, Any]:
    return {
        "users": list(users),
        "groups": [{"group_uuid": f"g-{name}", "name": name} for name in ("admins", "family")],
        "members": [{"id": i, "user_id": user, "group_id": f"g-{group}"} for i, (user, group) in enumerate(members)],
        "codes": [],
        **{table: [] for table in people_merge.DEVICES},
    }


class PeopleMergeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = document(person(5, "ana"), person(6, "ben"), members=((5, "admins"), (6, "family")))
        self.ours, self.theirs = copy.deepcopy(self.base), copy.deepcopy(self.base)

    def merge(self, base: bool = True) -> people_merge.Merged:
        return people_merge.merge(self.base if base else None, self.ours, self.theirs)

    def test_nothing_changed_is_nothing_to_do(self) -> None:
        self.theirs["users"][0]["last_updated"] = LATE  # they only signed in
        self.assertFalse(self.merge())
        self.assertFalse(self.merge(base=False))

    def test_a_person_added_there_comes_with_groups_and_keeps_the_number_when_it_is_free(self) -> None:
        self.theirs["users"].append(person(7, "cleo"))
        self.theirs["members"].append({"id": 9, "user_id": 7, "group_id": "g-family"})
        self.theirs[TOTP].append({"id": 1, "user_id": 7, "key": "k"})
        found = self.merge()
        self.assertEqual([user["id"] for user in found.add_users], [7])
        self.assertEqual(found.join, [(7, "g-family")])
        self.assertEqual(found.add_devices[0][:2], (TOTP, 7))
        self.ours["users"].append(person(7, "dan"))
        self.assertEqual([user["id"] for user in self.merge().add_users], [8])

    def test_a_password_comes_from_the_side_that_changed_it_and_from_the_newer_when_both_did(self) -> None:
        self.theirs["users"][0] |= {"password": "theirs", "password_change_date": EARLY}
        found = self.merge()
        self.assertEqual((found.change_users[5]["password"], found.told), ("theirs", []))
        self.ours["users"][0] |= {"password": "ours", "password_change_date": LATE}
        found = self.merge()
        self.assertNotIn(5, found.change_users)
        self.assertIn("ana's password", found.told[0])
        self.assertNotIn("theirs", " ".join(found.told))

    def test_someone_switched_off_or_removed_there_can_not_sign_in_here(self) -> None:
        self.theirs["users"][0]["is_active"] = False
        self.assertEqual(self.merge().change_users[5], {"is_active": False})
        self.assertEqual(self.merge(base=False).change_users[5], {"is_active": False})
        self.theirs = document(person(5, "ana"), members=((5, "admins"),))
        found = self.merge()
        self.assertEqual((found.change_users, found.leave), ({6: {"is_active": False}}, [(6, "g-family")]))
        self.assertFalse(self.merge(base=False).change_users)  # it may as well have been added here

    def test_someone_removed_here_does_not_come_back(self) -> None:
        self.ours = document(person(5, "ana"), members=((5, "admins"),))
        self.assertFalse(self.merge().add_users)

    def test_someone_switched_off_here_is_not_switched_on_by_the_other_side(self) -> None:
        self.ours["users"][0]["is_active"] = False
        self.assertFalse(self.merge().change_users)
        self.assertFalse(self.merge(base=False).change_users)

    def test_groups_take_both_sides_changes_and_without_a_start_ours_stay(self) -> None:
        self.theirs["members"] = [{"id": 1, "user_id": 5, "group_id": "g-family"}]
        found = self.merge()
        self.assertEqual((found.join, found.leave), ([(5, "g-family")], [(5, "g-admins"), (6, "g-family")]))
        found = self.merge(base=False)
        self.assertEqual((found.join, found.leave), ([], []))
        self.assertIn("ana's groups", found.told[0])

    def test_the_same_name_added_on_both_keeps_the_account_here(self) -> None:
        self.ours["users"].append(person(7, "cleo", uuid="one"))
        self.theirs["users"].append(person(7, "cleo", uuid="two"))
        found = self.merge()
        self.assertFalse(found.add_users)
        self.assertIn("cleo", found.told[0])

    def test_recovery_codes_travel_with_their_device(self) -> None:
        self.theirs[STATIC].append({"id": 3, "user_id": 5, "created": EARLY})
        self.theirs["codes"].append({"id": 1, "device_id": 3, "token": "it's"})
        text = people_merge.sql(self.merge())
        self.assertIn("'it''s'", text)
        self.assertTrue(text.startswith("BEGIN;") and text.rstrip().endswith("COMMIT;"))


if __name__ == "__main__":
    unittest.main()
