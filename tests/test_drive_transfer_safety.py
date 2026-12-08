"""Deleting a folder through the mover container must never reach above the folder it was given."""

from __future__ import annotations

import shlex
import unittest
from pathlib import Path
from unittest import mock

from ctl.drives import transfer


class DeleteGuardTests(unittest.TestCase):
    def delete(self, place: Path) -> mock.MagicMock:
        with mock.patch.object(transfer, "mover") as mover:
            transfer.delete(transfer.Endpoint(None, place), lambda _line: None)
        return mover

    def test_a_folder_with_a_name_is_deleted_through_its_parent(self):
        mover = self.delete(Path("/srv/mu3lab/media/photos"))
        script = mover.call_args.args[0][0]
        self.assertIn("find /parent/photos -mindepth 1 -delete", script)
        self.assertEqual(mover.call_args.args[1], [(Path("/srv/mu3lab/media"), "/parent", False)])

    def test_a_name_with_shell_characters_stays_one_word(self):
        mover = self.delete(Path("/srv/x/a b'; rm -rf x"))
        script = mover.call_args.args[0][0]
        words = shlex.split(script)  # what the shell in the mover container would see
        self.assertNotIn("rm", words)  # the name's own "rm -rf /" is part of a word, never a command
        self.assertTrue(any(word.startswith("/parent/a b'; rm -rf x") for word in words), words)

    def test_names_that_are_not_a_folder_of_their_own_are_refused(self):
        for place in (Path("/"), Path("/srv/mu3lab/..")):
            with self.subTest(place=str(place)):
                with mock.patch.object(transfer, "mover") as mover:
                    with self.assertRaises(transfer.TransferError):
                        transfer.delete(transfer.Endpoint(None, place), lambda _line: None)
                mover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
