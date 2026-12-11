"""Guests sign in only to the apps an administrator gave them, never the dashboard, and lose them on time."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from ctl.host.runtime import RuntimePaths
from ctl.household import guests
from ctl.household.authentik_blueprints import (
    GUEST_GROUP,
    GatedApp,
    OidcApp,
    render_gate_blueprint,
    render_oidc_blueprint,
)
from ctl.manifest.catalog import cached
from ctl.manifest.models import AppManifest
from ctl.sharing import outside_sharing

HOST = "mu3lab.example.ts.net"


def bindings(content: str, target: str) -> list[tuple[int, str, str]]:
    entries = yaml.load(content, Loader=yaml.BaseLoader)["entries"]
    found = []
    for entry in entries:
        if entry["model"] != "authentik_policies.policybinding" or target not in str(entry["identifiers"]["target"]):
            continue
        group = str((entry.get("attrs") or {}).get("group", ""))
        found.append((int(entry["identifiers"]["order"]), entry["state"], group))
    return sorted(found)


class BlueprintTests(unittest.TestCase):
    def test_an_app_that_takes_guests_admits_its_own_group_only(self):
        content = render_oidc_blueprint(
            HOST, OidcApp("immich", "Immich", 8443, "c", "s", ("/auth/login",), guest_group="immich")
        )
        found = bindings(content, "mu3lab-immich-application")
        self.assertEqual([order for order, state, _ in found if state == "present"], [0, 1, 2, 3])
        self.assertIn("mu3lab-app-immich", found[3][2])
        # A guest counts as one of the app's users, so the app lets them in.
        self.assertIn('or "mu3lab-app-immich" in groups', content)

    def test_an_app_that_does_not_take_guests_withdraws_any_guest_binding(self):
        content = render_oidc_blueprint(HOST, OidcApp("mealie", "Mealie", 8455, "c", "s", ("/login",)))
        found = bindings(content, "mu3lab-mealie-application")
        self.assertEqual([(order, state) for order, state, _ in found if order == 3], [(3, "absent")])
        self.assertNotIn("mu3lab-app-", content)

    def test_the_dashboard_never_admits_guests(self):
        content = render_gate_blueprint(
            HOST, 8446, (GatedApp("navidrome", "Navidrome", 8463, "household", "navidrome"),)
        )
        dashboard = bindings(content, "mu3lab-dashboard-application")
        self.assertFalse(any("guest" in group or "mu3lab-app-" in group for _, _, group in dashboard))
        self.assertIn(GUEST_GROUP, content)
        navidrome = bindings(content, "mu3lab-navidrome-application")
        self.assertIn("mu3lab-app-navidrome", navidrome[3][2])


class ManifestTests(unittest.TestCase):
    def test_only_the_reviewed_apps_take_guests(self):
        taking = sorted(app.id for app in cached().apps if app.manifest.guests is not None)
        self.assertEqual(taking, ["audiobookshelf", "immich", "navidrome"])

    def test_an_app_without_an_authentik_sign_in_cannot_take_guests(self):
        manifest = cached().get("vaultwarden").manifest.model_dump(mode="json", exclude_none=True)
        manifest["guests"] = {"sees": "everything"}
        with self.assertRaisesRegex(ValueError, "guests need a household tailnet route"):
            AppManifest.model_validate(manifest)


class PortTests(unittest.TestCase):
    def test_a_guest_needs_sign_in_and_their_apps_only(self):
        catalog = cached()
        identity = next(app for app in catalog.apps if "identity_provider" in app.manifest.capabilities)
        immich = catalog.get("immich").manifest.route
        self.assertEqual(guests.ports([]), [])
        found = guests.ports(["immich", "mealie"])
        self.assertIn(f"tcp:{identity.manifest.route.https_port}", found)
        self.assertIn(f"tcp:{immich.https_port}", found)
        self.assertEqual(len(found), 2)  # Mealie is not for guests


class OutsidePersonTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name))
        self.paths.state.mkdir(parents=True)
        with patch("ctl.sharing.outside_sharing.tailscale_share.connected", return_value=True):
            self.person = outside_sharing.add_person("Grandma", 7, "owner", self.paths)

    def test_giving_apps_keeps_their_sign_in_with_them_and_returns_the_invite_once(self):
        kept = {"email": "gran@example.test", "username": "guest-gran", "uid": "u1", "apps": ["immich"]}
        invite = {"url": "https://h/if/flow/recovery/?token=x", "valid_hours": 24}
        with patch("ctl.sharing.outside_sharing.guests.give", return_value=(kept, invite)) as give:
            record, link = outside_sharing.set_apps(self.person["id"], "gran@example.test", ["immich"], self.paths)
        self.assertEqual(give.call_args.args[1:], ("Grandma", "gran@example.test", ["immich"]))
        self.assertEqual((record["apps"], link), (["immich"], invite))
        with patch("ctl.sharing.outside_sharing.tailscale_share.connected", return_value=False):
            (view,) = outside_sharing.list_people("owner-uid", True, self.paths)
        self.assertEqual((view["apps"], view["email"]), (["immich"], "gran@example.test"))
        self.assertNotIn("recovery", str(view))  # the invite link is never kept

    def test_the_access_rule_covers_given_apps_too(self):
        kept = {"email": "gran@example.test", "username": "guest-gran", "uid": "u1", "apps": ["navidrome"]}
        with patch("ctl.sharing.outside_sharing.guests.give", return_value=(kept, None)):
            outside_sharing.set_apps(self.person["id"], "", ["navidrome"], self.paths)
        navidrome = cached().get("navidrome").manifest.route
        self.assertIn(f"tcp:{navidrome.https_port}", outside_sharing.needed_ports(self.paths))

    def test_removing_them_ends_their_app_sign_in_first(self):
        order = []
        with (
            patch("ctl.sharing.outside_sharing.guests.end", side_effect=lambda person: order.append("sign-in")),
            patch("ctl.sharing.outside_sharing._stop_links", side_effect=lambda *a: order.append("links") or []),
        ):
            outside_sharing.remove_person(self.person["id"], self.paths)
        self.assertEqual(order, ["sign-in", "links"])


class DeviceCountTests(unittest.TestCase):
    def test_each_login_counts_its_own_devices_not_shared_in_ones(self):
        from types import SimpleNamespace

        from ctl.sharing import tailscale_share

        body = {
            "devices": [
                {"user": "Laura@Example.test", "isExternal": False},
                {"user": "laura@example.test"},
                {"user": "owner@example.test"},
                {"user": "friend@other.test", "isExternal": True},
            ]
        }
        reply = SimpleNamespace(status_code=200, json=lambda: body)
        with patch("ctl.sharing.tailscale_share._request", return_value=reply):
            self.assertEqual(tailscale_share.devices_by_person(), {"laura@example.test": 2, "owner@example.test": 1})
