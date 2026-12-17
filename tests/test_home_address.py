"""The address while the home machine changes: the renames, with and without permission (plan 14.3, 14.6)."""

from __future__ import annotations

import json
import unittest

from ctl.machines import home_address
from ctl.machines.home_address import AddressError, Device
from ctl.sharing import tailscale_share
from tests.test_machine_placement import machine

OLD = Device("n-old", "dak-desktop", "Dak Desktop")
TARGET = Device("n-new", "power-pc", "Power PC")


def status(old: str, new: str) -> str:
    """``tailscale status`` on the old home: its own name, and the new home's."""
    return json.dumps(
        {
            "Self": {"ID": "n-old", "DNSName": f"{old}.tail1.ts.net."},
            "Peer": {"key": {"ID": "n-new", "DNSName": f"{new}.tail1.ts.net."}},
        }
    )


class RenamePlanTests(unittest.TestCase):
    def test_with_permission_mu3lab_does_the_three_renames_in_order(self) -> None:
        plan = home_address.rename_plan(OLD, TARGET, "power-pc", can_rename=True)
        self.assertFalse(plan.manual)
        self.assertEqual(plan.steps, ())
        self.assertEqual(
            [(step.device.id, step.new) for step in plan.renames],
            [("n-old", "dak-desktop-old"), ("n-new", "dak-desktop"), ("n-old", "power-pc")],
        )
        self.assertEqual(plan.wait_for, (("n-new", "dak-desktop"), ("n-old", "power-pc")))

    def test_without_permission_the_person_gets_three_steps_naming_both_machines(self) -> None:
        plan = home_address.rename_plan(OLD, TARGET, "power-pc", can_rename=False)
        self.assertTrue(plan.manual)
        self.assertEqual(len(plan.steps), 3)
        self.assertIn("dak-desktop-old", plan.steps[0])
        self.assertIn("Power PC", plan.steps[1])
        self.assertIn("power-pc", plan.steps[2])
        self.assertEqual([step.new for step in plan.renames], ["dak-desktop-old", "dak-desktop", "power-pc"])

    def test_the_old_machines_new_name_must_be_a_name_and_not_the_one_being_handed_over(self) -> None:
        for bad in ("Power PC", "", "dak-desktop", "-x"):
            with self.assertRaises(ValueError, msg=bad):
                home_address.rename_plan(OLD, TARGET, bad, can_rename=True)

    def test_status_names_are_read_from_self_and_peers(self) -> None:
        self.assertEqual(home_address.seen_labels(status("a", "b")), {"n-old": "a", "n-new": "b"})
        self.assertEqual(home_address.seen_labels("not json"), {})


class MoveAddressTests(unittest.TestCase):
    def setUp(self) -> None:
        self.old = machine("home", "Dak Desktop", role="home", dns_name="dak-desktop.tail1.ts.net", node_id="n-old")
        self.new = machine("power-pc", "Power PC", dns_name="power-pc.tail1.ts.net", node_id="n-new")
        self.calls: list[tuple[str, str]] = []

    def rename(self, node: str, name: str) -> None:
        self.calls.append((node, name))

    def move(self, choice: str, *, can: bool, status=lambda: status("power-pc", "dak-desktop"), clock=None):
        lines: list[str] = []
        ticks = iter(range(0, 1_000_000, 10)) if clock is None else clock
        change = home_address.move_address(
            self.old,
            self.new,
            choice,
            lines.append,
            keep_name_for_old="power-pc",
            can_rename=lambda: can,
            rename=self.rename,
            status=status,
            sleep=lambda _s: None,
            clock=lambda: float(next(ticks)),
        )
        return change, lines

    def test_using_the_new_homes_own_address_renames_nothing(self) -> None:
        change, _ = self.move("target", can=True)
        self.assertEqual(self.calls, [])
        self.assertEqual((change.choice, change.new_dns_name), ("target", "power-pc.tail1.ts.net"))

    def test_keeping_the_address_renames_through_tailscale_when_it_may(self) -> None:
        change, _ = self.move("keep", can=True)
        self.assertEqual(self.calls, [("n-old", "dak-desktop-old"), ("n-new", "dak-desktop"), ("n-old", "power-pc")])
        self.assertEqual(len(change.done), 3)
        self.assertEqual(
            (change.new_dns_name, change.old_dns_name), ("dak-desktop.tail1.ts.net", "power-pc.tail1.ts.net")
        )

    def test_without_permission_it_lists_the_steps_and_waits_for_both_names(self) -> None:
        polls = {"n": 0}

        def poll() -> str:
            polls["n"] += 1
            return status("power-pc", "dak-desktop") if polls["n"] > 2 else status("dak-desktop", "power-pc")

        change, lines = self.move("keep", can=False, status=poll)
        self.assertTrue(change.manual)
        self.assertEqual(self.calls, [])
        self.assertGreater(polls["n"], 2)
        self.assertTrue(any("dak-desktop-old" in line for line in lines))

    def test_manual_waiting_gives_up_after_thirty_minutes(self) -> None:
        with self.assertRaises(AddressError) as caught:
            self.move(
                "keep", can=False, status=lambda: status("dak-desktop", "power-pc"), clock=iter(range(0, 100_000, 600))
            )
        self.assertIn("30 minutes", str(caught.exception))

    def test_a_failed_rename_carries_what_was_done_and_undo_puts_it_back_newest_first(self) -> None:
        def rename(node: str, name: str) -> None:
            self.calls.append((node, name))
            if node == "n-new":
                raise tailscale_share.TailscaleError("no")

        with self.assertRaises(AddressError) as caught:
            home_address.move_address(
                self.old,
                self.new,
                "keep",
                lambda _l: None,
                keep_name_for_old="power-pc",
                can_rename=lambda: True,
                rename=rename,
                status=lambda: "",
                sleep=lambda _s: None,
            )
        change = caught.exception.change
        self.assertEqual([step.new for step in change.done], ["dak-desktop-old"])
        self.calls.clear()
        back = lambda: status("dak-desktop", "power-pc")  # noqa: E731
        home_address.undo_address(change, lambda _l: None, rename=rename, status=back)
        self.assertEqual(self.calls, [("n-old", "dak-desktop")])

    def test_names_that_tailscale_took_but_never_swapped_are_not_a_moved_address(self) -> None:
        # Both names exist before and after a swap: only which machine shows which one tells.
        with self.assertRaisesRegex(AddressError, "hasn't shown") as caught:
            self.move("keep", can=True, status=lambda: status("dak-desktop", "power-pc"))
        change = caught.exception.change
        self.assertEqual(len(change.done), 3)  # enough to put everything back
        with self.assertRaisesRegex(AddressError, "old names"):
            ticks = iter(range(0, 10_000, 60))
            home_address.undo_address(
                change,
                lambda _l: None,
                rename=self.rename,
                status=lambda: status("power-pc", "dak-desktop"),
                sleep=lambda _s: None,
                clock=lambda: float(next(ticks)),
            )

    def test_undoing_the_target_choice_does_nothing(self) -> None:
        change, _ = self.move("target", can=True)
        home_address.undo_address(change, lambda _l: None, rename=self.rename)
        self.assertEqual(self.calls, [])

    def test_an_unknown_choice_is_refused(self) -> None:
        with self.assertRaises(AddressError):
            self.move("elsewhere", can=True)


class RenamePermissionTests(unittest.TestCase):
    def test_the_permission_is_unknown_until_proved(self) -> None:
        from unittest.mock import patch

        with patch.object(tailscale_share, "_credentials", lambda paths=None: {"client_id": "a", "client_secret": "b"}):
            self.assertFalse(tailscale_share.can_rename_devices())
        with patch.object(
            tailscale_share,
            "_credentials",
            lambda paths=None: {"client_id": "a", "client_secret": "b", "renames": True},
        ):
            self.assertTrue(tailscale_share.can_rename_devices())
        with patch.object(tailscale_share, "_credentials", lambda paths=None: {}):
            self.assertFalse(tailscale_share.can_rename_devices())

    def test_the_old_mark_set_by_a_refusal_does_not_count(self) -> None:
        self.assertFalse(tailscale_share.may_rename({"client_id": "a", "client_secret": "b", "rename": True}))

    def test_a_device_the_key_cannot_see_is_a_refusal_not_a_success(self) -> None:
        from unittest.mock import patch

        import httpx

        with (
            patch.object(tailscale_share, "_request", lambda *_a, **_k: httpx.Response(404)),
            self.assertRaisesRegex(tailscale_share.TailscaleError, "Devices, Core: Write"),
        ):
            tailscale_share.rename_device("abc", "mu3lab")

    def test_a_name_must_be_a_name(self) -> None:
        with self.assertRaises(tailscale_share.TailscaleError):
            tailscale_share.rename_device("abc", "Not Valid")
        with self.assertRaises(tailscale_share.TailscaleError):
            tailscale_share.rename_device("../x", "ok")
