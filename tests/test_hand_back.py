"""Moving home back to the usual home once it is back (plan 16.6): the banner, Not now, and "auto"."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ctl.host.runtime import RuntimePaths
from ctl.machines import hand_back, make_home
from ctl.store import records
from ctl.store.control_state import ControlState

MOVED = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


class Case(unittest.TestCase):
    """Small serves Mu3Lab for a while; Big is the usual home."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.paths = RuntimePaths(Path(folder.name) / "mu3lab")
        self.paths.state.mkdir(parents=True)
        self.state = ControlState(self.paths.state / "mu3lab.db")
        self.state.ensure_home_machine("Small", "small")
        self.state.add_machine("big", "Big", iso(MOVED), node_id="n1")
        self.state.set_preferred_home("big")
        self.state.set_home_epoch("small", "stand_in")
        with self.state._connect() as conn:
            conn.execute("UPDATE home_epoch SET since = ?", (iso(MOVED),))

    def big_is(self, state: str, since: datetime) -> None:
        self.state.set_machine_state("big", state, now=iso(since))


class Offer(Case):
    def test_the_banner_asks_once_the_usual_home_came_back_after_home_moved(self) -> None:
        self.big_is("on", MOVED + timedelta(hours=2))
        self.assertEqual(hand_back.offer(self.paths), "big")

    def test_no_banner_while_it_is_off_or_when_it_was_on_all_along(self) -> None:
        self.big_is("offline", MOVED + timedelta(hours=1))
        self.assertEqual(hand_back.offer(self.paths), "")
        self.big_is("on", MOVED - timedelta(hours=1))  # a deliberate move: it never left
        self.assertEqual(hand_back.offer(self.paths), "")

    def test_not_now_hides_it_for_a_day(self) -> None:
        self.big_is("on", MOVED + timedelta(hours=2))
        now = MOVED + timedelta(hours=3)
        hand_back.snooze("dak", self.paths, now=now)
        self.assertEqual(hand_back.offer(self.paths, now=now + timedelta(hours=23)), "")
        self.assertEqual(hand_back.offer(self.paths, now=now + timedelta(hours=25)), "big")

    def test_automatic_has_no_banner(self) -> None:
        self.big_is("on", MOVED + timedelta(hours=2))
        self.state.set_home_settings("dak", hand_back="auto")
        self.assertEqual(hand_back.offer(self.paths), "")


class Automatic(Case):
    def setUp(self) -> None:
        super().setUp()
        self.state.set_home_settings("dak", hand_back="auto")
        self.asked: list[str] = []

    def tick(self, at: datetime, busy: int = 0, fails: bool = False) -> str:
        def request(target, choices, actor, *, paths):
            self.asked.append(target)
            if fails:
                raise make_home.MakeHomeError("Big is asleep.")

        return hand_back.tick(self.paths, now=at, busy=lambda _p: busy, request=request)

    def test_home_moves_back_after_five_quiet_minutes(self) -> None:
        back = MOVED + timedelta(hours=2)
        self.big_is("on", back)
        self.assertEqual(self.tick(back + timedelta(minutes=2)), "")
        self.assertEqual(self.tick(back + timedelta(minutes=6), busy=1), "")
        self.assertEqual(self.tick(back + timedelta(minutes=6)), "big")
        self.assertEqual(self.asked, ["big"])

    def test_a_move_that_failed_is_tried_again_an_hour_later(self) -> None:
        back = MOVED + timedelta(hours=2)
        self.big_is("on", back)
        self.assertEqual(self.tick(back + timedelta(minutes=6), fails=True), "")
        self.assertEqual(self.tick(back + timedelta(minutes=30)), "")
        self.assertEqual(self.tick(back + timedelta(minutes=70)), "big")
        self.assertEqual(records.get(*hand_back.TRIED, self.paths)["machine"], "big")


if __name__ == "__main__":
    unittest.main()
