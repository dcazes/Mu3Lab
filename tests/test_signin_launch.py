"""An app that starts its Authentik sign-in through a JSON call (LobeChat), checked right after a start or move."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import httpx

from ctl.lifecycle import signin_check

ORIGIN = "https://home.ts.net:8457"
AUTHORIZE = "https://home.ts.net/application/o/authorize/?client_id=x"


def client(*statuses: int) -> tuple[httpx.Client, list[int]]:
    """A client whose launch answers each status in turn, then the sign-in address."""
    asked: list[int] = []
    answers = iter(statuses)

    def handle(_request: httpx.Request) -> httpx.Response:
        status = next(answers)
        asked.append(status)
        return httpx.Response(status, json={"url": AUTHORIZE} if status == 200 else {})

    return httpx.Client(transport=httpx.MockTransport(handle)), asked


class JsonLaunchTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.object(signin_check.time, "sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_app_still_warming_up_is_asked_again(self) -> None:
        http, asked = client(502, 503, 200)
        response = signin_check._json_launch("lobehub", http, ORIGIN)
        self.assertEqual((response.headers["location"], asked), (AUTHORIZE, [502, 503, 200]))

    def test_one_that_keeps_failing_says_how(self) -> None:
        http, _asked = client(*[500] * signin_check.LAUNCH_TRIES)
        with self.assertRaisesRegex(
            signin_check.SignInError, r"LobeChat did not start an Authentik sign-in \(HTTP 500\)"
        ):
            signin_check._json_launch("lobehub", http, ORIGIN)

    def test_a_refusal_is_not_asked_again(self) -> None:
        http, asked = client(403)
        with self.assertRaises(signin_check.SignInError):
            signin_check._json_launch("lobehub", http, ORIGIN)
        self.assertEqual(asked, [403])
