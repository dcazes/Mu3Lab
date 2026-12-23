"""Every chat connector has a tool review: what starts on, what only reads, and what chat never gets."""

from __future__ import annotations

import unittest

from ctl.catalog.registry import load as load_registry
from ctl.chat import contextforge_ops
from ctl.chat.mcp_catalog import load as load_connectors
from ctl.manifest.catalog import cached
from ctl.manifest.mcp_review import load as load_review


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.connectors = {connector.id: connector for connector in load_connectors(load_registry())}

    def test_no_connector_starts_with_every_tool_on(self):
        self.assertEqual([item.id for item in self.connectors.values() if not item.review], [])

    def test_members_can_look_things_up_in_every_shared_app(self):
        """A shared app with no read tool that starts on gives a household member no assistant at all."""
        for connector in self.connectors.values():
            assistant = cached().get(connector.service_id).manifest.chat.assistant
            if connector.per_person or not assistant or assistant.audience != "household":
                continue
            with self.subTest(connector=connector.id):
                starting = contextforge_ops.starting_tools(connector)
                self.assertTrue(starting & contextforge_ops.read_tools(connector))

    def test_tools_that_hand_out_a_key_or_a_way_in_are_blocked(self):
        secrets = {
            "babybuddy-official": {"profile_get_profile"},  # returns the owner's API key
            "mealie-community": {
                "create_api_token",
                "create_invite_token",
                "get_ical_token",
                "get_invite_tokens",
                "get_shared_recipe",
                "set_member_permissions",
                "shared_recipes_create_one",
                "update_password",
            },
            # They read and write the connector's own disk.
            "homebox-community": {"attach_document", "get_attachment", "export_csv"},
        }
        for connector_id, names in secrets.items():
            with self.subTest(connector=connector_id):
                review = load_review(connector_id, self.connectors[connector_id].review)
                self.assertLessEqual(names, set(review.blocked))

    def test_what_cannot_be_undone_starts_switched_off(self):
        off = {
            "actual-budget-community": {"actual_transactions_delete", "actual_accounts_delete", "actual_rules_create"},
            "mealie-community": {"recipe_crud_delete_one", "bulk_delete_recipes", "merge_tags"},
            "outline-builtin": {"delete_collection"},
            "homebox-community": {"delete_item", "delete_location", "import_csv"},
            "radarr-community": {"delete_media"},
            "sonarr-community": {"delete_media", "delete_episode_files"},
            "wallos-adapter": {"delete_subscription"},
        }
        for connector_id, names in off.items():
            with self.subTest(connector=connector_id):
                connector = self.connectors[connector_id]
                self.assertLessEqual(names, set(load_review(connector_id, connector.review).tools))
                self.assertFalse(names & contextforge_ops.starting_tools(connector))


if __name__ == "__main__":
    unittest.main()
