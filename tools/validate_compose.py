"""Validate rendered app projects and connector Compose files in a temporary runtime.

This executes `docker compose config` only: it never starts a container,
creates a Docker network or reads/writes production runtime files.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ctl.engine.compose import option_env
from ctl.engine.project import Facts
from ctl.engine.runtime import render_rules
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import load
from ctl.rules import rules_for
from ctl.store.env_secrets import runtime_env_text
from ctl.store.workflows import JobIdentity

ROOT = Path(__file__).resolve().parents[1]
# Rules that write the installing owner into first-start settings need one, as at install.
OWNER = JobIdentity(owner_uid="test-only", email="owner@example.test", username="owner", display_name="Owner")


def main() -> int:
    catalog = load()
    with tempfile.TemporaryDirectory(prefix="mu3lab-compose-check-") as folder:
        paths = RuntimePaths(Path(folder))
        facts = Facts("compose-test.example.ts.net", paths, catalog)
        env = {
            **os.environ,
            "MU3LAB_DATA_ROOT": str(paths.data),
            "MU3LAB_INGRESS_TOKEN": "test-only",
            "AUTHENTIK_ENV_FILE": "/dev/null",
            "MU3LAB_VAULT_ENV_FILE": "/dev/null",
            "MU3LAB_RELAY_CONFIG": "/dev/null",  # written by ctl.sharing.tailnet_relay when the relay starts
            # Asked of Tailscale at install; a checker without Tailscale gets a placeholder tailnet address.
            "MU3LAB_TAILNET_IP": "100.64.0.1",
            # Asked of Docker for ContextForge; a checker without Mu3Lab's networks gets a placeholder.
            "CONTEXTFORGE_CONNECTOR_NETWORKS": '["172.30.0.0/16"]',
            # A machine's backup client gets both from the start command (ctl/backup/remote.py).
            "KOPIA_PASSWORD": "test-only",
            "MU3LAB_BACKUP_HOOK_TOKEN": "test-only",
            # The machine link gets its keys, its two Caddyfiles and its logs folder from the start command
            # (ctl/machines/link.py).
            "MU3LAB_JOIN_TOKEN": "test-only",
            "MU3LAB_LINK_TOKEN": "test-only",
            "MU3LAB_LINK_CADDYFILE": "/dev/null",
            "MU3LAB_ALIASES_CADDYFILE": "/dev/null",
            "MU3LAB_LINK_LOGS": str(Path(folder) / "link-logs"),
            # A photo import gets its one-time Immich key and the export's folder when it runs (apps/immich/hooks.py).
            "IMMICH_KEY": "test-only",
            "MU3LAB_IMPORT_FOLDER": str(Path(folder) / "import"),
            "MU3LAB_UID": str(os.getuid()),
            "MU3LAB_GID": str(os.getgid()),
            # The media share gets its one login line when it starts (ctl/machines/media_share.py).
            "MU3LAB_SHARE_USER": "mu3lab:test-only:e:33:33",
        }
        # Explicit manifest defaults for first-start rules and required settings.
        projects = []
        options: dict[Path, Path] = {}  # an app's copy with an optional part switched on -> that part
        for app in catalog.apps:
            project = render_rules(app, facts, rules_for(app.manifest), OWNER)
            values = {field.env: "test-only" for field in app.manifest.configuration if field.required}
            if app.manifest.sign_in.oidc:
                oidc = app.manifest.sign_in.oidc
                values[oidc.env.client_id] = oidc.client_id
            envfile = project / ".env"
            envfile.write_text(envfile.read_text() + runtime_env_text(values))
            projects.append(project / "docker-compose.yml")
            for option in sorted(project.glob("docker-compose.option-*.yml")):
                # Checked switched on, with every setting it may need filled in.
                switched = project.parent / f"{project.name}+{option.stem.removeprefix('docker-compose.')}"
                shutil.copytree(project, switched)
                every = {field.env: "test-only" for field in app.manifest.configuration} | {option_env(option): "true"}
                (switched / ".env").write_text(envfile.read_text() + runtime_env_text(every))
                options[switched / "docker-compose.yml"] = switched / option.name
            for connector in app.connectors:
                if connector.builtin:
                    continue  # the app serves MCP itself; its Compose project is validated above
                # Clone source into a private temp folder: no `.env` in the checkout.
                source = app.connector_folder(connector.id)
                target = paths.projects / ("mcp-" + connector.id)
                shutil.copytree(source, target)
                settings = {field.env: "test-only" for field in connector.credentials}
                settings.update({secret.env: "test-only" for secret in connector.secrets})
                (target / ".env").write_text(runtime_env_text(settings))
                projects.append(target / "docker-compose.yml")
        projects.extend(options)
        for source in (ROOT / "platform").glob("*/docker-compose.yml"):
            target = paths.projects / ("platform-" + source.parent.name)
            shutil.copytree(source.parent, target)
            (target / ".env").write_text("")
            projects.append(target / "docker-compose.yml")
        failures: list[str] = []
        for compose in projects:
            proc = subprocess.run(
                [
                    "docker",
                    "compose",
                    "--env-file",
                    str(compose.parent / ".env"),
                    "-f",
                    str(compose),
                    *(["-f", str(options[compose])] if compose in options else []),
                    "config",
                    "--quiet",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode:
                failures.append(compose.parent.name + ": " + proc.stderr.strip())
        # Report every failing project, not only the first, so none hides behind another.
        for failure in failures:
            print(failure)
        print(f"{len(projects) - len(failures)} of {len(projects)} rendered Compose projects validated.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
