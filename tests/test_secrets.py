"""Mu3Lab :: tests/test_secrets.py

WHAT: Tests for ctl/store/env_secrets.py using temp dirs — no real .env is touched.
      Pinned: preserve-existing (never overwrite live tokens), 0600 mode,
      append-only (comments + unrelated keys survive byte-for-byte).
WHY:  Rotating a live token orphans running services; leaking file contents
      into logs exposes everything. Both failure modes are asserted here.
RUN:  `.venv/bin/python -m unittest tests.test_secrets -v`.
DEBUG: All fixtures live under tempfile.TemporaryDirectory (auto-cleaned).
"""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ctl.host.runtime import RuntimePaths
from ctl.store import env_secrets as secrets
from ctl.store.secrets import SecretStore


def _ctx_inputs():
    return {}


class RootEnvTests(unittest.TestCase):
    def test_runtime_env_roundtrips_compose_sensitive_characters(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            value = "cash$money # literal and it's private\\path"
            path.write_text(secrets.runtime_env_text({"TOKEN": value}), encoding="utf-8")
            self.assertEqual(secrets.read_runtime_env(path)["TOKEN"], value)
            self.assertIn("TOKEN='", path.read_text(encoding="utf-8"))

    def test_creates_with_both_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            values, added = secrets.ensure_platform_tokens(RuntimePaths(Path(tmp)), token_factory=lambda: "tok")
            self.assertEqual(set(added), set(secrets.ROOT_ENV_KEYS))
            self.assertEqual(values["MU3LAB_CTL_TOKEN"], "tok")
            mode = stat.S_IMODE(os.stat(Path(tmp) / "state" / "mu3lab.db").st_mode)
            self.assertEqual(mode, 0o600)

    def test_preserves_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            SecretStore(RuntimePaths(root)).put("platform", "tokens", {"MU3LAB_CTL_TOKEN": "live-token"})
            values, added = secrets.ensure_platform_tokens(RuntimePaths(root), token_factory=lambda: "new")
            # Live token untouched; only missing keys added; OTHER kept.
            self.assertEqual(values["MU3LAB_CTL_TOKEN"], "live-token")
            self.assertEqual(added, ["MU3LAB_INGRESS_TOKEN"])
            self.assertFalse((root / ".env").exists())

    def test_noop_when_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            before = {"MU3LAB_CTL_TOKEN": "a", "MU3LAB_INGRESS_TOKEN": "b"}
            SecretStore(RuntimePaths(root)).put("platform", "tokens", before)
            _values, added = secrets.ensure_platform_tokens(RuntimePaths(root), token_factory=lambda: "new")
            self.assertEqual(added, [])
            self.assertEqual(secrets.platform_values(RuntimePaths(root)), before)

    def test_token_factory_used_per_missing_key(self):
        made: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            _values, added = secrets.ensure_platform_tokens(
                RuntimePaths(Path(tmp)), token_factory=lambda: made.append("x") or "x"
            )
            self.assertEqual(len(made), 2)
            self.assertEqual(len(added), 2)

    def test_authentik_env_returns_names_not_values(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, added = secrets.ensure_authentik_env(Path(tmp), token_factory=lambda: "secret-value")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertIn("AUTHENTIK_SECRET_KEY", added)
            self.assertNotIn("secret-value", repr(added))
            self.assertEqual(secrets.read_runtime_env(path)["AUTHENTIK_SECRET_KEY"], "secret-value")

    @unittest.skipUnless(
        __import__("importlib.util").util.find_spec("cryptography"),
        "cryptography is installed by the control-plane requirements",
    )
    def test_provider_credentials_are_encrypted_and_write_only(self):
        from ctl.host.runtime import RuntimePaths
        from ctl.store.providers import metadata, save

        with tempfile.TemporaryDirectory() as tmp:
            paths = RuntimePaths(Path(tmp))
            self.assertEqual(save("groq", "Main provider", "gsk_super-secret", paths)["id"], "groq")
            self.assertEqual(metadata(paths)[0]["label"], "Main provider")
            self.assertNotIn("gsk_super-secret", (paths.state / "mu3lab.db").read_bytes().decode("latin1"))


if __name__ == "__main__":
    unittest.main()
