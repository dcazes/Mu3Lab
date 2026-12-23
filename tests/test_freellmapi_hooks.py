"""FreeLLMAPI's hooks: the voice assistant's model list follows the catalog, and is saved only when it differs."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

spec = importlib.util.spec_from_file_location("freellmapi_hooks", Path("apps/freellmapi/hooks.py"))
hooks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hooks)


class VoiceListTests(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog: list[dict] = []
        self.saved: list[dict] = []
        self.writes = 0
        self.enterContext(mock.patch.object(hooks, "request", self.request))
        self.ctx = SimpleNamespace(
            env=dict, app=SimpleNamespace(manifest=SimpleNamespace(service=SimpleNamespace(local_port=1)))
        )

    def request(self, _port, path, *, method="GET", data=None, token=""):
        if path == "/api/auth/login":
            return {"token": "t"}
        if path == "/api/profiles":
            return [{"id": 7, "name": hooks.VOICE_OUTSIDE_LIST}]
        if path == "/api/models":
            return self.catalog
        if path == "/api/profiles/7/models":
            return [row for row in self.saved if self.on(row["model_db_id"])]
        self.assertEqual((method, path), ("PUT", "/api/profiles/7/reorder"))
        self.writes += 1
        self.saved = [{"model_db_id": row["modelDbId"], "enabled": row["enabled"]} for row in data]
        return {"success": True}

    def on(self, model: int) -> bool:
        return next(m["enabled"] for m in self.catalog if m["id"] == model)

    def known(self, count: int) -> None:
        self.catalog = [
            {"id": number, "platform": platform, "modelId": name, "enabled": True}
            for number, (platform, name) in enumerate(hooks.VOICE_MODELS[:count], 1)
        ]

    def upkeep(self) -> str:
        return hooks.Hooks().periodic(self.ctx)

    def test_the_list_fills_up_once_the_full_catalog_is_there(self) -> None:
        self.known(2)
        self.assertIn("2 of 5", self.upkeep())
        self.known(5)
        self.assertIn("5 of 5", self.upkeep())
        self.assertEqual([row["model_db_id"] for row in self.saved], [1, 2, 3, 4, 5])
        self.assertEqual((self.upkeep(), self.writes), ("", 2))  # nothing changed: nothing saved

    def test_a_model_that_is_switched_off_is_not_saved_again_and_again(self) -> None:
        # FreeLLMAPI passes it over by itself, and leaves it out when it reads the list back.
        self.known(5)
        self.upkeep()
        self.catalog[1]["enabled"] = False
        self.assertEqual((self.upkeep(), self.writes), ("", 1))


if __name__ == "__main__":
    unittest.main()
