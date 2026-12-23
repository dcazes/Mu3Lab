"""Chat's web search, approval cards, memory and speech, and what its assistants are told about them."""

from __future__ import annotations

import re
import unittest
from contextlib import ExitStack
from fnmatch import fnmatch
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import yaml

from ctl.ai import agent_context
from ctl.catalog.registry import load as load_registry
from ctl.chat import assistants as wording
from ctl.chat import librechat_ops
from ctl.chat.mcp_catalog import load as load_connectors
from ctl.lifecycle import app_control
from ctl.manifest.catalog import cached
from ctl.manifest.mcp_review import load as load_review

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = yaml.safe_load((ROOT / "apps/librechat/librechat.yaml").read_text(encoding="utf-8"))
OWNER = {"uid": "owner", "email": "owner@example.test", "operator": True}


def reviewed():
    return [
        (connector, load_review(connector.id, connector.review))
        for connector in load_connectors(load_registry())
        if connector.review
    ]


def state(*running: str, asleep: str = "") -> Mock:
    found = Mock()
    found.machines.return_value = [{"id": "big", "name": "Big PC", "state": "asleep"}] if asleep else []
    found.placements.return_value = {asleep: "big"} if asleep else {}
    found.app_installation.side_effect = lambda app_id: {"state": "running" if app_id in running else "stopped"}
    return found


class ApprovalTests(unittest.TestCase):
    def test_a_tool_mu3lab_does_not_know_asks(self):
        policy = SETTINGS["endpoints"]["agents"]["toolApproval"]
        self.assertEqual((policy["enabled"], policy["mode"]), (True, "default"))
        self.assertNotIn("allow", policy)
        self.assertEqual(SETTINGS["endpoints"]["agents"]["checkpointer"]["type"], "mongo")

    def test_only_look_ups_run_without_a_card(self):
        items = [
            {"id": "grocy", "url": "http://cf/servers/full/mcp", "active": True},
            {"id": "immich--p3ea0b54595", "url": "http://cf/servers/mine/mcp", "active": True},
            {"id": "mealie", "url": "http://cf/servers/off/mcp", "active": False},
        ]
        look_ups = {"full": ["grocy-stock-get"], "mine": ["immich-search"], "off": ["mealie-get"]}
        allow = librechat_ops._approvals(items, look_ups)["endpoints"]["agents"]["toolApproval"]["allow"]
        self.assertEqual(
            [entry for entry in allow if entry.startswith("mcp:")],
            ["mcp:m3-grocy:grocy-stock-get", "mcp:m3-immich-b54595:immich-search"],
        )
        self.assertIn("subagent", allow)

    def test_look_ups_come_from_the_review_under_contextforges_names(self):
        forge = MagicMock()
        forge.__enter__.return_value = forge
        forge.tools.return_value = [
            {"id": "t1", "name": "grocy-community-inventory-stock-get-all", "original_name": "inventory_stock_get_all"},
            {
                "id": "t2",
                "name": "grocy-community-inventory-transactions-consume",
                "original_name": "inventory_transactions_consume",
            },
            {"id": "t3", "name": "mu3lab-calendar-list-events", "originalName": "list_events"},
            {"id": "t4", "name": "mu3lab-calendar-delete-event", "originalName": "delete_event"},
        ]
        forge.servers.return_value = [
            {"id": "full", "associated_tools": ["t1", "t2"]},
            {"id": "cal", "associatedTools": ["t3", "t4"]},
            {"id": "someone-elses", "associated_tools": ["t1"]},
        ]
        with (
            patch("ctl.chat.contextforge.client", return_value=forge),
            patch("ctl.engine.service_state.tailnet_dns_name", return_value=""),
        ):
            counts, look_ups = librechat_ops._prepare_servers(print, {"full": "grocy-community", "cal": "calendar"})
        self.assertEqual(counts, {"full": 2, "cal": 2})
        self.assertEqual(
            look_ups,
            {"full": ["grocy-community-inventory-stock-get-all"], "cal": ["mu3lab-calendar-list-events"]},
        )

    def test_an_unreadable_review_asks_before_everything(self):
        lines: list[str] = []
        with patch("ctl.chat.contextforge_ops.read_tools", side_effect=ValueError("bad")):
            found = librechat_ops._reads(SimpleNamespace(name="Grocy MCP"), [{"name": "a"}], lines.append)
        self.assertEqual((found, len(lines)), ([], 1))

    def test_deleting_always_asks_and_looking_up_never_does(self):
        patterns = [entry.split(":")[2] for entry in SETTINGS["endpoints"]["agents"]["toolApproval"]["ask"]]
        for connector, review in reviewed():
            for name, tool in review.tools.items():
                asks = any(fnmatch(name.replace("_", "-").lower(), pattern) for pattern in patterns)
                with self.subTest(connector=connector.id, tool=name):
                    if tool.access == "read":
                        self.assertFalse(asks)
                    elif re.search(r"(^|_)(delete|remove|merge)", name):
                        self.assertTrue(asks)


class HelperTests(unittest.TestCase):
    """Web search and speech come from optional apps, so chat offers them only while those run."""

    def running(self, capability: str, found: Mock) -> bool:
        with patch("ctl.chat.librechat_ops.ControlState.runtime", return_value=found):
            return librechat_ops._running(capability) is not None

    def test_an_app_counts_only_while_it_runs_and_its_machine_is_awake(self):
        self.assertTrue(self.running("web_search", state("searxng")))
        self.assertFalse(self.running("web_search", state()))
        self.assertFalse(self.running("web_search", state("searxng", asleep="searxng")))

    def test_the_addresses_and_engines_are_the_apps_own(self):
        search = SETTINGS["webSearch"]
        engines = yaml.safe_load((ROOT / "apps/searxng/settings.yml").read_text(encoding="utf-8"))["engines"]
        on = {engine["name"] for engine in engines if not engine.get("disabled")}
        self.assertLessEqual(set(search["searxngSearchOptions"]["engines"]), on)
        for app_id, url in (("searxng", search["searxngInstanceUrl"]), ("firecrawl", search["firecrawlApiUrl"])):
            address = url.removeprefix("http://")
            compose = (ROOT / f"apps/{app_id}/docker-compose.yml").read_text(encoding="utf-8")
            self.assertIn(address, search["allowedAddresses"])
            self.assertIn(f"aliases: [{address.split(':')[0]}]", compose)
            self.assertIn(f":{address.split(':')[1]}", compose)

    def test_speech_follows_the_speech_apps_own_choices(self):
        fields = [
            {"key": "stt_model", "value": "whisper"},
            {"key": "tts_model", "value": "kokoro"},
            {"key": "tts_voice", "value": "af_heart"},
        ]
        with (
            patch("ctl.catalog.service_config.read", return_value=fields),
            patch("ctl.chat.librechat_ops.ControlState.runtime", return_value=state("speaches")),
        ):
            speech = librechat_ops._speech()["speech"]
        self.assertEqual(speech["stt"]["openai"]["url"], "http://speaches:8000/v1/audio/transcriptions")
        self.assertEqual(speech["stt"]["allowedAddresses"], ["speaches:8000"])
        self.assertEqual(
            (speech["tts"]["openai"]["model"], speech["tts"]["openai"]["voices"]), ("kokoro", ["af_heart"])
        )
        with patch("ctl.chat.librechat_ops.ControlState.runtime", return_value=state()):
            self.assertEqual(librechat_ops._speech(), {})

    def test_starting_or_stopping_one_brings_chat_in_step(self):
        for capability in ("web_search", "web_fetch", "speech"):
            service = SimpleNamespace(manifest=SimpleNamespace(capabilities=[capability]))
            with patch("ctl.chat.chat_ops.sync_agents", return_value=(True, "ok")) as sync:
                app_control.refresh_chat(service, Mock(), print, running=True)
                app_control.refresh_chat(service, Mock(), print, running=False)
            self.assertEqual(sync.call_count, 2)


class SyncTests(unittest.TestCase):
    def sync(self, *running: str) -> MagicMock:
        """One sync for a household of one, with these optional apps running; returns what LibreChat was sent."""
        api = MagicMock()
        api.__enter__.return_value = api
        api.users.return_value = [{"id": "acc", "email": OWNER["email"]}]
        api.effective.return_value = {}
        item = {
            "id": "grocy",
            "connector": "grocy-community",
            "title": "Grocy",
            "description": "Stock.",
            "instructions": "Help.",
            "url": "http://cf/servers/full/mcp",
            "status": "ready",
            "active": True,
            "audience": "household",
        }
        targets = {
            "chat_people": {"owner": OWNER},
            "chat_ops.gateway_name": "ContextForge",
            "chat_ops.gateway_up": True,
            "chat_ops.desired_assistants": [item],
            "guide": "",
            "client": api,
            "_ensure_accounts": None,
            "_prepare_servers": ({"full": 2}, {"full": ["grocy-stock-get"]}),
            "_speech": {},
            "_choices": [],
            "_check": {},
            "records.get": {},
            "records.put": None,
            "ControlState.runtime": state(*running),
        }
        with ExitStack() as stack:
            for name, value in targets.items():
                stack.enter_context(patch(f"ctl.chat.librechat_ops.{name}", return_value=value))
            stack.enter_context(patch("ctl.chat.librechat_ops._ensure_agents"))
            self.assertTrue(librechat_ops._sync(print)[0])
        return api

    def test_search_is_offered_only_while_it_works(self):
        for running, allowed in ((("searxng",), True), ((), False)):
            api = self.sync(*running)
            profiles = {call.args[1]: call.args[2] for call in api.save_profile.call_args_list}
            for overrides in (profiles["__base__"], profiles["acc"]):
                main = overrides["modelSpecs"]["list"][0]
                self.assertEqual(main.get("webSearch", False), allowed)
                self.assertTrue(main["memory"])
                self.assertIn("mcp:m3-grocy:grocy-stock-get", overrides["endpoints"]["agents"]["toolApproval"]["allow"])
            for call in api.set_role_permissions.call_args_list:
                self.assertEqual(call.args[1]["WEB_SEARCH"], {"USE": allowed})


class MemoryTests(unittest.TestCase):
    def test_nothing_is_saved_unless_asked_and_each_person_can_switch_it_off(self):
        self.assertNotIn("agent", SETTINGS["memory"])
        self.assertTrue(SETTINGS["memory"]["personalize"])

    def test_secrets_are_refused(self):
        patterns = [entry["regex"] for entry in SETTINGS["filters"]["memories"]["pii"]["customPatterns"]]

        def refused(text: str) -> bool:
            return any(re.search(pattern, text) for pattern in patterns)

        for secret in (
            "The Wi-Fi password is hunter2",
            "The door code is 4821",
            "My PIN is 1234",
            "4111 1111 1111 1111",
        ):
            self.assertTrue(refused(secret), secret)
        for fact in ("Is vegetarian", "Mum's number is +1 416 555 0123", "The dress code is casual", "Born 2019-04-12"):
            self.assertFalse(refused(fact), fact)


def told(**kwargs) -> str:
    return wording.main_instructions([], now=librechat_ops.NOW, pick=librechat_ops.PICK, **kwargs)


class WordingTests(unittest.TestCase):
    def app(self, app_id: str) -> str:
        app = cached().get(app_id)
        return agent_context.app_instructions(
            app, per_person=True, review=None, dns_name="", others=[], cards=True, now=""
        )

    def test_the_main_assistant_never_claims_a_search_it_cannot_make(self):
        self.assertIn("you cannot search the web now", told())
        self.assertIn("a short preview", told(search="previews"))
        self.assertNotIn("a short preview", told(search="pages"))
        self.assertNotIn("you cannot search the web now", told(search="pages"))

    def test_chat_asks_with_the_card_and_voice_still_asks_in_words(self):
        self.assertIn("shows the person a card", self.app("mealie"))
        voice = agent_context.app_instructions(
            cached().get("mealie"), per_person=False, review=None, dns_name="", others=[]
        )
        self.assertIn("Ask before anything that changes or deletes data", voice)
        self.assertNotIn("a card", voice)

    def test_an_administrators_assistant_that_can_change_things_is_not_told_otherwise(self):
        reviews = {connector.service_id: review for connector, review in reviewed()}
        for app_id, writes in (("qbittorrent", True), ("kopia-ui", False)):
            text = agent_context.app_instructions(
                cached().get(app_id), per_person=False, review=reviews[app_id], dns_name="", others=[]
            )
            self.assertEqual("you cannot change anything" in text, not writes)

    def test_overlapping_jobs_have_one_first_choice(self):
        ids = ["mealie", "grocy", "outline", "paperless-ngx", "nextcloud"]
        guide = agent_context.household_guide([cached().get(app_id) for app_id in ids], set(ids), "")
        lines = {line.split(":")[0].removeprefix("- "): line for line in guide.splitlines()}
        self.assertIn("First choice for: recipes and meal plans.", lines["Mealie"])
        self.assertIn("the shopping list", lines["Grocy"].split("First choice for:")[1])
        for name in ("Outline", "Paperless-ngx", "Nextcloud"):
            self.assertIn("First choice for:", lines[name])
        # Without its assistant an app is nobody's first choice.
        self.assertNotIn("First choice for:", agent_context.household_guide([cached().get("grocy")], set(), ""))
        self.assertIn("use the one listed as first choice", told(guide=guide))

    def test_assistants_use_plain_current_words(self):
        for app in cached().apps:
            assistant = app.manifest.chat.assistant
            if not assistant:
                continue
            text = " ".join([assistant.instructions, *assistant.starters, *(item.answer for item in assistant.faq)])
            with self.subTest(app.id):
                self.assertNotIn("reviewed", text)
                self.assertNotIn("Security & backups", text)
        nextcloud = cached().get("nextcloud").manifest.chat.assistant
        self.assertNotIn("calendar", (nextcloud.description + " ".join(nextcloud.starters)).lower())


if __name__ == "__main__":
    unittest.main()
