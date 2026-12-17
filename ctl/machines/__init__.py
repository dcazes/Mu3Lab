"""One Mu3Lab across several computers in the home (docs/multi-machine-plan.md, section 4.2).

- The always-on home machine is the only brain: dashboard, worker, state database, sign-in, vault,
  front door and backups. Other machines hold only their apps' projects and data, so a sleeping
  machine never blocks a decision.
- Other machines' Docker is driven from home over SSH (``docker --context mu3lab-<id>``), added in
  one place (``ctl.host.actions``), so the engine works unchanged. The compose files are read at
  home, and each project folder is mirrored to the machine that runs it.
- machine-link (``platform/machine-link``) makes an app on another machine answer on this one's
  loopback address and Docker networks, and lets in only requests carrying the link token.
- A small agent on each other machine does what Docker can't (host facts, receiving project folders,
  idleness, suspend, updating itself). Home calls it; it never calls home.
- The tailnet relay runs on every machine, so apps everywhere sign in through home's private name.

Phase 1 knows about machines but only ever has one: the home machine.
"""

from __future__ import annotations

# Defined in ctl.store, the lower layer, so ControlState validates with the same values.
from ctl.store.control_state import MACHINE_ICONS as MACHINE_ICONS  # keys the dashboard maps to its icons
from ctl.store.control_state import MACHINE_POWER, MACHINE_STATES

SERVICE_ID = "system:machines"
HOME_CONTEXT = "default"  # the home machine's Docker context
CONTEXT_PREFIX = "mu3lab-"  # other machines: "mu3lab-<id>"
AGENT_PORT = 7731  # on each other machine's tailnet address
LINK_CONTROL_PORT = 7732  # on the home machine's tailnet address: join + backup hooks
LINK_HEADER = "X-Mu3Lab-Link"
LINK_UNREACHABLE_HEADER = "X-Mu3Lab-Link-Unreachable"  # a link's own 502: the other machine can't be reached
PROBE_AGENT = "Mu3Lab-Probe"  # User-Agent of Mu3Lab's own periodic requests, which never count as someone using an app
HASH_HEADER = "X-Mu3Lab-Sha256"  # a project folder upload to the agent: the tar.gz's SHA-256
PROTOCOL = 1  # what a joining computer and its agent speak; a different number is refused at join
KEY_MARKER = "mu3lab-home"  # the comment on home's SSH key, so the agent can find and remove its line
PREVIOUS_HOME = "state.previous-home"  # home's own state, kept on the old home after Make home (docs 14.6)
INCOMING = "state.incoming"  # on another machine: home's state, waiting to take the place of its own
RSYNC_PORT = 7733  # a move's temporary rsync daemon, on the receiving machine's tailnet address
STATES = MACHINE_STATES
POWER = MACHINE_POWER
