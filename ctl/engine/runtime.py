"""Render runtime projects with their manifest's environment rules."""

from __future__ import annotations

from functools import partial
from pathlib import Path

from ctl.catalog.registry import Service, load
from ctl.engine.project import Facts, render
from ctl.engine.service_state import tailnet_dns_name
from ctl.host.runtime import RuntimePaths
from ctl.manifest.catalog import App
from ctl.rules import Rule, rules_for
from ctl.store import onboarding as onboarding_state
from ctl.store.workflows import JobIdentity


def render_rules(
    app: App,
    facts: Facts,
    rules: list[Rule],
    owner: JobIdentity | None,
    *,
    copy_files: bool = True,
    stage: bool = False,
) -> Path:
    return render(
        app,
        facts,
        hooks=[partial(rule.prepare_env, owner=owner, paths=facts.paths) for rule in rules],
        copy_files=copy_files,
        stage=stage,
    )


def render_service(service: Service, root: Path, *, copy_files: bool = True) -> Path:
    catalog = load().catalog
    app = catalog.get(service.id)
    paths = RuntimePaths()
    return render_rules(
        app,
        Facts(tailnet_dns_name(), paths, catalog),
        rules_for(app.manifest),
        onboarding_state.read(service.id, paths).get("owner"),
        copy_files=copy_files,
    )
