"""Golden routes retain existing access behavior while following manifests.

Compared with the before fixtures: the generic renderer uses an explicit
ordered route, no redundant handle around a plain proxy, the declared
forwarded-host mode, and generic launcher body fields. Token bypass now uses
mutually exclusive handles. The trusted-header comment is shorter but keeps
Caddy's delete-after-set warning. LiteLLM's former plain generated route is
now gated as its manifest requires (the old base previously supplied the gate).
"""

from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path

from ctl.catalog.registry import load
from ctl.catalog.routes import _block
from ctl.manifest.models import BlockedPath
from tools.check_no_app_ids import violations

FIXTURES = Path(__file__).parent / "fixtures/routes"


class ManifestRoutesTests(unittest.TestCase):
    def test_reviewed_routes_match_golden_files(self):
        apps = (
            "mealie",
            "surfsense",
            "baby-buddy",
            "actual-budget",
            "litellm",
            "grocy",
            "beaver-habits",
            "dawarich",
            "kopia-ui",
        )
        for app_id in apps:
            with self.subTest(app=app_id):
                self.assertEqual(_block(load().get(app_id)) + "\n", (FIXTURES / (app_id + ".caddy")).read_text())

    def test_a_route_must_say_who_may_open_it(self):
        # Review A-L2: leaving access out no longer publishes the app ungated.
        from pydantic import ValidationError

        from ctl.manifest.models import Route

        with self.assertRaises(ValidationError):
            Route.model_validate({"https_port": 8450, "caddy_port": 19467})
        self.assertEqual(
            Route.model_validate({"https_port": 8450, "caddy_port": 19467, "access": "gate"}).access, "gate"
        )

    def test_shared_code_has_no_app_id_literals(self):
        self.assertEqual(violations(), [])

    def test_phone_token_bypass_strips_identity_and_browser_gets_verified_identity(self):
        block = _block(load().get("baby-buddy"))
        bypass, browser = block.split("\t\thandle {", 1)
        self.assertIn("header_up -Remote-User", bypass)
        self.assertNotIn("forward_auth", bypass)
        self.assertIn("forward_auth", browser)
        self.assertIn("header_up Remote-User {http.request.header.X-Authentik-Username}", browser)
        self.assertNotIn("header_up -Remote-User", browser)

    def test_closed_registration_follows_the_manifest(self):
        service = load().get("mealie")
        blocked = BlockedPath(path="/auth/register*", message="Accounts are provisioned by Mu3Lab.")
        route = service.manifest.route.model_copy(update={"blocked_paths": (blocked,)})
        service = dataclasses.replace(service, manifest=service.manifest.model_copy(update={"route": route}))
        self.assertIn('respond /auth/register* "Accounts are provisioned by Mu3Lab." 403', _block(service))
