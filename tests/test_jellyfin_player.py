import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ctl.home.app_widgets import WidgetError

spec = importlib.util.spec_from_file_location("jellyfin_widgets", Path("apps/jellyfin/widgets.py"))
jellyfin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jellyfin)

SESSIONS = [
    {"Id": "mine", "UserId": "me", "NowPlayingItem": {"Id": "a" * 32, "Name": "Film", "Type": "Movie"}},
    {"Id": "theirs", "UserId": "them", "NowPlayingItem": {"Id": "b" * 32, "Name": "Secret", "Type": "Movie"}},
    {"Id": "idle", "UserId": "me"},
]


class NowPlayingTests(unittest.TestCase):
    def setUp(self) -> None:
        patches = (
            mock.patch.object(jellyfin, "_viewer", return_value="me"),
            mock.patch.object(jellyfin, "_as_service", return_value=SESSIONS),
            mock.patch.object(jellyfin, "_service", return_value=("token", "svc")),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_only_the_viewers_own_players_show(self) -> None:
        players = jellyfin.player(SimpleNamespace())["view"]["players"]
        self.assertEqual([item["session"] for item in players], ["mine"])

    def test_someone_elses_player_cannot_be_controlled(self) -> None:
        ctx = SimpleNamespace(payload={"session": "theirs"}, request=mock.Mock())
        with self.assertRaises(WidgetError):
            jellyfin.player_action(ctx, "PlayPause")
        ctx.request.assert_not_called()

    def test_play_pause_goes_to_the_viewers_session(self) -> None:
        ctx = SimpleNamespace(payload={"session": "mine"}, request=mock.Mock())
        jellyfin.player_action(ctx, "PlayPause")
        self.assertEqual(ctx.request.call_args.args[:2], ("POST", "/Sessions/mine/Playing/PlayPause"))

    def test_unknown_commands_are_refused(self) -> None:
        with self.assertRaises(WidgetError):
            jellyfin.player_action(SimpleNamespace(payload={"session": "mine"}), "Seek")

    def test_pictures_only_of_what_the_viewer_plays(self) -> None:
        with self.assertRaises(WidgetError):
            jellyfin.player_file(SimpleNamespace(), "b" * 32)


if __name__ == "__main__":
    unittest.main()
