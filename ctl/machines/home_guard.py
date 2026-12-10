"""Which home is the newest: the generation number every move of the home adds one to (docs/multi-machine-plan.md, 16.7).

The database records it (``home_epoch``); a plain file, ``state/home-generation``, holds the same number
so the agent and the start-up guard can read it without the database. Standard library only.
"""

from __future__ import annotations

import os
from pathlib import Path

FILE = "home-generation"


def read(state: Path) -> int:
    """The generation this machine last served or followed; 0 when it never recorded one."""
    try:
        return max(0, int((state / FILE).read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return 0


def write(state: Path, generation: int) -> None:
    """Record ``generation`` (never half-written, 0600)."""
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = state / f".{FILE}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(f"{int(generation)}\n")
    os.replace(temporary, state / FILE)
