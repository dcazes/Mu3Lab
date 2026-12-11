"""Grocy's steps for Mu3Lab: everyone in the household shares one Grocy, so what is in it stays
when someone leaves for good (ctl/household/departures.py)."""

from __future__ import annotations

from ctl.engine.hooks import AppHooks


class Hooks(AppHooks):
    shared_data = "The household's groceries, stock and shopping lists"
