"""Members' chat looks things up in shared apps; administrators, and whom they let, may change things."""

from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ctl.chat import chat_ops, chat_rights, contextforge_ops
from ctl.host.runtime import RuntimePaths

CONNECTOR = "grocy-community"
PEOPLE = {
    "admin-uid": {"email": "owner@example.test", "operator": True},
    "kid-uid": {"email": "kid@example.test", "operator": False},
}


class Installed:
    def machines(self):
        return []

    def placements(self):
        return {}

    def app_installation(self, app_id):
        return {"state": "running"} if app_id == "grocy" else None

    def mcp_server(self, connector_id):
        return {"enabled": True, "state": "live"} if connector_id == CONNECTOR else None


def assistants(*, rights=None, readable=5, **kwargs):
    targets = {
        "ctl.chat.chat_ops.ControlState.runtime": lambda: Installed(),
        "ctl.chat.chat_ops.tailnet_dns_name": lambda: "mu3lab.example.ts.net",
        "ctl.chat.contextforge_ops.virtual_server": lambda connector: "full" if connector == CONNECTOR else "",
        "ctl.chat.contextforge_ops.read_server": lambda connector: "look-up",
        "ctl.chat.contextforge_ops.changes_team": lambda connector: "changers",
        "ctl.chat.contextforge_ops.look_up_tools": lambda connector: readable,
        "ctl.chat.contextforge_ops.person_key": lambda uid, email, connector, server, team_id="": f"{server}/{team_id}",
        "ctl.chat.contextforge.endpoint": lambda server: f"https://cf.test/servers/{server}/mcp",
        "ctl.household.people.chat_people": lambda: PEOPLE,
        "ctl.chat.chat_rights.everyone": lambda: rights or {},
        "ctl.calendars.calendar_tools.assistants": lambda uid: [],
    }
    with ExitStack() as stack:
        for target, value in targets.items():
            stack.enter_context(patch(target, side_effect=value))
        return [item for item in chat_ops.desired_assistants(gateway=True, **kwargs) if item["id"].startswith("grocy")]


class RoutingTests(unittest.TestCase):
    def test_each_person_reaches_the_server_their_rights_allow(self):
        items = {item["person"]: item for item in assistants()}
        self.assertTrue(items["owner@example.test"]["url"].endswith("/full/mcp"))
        self.assertTrue(items["kid@example.test"]["url"].endswith("/look-up/mcp"))
        self.assertIn("not change anything", items["kid@example.test"]["instructions"])
        self.assertNotIn("not change anything", items["owner@example.test"]["instructions"])
        self.assertEqual(len({item["id"] for item in items.values()}), 2)

    def test_an_administrator_can_let_a_member_change_one_app(self):
        items = {item["person"]: item for item in assistants(rights={"kid-uid": {"grocy"}})}
        self.assertTrue(items["kid@example.test"]["url"].endswith("/full/mcp"))

    def test_one_persons_list_carries_a_key_for_their_own_server(self):
        (kid,) = assistants(uid="kid-uid", email="kid@example.test", operator=False)
        self.assertEqual(kid["token"], "look-up/")
        (owner,) = assistants(uid="admin-uid", email="owner@example.test", operator=True)
        self.assertEqual(owner["token"], "full/changers")

    def test_a_member_gets_no_assistant_where_nothing_is_known_to_only_read(self):
        self.assertEqual([item["person"] for item in assistants(readable=0)], ["owner@example.test"])


class FakeForge:
    def __init__(self):
        self.calls: list[tuple] = []
        self.look_up = {"id": "look-up", "associated_tools": [], "visibility": "public"}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def ensure_team_members(self, name, emails):
        self.calls.append(("team", name, set(emails)))
        return "changers"

    def server(self, server_id):
        return {"id": server_id, "associated_tools": ["t-stock", "t-consume", "t-chores"], "visibility": "public"}

    def keep_server_to_team(self, server, team_id):
        self.calls.append(("team-only", server["id"], team_id))

    def tools(self, gateway_id):
        return [
            {"id": "t-stock", "name": "grocy-stock-get", "original_name": "inventory_products_get"},
            {"id": "t-consume", "name": "grocy-consume", "original_name": "household_chores_execute"},
            {"id": "t-chores", "name": "grocy-chores", "original_name": "household_chores_get"},
            {"id": "t-off", "name": "grocy-shopping", "original_name": "shopping_lists_get"},
        ]

    def ensure_server(self, name, description, tool_ids, *, team_id=""):
        self.calls.append(("look-up", name, sorted(tool_ids)))
        return self.look_up

    def make_server_public(self, server):
        self.calls.append(("public", server["id"]))

    def set_server_tools(self, server, tool_ids):
        self.calls.append(("tools", sorted(tool_ids)))
        self.look_up = {**self.look_up, "associated_tools": tool_ids}

    def accept_chat_sign_ins(self, server, dns_name):
        return None


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir(parents=True)
        self.forge = FakeForge()
        records = {CONNECTOR: {"gateway_id": "g1", "server_id": "full"}}
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch("ctl.chat.contextforge_ops.client", return_value=self.forge))
        stack.enter_context(
            patch("ctl.chat.contextforge_ops.records.get", side_effect=lambda scope, name, *a: records.get(name, {}))
        )
        stack.enter_context(
            patch(
                "ctl.chat.contextforge_ops.records.put",
                side_effect=lambda scope, name, value, *a: records.update({name: value}),
            )
        )
        stack.enter_context(patch("ctl.engine.service_state.tailnet_dns_name", return_value=""))
        self.records = records

    def server(self):
        from ctl.catalog.registry import load
        from ctl.chat.mcp_catalog import load as load_connectors

        return next(item for item in load_connectors(load()) if item.id == CONNECTOR)

    def test_members_look_up_with_read_tools_only_and_changes_stay_with_the_team(self):
        changed = contextforge_ops.sync_access(self.server(), "Grocy", {"owner@example.test"}, print)
        self.assertTrue(changed)
        self.assertIn(("team", "Grocy changes", {"owner@example.test"}), self.forge.calls)
        self.assertIn(("team-only", "full", "changers"), self.forge.calls)
        # Read tools the administrator kept on the full server; never a writing one, never one switched off.
        self.assertIn(("tools", ["t-chores", "t-stock"]), self.forge.calls)
        self.assertEqual(self.records[CONNECTOR]["read_server_id"], "look-up")
        self.assertEqual(self.records[CONNECTOR]["read_tools"], 2)

    def test_nothing_changes_when_nobody_was_added_or_removed(self):
        contextforge_ops.sync_access(self.server(), "Grocy", {"owner@example.test"}, print)
        self.assertFalse(contextforge_ops.sync_access(self.server(), "Grocy", {"owner@example.test"}, print))
        self.assertTrue(
            contextforge_ops.sync_access(self.server(), "Grocy", {"owner@example.test", "kid@example.test"}, print)
        )

    def test_without_a_review_only_tools_marked_read_only_are_trusted(self):
        tools = [
            {"name": "a", "annotations": {"readOnlyHint": True}},
            {"name": "b", "annotations": {"readOnlyHint": False}},
            {"name": "c"},
        ]
        self.assertEqual(contextforge_ops.read_tools(SimpleNamespace(review=None), tools), {"a"})


class RightsTests(unittest.TestCase):
    def test_rights_are_kept_per_person_and_cleared_when_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = RuntimePaths(Path(folder))
            paths.state.mkdir(parents=True)
            chat_rights.set_apps("kid-uid", ["grocy", "mealie"], paths)
            self.assertTrue(chat_rights.may_change("kid-uid", "grocy", operator=False, paths=paths))
            self.assertFalse(chat_rights.may_change("kid-uid", "romm", operator=False, paths=paths))
            self.assertTrue(chat_rights.may_change("kid-uid", "romm", operator=True, paths=paths))
            chat_rights.set_apps("kid-uid", [], paths)
            self.assertEqual(chat_rights.everyone(paths), {})
