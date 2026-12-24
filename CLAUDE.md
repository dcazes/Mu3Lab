# Mu3Lab

A control plane that installs, connects, updates, backs up and moves self-hosted apps for one household, on one or more Linux computers. Python (`ctl/`) serves an API and runs jobs; a React dashboard (`dashboard/`) shows it; each app is a folder in `apps/`.

Read when the work touches it: [PRODUCT.md](PRODUCT.md) (who it is for, wording), [DESIGN.md](DESIGN.md) (every UI change), [docs/architecture.md](docs/architecture.md), [docs/development.md](docs/development.md) (builds, releases), [docs/chat-connectors.md](docs/chat-connectors.md). `docs/multi-machine-plan.md` is a plan: where it and the code differ, the code is right.

## Is this checkout also the running install?

Check first: `systemctl --user cat mu3lab-ctl mu3lab-agent | grep WorkingDirectory`. If it names this folder, a household is using it:

- **Never run `uv run`, `uv sync` or `make` targets that use them with the default environment.** They rebuild the live `.venv`. Set `UV_PROJECT_ENVIRONMENT` to a scratch folder and use its `bin/python`.
- `tools.dashboard build` replaces the dashboard people are using. Build and check the UI in a copy of `dashboard/`.
- `apps/*/app.yaml` is re-read from disk at once, but Python models only when `mu3lab-ctl` and `mu3lab-worker` restart. A new manifest field answers HTTP 500 until then.
- Don't press buttons, run jobs or start a second worker on it. Hand over a list of live checks instead.
- Others may be editing the same folder: format and `git add` only the files you changed.

## Commands

`PY` is `.venv/bin/python`, or the scratch environment's.

| Need | Command |
| --- | --- |
| One test module | `$PY -m unittest tests.test_machine_moves` |
| All Python tests, in parallel (about a minute) | `ls tests/test_*.py \| sed 's/\.py$//; s#/#.#' \| xargs -r -n 5 -P 8 $PY -m unittest 2>&1 \| grep -E '^(FAIL\|ERROR\|FAILED)'` (no output: all passed) |
| Lint and types | `ruff check . && ruff format --check . && mypy && $PY tools/check_no_app_ids.py` |
| Compose files | `$PY -m tools.validate_compose` |
| Dashboard: types, lint, format, tests | `$PY -m tools.dashboard check` (in a pinned Node container; one at a time per folder) |
| After changing `ctl/api/models.py` or a route | `make api-schema` |
| Voice agent | `cd apps/livekit/voice-agent && .venv/bin/python -m pytest -q` |
| Everything CI runs | `make verify` and `make verify-security` |

Tests must load `tests/__init__.py`, which points them away from `/srv/mu3lab`. Naming modules as `tests.…` does; `unittest discover -s tests` without `-t .` does not, and has written fake jobs into a live database. A bare `$PY -m unittest` (no names, as when `xargs` gets an empty list) did the same; `tests/__init__.py` now refuses it.

## Where things go

- `ctl/__init__.py` maps the packages. Modules directly in `ctl/` are started by name from outside Python: don't move them.
- Shared code never names an app. App facts belong in `apps/<id>/app.yaml`, exceptions in its `hooks.py` or `scripts/`, repeated behaviour in `ctl/rules/`. Find platform apps by capability.
- Run commands through `ctl.host.process` and Docker through `ctl.host.actions`: they add time limits, cancelling and the right machine.
- Copy big data with `ctl.drives.transfer`: it resumes, retries and compares.
- `dashboard/openapi.json`, `src/api/schema.ts` and `src/api/models.ts` are generated and committed on purpose, so an API change that breaks the UI fails CI. Never edit them by hand.
- A new recurring check needs a reason: upkeep runs on events with an hourly safety pass.

## Before deleting "unused" code

Search the whole repo, including YAML, tests and strings. These are found by name, not imported:

- widget functions in `apps/*/widgets.py` (`<widget>`, `_settings`, `_action`, `_file`) and `Hooks` in `apps/*/hooks.py`
- `@register` rules, FastAPI routes and Pydantic validators
- `apps/*/scripts/*`, which run inside the app's container and answer with `MU3LAB_OUTPUT key=value`

Then delete the tests that only covered it. A test that mocks the removed function but protects something else must keep protecting it.

## Safety rules

- Archives and file names from outside: resolve the full path and check it is still inside the target folder. Refusing `..` is not enough (`files//etc/x`).
- Never a fixed name in `/tmp`. Keep the bytes in memory or use `tempfile`.
- Downloads: HTTPS only (`curl --proto '=https'`) and checked against a pinned SHA-256. Pin images by digest and build tools by version.
- Our own chat connectors run as an ordinary user (`USER`), with `no-new-privileges`.
- A pattern run on outside text must not backtrack: no two neighbouring repeats that can match the same characters.
- Secrets go through the environment or a private file, never on a command line or in a log.
- This repository is public: no household names, addresses or logs.

## Scanner findings (SonarQube)

Read the code behind a finding before changing it; don't change working code to quiet a tool. Reviewed on 2026-12-24 and kept on purpose:

- AES-CBC, SHA-1 OAEP and one-round PBKDF2 in `ctl/integrations/vaultwarden/` are Bitwarden's protocol; MD5 in Navidrome is Subsonic's.
- Plain HTTP between machines runs inside Tailscale's encryption; the rest is loopback, container networks or home-network apps.
- `platform/file-mover` runs as root to keep file owners.
- `uv --no-build` fails: `chacha20poly1305` is published as source only.
- Radio groups and menus use roving focus (`lib/roving.ts`): their buttons take focus, not the container.
- `Params` and `params` on rules are the class and its value.

## Style

- Smallest change that fully works; reuse what is here. A known limit gets a `shortcut:` comment saying when to upgrade.
- Comments, UI text and commit messages use plain English and say why. Commits: `fix(machines): what is different now`.
- Test decisions with plain data. Don't write tests against a pretend app server: they passed while the real app refused. Check those on a real one.
