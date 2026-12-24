"""The app engine: renders Compose projects and installs, starts, updates, restores and removes apps."""

from __future__ import annotations

from ctl.host import actions
from ctl.machines import registry

# Every process that runs the engine (worker, API, installer, power, self-update) imports this
# package, so each sends an app's Compose commands to the machine the app is placed on. Installed
# here rather than in ctl.host, which sits below ctl.machines (docs/multi-machine-plan.md, 7.7).
actions.context_resolver = registry.context_for_project
actions.machine_away = registry.away
