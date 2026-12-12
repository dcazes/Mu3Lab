"""The Ask widget's recent chats: each person's own, newest first, titles and times only."""

from __future__ import annotations

import json
import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock, patch

from ctl.chat import chat_ops, chat_recent


class RecentChatTests(unittest.TestCase):
    def setUp(self):
        chat_recent._kept.clear()
        for target, value in ((chat_ops, "installed"), (chat_ops, "origin")):
            patcher = patch.object(
                target, value, return_value=True if value == "installed" else "https://box.example:8472"
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_librechat_asks_its_database_for_this_person_only(self):
        api = MagicMock()
        api.users.return_value = [{"id": "6b038e4927ac0a8a1247cb63", "email": "Sam@Example.com"}]
        rows = [{"id": "c-1", "title": "Dinner plans", "at": 1795540744.8}]
        with (
            patch("ctl.chat.librechat_ops.client", return_value=nullcontext(api)),
            patch("ctl.host.actions.compose_exec", return_value=(0, "noise\n" + json.dumps(rows))) as run,
        ):
            chats = chat_recent.recent(chat_ops.default_app(), uid="u1", email="sam@example.com")
        self.assertEqual(
            chats, [{"title": "Dinner plans", "url": "https://box.example:8472/c/c-1", "updated_at": 1795540744.8}]
        )
        script = run.call_args.args[2][-1]
        self.assertIn('{user: "6b038e4927ac0a8a1247cb63"', script)

    def test_librechat_never_builds_a_query_from_an_odd_id(self):
        api = MagicMock()
        api.users.return_value = [{"id": '"}); db.dropDatabase(); ({"', "email": "sam@example.com"}]
        with (
            patch("ctl.chat.librechat_ops.client", return_value=nullcontext(api)),
            patch("ctl.host.actions.compose_exec", side_effect=AssertionError("must not run")),
        ):
            self.assertEqual(chat_recent.recent(chat_ops.default_app(), uid="u1", email="sam@example.com"), [])


if __name__ == "__main__":
    unittest.main()
