# Several machines: plan

Status: plan, written 2026-12-01 on `feature/multi-machine`, with Phase 10 added 2026-12-02.
**Updated 2026-12-08: Phases 1–9 are built on `feature/multi-machine`; Phase 10 is not.** The text below
is still the plan as written, so where the code differs the code wins (the review in
`REVIEW-feature-multi-machine.md` lists the differences that matter). Phases 1–9 are option A (the
small machine is always home). Phase 10 is option B (home can move to whichever machine is on), and it
waits for the owner's tests of Phases 1–9.

This plan lets one Mu3Lab run across several computers in the same home. It is written so that a
smaller model can build it phase by phase. Every phase says which files to add or change, what
each change does, how to test it and where to stop and commit. Read sections 1–6 before starting
any phase: they hold the decisions and the vocabulary that every phase relies on.

---

## 0. Rules for whoever builds this

- Work on `feature/multi-machine`. Commit at the end of each phase (and more often inside the large
  ones), with messages ending in `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Don't
  push.
- Tests: `make test` (it runs `unittest` with `-t .`, which keeps tests away from the live
  `/srv/mu3lab`). Never run `uv run` or `uv sync` with the default environment in the live
  checkout, because it recreates the live `.venv`: use a scratch `UV_PROJECT_ENVIRONMENT`.
- After changing any Pydantic API model, run `make api-schema` so `dashboard/src/api/schema.ts` and
  the dashboard types follow. After changing any `app.yaml` or manifest model, the live dashboard
  needs `mu3lab-ctl` and `mu3lab-worker` restarted, or it answers 500.
- Don't test on the live install. Every phase ends with a list of live checks for the owner.
- Don't write tests that fake an app's server. Unit-test the decisions (placement rules, plans,
  rendered configuration, state changes) with plain data. Real machines are checked live.
- Keep `docs/architecture/workspace.dsl` in step (section 18) and run `make architecture-check`.
- Words on screen follow section 2. Never show "node", "agent", "context", "hub" or "helper" to a
  person: those are code words.

---

## 1. Goal and decisions

**Goal.** A household has a big, powerful computer that doesn't need to run all the time, and a
small one that is always on. The small one runs the things people expect at any hour (sign-in,
passwords, the dashboard, photos, Jellyfin). The big one runs heavy, occasional apps (local AI
models, speech, game streaming, batch work), sleeps when idle and is woken when wanted. The
dashboard keeps working while the big one sleeps. Moving an app from one machine to the other is a
button, and it is done safely: copy, compare, switch, and keep the old copy until the admin deletes
it.

**Decisions the owner made (2026-12-01):**

| Question | Answer |
| --- | --- |
| Which machine is Mu3Lab's home (dashboard, sign-in, vault, backups)? | **The small always-on machine.** The big one joins as an extra machine that sleeps. The current install, which runs on the big machine, moves its home once, with a guided step (Phase 8). |
| How does the dashboard show machines? | **A machine switcher.** A picker switches the dashboard between machines. Each machine has its own Home boards and Apps list. |
| What happens when someone needs an app on a sleeping machine? | **Admins wake it.** Members see "Asleep" and can ask an administrator, who gets an alert with a Wake button. Nothing wakes a machine just because a request arrived. |
| Sleep or shut down when idle? | **Sleep (suspend).** It wakes in about 5–15 seconds. |
| Which apps may run on which machine? (2026-12-02) | **Any app on any machine; the person chooses.** The only exception is Mu3Lab's core (Caddy, Authentik, Vaultwarden, Kopia): those four make a machine the home machine, so they stay together and move only with "Make this the home machine" (Phase 8). Nothing is refused or warned about because a machine sleeps. |
| Jellyfin and the downloading apps? (2026-12-02) | **One media group.** Seerr reaches Jellyfin over Jellyfin's private Docker network, so Jellyfin, Seerr, qBittorrent, Sonarr, Radarr, Prowlarr and Cleanuparr always run on the same machine and move together. |
| Should the dashboard work when **either** machine is off? (2026-12-02) | **Yes, later: Phase 10 ("home follows the power").** It is built only after Phases 1–9 are done **and the owner has tested them**. Low energy: no background sync; the core is copied at a handover and when the standby is awake anyway for its backup. The address follows the home through Tailscale Services. |

**Defaults chosen in this plan.** The owner can change any of these; each is a single setting or
constant.

| Default | Why | Where it lives |
| --- | --- | --- |
| A machine that sleeps goes to sleep after **60 idle minutes**. | Long enough not to interrupt a session; short enough to save power. | Machine → Power, `machines.idle_minutes` |
| **Wake it for the weekly backup** is on for sleeping machines. | Backups must not depend on someone remembering to wake it. This is a scheduled wake, not a wake on request. | Machine → Power, `machines.wake_for_backups` |
| Chat falls back to a hosted model while the local-model machine sleeps, when a hosted model is set up. Otherwise the model shows "(asleep)". | No silent waking (owner's choice), and chat keeps working when it can. | LiteLLM fallbacks (Phase 7) |
| Apps can only reach each other across machines over **HTTP**. Databases, MQTT and UDP stay on one machine with their app. | HTTP through a proxy is reliable; everything else is not worth the risk. | Placement rules (section 6) |
| A machine that sleeps must be on the **same home network** as the home machine. | Wake-on-LAN magic packets don't cross routers or Tailscale. | Add-machine checks |
| The old copy of a moved app stays on its old machine until the admin deletes it. | Same rule as the library moves built in December 2026. | Move app |
| Members see the switcher too, but only the machines that hold an app they can open. | The switcher is the dashboard's navigation now; hiding it from members would leave them stuck on one machine. | Switcher |

---

## 2. Words

| On screen | In code | Meaning |
| --- | --- | --- |
| **machine** | `Machine`, table `machines` | A computer running part of Mu3Lab. |
| **home machine** | `role = "home"` | The one machine with the dashboard, its worker and the state database, sign-in (Authentik), the vault (Vaultwarden), the front door (Caddy), the Tailscale private addresses people open, and the backup server (Kopia). There is exactly one. |
| **other machines** | `role = "helper"` | Every machine that joined the home machine. They run apps and nothing else of Mu3Lab's core. |
| **Always on** / **Sleeps when idle** | `power = "always_on" \| "sleeps"` | The machine's power habit. The home machine is always Always on. |
| **On, Asleep, Waking up, Going to sleep, Not answering, Joining, Updating** | `state` | A machine's state (section 9). |
| **Asleep** (app) | display state `asleep` | An app whose machine sleeps. Shown grey with a moon. |
| **Move to another machine** | job `system:machines` / `move-app` | Moving an app and its data to another machine. |
| **Make this the home machine** | job `make-home` | Moving Mu3Lab's home to another machine. |
| **Ask to wake** | wake request | A member asking the administrators to wake a machine. |

---

## 3. What other products do, and what we take from them

| Product | How it handles several machines | What we take | What we avoid |
| --- | --- | --- | --- |
| **Komodo** (Core + Periphery) | One Core (database, API, UI) and a small Periphery agent on each server. Stacks are Compose projects pinned to a server, and deploy order can span servers. Periphery accepts only Core's IP and passkey. | One central brain plus small helpers. Compose projects pinned to a machine. Helpers that accept only the brain's address and a secret. | Core needing open inbound ports on every server. We use Tailscale. |
| **Portainer** (environments, agent / edge agent) | A Home list of environments, then you pick one and manage it. The agent needs port 9001; edge agents dial out. | An environment picker as the main navigation: our **machine switcher**. A clear list of machines with their state. | Showing the same host twice when it is registered two ways. A machine is registered once, by its Tailscale node ID. |
| **Coolify / Dokploy** | Servers are added over SSH. Each app has a Server setting chosen at creation, and can be redeployed to another. Dokploy runs a separate proxy per server and doesn't cluster. | **Docker over SSH** to reach another machine's Docker. A per-app "Runs on" choice made at install and changeable later. | Calling it high availability: Coolify's own docs say attaching more servers doesn't make an app highly available. |
| **Proxmox VE** (2-node cluster) | Two nodes lose quorum when one is off, and the survivor goes read-only unless a third vote (QDevice) exists. | A firm decision: **no cluster and no voting**. One home machine is the source of truth, so a sleeping machine can never block anything. | Two-node failover. |
| **Proxmox Datacenter Manager 1.0** (Dec 2025) | One central view over independent nodes and clusters, with search across all of them, central updates and migration between them. | Independent machines under one manager. Search across machines. Central updates. Moving workloads between machines. | — |
| **Unraid Connect** | A cloud dashboard with each server as a tile showing online/offline, version and health. Users report switching failing when one server is down. | Machine tiles with state, version and health. **Switching must work even when the selected machine is asleep**: the switcher reads the home machine's records, never the other machine. | Depending on the remote machine to render its own tile. |
| **ZimaOS (ZimaClient)** | A device list in the client to switch between several ZimaOS boxes, with a custom icon per device. | **A chosen icon per machine** in the switcher. | — |
| **Olares** (k3s worker nodes) | Joins workers to a master with a printed `join-command`. Labelled alpha and not for production. | A printed **one-line join command** with a one-time code. | Kubernetes and JuiceFS for a home. |
| **Plex** (several servers) | A server picker. Users complain about stale offline servers and not being able to switch when one is down. | Offline or asleep machines stay in the list with a clear state. Removing a machine really removes it. | — |
| **Sablier**, **caddy-wol**, **traefik-wol**, **wol-proxy**, **idle-less** | Start containers or wake a machine on the first request, show a waiting page, and stop after an idle session. idle-less has patterns so background polling doesn't keep waking. | The **waiting / asleep page** in the proxy's error handler. Idle sessions measured from real traffic, ignoring background polling. | Waking on request: the owner chose admins wake. |
| **Tailscale + WoL** (Tailscale's UpSnap post, tailscale-wakeonlan) | Tailscale can't carry Wake-on-LAN, a link-layer packet. An always-on machine on the home network sends it. | The **home machine sends the magic packet**, so a phone away from home can still wake the big machine through the dashboard. | — |
| **Immich remote machine learning** | Several ML URLs are tried in order, with the local one as fallback, because "the expectation of constant uptime of the remote PC was a pain point". | Precedent for an app using a sleeping machine with a fallback. Later: Immich ML on the big machine with local fallback (section 17). | — |
| **LiteLLM router** | Deployment cooldowns and ordered fallbacks after retries. | Chat falls back to a hosted model while Ollama's machine sleeps. | — |
| **Kopia repository server** | Clients connect to one repository server with a user `name@host`, each seeing its own snapshots, over TLS with a pinned fingerprint. | **One backup repository on the home machine**, with each other machine backing up to it as its own Kopia user. | — |
| **Tailscale Services** (`svc:` names, TailVIPs, several hosts per service) | A stable name that can move between hosts. Hosts must be **tagged devices**, need client 1.86+ and admin approval. | Used in Phase 10 (section 16) so the dashboard's address follows whichever machine is home. | Using it before Phase 10: tagging the home machine changes who owns it and how outside sharing works, so it is checked first (16.3). |

Sources are listed at the end of this document.

---

## 4. Architecture

### 4.1 The shape

```text
Phone / laptop (household tailnet)
  └─ https://<home-name>.<tailnet>.ts.net:<port>     ← every address stays on the home machine
       └─ HOME MACHINE (always on)
            Tailscale Serve → Caddy ingress (forward auth, as today)
              ├─ dashboard / API / worker / state DB      (only here)
              ├─ Authentik, Vaultwarden, Kopia server     (only here)
              ├─ apps placed on home                       (as today)
              └─ apps placed on another machine:
                   Caddy → 127.0.0.1:<app port>  ── machine-link (home side) ──┐
                                                                              │ HTTP over the tailnet
                                                                              │ + X-Mu3Lab-Link token
       OTHER MACHINE (always on, or sleeps)                                   │
         machine-link (its side): <tailnet-ip>:<app port> checks the token ◄──┘
           └─ 127.0.0.1:<app port> → the app's containers (as today)
         Docker  ◄── the home worker runs `docker --context mu3lab-<id> compose …` over SSH
         mu3lab-agent (tiny HTTP service on the tailnet IP): facts, project files, power, updates
         tailnet relay (so its apps reach the home machine's private name for sign-in)
         Kopia client (backs up its apps' data to the home Kopia server)
```

### 4.2 Six building blocks

1. **The home machine is the only brain.** It runs the dashboard, worker and state database, as
   now. Other machines hold no Mu3Lab state except their apps' rendered projects and data. A
   sleeping machine therefore can never block a decision, and there is nothing to vote on.

2. **Docker over SSH reaches other machines.** At join, the home machine creates a Docker context
   `mu3lab-<machine-id>` with host `ssh://<user>@<tailnet-ip>`. Every Docker and Compose command
   for an app on that machine gets `--context mu3lab-<id>` added in one place
   (`ctl/host/actions.py`), so nearly all of the engine (install, start, stop, update, logs,
   exec, `run_script`, database dumps) works unchanged. The compose files are read on the home
   machine and the containers run on the other machine.
   - **Key restriction:** the SSH key is limited to that use in `authorized_keys`:
     `restrict,from="<home tailnet ip>",command="docker system dial-stdio"`.
   - **Host key:** the other machine's SSH host key is pinned at join.

3. **Project files are mirrored.** Compose bind-mounts files from the project folder
   (`./Caddyfile`, rendered templates). The remote Docker engine looks for those paths on its own
   disk, so after every render the home machine sends the project folder to the other machine at
   the same path (`/srv/mu3lab/projects/<app>`) through the agent. The home machine keeps the
   original and remains the source of truth.

4. **machine-link makes a remote app look local** (`platform/machine-link`, one Caddy container on
   every machine with host networking).
   - **Inbound:** for each app placed on this machine that another machine needs, a listener on
     `<this tailnet ip>:<app port>`. It refuses any request without the right
     `X-Mu3Lab-Link: <token>` header and forwards the rest to `127.0.0.1:<app port>`.
   - **Outbound:** for each app placed on another machine, a listener on `127.0.0.1:<app port>`
     that forwards to that machine's inbound listener and adds the token.
   - **Why this matters:** the home Caddy ingress, the 46 Python files that call apps at
     `http://127.0.0.1:<port>`, health checks, widgets and hooks all keep working unchanged.
   - **Container names:** an app container that calls another app by name (`http://ollama:11434`,
     `http://litellm:4000`) also has to keep working. The link project has a second service on
     the shared Docker networks with **network aliases** for remote apps' Compose service names,
     forwarding the same way.

5. **A small agent covers host-only jobs** (`ctl/machines/agent.py`, run as `mu3lab-agent.service`
   on other machines, listening on `<tailnet ip>:7731`). It does only the things Docker can't:
   - report host facts (CPU, memory, GPU, drives, LAN address and MAC, Wake-on-LAN support,
     timezone);
   - receive project folders;
   - report how idle the machine is;
   - suspend;
   - update its own checkout to the home machine's release.

   It accepts only the home machine's tailnet address plus a bearer token, opens no state database
   and holds no secrets beyond its own token. It is pull-only: the home machine calls it, and it
   never calls home. So the home machine needs no new inbound listener for the agent. Joining
   (4.4) and backup hooks (Phase 9) are the two exceptions, and they go through the home
   machine's link control port.

6. **The tailnet relay runs on every machine.** Apps on another machine still sign in through
   Authentik at the home machine's private name, so their containers need the same relay
   (`ctl/sharing/tailnet_relay.py`) on their own machine, forwarding to the home name.

### 4.3 Security model

- **Root reach:** the home machine gains root-equivalent control of every machine that joins.
  Docker access is root, as it already is on the home machine. The admin agrees to this when
  joining a machine, and the Add-machine dialog says so in plain words.
- **Tailnet listeners:** every listener on a tailnet IP (agent, link inbound) is reachable by every
  device on the household tailnet, phones included. Each one therefore checks a secret and, for
  the agent, the caller's address. Never rely on "it's only the tailnet".
- **Secrets:** each machine's secrets live in the home SecretStore under scope `machine:<id>`:
  `agent_token`, `link_token`, the SSH host key fingerprint, and the home machine's SSH key pair
  (one pair, scope `machines`, name `ssh_key`). Another machine stores only its own agent token
  (`state/agent.token`, mode 0600), the link token in its link project's `.env`, and the rendered
  `.env` of the apps placed on it.
- **Rotation:** "Remove this machine" deletes the tokens, Docker context, known_hosts entry and the
  home key from the other machine's `authorized_keys` through the agent.
- **Join codes:** one-time, 30-minute, about 80 bits, stored hashed, and rate-limited to five tries
  a minute per source address.
- **Asleep page:** it shows only the app's name and the machine's name, never household data.

### 4.4 Joining, end to end

1. **Admin:** Settings → Machines → **Add a machine**. The API creates a join code and returns the
   command to run on the new computer:
   `git clone <repo> mu3lab && cd mu3lab && git checkout <home's release tag> && ./install.sh --join <home-name>.<tailnet>.ts.net/<code>`
2. **New computer:** `install.sh --join` runs a shortened installer (Phase 2):
   1. checks;
   2. system packages;
   3. Tailscale join (the same browser approval as today);
   4. Docker and its networks;
   5. NVIDIA toolkit when there's a GPU;
   6. `/srv/mu3lab` layout;
   7. OpenSSH server;
   8. Wake-on-LAN made persistent;
   9. permission to suspend;
   10. the agent service.

   It then POSTs to `http://<home tailnet ip>:7732/api/v1/machines/join` (home link control port)
   with the code, its facts, its SSH host public key, its agent token and its user name.
3. **Home machine** checks the code and records the machine (`state = joining`). It answers with
   the home SSH public key, the link token, and the home machine's tailnet IP and name.
4. **New computer** installs the key in `authorized_keys` with the restriction in 4.2, prints
   "Joined <home name>. Finish in the dashboard." and exits.
5. **Home worker** runs a `setup` job:
   1. create the Docker context and pin known_hosts;
   2. check `docker --context … info`;
   3. create the shared Docker networks on the new machine;
   4. deploy machine-link and the tailnet relay there;
   5. mark it `on`.
6. **Dashboard:** the Add-machine dialog, which was polling, moves on to "Name it" (section 11.3).

### 4.5 One request to an app on another machine

1. A browser opens `https://home.tailnet.ts.net:2283` (Immich).
2. Tailscale Serve on the home machine passes it to home Caddy at `127.0.0.1:19xxx`, which applies
   forward auth or the app's route rules as today.
3. Home Caddy does `reverse_proxy 127.0.0.1:2283`, as today.
4. The home link listening on `127.0.0.1:2283` forwards to `http://<other tailnet ip>:2283` with
   `X-Mu3Lab-Link`.
5. The other machine's link checks the token and passes the request to `127.0.0.1:2283`.
6. Immich answers.

Bodies and websockets stream through Caddy, which already handles them.

If the other machine is asleep, step 4 fails fast: the link uses `dial_timeout 2s`. Home Caddy's
generated route for that app has a `handle_errors 502 503 504` block, which shows the asleep page
(Phase 6).

---

## 5. Data model

### 5.1 Migration `ctl/store/migrations/0011_machines.sql`

```sql
CREATE TABLE machines (
    id              TEXT PRIMARY KEY,          -- slug from the name, unique, never reused ("power-pc")
    name            TEXT NOT NULL,             -- "Power PC"
    icon            TEXT NOT NULL DEFAULT 'server',   -- one of MACHINE_ICONS (section 11.1)
    role            TEXT NOT NULL CHECK (role IN ('home', 'helper')),
    power           TEXT NOT NULL DEFAULT 'always_on' CHECK (power IN ('always_on', 'sleeps')),
    idle_minutes    INTEGER NOT NULL DEFAULT 60 CHECK (idle_minutes BETWEEN 10 AND 1440),
    wake_for_backups INTEGER NOT NULL DEFAULT 1,
    keep_awake_until TEXT,                     -- ISO time, 'always', or NULL
    node_id         TEXT NOT NULL DEFAULT '',  -- Tailscale stable node ID: one machine, one row
    tailnet_ip      TEXT NOT NULL DEFAULT '',
    dns_name        TEXT NOT NULL DEFAULT '',
    ssh_user        TEXT NOT NULL DEFAULT '',
    lan_ip          TEXT NOT NULL DEFAULT '',
    lan_mac         TEXT NOT NULL DEFAULT '',
    lan_iface       TEXT NOT NULL DEFAULT '',
    lan_cidr        TEXT NOT NULL DEFAULT '',  -- "192.168.1.0/24"
    facts_json      TEXT NOT NULL DEFAULT '{}',-- last /v1/facts answer (section 7.2)
    agent_version   TEXT NOT NULL DEFAULT '',
    state           TEXT NOT NULL DEFAULT 'joining',
    state_since     TEXT NOT NULL,
    last_seen       TEXT,
    last_wake_seconds REAL,                    -- how long the last wake took, shown as "wakes in ~12 s"
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX machines_one_home ON machines(role) WHERE role = 'home';
CREATE UNIQUE INDEX machines_node ON machines(node_id) WHERE node_id != '';

-- Where each app runs. No row means the home machine: today's installs need no data change.
CREATE TABLE app_machines (
    app_id      TEXT PRIMARY KEY,
    machine_id  TEXT NOT NULL REFERENCES machines(id),
    since       TEXT NOT NULL,
    old_copy_json TEXT        -- {"machine": "...", "paths": [...], "bytes": n, "moved_at": "..."} until deleted
);

CREATE TABLE machine_joins (
    id          TEXT PRIMARY KEY,
    code_hash   TEXT NOT NULL,             -- sha256 of the code
    created_by  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    used_at     TEXT,
    machine_id  TEXT
);

CREATE TABLE machine_wake_requests (
    machine_id  TEXT NOT NULL REFERENCES machines(id),
    uid         TEXT NOT NULL,
    app_id      TEXT NOT NULL DEFAULT '',
    asked_at    TEXT NOT NULL,
    answered_at TEXT,
    PRIMARY KEY (machine_id, uid)
);
```

The migration also inserts the home machine. Its `id` is a slug of the hostname, its `name` is the
hostname title-cased, `role='home'`, `power='always_on'` and `state='on'`. Because a SQL migration
can't read the hostname, add a one-time "ensure home machine" step to `ControlState.runtime()`
start-up instead (see 7.1).

### 5.2 `ControlState` (`ctl/store/control_state.py`)

Add these methods, each a small SQL wrapper with a docstring, in the existing style:

- `machines() -> list[dict]`
- `machine(machine_id) -> dict | None`
- `home_machine() -> dict`
- `ensure_home_machine(name, slug) -> dict`
- `set_machine(machine_id, **fields)`, which validates the field names against a whitelist
- `set_machine_state(machine_id, state, *, now)`
- `delete_machine(machine_id)`
- `app_machine(app_id) -> str`, which returns the home id when there is no row
- `place_app(app_id, machine_id, old_copy: dict | None)`
- `old_copies() -> dict[str, dict]`
- `clear_old_copy(app_id)`
- `create_join(...)`, `use_join(code_hash, now) -> dict | None`, `join(join_id)`
- `ask_to_wake(machine_id, uid, app_id, now) -> bool`, which is False when the person already asked
  in the last 15 minutes
- `wake_requests(machine_id)`, `answer_wake_requests(machine_id, now)`

### 5.3 Manifest additions (`ctl/manifest/models.py`)

```python
class Placement(Model):
    """Where an app may run when Mu3Lab has more than one machine (docs/multi-machine-plan.md §6)."""

    # "home": only on the home machine (sign-in, the vault, backups, what everything else calls).
    machine: Literal["home", "any"] = "any"
    # Apps that must run on the same machine as this one (they share a private network or files).
    # The relation is symmetric: the catalog adds the reverse side, and a move moves the whole group.
    with_apps: tuple[str, ...] = ()
    # Shown in the move dialog when moving changes something people notice.
    move_note: str = ""
```

- Add `placement: Placement = Placement()` to `AppManifest`.
- In `ctl/manifest/catalog.py`:
  - make `with_apps` symmetric;
  - check that every id exists;
  - check that a `home` app doesn't list an `any` app in `with_apps`;
  - force `machine: home` for tier `foundation`.
- Set `placement` in these app manifests:

| App(s) | placement |
| --- | --- |
| ingress, authentik, vaultwarden | `machine: home` (forced by tier `foundation`) |
| kopia-ui | `machine: home` (the backup server is part of the core; owner's decision 2026-12-02) |
| qbittorrent, sonarr, radarr, prowlarr, seerr, cleanuparr, jellyfin | one `with_apps` group: they share the internal `mu3lab_media` network and qBittorrent's private network, and Seerr joins Jellyfin's private network |
| nextcloud | `move_note: "Phones and computers syncing files keep the same address; Nextcloud only shows the media libraries on its own machine."` |
| immich | `move_note: "The Immich phone app keeps the same address."` |
| jellyfin | `move_note: "TVs on the home network connect to the new machine's home address (shown after the move); set it again on each TV."` |
| every other app | default (`machine: any`): the person chooses (owner's decision 2026-12-02) |

Re-check this table against the catalog when implementing. Any app whose compose file joins an
**app-private** network of another app must list that app in `with_apps`. Add a catalog check that
enforces it by reading each compose file's `networks:`; the reusable reading lives in the catalog
already, for the external-network check.

---

## 6. Placement rules (`ctl/machines/placement.py`)

The pure functions below decide whether an app may go to a machine. They are used by install, move
and make-home. Each one takes plain data (manifest, machine records, facts, sizes) so it's easy to
unit-test.

```python
@dataclass(frozen=True)
class MovePlan:
    app_id: str
    target: str
    group: tuple[str, ...]  # the app plus everything in its with_apps group, dependency order
    blockers: tuple[str, ...]  # sentences; non-empty = the Move button stays disabled
    warnings: tuple[str, ...]  # sentences shown before confirming
    data: tuple[DataItem, ...]  # each folder / named volume / library that moves, with bytes
    total_bytes: int
    target_free_bytes: int
    gpu_switch: str  # "" | "cpu" (target has no matching GPU; install the CPU build)
    home_port_changes: tuple[str, ...]  # "Jellyfin: http://192.168.1.20:8096 → http://192.168.1.50:8096"
    downtime_seconds: int  # estimate: second copy pass + start
```

`plan_move(app_id, target_id, *, catalog, state, facts_by_machine, sizes) -> MovePlan`

**Blockers.** Each blocker is shown to the admin as written below.

| Rule | Sentence |
| --- | --- |
| `placement.machine == "home"` and the target isn't home | "{App} stays on the home machine: everything else relies on it." |
| The app already runs on the target | "{App} already runs on {Machine}." |
| A new install whose group already has an installed app on another machine | "{App} runs on the same machine as {Other}, which is on {Machine}." |
| The target's `state` isn't `on` | asleep / going to sleep: "{Machine} is asleep. Wake it first."; waking: "{Machine} is waking up. Try again in a moment."; offline: "{Machine} isn't answering."; joining: "{Machine} is still joining. Finish adding it first."; updating: "{Machine} is updating. Try again when it finishes."; leaving: "{Machine} is being removed." |
| `total_bytes + 2 GiB > target_free_bytes` | "{Machine} has {free} free; this needs {need}." |
| The app uses a media folder (`manifest.media`) | "Move the {Library} library to {Machine} first (Settings → Storage on {Machine})." This applies to a **new install**, when the library isn't on the target. A **move** carries its libraries instead (section 10). |
| A job is running for any app in the group | "{App} is busy: {job}. Try again when it finishes." |
| The target's Mu3Lab version differs from home's | "{Machine} needs updating first." |

Built in Phase 1 (`ctl/machines/placement.py`). Two rows of the first draft were dropped:
- **GPU without a CPU build:** every GPU app also runs on the processor from its base compose file
  (`ctl.host.compute.build`), so this becomes the CPU-build warning instead.
- **Port already used on the target:** the catalog already keeps every app's ports unique across
  all apps.

Still open for Phase 4: an NVIDIA build moving to an AMD machine that has an AMD build needs a
build switch (`gpu_switch` only knows `""` and `"cpu"`).

**Warnings** (the admin can still confirm):

- the group (so moving Sonarr says "Radarr, Prowlarr, Seerr, qBittorrent and Cleanuparr move with it");
- each `move_note`;
- `home_port_changes`;
- the CPU-build switch;
- "Nothing on {old machine} is deleted. The old copy stays until you delete it.";
- the downtime estimate.

`suggest_machine(app, machines, facts) -> str` picks the default for a new install:

1. `machine: home` gives home.
2. A GPU app goes to the machine whose GPU kind matches the app's compose overrides, preferring the
   most GPU memory.
3. Otherwise the machine selected in the switcher, if the app is allowed there.
4. Otherwise home.

Other functions:

- `group_of(app_id, catalog) -> tuple[str, ...]`
- `allowed(app, machine) -> tuple[bool, str]`, which is the blockers above without size and job
  checks; used by the install dialog's machine list
- `data_items(app, project, facts) -> list[DataItem]`. It covers:
  - the app's data folder (`paths.data / (data_dir or id)`);
  - every **named volume** in `docker compose config --volumes` for the project;
  - any library from `ctl/drives/libraries.py` that the app owns (`manifest.libraries`).

---

## 7. Phase 1: groundwork. One machine, but everything knows about machines

Nothing changes for the person in this phase. At the end, the code reads "which machine?" in
every place that matters, and the answer is always "home".

### 7.1 New package `ctl/machines/`

`ctl/machines/__init__.py` holds the package docstring (copy section 4.2 in short form) and these
constants:

```python
SERVICE_ID = "system:machines"
HOME_CONTEXT = "default"  # the home machine's Docker context
CONTEXT_PREFIX = "mu3lab-"  # other machines: "mu3lab-<id>"
AGENT_PORT = 7731  # on each other machine's tailnet address
LINK_CONTROL_PORT = 7732  # on the home machine's tailnet address: join + backup hooks
LINK_HEADER = "X-Mu3Lab-Link"
RSYNC_PORT = 7733  # a move's temporary rsync daemon, on the receiving machine's tailnet address
STATES = ("joining", "on", "going_to_sleep", "asleep", "waking", "offline", "updating", "leaving")
```

Reserve 7731–7733 in the Ports page data (`ctl/status/ports.py`), and add a catalog check that no
app uses them.

`ctl/machines/registry.py`:

- A frozen dataclass `Machine` with every column of `machines`, plus properties:
  - `is_home`
  - `context`, which is `HOME_CONTEXT` for home and `f"mu3lab-{id}"` otherwise
  - `facts`, the parsed `facts_json` as a `MachineFacts` dataclass: `cpu_model`, `cores`,
    `memory_bytes`, `gpu_kind` (`cpu` / `nvidia` / `amd`), `gpu_name`, `gpu_memory_bytes`, `drives`
    (list), `timezone`, `wol` (`"supported"` / `"enabled"` / `"none"`), `os`, `kernel`
  - `asleep`, which is true when `state in {"asleep", "going_to_sleep"}`
- Functions:
  - `home() -> Machine`
  - `all_machines() -> list[Machine]`
  - `get(machine_id) -> Machine`
  - `machine_of(app_id) -> Machine`
  - `context_for_project(projdir: Path) -> str`. It maps the project folder name to the app id:
    - an app id is the folder name;
    - a connector project is mapped to its app through the MCP registry; check how
      `ctl/chat/mcp_ops.py` names connector projects and add a helper there;
    - platform projects (`platform/*`) are always local.
  - `ensure_home(paths)`. It is called once from worker start-up and API start-up. It inserts the
    home row from `socket.gethostname()` when the table has none, and refreshes the home row's
    `tailnet_ip` and `dns_name` from `service_state` on every start.
- Read the placement table through a small cache that is invalidated when the `machines` or
  `app_machines` tables change. Use the same pattern as other cached reads, or simply re-read: the
  table is tiny.

### 7.2 Docker commands get a machine (`ctl/host/actions.py`)

- `_compose_project_command(projdir, extra_files)`: insert `["--context", context]` right after
  `docker` when `registry.context_for_project(projdir) != HOME_CONTEXT`. Import lazily inside the
  function, with a comment, because `ctl.host` is a shared layer and `ctl.machines` sits above it.
  Better: add a module-level hook, `actions.context_resolver: Callable[[Path], str] | None = None`,
  which `ctl.machines.registry` sets at import time. That avoids a red "reaches up" arrow in the
  architecture check. **Use the hook.**
- `docker_argv(argv, context: str | None = None)` and every `docker_cmd*` function get an optional
  `context` keyword, passed through as `--context`. Calls about a project derive it from the
  project; host-wide calls (`docker ps`, `docker info`, images, networks) take it explicitly.
- `docker_network_create(name, log, internal, context=None)`.
- `compose_logs`, `docker_container_statuses`, `compose_image_list`, `docker_image_present`,
  `docker_image_remove`, `docker_local_images`, `docker_load_stream` and `docker_image_digest` all
  get `context=None`.

Tests (`tests/test_machine_context.py`):

- with the resolver unset, argv is unchanged;
- with a resolver that returns `mu3lab-power` for `/x/projects/ollama`, compose argv starts
  `docker --context mu3lab-power compose …`;
- a platform project stays local.

### 7.3 Loops over machines

These places do host-wide Docker work today. They must take a machine (default home) and, where
they observe, loop over machines that are `on`:

| File | Change |
| --- | --- |
| `ctl/engine/service_state.py` | `compose_snapshot()` and `compose_states()` take `context`. Callers loop over `on` machines and merge the results. Apps on a machine that isn't `on` get no container observation and are marked by the reconciler instead (Phase 6). |
| `ctl/status/reconciler.py` | Collect the snapshot per machine (above). Skip probing apps whose machine is `asleep`, `going_to_sleep` or `waking`. |
| `ctl/status/host.py` | `observe_system()` stays for home. Add `observe_machine(machine)`, which asks the agent's `/v1/system` (Phase 2) for other machines. |
| `ctl/status/resource_usage.py` | Functions that read cgroups and `docker stats` take `context`. Cgroup reads of another machine come from the agent (`/v1/system`), so mark the local-only functions as local. |
| `ctl/drives/disk_cleanup.py` | Run per machine (`context`); images are per machine. |
| `ctl/engine/image_downloads.py`, `image_fetch.py`, `download_manager.py`, `update_downloads.py` | The download target is the app's machine. Fetching stays on home; `docker load` streams to the target context. Record the machine in the download state, so a download for one machine isn't counted as present on another. |
| `ctl/engine/app_sizes.py` | Unchanged (registry sizes); free space now comes from the target machine's facts. |
| `ctl/power.py` | `running_containers()` stays home-only. Turning everything off also handles other machines (Phase 6). |
| `ctl/lifecycle/uninstall.py` | Deleting an app's data runs on the app's machine. Use the file-mover container with `context` (as `libraries._mover` does) instead of deleting paths on the home disk. |
| `ctl/drives/libraries.py`, `ctl/drives/storage.py` | `catalog`, `sizes` and `move` work per machine. Locations get a `machine` key; a missing key means home. A library moves only between drives of one machine in this plan. |
| `ctl/backup/*` | Phase 9. |
| `ctl/sharing/tailnet_relay.py` | Deploy per machine with a `context`; on another machine its target is the home name (Phase 3). |
| `ctl/engine/project.py` | Phase 3 (facts per machine). |

### 7.4 Status display

- `ctl/status/display.py`: add `"asleep"` to `DisplayState`. When `item["machine_state"]` is
  `asleep`, `going_to_sleep` or `waking`, set `display = "asleep"`, with the reason "{Machine} is
  asleep." or "{Machine} is waking up.". When it is `offline`, set `display = "needs_attention"`,
  with the reason "{Machine} isn't answering."
- `dashboard/src/components/Status.tsx`: the `asleep` tone is grey with the `Moon` icon and the
  label "Asleep".

### 7.5 API: machine on every app, machines in the snapshot

- `ctl/api/models.py`:
  - `Service` gets `machine: str = ""` (machine id) and `machine_state: str = ""`.
  - New `MachineSummary` with `id`, `name`, `icon`, `role`, `power`, `state`, `state_since`,
    `apps: int`, `is_home: bool` and `wake_seconds: float | None`.
  - `SnapshotResponse` gets `machines: list[MachineSummary] = []`.
- `ctl/api/service_view.py`: fill `machine` and `machine_state` from the registry.
- `ctl/api/routes/snapshot.py`: add `machines`. Members only get machines that hold at least one
  app they can open, plus home.
- `make api-schema`.

### 7.6 Tests and commit

- Unit tests:
  - `tests/test_machines_registry.py`: `ensure_home` is idempotent; `app_machine` defaults to home;
    `context_for_project` maps connector projects.
  - `tests/test_machine_placement.py`: every blocker and warning in section 6, with plain data.
  - Display state `asleep`.
- `make test`, `make lint`, `make typecheck`. Commit: "machines groundwork: every Docker command and
  observation knows its machine (still one machine)".
- Live check for the owner: nothing looks different, and `docker context ls` shows only `default`.

### 7.7 Notes from building Phase 1 (for later phases)

- **Phase 2 (8.4):** record which machine used a join code: `machine_joins.machine_id` has no
  setter yet; add one to `ControlState` when `accept` creates the machine.
- **Phase 4 (10.2):** refuse a move to a third machine while the app has an `old_copy`; `place_app`
  replaces the record, so that move would lose track of the first old copy on disk. Moving back to
  the machine holding the old copy is allowed (owner, 2026-12-03): the copy reuses it.
- **Phase 9 (15.4):** "forget" can't leave `app_machines` rows pointing at a deleted machine:
  `app_machines.machine_id` is a foreign key and `delete_machine` refuses. Keep the machine row
  with a forgotten marker (a new state or column) instead of deleting it.
- **Phase 3 (9.4):** the tailnet relay isn't plumbed yet. `actions.compose_up` takes its machine
  from the project folder, and the relay's folder is the same on every machine, so deploying it
  to another machine needs an explicit `context` on the compose helpers first.
- **Phase 3+ (libraries):** `ctl/drives/libraries.py` runs its file steps on the library's
  machine (`machine` key in `library-locations`, missing = home), but `size`, `missing` and
  `delete_old` still test folders on the home disk (`is_dir`). Those need the machine's own
  answer once libraries live on other machines.
- **Phase 2:** uninstall removes the project folder on home only; the mirrored copy on the app's
  machine has to go too once mirroring exists.
- The Docker context hook (`actions.context_resolver`) is installed by `ctl/engine/__init__.py`,
  so every process that runs the engine sends Compose commands to the right machine. A process
  that forgot to install it would silently use the home machine. For the same reason
  `ctl.machines.registry` stays below the engine (it imports only `ctl.host`, `ctl.store` and
  `ctl.manifest`), and `ensure_home` takes the Tailscale values from its caller.

---

## 8. Phase 2: joining a machine

### 8.1 The agent (`ctl/machines/agent.py`, helper side)

- **Process:** `.venv/bin/python -m ctl.machines.agent --listen <tailnet-ip>:7731` (the checkout's
  venv, so it can reuse `ctl.host.hostinfo`, `ctl.host.compute.detect`,
  `ctl.status.resource_usage` and `ctl.engine.service_state.tailnet_ip/home_address`). It must not
  import anything that opens the state database or SecretStore. Add a unit test that imports the
  module with `ControlState`/`SecretStore` patched to raise.
- **Server:** stdlib `ThreadingHTTPServer`, the same style as `ctl/power_wake.py`.
- **Auth on every request:**
  1. `Authorization: Bearer <token>` compared with `hmac.compare_digest` against `state/agent.token`.
  2. The client address must equal `state/agent.json` → `home_tailnet_ip`.
  3. Otherwise answer 403 with no body.
- **Endpoints**, all JSON:

| Method and path | Does |
| --- | --- |
| `GET /v1/health` | `{"ok": true, "version": "<git describe>", "protocol": 1, "booted_at": …, "lan": {…}}` (`lan` as in facts: home follows an address the router changed) |
| `GET /v1/facts` | `MachineFacts` (7.1) and `lan` (`ip`, `mac`, `iface`, `cidr`, read from `ip -j addr` and `ip -j route` for the default route's interface) and `tailnet_ip`, `dns_name`, `ssh_user`, `ssh_host_key` (the ed25519 public key) |
| `GET /v1/system` | The same shape as `observe_system()` for this machine (memory, CPU, disks, GPU, container memory, drives), without backup, Tailscale Serve and the worker |
| `GET /v1/idle` | `{"connections": n, "cpu_percent_5m": x, "since_activity_seconds": s, "busy_reasons": []}` (Phase 6) |
| `PUT /v1/projects/<app>` | Body: tar.gz of the project folder; header `X-Mu3Lab-Sha256`. Checks the hash and unpacks to `projects/<app>.incoming`, refusing absolute paths, `..`, links pointing outside and device files. It sets modes (dirs 0750, `.env` 0600) and swaps atomically with `projects/<app>`, keeping `.previous` until the next successful sync. A folder that already holds the same is left alone, so running containers keep their mounts; the answer's `replaced` says which. |
| `DELETE /v1/projects/<app>` | Removes the project folder (not data). |
| `POST /v1/power/sleep` | Answers `{"ok": true}`, then after 2 s runs `systemctl suspend` (8.3). |
| `POST /v1/update` | `{"tag": "v0.2.0"}`. Runs `git fetch --tags` and `git checkout <tag>` in the checkout, then `tools/toolchain.sh` sync in the agent's venv, then restarts itself (`systemctl --user restart mu3lab-agent`). The response returns before the restart. |
| `POST /v1/authorized-key` | `{"action": "remove"}` removes the home key line on leave. |

- **systemd unit:** `deploy/mu3lab-agent.service`, a user unit like `mu3lab-ctl.service`:
  `Restart=always`, `After=tailscaled.service docker.service`.
- **Start-up:** it waits up to 2 minutes for the tailnet address to exist, then binds. It re-binds
  if the tailnet address changes.

### 8.2 Hub-side client (`ctl/machines/agent_client.py`)

`AgentClient(machine)` uses `httpx` with a 5 s timeout (300 s for uploads) and these methods:

- `health()`, `facts()`, `system()`, `idle()`
- `put_project(app_id, folder)`, which tars with `tarfile` in memory up to 50 MB and in a temp file
  beyond that
- `delete_project(app_id)`, `sleep()`, `update(tag)`, `remove_key()`

Errors raise `MachineUnreachable(machine, detail)`.

`sync_project(app_id)` is called after every successful `project.render` for an app on another
machine. Hook it into `ctl/engine/project.py` `render()` after publishing outputs. When the app's
machine is home, do nothing. When the machine is asleep, raise `MachineAsleep`, which callers turn
into "{Machine} is asleep" job failures.

### 8.3 Installer: `./install.sh --join <home>/<code>`

- `install.sh`: accept `--join <value>` (with `--restore` still on its own) and pass it to the
  Python installer as `MU3LAB_JOIN=<value>`. Update `usage`:
  `--join HOME/CODE  Add this computer to an existing Mu3Lab (code from Settings → Machines).`
- `ctl/install/steps.py`: a second table, `JOIN_STEPS`, picked when `MU3LAB_JOIN` is set. Reuse
  these existing steps by id, in order:
  1. `host_supported`, `host_base`
  2. Tailscale package, operator and join
  3. Docker, Docker group, address pools, NVIDIA toolkit
  4. runtime layout
  5. toolchain and venv

  Then add new steps in a new file `ctl/install/join.py`:
  1. `ssh_server`: `apt install openssh-server` if missing. Leave `sshd_config` alone. Check that
     `PubkeyAuthentication` is not `no`, and if it is, tell the person which line to change.
  2. `wake_on_lan`: find the default-route interface. If `ethtool <iface>` shows `Supports Wake-on:`
     containing `g`, write `/etc/systemd/system/mu3lab-wol@.service`, a oneshot running
     `ethtool -s %i wol g`, `WantedBy=multi-user.target`, and enable it for the interface. Record
     `wol=enabled`. Otherwise record `wol=none` and warn: "This computer can't be woken over the
     network, so it can only be Always on." Wi-Fi gives `wol=none`.
  3. `suspend_permission`: write a polkit rule
     `/etc/polkit-1/rules.d/50-mu3lab-suspend.rules` that allows the installing user
     `org.freedesktop.login1.suspend` and `…suspend-multiple-sessions`. Check it with
     `systemctl suspend --dry-run` if available; otherwise `busctl` introspection is enough.
  4. `agent_service`: write `state/agent.token` (32 random bytes, hex, 0600) and install and start
     `mu3lab-agent.service`.
  5. `join_home`: POST to `http://<home tailnet ip>:7732/api/v1/machines/join`. Resolve the home
     name through `tailscale status --json` peers, matching on DNS name. On success, write
     `state/agent.json` (`home_tailnet_ip`, `home_dns_name`, `machine_id`) and add the home public
     key to `~/.ssh/authorized_keys` with the restriction in 4.2. Show "Joined. Finish in the
     dashboard: Settings → Machines."
- `ctl/bootstrap/terminal.py`: no questions in join mode (no owner name, email or password).
- The dashboard build step, Caddy, Authentik, Vaultwarden and the core apps are **skipped** in join
  mode.
- The installer must refuse `--join` on a computer that already has a Mu3Lab home: if
  `state/mu3lab.db` exists, say "This computer already runs a Mu3Lab home. Use a fresh computer, or
  uninstall first."

### 8.4 Home side of joining

`ctl/machines/join.py`:

- `create(actor) -> dict`. It makes a code with `secrets.token_bytes(10)`, shown in Crockford
  base32 as `XXXX-XXXX-XXXX-XXXX`. It stores the hash, expires in 30 minutes and returns `id`,
  `code`, `expires_at` and `command`. The command is built from `ctl.updates.releases` current tag
  and the repo URL in `pyproject.toml` or `ctl/updates`.
- `accept(code, payload, source_ip) -> dict`:
  1. rate-limit by source address;
  2. check the code (constant time);
  3. check `payload.protocol == 1`;
  4. check the version equals home's, otherwise refuse with "Use Mu3Lab <tag> on the new computer
     (git checkout <tag>)";
  5. refuse a `node_id` that is already joined, with "This computer is already part of Mu3Lab as
     <name>.";
  6. create the `machines` row (`state='joining'`, name = hostname title-cased, id = unique slug);
  7. store tokens in the SecretStore and mark the join used;
  8. queue the `setup` job;
  9. return the home SSH public key (made on first use with `ssh-keygen -t ed25519 -N ''` into
     SecretStore scope `machines`, name `ssh_key`, and written to `state/ssh/id_ed25519` (0600) for
     the ssh client), the link token, and the home tailnet IP and DNS name.
- `setup(machine, log)` (job step):
  1. write `~/.ssh/known_hosts` entry `<tailnet_ip> <ssh_host_key>` (a Mu3Lab-owned file
     `state/ssh/known_hosts`, used through `~/.ssh/config` `Host mu3lab-<id>` blocks written by
     Mu3Lab: `HostName <tailnet ip>`, `User <ssh_user>`, `IdentityFile`, `UserKnownHostsFile`,
     `StrictHostKeyChecking yes`);
  2. `docker context create mu3lab-<id> --docker host=ssh://mu3lab-<id>`, replacing any old one;
  3. `docker --context … info`;
  4. create the shared networks (`ctl/install/host.py` has the list; reuse it with `context`);
  5. deploy machine-link (Phase 3) and the tailnet relay;
  6. `state = on`;
  7. raise an alert to admins: "<Name> joined Mu3Lab".

### 8.5 Link control port on home (join and backup hooks)

The home machine's machine-link project also listens on `<home tailnet ip>:7732` with two routes
only:

- `POST /api/v1/machines/join` goes to `reverse_proxy 127.0.0.1:8787`. The join code is the
  authentication; the route adds `X-Mu3Lab-Proxy-Token` so the API trusts the hop.
- `POST /api/v1/backup-hooks/*` goes to the same place, with the existing bearer-token check
  (Phase 9).

Every other path returns 404. Until another machine exists, the listener runs only while a join
code is open: the join endpoint starts it, and it stops when the code expires or is used.

### 8.6 API (`ctl/api/routes/machines.py`, new)

The Operator dependency is written `Admin` below; use the existing operator dependency names from
`ctl/api/security.py`.

| Route | Who | Returns |
| --- | --- | --- |
| `GET /api/v1/machines` | member | `MachinesResponse { machines: [MachineView], home: str }`. Members get the filtered list (7.5). |
| `GET /api/v1/machines/{id}` | admin | `MachineDetail`: the view plus facts, drives, apps (id, name, state, data bytes), power settings, version, last backup, old copies kept on it |
| `PATCH /api/v1/machines/{id}` | admin mutation | `{name?, icon?, power?, idle_minutes?, wake_for_backups?}`. Refuses `power=sleeps` for home, for `wol != enabled`, or for a machine on a different LAN from home (`lan_cidr` differs). Each refusal is a sentence. (No refusal for the apps it holds: owner's decision 2026-12-02.) |
| `POST /api/v1/machines/joins` | admin mutation | `JoinCode {id, code, command, expires_at}` |
| `GET /api/v1/machines/joins/{id}` | admin | `{state: "waiting" \| "joined" \| "expired", machine?: MachineView}` |
| `DELETE /api/v1/machines/joins/{id}` | admin mutation | cancels the code |
| `POST /api/v1/machines/join` | machine (code) | 8.4 `accept` |
| `GET /api/v1/machines/{id}/system` | member | `SystemResponse` for that machine (home: today's observation; others: the last `/v1/system` the worker stored) |
| `POST /api/v1/machines/{id}/wake` | admin mutation | `JobResponse` |
| `POST /api/v1/machines/{id}/sleep` | admin mutation | `JobResponse` (refused when jobs run there) |
| `POST /api/v1/machines/{id}/keep-awake` | admin mutation | `{until: ISO \| "always" \| null}` |
| `POST /api/v1/machines/{id}/test-wake` | admin mutation | `JobResponse` |
| `POST /api/v1/machines/{id}/wake-requests` | member mutation | `{app?}` gives `{asked: bool, already: bool}` |
| `GET /api/v1/services/{app}/move-plan?machine=` | admin | `MovePlan` (section 6) |
| `POST /api/v1/services/{app}/move` | admin mutation | `{machine}` gives `JobResponse` |
| `POST /api/v1/services/{app}/old-copy/delete` | admin mutation | `JobResponse` |
| `GET /api/v1/machines/{id}/make-home-plan` | admin | `MakeHomePlan` (Phase 8) |
| `POST /api/v1/machines/{id}/make-home` | admin mutation | `JobResponse` |
| `POST /api/v1/machines/{id}/retry-setup` | admin mutation | `JobResponse` (queues `setup` again; only for a machine in `joining` with no machine job running; built in Phase 2) |
| `DELETE /api/v1/machines/{id}` | admin mutation | `JobResponse` (remove; refused while apps are placed there). Phase 2 builds it only for a machine in `joining` (see 8.10, "Starting over"); later phases extend it. |
| `POST /api/v1/machines/{id}/forget` | admin mutation | `JobResponse`. For a machine that is gone for good: its apps become "Lost" and offer Restore from backup onto another machine. |
| `GET /machine-asleep` (HTML, no auth beyond Caddy) | anyone reaching an asleep app | Phase 6 |

Register the router in `ctl/api/__init__.py` and run `make api-schema`.

### 8.7 Worker

- `ctl/worker.py` `_dispatch`: `elif job.get("service_id") == machines.SERVICE_ID:
  machines.jobs.execute_claimed(store, job, worker_id, ROOT)`.
- `resources(job)`, by action:
  - `move-app`: `("app:<id>", …each app in the group, "machine:<target>", "machine:<source>")`
  - `make-home`: `("platform",)`
  - `wake`, `sleep`, `test-wake`, `setup`, `update-agent`, `remove`, `forget`: `("machine:<id>",)`
- `ctl/machines/jobs.py` holds `execute_claimed`, which branches on `action` to `setup`, `wake`,
  `sleep`, `test-wake`, `move-app`, `delete-old-copy`, `make-home`, `remove`, `forget` and
  `update-agent`. Each function logs through `store.append_event(job_id, "log", redact(line))` and
  uses `store.transition` like `ctl/imports/__init__.py`.
- **Upkeep** (`ctl/machines/upkeep.py`), started from `ctl/worker.py` `run()` beside the reconciler
  and paced like it: every 15 s while a dashboard is open, every 60 s otherwise, and not at all
  when no other machine exists. For each other machine:
  - `health()`: a success sets `last_seen` and moves `waking` or `offline` to `on`; a failure moves
    `on` to `offline` after 3 failures in a row. Never mark offline a machine whose state is
    `asleep` or `going_to_sleep`.
  - every 5 minutes, `system()`, stored as an observation `system:<id>` (`ctl/status/snapshots.py`);
  - `idle()` and the sleep decision (Phase 6);
  - agent version check: when it differs from home's, queue `update-agent` (Phase 9).

### 8.8 Dashboard: Settings → Machines (list) and Add a machine

**`dashboard/src/features/settings/sections.ts`:** add
`{ id: 'machines', label: 'Machines', icon: Server, adminOnly: true, group: 'Server' }` after
`system`, and `{ id: 'machine', label: 'Machine', icon: Server, adminOnly: true, within: 'machines', group: 'Server' }`.
`SettingsPage.tsx` reads a second path segment for `machine` (`/settings/machine/<id>`); extend its
`section` prop parsing in `App.tsx`.

**`dashboard/src/features/machines/MachinesSettings.tsx`** (new). Layout from top to bottom:

```text
PageHeader  "Machines"
            "The computers Mu3Lab runs on. The home machine keeps sign-in, passwords and this
             dashboard; other machines run apps and can sleep when idle."
            [ + Add a machine ]                                   (primary button, right)

Card per machine (home first, then by name)
 ┌──────────────────────────────────────────────────────────────────────┐
 │ [icon] Home server            Home machine · Always on        ● On     │
 │        Intel N100 · 16 GB · 2 TB free of 4 TB                          │
 │        14 apps                                  [ Open ]               │
 └──────────────────────────────────────────────────────────────────────┘
 ┌──────────────────────────────────────────────────────────────────────┐
 │ [icon] Power PC               Sleeps when idle               ☾ Asleep  │
 │        Ryzen 9 · 64 GB · RTX 4090 24 GB · 1.2 TB free                  │
 │        4 apps · asleep since 21:40 · wakes in about 12 s               │
 │                                             [ Wake ]  [ Open ]         │
 └──────────────────────────────────────────────────────────────────────┘
```

- State badge tones: On green, Asleep grey with moon, Waking up blue with spinner, Going to sleep
  grey, Not answering amber, Joining blue, Updating blue.
- Buttons:
  - **Wake**: shown when asleep. Queues the job, and the card shows Waking up with a progress line
    from the job.
  - **Sleep**: in the Open page's Power card only, not on the list.
- Empty case (only home):
  `EmptyState icon={Server} title="Only this computer so far"` with the text "Add a computer to run
  heavy apps that don't need to be on all the time, like local AI models, or to spread apps over
  two computers." and the Add button.

**`dashboard/src/features/machines/AddMachineDialog.tsx`** (new) is a stepper `Dialog size="lg"`:

1. **Before you start.** A checklist, as text with icons, no checkboxes:
   - "A 64-bit Intel or AMD computer with Ubuntu 22.04 or newer, or Debian 12 or newer."
   - "On the same home network as {home name}, preferably by cable (needed to wake it)."
   - "Mu3Lab will fully manage its apps: anyone who is an administrator here controls that
     computer."

   Button **Get the command**, which POSTs `/joins`.
2. **Run this on the new computer.**
   - `CopyField` with the command, plus "The code works once and for 30 minutes." and a live
     countdown.
   - Below: "Waiting for the new computer…" with a spinner, polling `GET /joins/{id}` every 3 s.
   - When the code expires: "The code expired." with **New code**.
   - **Cancel** deletes the code.
3. **Found it.** Shown when the state is joined.
   - Shows "Found {hostname}: {cpu} · {memory} · {gpu or 'no graphics card'} · {free disk} free."
   - **Name** field, defaulting to the hostname title-cased.
   - **Icon** picker: 8 icons from lucide: `Server`, `Monitor`, `Cpu`, `Laptop`, `HardDrive`,
     `Gamepad2`, `Box`, `Zap`.
4. **How should it run?** A radio pair:
   - **Always on**: "Its apps are there whenever someone opens them."
   - **Sleeps when idle**: "Saves power. It goes to sleep after {60} minutes without use, and an
     administrator wakes it when it's needed." Disabled with the reason when `wol=none` or it is on
     a different home network.

   If Sleeps is chosen, a **Test sleep and wake** button runs `test-wake` (Phase 6) and shows
   "Woke in 11 seconds" or the failure help.
5. **Done.** "{Name} is ready." Then suggestions, from `suggest_machine` for installed apps whose
   best machine is now this one (for example "Ollama would use {Name}'s graphics card"), each with
   **Move…**, which opens the Move dialog. Then **Finish**.

Save name, icon and power with `PATCH` when leaving steps 3 and 4.

### 8.9 Tests, commit, live checks

- Tests:
  - join code creation, hashing, expiry, single use and rate limit;
  - version mismatch refusal;
  - duplicate node refusal;
  - agent auth (wrong token, wrong address);
  - tar unpack refusing `..`, absolute paths and links;
  - `PATCH` refusals;
  - dashboard tests for the dialog steps with `stubFetch`.
- Commit: "machines: add a computer to Mu3Lab with one command".
- Live checks:
  1. on the small machine, run the command; it joins;
  2. Settings → Machines shows it with real facts;
  3. on home, `docker context ls` shows `mu3lab-<id>` and `docker --context mu3lab-<id> ps` works;
  4. `ssh mu3lab-<id> ls` is refused (forced command).

### 8.10 Notes from building Phase 2 (for later phases)

- **Home side of joining (8.4, 8.6, 8.7) is built; setup step 5 is not.** `join.setup` does steps
  1–4, 6 and 7; it deploys neither the app links of machine-link nor the tailnet relay. Phase 3 adds
  those between creating the networks and marking the machine `on`. The link control port (8.5) is built
  (below).
- **The "<Name> joined Mu3Lab" alert is built.** `ctl/alerts/store.py` has the category
  `machines` (administrators only, in `AlertCategory` and the generated dashboard types), and
  `join.setup` ends by calling `alerts.checks.machine_joined`, which raises it once and lists it as
  done at once. Phase 6 (12.7) adds its alert keys under the same category.
- **Hardware reports** are stored with `ctl.store.records` as `("status", "system:<id>")`, beside
  home's `("status", "system")`, not in `status_snapshot`, whose rows are per-app projections.
- **Docker contexts: one copy.** Mu3Lab's own Docker commands use an isolated `DOCKER_CONFIG` in the
  temporary folder, but its `contexts` folder is a link to the person's own (`~/.docker/contexts`,
  made 0700 if missing; `actions._docker_config_env`). A context therefore survives a reboot, and
  the person's `docker context ls` shows the same list. `join._create_context` makes it once.
  Tests keep both folders inside the test directory (`tests/__init__.py`).
- **SSH settings** live in `state/ssh/config` (one `# BEGIN/# END mu3lab-<id>` block per machine)
  and `state/ssh/known_hosts`; `~/.ssh/config` only gets one `Include` line at its top.
- **`POST /api/v1/machines/join`** is left out of the OpenAPI schema, like the backup hooks: only
  a computer joining calls it, through the link control port.
- **One machine job at a time.** Jobs conflict per `service_id`, and every machine job shares
  `system:machines`, so a second computer can't join while the first one's `setup` is queued or
  running, and later wake or move jobs queue behind each other.
- **Not in `MachineDetail` yet:** the last backup (Phase 9) and each app's data size.
- **Part B2 is built (installer and control port).**
  - `./install.sh --join HOME/CODE` sets `MU3LAB_JOIN` and runs `steps.JOIN_STEPS` (`steps.active_steps()`
    picks the table; `runner.new_job` and `terminal.py` follow it). It refuses `--restore` with it, and a
    computer with `state/mu3lab.db`, before asking for a password. It skips the Bitwarden tool, the
    dashboard, Caddy, Authentik, Vaultwarden and the core apps, and never prefetches core images.
  - `ctl/install/join.py` holds `ssh_server`, `wake_on_lan`, `suspend_permission`, `agent_service` and
    `join_home`. `wol=enabled|none` is written into `state/agent.json` (the agent's `/v1/facts` reads it
    from there); `join_home` adds the home keys to it, never replacing `wol`. The facts home gets are the
    same `Agent.facts()` answer, taken in-process, because the agent refuses everyone until
    `agent.json` names home.
  - **The link control port (8.5) is `ctl/machines/link.py` plus `platform/machine-link/`**, the first
    piece of machine-link (9.1): Docker project `mu3lab-link`, one `link` service on the ingress Caddy
    image and digest (a test keeps them equal), Caddyfile rendered from data into
    `projects/mu3lab-link/Caddyfile` (no secret in it; the ingress key comes from Caddy's environment,
    passed in the compose command's environment like the ingress does). Phase 3 adds the app listeners
    and the `aliases` service to the same project and `render`.
  - **Open and close rules** (`link.refresh`, idempotent): open while a code is open or was used in the last
    2 minutes (so the answer to that computer isn't cut off), or while a computer past `joining` exists.
    `join.create` and `join.cancel` call it; `upkeep.keep_link_right` calls it on every pass of the
    worker's machine loop (15 to 60 seconds), which is what closes it after a code expires.

### Starting over (reset and retry)

- **Home, a failed `setup`:** the machine stays in `joining`. The person's answer is **Try again**
  (`POST /api/v1/machines/{id}/retry-setup`, queues `setup`) or **Remove** (`DELETE /api/v1/machines/{id}`,
  queues `remove`). Both are admin mutations, refused (409) unless the state is `joining` and no machine job
  is queued or running. Removing a machine in any other state arrives with the phases that move apps.
- **`remove` undoes what home made** (`join.undo`): the Docker context, the machine's block in
  `state/ssh/config`, its `known_hosts` line, the SecretStore scope `machine:<id>` and the row (wake requests
  with it; `machine_joins.machine_id` has no foreign key and is left, so the code still reads "joined"). Each
  step copes with its thing already being gone, so running it twice is safe. Before undoing, `remove` asks the
  computer to forget home (`DELETE /v1/home`); if it doesn't answer, that is logged and the removal goes on.
- **Home, running the command again:** `join.accept` meets a `node_id` already held in state `joining`,
  clears that half-made record with `undo` (no agent needed) and joins the computer as new. A computer in any
  other state keeps the refusal "This computer is already part of Mu3Lab as <name>." If a machine job is
  still running, it answers "Mu3Lab is busy with another computer. Try again in a minute." and changes nothing.
- **The computer, running `./install.sh --join HOME/CODE` again (with a fresh code):** every step is
  idempotent. `agent.token` is reused; the `authorized_keys` line that ends in `mu3lab-home` is replaced, never
  added to; `state/agent.json` is swapped in atomically and only after home said yes; the unit is re-rendered
  and restarted. `join_home` always asks again, because home may have forgotten this computer.
- **The agent's `DELETE /v1/home`** removes the `mu3lab-home` line and deletes `state/agent.json`. The agent
  keeps running and keeps its token, answers no one, and can join again with a new code.
- **Say it to the person this way:** a failed join is answered with "Try again" or "Remove", and then the
  command is run again (a code works once, so Add a machine gives a new one).


---

## 9. Phase 3: running apps on another machine

### 9.1 machine-link (`platform/machine-link/`)

- `docker-compose.yml`: project `mu3lab-link`. Two services, both using the ingress Caddy image and
  digest (keep them equal; add a test that they match):
  - `link`: `network_mode: host`, Caddyfile at `${MU3LAB_LINK_CADDYFILE}`, `env MU3LAB_LINK_TOKEN`
    (this machine's inbound token) and `MU3LAB_LINK_PEERS` file (tokens for outbound, one env per
    machine), `restart: unless-stopped`, and the healthcheck as ingress.
  - `aliases`: attached to `mu3lab_frontend`, `mu3lab_backend`, `mu3lab_mcp` and
    `mu3lab_mcp_upstream` (external), with `networks: <net>: aliases: [...]` generated per network.
    It forwards to the outbound listeners on the host:
    `reverse_proxy host.docker.internal:<port>` with `extra_hosts: host.docker.internal:host-gateway`.
- `ctl/machines/link.py` has `render(machine) -> (caddyfile_text, compose_override_text, env)` and
  `apply(machine, log)`. `apply` writes into `projects/mu3lab-link` on home (for each machine,
  `projects/mu3lab-link-<id>` mirrored with `put_project` for others) and runs
  `docker --context <machine> compose up -d`.
- Caddyfile rules (render from data, no hand-written strings per app):
  - **Inbound**, for every app placed on this machine that any other machine's app or the home
    ingress needs (just use every app placed here):
    ```caddy
    http://{this_tailnet_ip}:{port} {
        bind {this_tailnet_ip}
        # The token alone is not enough: the caller must also be one of the other machines.
        # `remote_ip` is the direct peer, which is what Caddy sees on this listener.
        @link {
            remote_ip {other_tailnet_ip} ...
            header X-Mu3Lab-Link {env.MU3LAB_LINK_TOKEN}
        }
        handle @link {
            request_header -X-Mu3Lab-Link
            reverse_proxy 127.0.0.1:{port}
        }
        respond 403
    }
    ```
  - **Outbound**, for every app placed on another machine:
    ```caddy
    http://127.0.0.1:{port} {
        bind 127.0.0.1
        reverse_proxy http://{other_tailnet_ip}:{port} {
            header_up X-Mu3Lab-Link {env.MU3LAB_LINK_PEER_{OTHER}}
            transport http { dial_timeout 2s }
        }
        handle_errors {
            header X-Mu3Lab-Link-Unreachable {other_machine_id}
            respond "{other_name} isn't reachable" 502
        }
    }
    ```
  - **Ports:** each app's `local_port` and every `loopback` extra port that another app or the home
    ingress uses through an `extra_route`. `tailnet` and `home` extra ports aren't linked: clients
    reach them on the app's own machine (9.3).
  - **Aliases:** for each Compose service name of a remote app that is reachable on a shared
    network. Read the app's compose file: the service names attached to the external networks. Each
    gets an alias on those networks and a site `:{container_port}` in the aliases Caddy, forwarding
    to `host.docker.internal:{host_port}`. **Check carefully**: the container port often differs
    from the published host port (Ollama publishes `127.0.0.1:11434:11434`, LiteLLM
    `127.0.0.1:4000:4000`). Build the mapping from the compose `ports:` entries. If a service on a
    shared network publishes no host port, it can't be linked: the placement check must then refuse
    to split it from apps that call it. Add that as a blocker: "{App} is reached by {other} inside
    Docker without a published port, so they must stay on the same machine."
- Apply the link on **both** machines whenever placement changes, a machine joins or leaves, or an
  app is installed or uninstalled on a non-home machine. `ctl/machines/link.py` exposes
  `refresh_all(log)`, which is idempotent: render, compare bytes, and only restart when changed,
  like `routes._same`.
- The link token is one per machine, 32 bytes, in SecretStore `machine:<id>` / `link_token`. The
  home machine's own token is under `machine:<home id>`.

### 9.2 Probing through the link (`ctl/engine/service_state.py`)

- `_tcp_open(port)` is true for any link listener. For apps on another machine, `_healthy` must use
  the HTTP probe only and treat a 502 that carries `X-Mu3Lab-Link-Unreachable` as down with the
  detail "{Machine} isn't reachable". Pass the app's machine into `status()` from the reconciler.
- `route_probe` and `route_answers` are unchanged (they go through ingress).

### 9.3 Rendering for a machine (`ctl/engine/project.py`)

- `Facts` gets `machine: Machine` (defaulting to home in every constructor).
  - `tailnet_ip`: `machine.tailnet_ip` when the machine isn't home, else today's lookup.
  - `home_address`: from `machine.lan_ip` and `lan_cidr` for another machine. Keep the
    `HomeAddress` type; check `service_state.home_address` for its fields.
  - `media_folders`: the media folders on that machine, from the agent's facts (`drives` and a
    `media` list the agent includes: names of folders under its `/srv/mu3lab/media`).
  - `connector_networks`: from `docker --context <machine> network ls`; pass the context.
  - `dns_name` stays the **home** name: every address people and apps open goes through home.
- `build_env`: GPU mode comes from `machine.facts.gpu_kind` for another machine
  (`ctl/host/compute.py` gets `resolved_mode(machine=None)`), so `app_mode` and `build` use the
  machine's GPU.
- Every caller that builds `Facts` passes the app's machine (`registry.machine_of(app.id)`). Grep for
  `Facts(` and update each one.
- After `render()` publishes, call `agent_client.sync_project(app.id)` (8.2).

### 9.4 Tailnet relay on other machines

`ctl/sharing/tailnet_relay.py`:

- `ensure(machine, log)` deploys `platform/tailnet-relay` on the machine's context. On another
  machine, the relay forwards to the **home** machine's name. Look at how it finds its target today
  (config file in `config_path`); write a per-machine config into
  `projects/tailnet-relay-<id>` and mirror it.
- Apps that sign in through Authentik already map the home name to the Docker host address through
  `extra_hosts`. On another machine, that maps to its local relay, which reaches the home name over
  its own Tailscale. Nothing changes in app files.

### 9.5 Install onto a chosen machine

- `ctl/engine/install.py`: the install request gets `machine: str = ""` (empty means
  `suggest_machine`). Before render:
  1. check `placement.allowed`;
  2. `state.place_app(app, machine)` when it isn't home;
  3. download images to that machine;
  4. continue as today. All compose calls already pick the context (Phase 1), and render syncs the
     project.
  5. Then `link.refresh_all`.
  6. Connectors of the app (`ctl/chat/mcp_ops.py`) are placed on the same machine: they call the
     app on `127.0.0.1` or its compose name, so they must stay with it. Record connector projects'
     machine by their app (7.1 `context_for_project`).
- `ctl/tasks/install_batches.py`: a batch carries one machine per app.
- API: `InstallRequest` (find it in `ctl/api/models.py`, used by `routes/services.py` and
  `install_batches.py`) gets `machine: str = ""`. Also the install plan endpoint: each planned app
  gets `machine` (suggested) and `machines: [{id, name, allowed, reason}]`.
- Dashboard `InstallPlanDialog.tsx`: when there is more than one machine, each app row gets a small
  select, "On: [Power PC ▾]", defaulting to the suggestion. Disallowed machines appear disabled with
  the reason as the option's title. The header says "Installs on {selected machine}" when all are
  the same.

### 9.6 Uninstall, update, restore, compute switch on another machine

- `ctl/lifecycle/uninstall.py`: `delete_project(app)` on the agent, data removal through the
  file-mover with `context`, `place_app` row removed (only when the data is deleted: kept data keeps
  the app's machine), then `link.refresh_all`.
- `ctl/lifecycle/update.py`: works through contexts. Its backup and restore steps go through Kopia
  per machine (Phase 9). Until Phase 9 ships, refuse updates of apps on another machine with the
  reason "Updates of apps on other machines come with backups on other machines." Remove this guard
  in Phase 9.
- `ctl/lifecycle/compute_switch.py`: uses the machine's GPU facts.
- `ctl/lifecycle/restore.py`: restore onto the app's machine (Phase 9).

### 9.7 Tests, commit, live checks

- Tests:
  - link rendering: inbound/outbound blocks, aliases from compose `ports:`, and the blocker for
    unpublished shared services;
  - `Facts` per machine;
  - the install request carries the machine;
  - the update guard.
- Commit: "machines: apps run on another machine, reached through the home machine as before".
- Live checks (the owner; the small machine is still a joined extra machine at this point):
  1. install Speaches on the small machine; open it from the dashboard; it works;
  2. `docker --context mu3lab-<id> ps` shows it;
  3. Home shows it running;
  4. stop and start it from its page;
  5. its logs show in Advanced;
  6. uninstall it.

### 9.8 Notes from building Phase 3 (for later phases)

Part A (9.1 to 9.4), part B1 (the back end of 9.5 and 9.6) and part B2 (the dashboard's machine select,
"Update all", the leftover `app_mode` callers, `project._media_folders`) are built; see the notes below.

- **One Caddy, one refresh.** `ctl/machines/link.py` renders each machine's `Plan` (Caddyfile,
  `aliases.Caddyfile`, `docker-compose.peers.yml`, environment) from data: the installed apps on each
  machine, their `service.local_port`, `extra_routes` and compose `ports:`. `refresh` (home) keeps
  its old open/close rules; `refresh_all(log)` calls it and then `refresh_remote` for every other
  machine that is `on` or `joining` (others are "skipped"). It compares every file's bytes and
  restarts only on a change; a failed send or start deletes the files so the next call retries.
  Part B and Phase 4 must call `link.refresh_all` after install, uninstall and move (9.1); it is
  already called by `join.setup` (machine joins). `join.undo` only deletes home's per-machine
  folders (`link.forget`): taking a machine's containers down belongs to Phase 9 (15.4).
- **Listeners are `:<port>` plus `bind`, not `http://<address>:<port>`.** An address site matches the
  Host header, and callers pass the private name through (checked with `caddy adapt`). Only the
  control port keeps its address.
- **Aliases forward straight to the other machine's inbound listener**, not to
  `host.docker.internal` and the outbound loopback listener: a loopback listener can't be reached
  from a container by the bridge address. The alias site is `http://<name>:<container port>`
  (matched on the name, so two services with the same container port don't collide) and forwards to
  `<peer ip>:<published host port>` with the token. Names come from the service name and the
  `aliases:` of its shared-network entries. If two remote apps want the same name and port, the
  first by app id keeps it. Inbound listeners also cover every published host port of an app's
  shared-network services, not only `local_port` and extra routes. **Live check:** a container
  reaches a tailnet address through the host; if the household's Tailscale refuses that, the alias
  needs the host-gateway route after all.
- **Tokens** travel in the environment of the compose command:
  `MU3LAB_LINK_TOKEN` (this machine's inbound token) and `MU3LAB_LINK_PEER_<ID>` for each machine
  whose apps this machine calls. The override file lists the variable names only. The control port
  adds its own join key (`MU3LAB_JOIN_TOKEN`, `link.join_token`, header `X-Mu3Lab-Join-Token`), not
  the front door's key, and the API's join route accepts only that; another machine gets
  `MU3LAB_JOIN_TOKEN=unused`. The home machine's own link token is made on first need.
- **Folders per machine.** Another machine's link is `projects/mu3lab-link-<id>` (a copy of
  `docker-compose.yml`, the three generated files), its relay `projects/tailnet-relay-<id>`;
  `registry.context_for_project` maps both to that machine, and the agent accepts both names
  (`PLATFORM_PROJECT`). This is why the compose helpers needed no `context` parameter (7.7): the
  folder says the machine. An unknown machine id raises `LookupError` instead of meaning home.
  `agent_client.sync_folder(machine, name)` is the shared upload.
- **Placement blocker** (`placement._unlinkable`, in `allowed` and `plan_move`): an app that calls
  another by name (`depends_on`) can't be split from it when the called app has a service on a shared
  network with no loopback `ports:` entry. Apps that stay on home are left out (others reach them
  through home's private name). No app in the catalog matches today; a test lists the pairs.
- **Probing:** `service_state._healthy(service, machine)`; the reconciler passes each app's machine.
  A TCP check through the link asks `/` over HTTP and counts anything below 500 as up.
- **`Facts.machine`** is `None` for home (no state needed). `Facts.for_app(app)` resolves the app's
  machine and is called by `project.render` and `install.context`, so the callers that share one
  `Facts` across apps (rewire, local models, periodic upkeep) need no change. `media_folders` asks
  the machine's agent (falling back to what it reported at joining). The agent's facts now include
  `media`. `compute.resolved_mode(machine)` gives another machine its own graphics card.
- **Left for part B:** `app_mode`/`build` callers that run on installed apps (`service_ops`,
  `rewire`, `imports`, `core_setup`, `compose_settings`, `libraries`, `service_config`) still use
  home's compute mode where an app has no release record; `project._media_folders` still creates
  libraries on home's disk; connector projects (`mcp-<id>`) are not in the link (their apps call
  them on the machine they share).
- **Part B1 (install, uninstall, guards).** Back end only; the dashboard still sends no machine.
  - *Choosing.* `ctl/engine/machine_layout.py` gathers the `placement.Layout` (machines, installed apps,
    placements, library locations, versions) and offers `chooser()(app, picked) -> machine id` (empty
    picked = `suggest_machine` with home as the switcher's selection; a non-home answer must pass
    `placement.allowed`; `ValueError` carries its sentence; "" before a home machine is recorded) and
    `machine_choices(app, layout)`. It lives in the engine because `ctl.machines` may not import
    `ctl.drives`.
  - *Requests.* `InstallBatchRequest.machines` (app id to machine id; apps left out take the suggestion,
    dependencies too) and `ServiceActionRequest.machine` (install). Both are settled and refused
    **when queued** (409 `machine_not_allowed` for a single install, 409 for the batch). Batch items
    store the machine (`install_batch_items.machine`, migration `0012_batch_machine.sql`; the job gets
    it as the `machine` param); the download manager downloads into that machine's Docker before the
    app has a placement. **The Phase 10 migration is `0014_home_handover.sql` (0013 is Phase 9's `machine_forgotten`).**
  - *New endpoint.* There was no install-plan endpoint, so `GET /api/v1/install-plan?ids=a,b` returns
    `{apps: [{id, machine, machines: [{id, name, allowed, reason}]}]}` (home is always allowed there).
  - *Install flow (`ctl/engine/install.py`).* `_settle_machine` runs first: re-checks the rules (a machine
    may have gone to sleep), then `place_app` (choosing home removes an earlier row). **An app keeps its
    machine while it is placed but not installed** (owner, 2026-12-03): `suggest_machine` returns that
    placement first, so a retry or a reinstall with no machine named goes back to it. Images are fetched into the app's machine
    (`download_images` passes the project's context). `link.refresh_all` runs right **after the first
    start** (not at the end as 9.5 says): the set-up hooks and `wait_healthy` reach the app through
    home's loopback listener, and the networks the link joins exist only once the app is up. It runs
    only when the app is on another machine or any app is. A failed install on another machine keeps
    its placement and files there, as a failed install on home does, so "Retry setup" finds it.
  - *Uninstall.* Refuses while the machine isn't `on`. After the data and images go: project folders
    of the app and its connectors deleted on the agent, `unplace_app` (new `ControlState` method) only
    when the data is deleted (keeping the data keeps the placement, so a reinstall goes back to it),
    `link.refresh_all` (a failure there is logged, not fatal). A failed agent call fails the job with the
    placement kept, so the retry still finds the machine.
  - *Connectors.* `context_for_project` already resolved them (part A); `mcp_ops._materialize` now also
    mirrors the connector's folder to the app's machine. **Not done (Phase 7):** `_probe` and tool
    discovery still talk to the connector on home's loopback, so a connector of an app on another machine
    can't be verified yet; per-person connector copies (`mcp-<id>--<person>`) are not mirrored or deleted
    there.
  - *Guards until Phase 9.* `app_releases.elsewhere(app)` with `OTHER_MACHINE_UPDATE` (the exact sentence)
    and `OTHER_MACHINE_RESTORE`: `update.update` and `restore.restore` raise, the API refuses with 409
    `other_machine`, `_release()` reports it as `blocked_reason` (so `update_enabled` is false), and the
    hourly "update ready" alert skips such apps. No code applies updates by itself, so nothing else
    needed a guard. The snapshot's `update.update_available` is still true: the dashboard's "Update all"
    should skip apps whose `machine` isn't home (part B2). Remove all of this with Phase 9.
  - *Compute switch.* `compute_switch.wanted/info/switch` take the machine's `facts.gpu_kind` through
    `resolved_mode(card)`; `ctl.host` is untouched.
- **Part B2 (dashboard and leftovers).**
  - *Install dialog.* `InstallPlanDialog` fetches `/api/v1/install-plan?ids=…` and shows "On: [machine]" per app
    only when some app has more than one machine to choose from (one machine: nothing asked, no `machines` sent).
    Disallowed machines are disabled options whose `title` is the reason; "Installs on {machine}" shows while all
    chosen machines are the same. `useInstallBatch.install` sends `machines` (app id to machine id) with the batch.
    The install progress labels `choose_machine` and `link_machine` are in `steps.ts`.
  - *Update all.* The service snapshot (`service_state.status`) now sets `update.update_available` to false and
    `update.blocked_reason` to `OTHER_MACHINE_UPDATE` for an app on another machine, so "Update ready", the app
    list and "Update all" never offer it; `canUpdate` also checks `blocked_reason`. The app's own Advanced tab
    still gets the sentence from the release endpoint. Remove with Phase 9.
  - *Graphics card for apps with no release record.* `registry.card_of(app_id, paths)` (None for home) feeds
    `app_mode`/`resolved_mode` in `compose_settings.compose_overrides`, `libraries.project_files/binds`,
    `service_ops` (the app and its dependencies), `rewire.rewire_one` (`facts.for_app(app).card`), `imports.run` and
    `service_config.read/write(card=…)` (the configuration routes pass it; `ctl.catalog` may not import machines).
    `compute_switch._card` uses it too. Core, home-only callers (`core_setup._images`) are unchanged.
  - *Media libraries.* `project._media_folders` makes nothing on home for an app on another machine: the agent
    has no way to create folders, so Docker creates a missing source there at first start (root-owned).
    Needs an agent endpoint (see Questions in the part B2 report) before Mu3Lab can make them as the user.
- **Live checks** to add for the owner: after joining, the small machine runs the link and relay
  (`docker --context mu3lab-<id> ps`); an app there is reached through home's address and listed as
  running; with the machine off the app shows "<Machine> isn't reachable".

---

## 10. Phase 4: moving an app to another machine

**Owner decision, 2026-12-03: a move carries the app's libraries with it, wherever they are.** This replaces part A's
"an own library on another drive blocks the move". A library is a `ctl/drives/libraries.py` library: an app's own
(`<app>-<name>`, such as Immich's photos) or a shared media library (`media-<name>`). For each library that moves, the
person picks a drive on the target machine ("Machine 2 · Drive 1" or "Drive 2"); the app's own files (settings, database,
data folders and volumes) always go to Mu3Lab's data place on the target, as before. Rules:

- A library moves with the group only when every app that declares it is in the group. Otherwise the move is blocked
  ("The Movies library is also used by Jellyfin, which doesn't move with Radarr, so it can't follow."). Nextcloud declares
  no media library (it only *shows* them, its `move_note`), so it is never a user for this rule; its own library
  (`nextcloud-files`) moves with it. A media library that leaves Nextcloud's machine gets the warning that it will no
  longer appear in Nextcloud.
- A library already on the target stays where it is.
- The default drive is the target's drive that holds Mu3Lab's data place, unless the library doesn't fit there; then it is
  the usable drive with the most free space. The plan says which it chose and why. Biggest library first, and what is
  placed counts against a drive's room.
- A library is copied alongside the app data (first copy while running, final copy and byte-for-byte compare after
  stopping). At the switch its record in `state/library-locations.json` becomes `{machine: target, path, drive,
  drive_name, marker}` (no `machine` for home, no `path` at its default place), and the folder it left is added to its
  `old` list as `{path, drive_name, machine, moved_at}`. The apps' compose overrides are rendered for the new place before
  anything stops (`libraries.write_override(planned=)`), and a rollback writes the old records back.

### 10.1 Shared copy code (`ctl/drives/transfer.py`, extracted)

- Move these pieces out of `ctl/drives/libraries.py` into `transfer.py`:
  - the two-pass rsync;
  - the checksum dry-run comparison with its itemize-line check;
  - the `_mover` docker-run helper.
- Generalize them for copying between machines:
  - `copy(source: Endpoint, target: Endpoint, log, *, final: bool) -> None`, where
    `Endpoint = (machine, path | volume)`.
  - `compare(source, target, log) -> list[str]`, which returns the differences.
  - Same machine: today's local rsync in one file-mover container.
  - Different machines:
    1. Start a **receiver** on the target: a file-mover container via `--context <target>`,
       `network_mode: host`, running `rsync --daemon --no-detach --config=/tmp/rsyncd.conf`. The
       config is written into the container through the command: one module `move`, path the
       target mount, `read only = false`, `uid = 0`, `gid = 0`, `auth users = mu3lab`,
       `secrets file`, `hosts allow = <source tailnet ip>`, `address = <target tailnet ip>`,
       `port = 7733`.
    2. Run the **sender** on the source: file-mover with `rsync -aHAX --numeric-ids --delete
       --password-file … /src/ rsync://mu3lab@<target ip>:7733/move/`.
    3. The secret is random per move and passed through a file inside each container, never on the
       command line.
    4. Stop the receiver at the end, success or failure, in `finally`.
- Named volumes: mount the volume in the file-mover on each side (`-v <volume>:/src`). The target
  volume is created by `docker --context <target> volume create <name>` before copying, with the
  same name: Compose names them `<project>_<volume>`.
- `libraries.py` keeps its behavior through `transfer.copy` with a same-machine endpoint. Its 8
  tests must still pass unchanged.

### 10.2 The move job (`ctl/machines/moves.py`)

`move_app(job, log)`:

1. `plan = plan_move(...)` again (things may have changed since the dialog). Fail with the first
   blocker if any.
2. Hold: the job already holds `app:<id>` locks for the group (8.7).
3. Download the group's images on the target (the download manager with the target context). Show
   progress as today.
4. Render each app in the group **for the target** into a staging folder (`projects/<id>.next`)
   and mirror it to the target as `projects/<id>`. On the target, nothing else uses that path yet.
5. First copy (apps keep running): for each `DataItem`, `transfer.copy(..., final=False)`.
6. Stop the group on the source (`compose down` with the source context, in reverse dependency
   order). From here on, failures roll back.
7. Final copy, `final=True`, then `transfer.compare`. Any difference fails the move with "The copy
   on {target} doesn't match: {first difference}."
8. Switch placement: `place_app(id, target, old_copy={machine: source, paths, bytes, moved_at})`
   for each app in the group.
9. Swap `projects/<id>.next` into `projects/<id>` on home (keep `.previous` until success), then
   `link.refresh_all`.
10. Start the group on the target, in dependency order, with `Compose.up` (the same wait as a
    start).
11. Verify, reusing `ctl/engine/install.py` health, route and sign-in checks: the app answers
    through home ingress. Then run `ctl/engine/rewire.py` for apps that depend on the moved ones
    (their settings may name its tailnet address or home address).
12. Success: an alert to admins, "{App} now runs on {target}." with the home-port changes if any.

**Rollback** (any failure after step 6):

1. placement goes back to the source;
2. the `.previous` project is restored and mirrored;
3. `link.refresh_all`;
4. start the group on the source;
5. the target's half-copied data stays (log its paths);
6. the job fails with the reason and "{App} is running on {source} again."

`delete_old_copy(app_id)`: for each `old_copy.paths` item, delete on the old machine with the
file-mover (`find -mindepth 1 -delete` then `rmdir` for app folders; `docker volume rm` for
volumes), then `clear_old_copy`. Refuse if the app moved back there since (placement equals
`old_copy.machine`).

### 10.3 Dashboard: Move dialog

**App page** (`AppDetailPage.tsx`, About card in `AppDetailsCard.tsx`): when more than one machine
exists, add a fact row "Runs on: [icon] {Machine}". For admins, add a **Move…** link button next to
it. When `old_copy` exists, add a line "An old copy is still on {Machine} ({size}). [Delete old
copy]", using the same confirm as the library old copy.

**`dashboard/src/features/machines/MoveAppDialog.tsx`** (new):

```text
Move {App} to another machine
  Machine:  ( ) Home server   — On · 1.8 TB free
            (•) Power PC      — On · 1.2 TB free · RTX 4090
            ( ) Garage NUC    — Asleep · wake it to move here        (disabled)

  [after choosing, GET move-plan]
  Moves with it:  Radarr, Prowlarr, qBittorrent …             (when a group)
  Data to copy:   38.2 GB  (Photos and videos 37.9 GB, settings and databases 0.3 GB)
  Unavailable for: about 3 minutes, near the end.

  Libraries
    Photos and videos   37.9 GB · now on Drive 2 of Home server      [ Power PC · Main drive ▾ ]
                        (the drive Mu3Lab keeps its files on is suggested; each drive shows its free space)
  ⚠ TVs on the home network connect to http://192.168.1.50:8096 after the move.
  ⚠ Uses the CPU version on Power PC (no matching graphics card).
  Nothing is deleted from Home server: the old copy stays until you delete it.

  [ Cancel ]                                   [ Move to Power PC ]
```

- Blockers are shown as a red `Callout` list, with the primary button disabled.
- Pressing Move POSTs and opens the existing `JobDialog` on the job. Its steps are listed in
  `dashboard/src/features/apps/steps.ts`; add the move steps "Downloading", "Copying (apps still
  running)", "Final copy", "Comparing", "Starting on {target}" and "Checking".

### 10.4 Tests, commit, live checks

- Tests:
  - `transfer` same-machine behavior (the existing library tests);
  - receiver and sender argv building (secret never in argv);
  - `move_app` with fakes for `transfer`, compose and agent: success path; failure in the final
    copy rolls back placement and starts on the source;
  - group moves;
  - `delete_old_copy` refusal after moving back;
  - the dialog test.
- Commit: "machines: move an app and its data to another machine, safely".
- Live checks:
  1. move Speaches (small) home → small machine → home;
  2. compare it works each time;
  3. delete the old copy;
  4. move Immich to the small machine and check the phone app still syncs.

### 10.5 Notes from building Phase 4 (for later phases)

Part A (the back end: 10.1, 10.2, the three routes and the two job kinds) and part B (the library decision above, the
dashboard in 10.3 and the step labels) are built.

- **`ctl/drives/transfer.py`.** `Endpoint(machine, place)` (a `NamedTuple`; machine `None` is home, place a `Path` for a
  folder or a `str` for a named volume), `copy(source, target, log, *, final, exclude=())`,
  `compare(...) -> list[str]`, `size(place, log, *, context) -> int | None` (None: not there; a folder is looked at
  through its parent so a missing one isn't created), `delete(endpoint, log)` and `mover(...)`, the one root file step.
  Same machine: `docker compose -f platform/file-mover/docker-compose.yml run`, exactly the old command. Anything with a
  volume, a secret or the host network runs as `docker run` (Compose refuses a named volume it doesn't declare), after a
  `compose run ... --version` that makes sure the image is on that machine. Between machines the receiver is
  `docker run -d --rm --name mu3lab-move-<hex> --network host` on the target (read-only for `compare`), the sender a
  second host-network container on the source that retries while the receiver starts (rsync exit 10). The secret
  (`MU3LAB_MOVE_SECRET`) is in the environment of the `docker` process and `-e MU3LAB_MOVE_SECRET` names it, so it is
  never in argv or in the log; each container writes it to `/tmp` with umask 077. `hosts allow` is the source's tailnet
  address, `hosts deny = *`; the daemon keeps rsync's default chroot (without it rsync rewrites symlinks). The receiver
  is stopped in `finally`, inside `job_guard.uncancellable()`.
  `libraries.py` goes through `transfer`; `libraries.LibraryError` is now `transfer.TransferError`, and `libraries.MOVER`
  and `COPY_TIMEOUT` are re-exports.
- **`final`** only chooses the log wording: both passes run the same rsync (the second has little left to send).
- **`ctl/machines/moves.py`.** `move_plan(app, target, ..., measure=True)` gathers everything `placement.plan_move`
  needs (the folders and volumes with their sizes, free space asked of the target's agent, busy jobs, builds, old copies,
  libraries off their default drive). `move_app` is the 12 steps; `delete_old_copy` the deletion. Deviations from 10.2:
  1. **Render before download.** The images are listed from the staged project (`projects/<id>.next`), so rendering comes
     first. `project.render(..., stage=True)` writes `.next` for `facts.machine` without syncing; the caller copies the
     live project into `.next` first, so the release record (`docker-compose.digest.yml`) and the rest come along.
     `build_env(..., project=)` reads the build from that folder.
  2. **Apps that were stopped stay stopped**; they move, but are not started on the target.
  3. **The build changes when it must.** An app on an NVIDIA build moving to a machine without that card gets
     `app_releases.target(...)` for the card's build (or CPU), written into `.next` (`app_releases.write(folder=)`);
     it refuses when that release isn't the installed version ("update it first"). `gpu_switch` in the plan still only
     says `"" | "cpu"`, so the dialog can't yet say "AMD version" (open item from section 6). *Part B:* `gpu_switch` is now
     `"" | "cpu" | "nvidia" | "amd"`, the build the app takes on the target (the same rule as `moves._build_for`:
     `placement._target_build`), and the warning names it ("Radeon Box has an AMD graphics card, so Ollama will run its
     AMD version there instead of its NVIDIA one.").
  4. **Rollback covers the stop too.** It starts at the first stop, so a failure while stopping also starts the apps again.
     It puts placement back (`unplace_app` if the app had no row, else `place_app(source)`), restores `.previous`,
     removes `.next`, takes the apps down on the target (`actions.compose_down(..., context=)`) and deletes the project
     mirror there, refreshes the link and starts the stopped apps on the source in dependency order. A cancel runs the
     same rollback inside `uncancellable()` and then goes on; a lost lease does nothing (the other worker owns the job).
  5. A move **to home** also records the row (`place_app(app, "home", old_copy)`): that row is where the old copy lives.
     `Layout.placements` already leaves home rows out.
- **Plan additions** (`placement.py`): `MovePlan.data`, `.downtime_seconds` (60 s per app plus the byte-for-byte check at
  300 MB/s), `plan_move(items=, old_copies=, libraries_moved=)`, `free_bytes=None` while the target isn't on (no
  free-space blocker), and two blockers beyond the table in section 6: the source machine must be on too, and the
  old-copy blocker below. (The own-library blocker of part A is gone: see the decision at the top of section 10.)
- **Old copies.** `old_copy = {machine, paths: [{kind: "folder"|"volume", place, bytes}], bytes, moved_at}`, one per app of
  the group. A move to a third machine is refused while any app of the group has an old copy ("... still has an old
  copy on X. Delete it before moving somewhere else."); moving back to the machine that holds it is allowed and reuses
  it, with a warning saying so (owner, 2026-12-03). `delete_old_copy` refuses when the app runs on that machine again, when the
  machine isn't on, and for any folder outside the data root.
- **Routes** (`ctl/api/routes/services.py`): `GET /services/{app}/move-plan?machine=` (measures; can take a while for big
  data), `POST /services/{app}/move` (quick check with `measure=False`, then queues), `POST /services/{app}/old-copy/delete`.
  Both jobs are queued under `system:machines` (so the machines' one-job-at-a-time rule applies, 409 `machine_busy`)
  with params `app`, `apps`, `source`, `target` (move) or `app`, `machine` (delete). `jobs.resources` locks
  `app:<each>`, `machine:<target>`, `machine:<source>` for a move and `app:<id>`, `machine:<old>` for a deletion.
  The move is not under the app's own `service_id`, so the app's tile and `jobs_for_service(app)` don't show it; find it by
  action and the `apps` param (the dialog opens the job it just queued, so it never needs to). The service snapshot now has
  `old_copy` (`{machine, machine_name, bytes, moved_at}`) and `machine_name`.
- **Step ids** for `steps.ts` (stage events `name: detail`): `check_move`, `prepare_files`, `pull_images` (exists),
  `first_copy`, `stop_apps`, `final_copy`, `compare`, `switch_machine`, `link_machine` (exists), `start_target`,
  `verify_move`, `finalize`.
- **Not handled yet.** Per-person chat connector folders and `mcp-<id>` projects are mirrored to the target but their old
  containers are left stopped on the source (Phase 7). `settings.replace_generated` keeps the target's values after a
  rolled-back move until the app is rendered again (the next render recomputes them). Docker volumes made on the
  target before Compose first starts the app carry no Compose labels (Compose only warns). The estimate of
  `target_free_bytes` is the agent's last `/v1/system` disk reading (`total - used` of the runtime root's drive).
- **Live checks** to add: the two from 10.4, plus: move an app that has a named volume (Compose-made) and check it starts
  without data loss; cancel a move during the final copy and check the app is running on the source and no
  `mu3lab-move-*` container is left on either machine (`docker --context mu3lab-<id> ps -a`).

### What part B built

- **Libraries in the plan** (`placement.py`, `moves.py`). `MovePlan.libraries` is a tuple of `LibraryMove` (id, title, bytes,
  the apps that use it, current machine/drive/folder, `choices` as `DriveChoice(id, name, path, free_bytes, allowed,
  reason)`, `default`, `default_reason`, and `drive`, the one picked). `plan_move(libraries=, library_drives=,
  libraries_apart=)`; the pure helpers `drive_choices` and `suggest_drives`; `Drive` is a drive as the rules see it (`id`
  is `"main"` for the drive that holds the data folder, else its mount point). Blockers: an unknown drive, a drive that is
  not usable or has no room, several libraries that don't fit one drive together, and a library shared with an app that
  stays. The main drive's room is checked together with the apps' own data (`_too_full`).
  `moves._library_plan` classifies the libraries; `moves._drives` lists the target's drives (home: Settings → Storage's
  `storage.drives`; another machine: its agent, asked live while measuring, else what it reported when it joined).
- **The agent's drives** (`agent._drives(paths)`) now also report `free_bytes`, `fstype`, `main` (the drive holding the data
  folder) and `writable` beside `mount`, `total` and `used`. An older agent without `main` is read by where the data
  folder is mounted. A drive's name is its mount folder's name ("Main drive" for the main one): the agent holds no
  Mu3Lab state, so it has no Storage settings or labels.
- **The data folder's copy leaves a library out.** `DataItem.exclude` holds the rsync patterns (a library whose default
  folder sits inside an app's folder, like Immich's `library`); the folder's size doesn't count it. Both copies and the
  comparison use them.
- **API.** `GET move-plan` returns `libraries`; `POST move` takes `{machine, libraries: {id: drive}}` (a library left out goes
  to its suggested drive; an id that doesn't move with the app is a 409). The choice is checked when queued (against the
  drives the machine reported; nothing is measured) and again in the job, which reads it from the job's `libraries`
  param (JSON). The dialog sends every library's drive, so what was shown is what runs.
- **Library records on other machines** (`libraries.py`). `relocate(...)` makes the new record at the switch and `save(...)`
  stores it; `write_override(machine_id=, planned=)` binds only the libraries that are on the project's machine (so
  Nextcloud on home never binds a drive that another computer has) and can render for a place not yet recorded; `size`,
  `missing` and `delete_old` work for another machine (`missing` can't read another machine's marker from home, so it
  says "not missing"); an old copy's `machine` says where it is, and Settings → Storage shows it as "{drive} on
  {machine}". `machine_layout.gather` keys `Layout.libraries` by media name (it used the record id before, so a library
  that had moved never counted for the install check). `libraries.move` (Settings → Storage) refuses a library that is
  on another machine: that page only knows home's drives.
- **Old copies.** `old_copy.paths` gains `{kind: "library", library, place, bytes}` (on the first app of the group that uses
  the library); `delete_old_copy` deletes those through `libraries.delete_old` (which also clears the library's own
  `old` list) before the app's folders, and skips one that was deleted already from Storage.
- **Dashboard.** `MoveAppDialog.tsx` (machine radio list; the plan: moves with, data to copy, downtime, a drive select per
  library with the suggestion's reason, red blockers that disable the button, warnings; Move posts and opens
  `JobDialog`), `apps/AppMachine.tsx` (`RunsOn` with Move…, `OldCopy` with the confirm), the move steps in `steps.ts`, and
  "Machines" as the subject of `system:machines` jobs. With more than one machine the About card's "Runs on" names the
  machine, and the graphics-card build's row is called "Version" so the two don't clash. `DashboardData.machines` is
  the snapshot's machine list.
- **Left for later.** Backups of a library that lives on another machine (Phase 9); choosing a library's drive on another
  machine outside a move (Settings → Storage per machine, Phase 5); the dialog fetches the plan once per machine, so
  a combination of drives that doesn't fit together is refused by the server when Move is pressed.
- **Live checks** to add: move Immich with its photos on a second drive to a machine with two drives, once to each drive,
  and check the phone app still syncs; move the media stack (Radarr, Sonarr, Jellyfin, qBittorrent, Seerr) and check
  Jellyfin sees its libraries; move back and check the old copies on both machines are reused; delete the old copy
  and check the library folder on the old machine is gone; cancel during a library's final copy and check
  `state/library-locations.json` is unchanged.

---

## 11. Phase 5: the machine switcher

### 11.1 State (`dashboard/src/state/dashboard.tsx`)

- Snapshot `machines` (7.5) is in `DashboardData`.
- New hook `useMachine()` returns `{ machines, current: MachineSummary, select(id), many: boolean }`:
  - the selection lives in a URL query parameter `?m=<id>` when present, else `localStorage`
    `mu3lab.machine` (wrapped in try/catch), else the home machine;
  - `select` updates both and keeps the path;
  - when the stored id no longer exists, fall back to home.
- `many` is `machines.length > 1`; with one machine nothing in this section shows.

### 11.2 The switcher (`dashboard/src/features/machines/MachineSwitcher.tsx`)

- **Where:**
  - desktop: in `Sidebar.tsx`, under the brand link and above Search; collapsed sidebar shows the
    icon only, with the name in the hover hint;
  - mobile: in the mobile top bar, as a pill between the brand and the search button.
- **Look:** a button "[icon] {Machine name} ⌄" with a small state dot (green On, grey moon Asleep,
  blue pulsing Waking, amber Not answering).
- **Menu** (`components/Menu.tsx`):
  ```text
  [icon] Home server          Home machine        ● On
  [icon] Power PC             Sleeps when idle    ☾ Asleep
  ──────────────
  Manage machines…            (admins only → /settings/machines)
  ```
  Each row is selectable, asleep ones included: the switcher reads home's records, so it always
  works (Unraid Connect lesson).
- **Keyboard:** the menu is reachable from the command palette ("Switch to Power PC" entries) and by
  `Alt+1…9` in the order shown. Register this in `CommandPalette.tsx` and document it in the
  shortcuts list if one exists.

### 11.3 What the switcher changes

| Page | With a machine selected |
| --- | --- |
| **Home** (`HomePage.tsx`, board) | Shows **that machine's boards** (11.4). A banner at the top when the machine isn't on (11.5). |
| **Apps** (`AppsPage.tsx`, `AppStacks.tsx`) | Lists the apps placed on that machine. Discover installs onto that machine by default. A muted line at the end: "{n} more apps on other machines" with links that switch. |
| **App page** (`/apps/<id>`) | Opening an app on another machine switches the selection to its machine automatically, with the toast "Showing Power PC". The App page itself is the same everywhere. |
| **Settings → System** | The "Server" card, resource charts, GPU and uptime show the selected machine (`GET /machines/{id}/system`). Mu3Lab updates stays global and lists each machine's version. |
| **Settings → Storage** | Drives, folders and libraries of the selected machine. The header says "Storage on {Machine}". |
| **Settings → Ports** | Ports on the selected machine. |
| **Sidebar health pill** | The selected machine's health; the warning count includes all machines. |
| Calendar, People, Chat, Settings (You, Household, AI, Backups, Activity, Notifications) | Unchanged and global. Backups and Activity show a machine column or tag when there is more than one machine. |
| **Search** (command palette) | Finds apps on every machine; each result shows its machine's name in muted text, and opening one switches. |
| **Alerts bell** | Global; alerts about a machine name it. |

### 11.4 Boards per machine (`ctl/home/home_board.py`, `useBoard.ts`)

- **Record:** today each person has a record of tabs. Change the record to
  `{ "machines": { "<machine id>": { "tabs": [...], "shown": "..." } } }`. On read, an old-shape
  record (`tabs` at the top) is treated as the home machine's. Write the new shape on the next
  save, with an `_upgrade` function and a test.
- **API:** `/api/v1/home/board`, `/board/tabs`, `/board/shown` and `/board/household` get
  `machine: str = ""` (empty means home) as a query parameter. The household board is per machine
  too (`household()` keyed by machine).
- **First visit:** a person's first visit to a machine with no saved board gets a starting board
  for that machine, built in `ctl/home/home_board.py` `_start_for_machine(machine)`:
  - an Apps widget showing "this machine's apps" (the new AppsWidget setting below);
  - a Resources widget for this machine;
  - for admins, a new Machine widget.
- **AppsWidget** (`AppsWidget.tsx` and its `widget_fields.py` entry): a new setting `machine`:
  - "This board's machine" (default) or "All machines";
  - the server filters the apps to the board's machine unless "All";
  - tiles of apps on another machine (with "All") show a small machine label.
- **ResourcesWidget:** a `machine` setting, defaulting to the board's machine.
- **New widget "Machine"** (`MachineWidget.tsx`, kind `machine`, admin-only like other admin
  widgets):
  - shows name, state, uptime, "asleep since", CPU, memory and GPU bars, and Wake/Sleep buttons;
  - size 2×2 minimum;
  - register it in `widgets.tsx`, `cards.ts`, `ctl/home/home_widgets.py` and the kind list;
  - check how existing widget kinds are registered end to end (the ResourcesWidget is the closest
    model).
- `useBoard.ts`: every board request carries `?machine=<current>`; switching machine reloads the
  board; an edit in progress asks "Save changes to this board first?" before switching.

### 11.5 Asleep banner and tiles

- **App tiles** (`AppWidget.tsx`, `AppsWidget.tsx`, `AppsPage` tiles): `display_state === 'asleep'`
  gives the greyed style used for Stopped, a `Moon` badge and the title "Asleep: {Machine} is
  asleep". Clicking:
  - **admin:** opens a small confirm, "Wake {Machine}? {App} will open when it's ready." with Wake
    and Cancel. Wake queues the job, then shows "Waking {Machine}…" and opens the app in a new tab
    when the machine is `on` and the app is running.
  - **member:** opens the confirm "{Machine} is asleep. Ask an administrator to wake it?" with Ask
    and Cancel. Ask POSTs a wake request and shows the toast "Asked. You'll get a notification when
    it's awake."
- **Banner on Home and Apps** when the selected machine isn't on:
  - Asleep: `Callout tone="info" icon={Moon}`, title "{Machine} is asleep" and the text "Its apps
    are unavailable until it's woken.", plus a **Wake** button for admins or **Ask an administrator
    to wake it** for members (disabled with "Asked" once asked).
  - Waking up: a spinner and "Usually about {last_wake_seconds} s."
  - Not answering: tone warning, "{Machine} isn't answering. It may be switched off or unplugged.",
    and for admins **Try to wake** and **Open machine settings**.

### 11.6 Tests, commit, live checks

- Tests:
  - `useMachine` selection, fallback and URL parameter;
  - switcher renders only with two or more machines;
  - board record upgrade;
  - board per machine API;
  - AppsWidget machine filter;
  - the asleep tile click for admin and member.
- Commit: "machines: a machine switcher, with each machine's own boards and apps".
- Live checks:
  1. switch machines; Home shows a different board for each;
  2. Apps lists the right apps;
  3. search finds an app on the other machine and switches;
  4. a member account sees only machines with their apps.

### 11.7 Notes from building Phase 5 (for later phases)

- **Board records** (`home_board.py`): `{"machines": {<machine id>: {"tabs", "shown"}}}`; the household record is
  `{"machines": {<id>: {widgets, columns, placement, look}}}`. An old record is home's (`_upgrade_record`), and one saved
  under `"home"` before the home machine was recorded is read as home's. Boards are keyed by machine id, so
  **Phase 8 (make home) must re-key home's boards** (personal and household) to the new home machine, or people lose
  their Home boards. Every board route takes `?machine=` (empty is home);
  `machine_view.require_visible` gives 404 "There is no such machine." for an unknown machine or one a member can't see.
- **Widgets.** The Apps and Resources widgets filter on the client (services carry `machine`, `machine_name`); `apps`
  has the setting `machine` = `board` | `all`, `resources` a hidden `machine` (empty: the board's). The `machine` widget
  (admin-only, no settings) shows the board's machine; it has a Wake button, and Sleep waits for Phase 6.
- **Wake routes.** `POST /machines/{id}/wake` queues the `wake` job, which fails with "Mu3Lab can't do that to a machine
  yet." until Phase 6 adds it to `execute_claimed`. `POST /machines/{id}/wake-requests` uses `ask_to_wake` and raises
  `machine:wake-request:<id>:<uid>` (category `machines`, link `/asleep/<id>?app=`). **Phase 6 must resolve these alerts**
  when the machine wakes (and build the `/asleep/<id>` page the link points at).
- **Dashboard.** `useMachine()`, `runsOn`, `machineQuery` and `guardMachineSwitch` are in `state/dashboard.tsx`; the
  switcher in `features/machines/MachineSwitcher.tsx`; waking in `features/machines/wake.tsx` (`WakeProvider` in
  `App.tsx`; after a wake the app is offered by a toast with Open, since a pop-up not started by a click is blocked);
  the banner in `MachineBanner.tsx` (uses `MachineSummary.wake_seconds`). The command palette has "Switch to
  {Machine}" and Alt+1…9.
- **Storage and Ports follow the switcher.** `GET /ports`, `/system/storage` and `/system/storage/libraries` take `?machine=`
  (empty is home). Ports lists the apps placed on that machine: tailnet routes keep home's name (home's Caddy is the
  front door), home-network ports use the machine's `lan_ip`, tailnet extra ports its `tailnet_ip`. Storage for another
  machine is its drives only (`machines/drive_list.py`, from its agent when it is on, else what it reported at joining);
  shared folders, people and the New folder / "seen" actions stay home-only (their routes take no machine).
  Libraries lists those on that machine and moves one between that machine's drives (`libraries.move` asks the agent;
  `write_all` sends the changed overrides to the machine).

---

## 12. Phase 6: sleep and wake

### 12.1 Idle and sleep (`ctl/machines/power.py`)

- `idle_report(machine) -> Idle` combines:
  - the agent's `/v1/idle`. The agent counts **established TCP connections** to the ports of the
    machine's apps from anything except the link's own keep-alive probes. It reads
    `ss -Htn state established` and filters local ports from the placed apps, which the home
    machine sends with the project sync in `projects/.placed.json`. It also reports the CPU
    average over 5 minutes from `/proc/stat`. Busy reasons:
    - "people connected to {app}" (connections > 0);
    - "working hard" (CPU > 25 % for 5 minutes, for example a transcode or model download).
  - the home machine's view:
    - a job running or queued for any app on the machine, or for the machine;
    - the home link's request log for the machine's outbound listeners. The link logs requests to a
      file in `projects/mu3lab-link/access.log`; the worker reads its tail. Ignore requests from
      the home worker's own health probes (they carry `User-Agent: Mu3Lab-Probe`; make the probe
      set it in `service_state`);
    - `keep_awake_until` in the future;
    - a backup running there (Phase 9).
- `should_sleep(machine, idle, now) -> tuple[bool, str]`: true when:
  - `power == "sleeps"` and `state == "on"`;
  - no busy reason;
  - `since_activity_seconds >= idle_minutes * 60`;
  - the machine has been on for at least 10 minutes (no flapping).
- `sleep(machine, log)` (job, and called by upkeep through a queued job so it shows in Activity):
  1. `state = going_to_sleep`;
  2. `agent.sleep()`;
  3. wait up to 60 s for `health()` to fail;
  4. `state = asleep`;
  5. answer wake requests as "asleep again" (no alert).

  If the health check still answers after 60 s, set `state = on`, log "Sleep was refused by
  {Machine}", and raise an alert after 3 refusals in a day.
- **Ignore background chatter** (idle-less lesson): LiteLLM health checks to Ollama, ContextForge
  tool listing and widget refreshes. Requests marked `User-Agent: Mu3Lab-Probe` don't count, and
  set that User-Agent on Mu3Lab's own periodic calls (`ctl/home/app_widgets.py` fetches, the
  `ctl/status` probes). LiteLLM's own health checks for models on a sleeping machine are switched
  off (Phase 7).

### 12.2 Wake (`ctl/machines/power.py`)

- `wake(machine, log)`:
  1. `state = waking`;
  2. send the magic packet 3 times, 200 ms apart, from the home host:
     - a UDP socket with `SO_BROADCAST`;
     - destination the broadcast address of `lan_cidr` port 9, and also `lan_ip` port 9;
     - payload `b"\xff" * 6 + mac_bytes * 16`;
  3. poll `health()` every 2 s for up to 120 s;
  4. then `docker --context … info`;
  5. record `last_wake_seconds`;
  6. `state = on`;
  7. reconcile its apps right away (`reconciler.reconcile(only=…)`);
  8. answer wake requests: alert each requester "{Machine} is awake: {app} is ready".

  On timeout: `state = asleep` again and the job fails with "{Machine} didn't wake. It may be
  switched off at the wall, or Wake-on-LAN is off in its BIOS settings."
- Home and the other machine must share the LAN: checked at `PATCH power=sleeps` (8.6) and again
  before waking (`lan_cidr` of home equals the machine's).
- `test_wake(machine, log)`: `sleep`, then wait for health to fail, wait 10 s, `wake`. Report
  "Slept and woke in {n} s." On failure, show the BIOS help (12.4).

### 12.3 What's reachable while asleep

- **Ingress** (`ctl/engine/routes.py` `render`): for every generated route of an app placed on
  another machine, add inside the site block:
  ```caddy
  handle_errors 502 503 504 {
      rewrite * /machine-asleep?app={app_id}
      reverse_proxy 127.0.0.1:8787 {
          header_up X-Mu3Lab-Proxy-Token {env.MU3LAB_INGRESS_TOKEN}
      }
  }
  ```
  Add a routes test for the rendered block. Foundation routes don't need it (they're home-only).
- **The page** (`ctl/api/routes/machines.py`, `GET /machine-asleep`): it requires the proxy token,
  like every API call, but no person. It returns a small self-contained HTML page in the dashboard
  look, using the same CSS variables as `power_wake.page()`:
  - title "{App} is asleep";
  - text "{App} runs on {Machine}, which is asleep to save power.";
  - one button, **Open Mu3Lab to wake it**, linking to
    `https://<home>:8446/asleep/<machine>?app=<id>&return=<the original URL>`. Only same-host URLs
    are accepted for `return`: check host and scheme.
  - When the machine is `offline` instead: "{Machine} isn't answering." with the same button.
  - No household data.
- **Dashboard route `/asleep/<machine>`** (new page `AsleepPage.tsx`, all members): it shows the
  machine's state live (poll the snapshot every 3 s):
  - admins get **Wake {Machine}**;
  - members get **Ask an administrator to wake it**;
  - when the machine is on and the app is running, a 2-second countdown and redirect to `return`.
- **Native apps** (the Immich phone app, Jellyfin TVs) get a 502 with the page body. They show
  their own "server unreachable". That is expected and documented in the user guide.

### 12.4 Wake failures and BIOS help

`MachineDetail` Power card shows, after a failed test or wake, a `Callout tone="warning"`
"{Machine} didn't wake" with steps:

1. "In {Machine}'s BIOS or UEFI settings, turn on Wake on LAN (sometimes called Power On by PCI-E
   or Resume by LAN)."
2. "Keep it connected by cable to the same router as {home}."
3. "Some computers only wake from sleep, not when shut down: use Sleep."
4. Then **Test again**.

Wi-Fi-only machines never get here, because Sleeps is disabled for them.

### 12.5 Turning everything off (`ctl/power.py`)

- Turn off: first put every other machine to sleep (`agent.sleep()`, best effort with a 30 s cap
  per machine), then today's steps on home.
- Turn on: home as today. Other machines stay asleep: admins wake them (owner's rule). The Machines
  page shows them Asleep.
- `UserMenu.tsx` "Turn off…" opens a dialog (`PowerOverlay` stays for the whole-off progress):
  - with other machines: radio "Put {Machine} to sleep" (one per sleeping-capable machine that's
    on) / "Turn off all of Mu3Lab (every machine)";
  - with only home: unchanged.

### 12.6 Machine page (`dashboard/src/features/machines/MachineDetail.tsx`, `/settings/machine/<id>`)

```text
← Machines
[icon] Power PC                                  ☾ Asleep since 21:40      [ Wake ]
       Sleeps when idle · Mu3Lab v0.2.0 · joined 3 Dec 2026

Card "Power"
   How it runs:  (•) Sleeps when idle   ( ) Always on
   Sleep after:  [ 60 ] minutes without use        (10–1440)
   Wake it for the weekly backup  [on]
   Keep awake:   [ Until 23:00 ▾ ]  (Not now / 1 hour / Until tonight 23:00 / Always)
   [ Put to sleep now ]   [ Test sleep and wake ]
   Last woke in 12 s.

Card "Apps on Power PC"  (rows: icon, name, state, data size, [Move…])
   + "Install an app here" → Apps/Discover with this machine selected

Card "Hardware"  Facts: processor, cores, memory, graphics card + memory, drives (name, size, free)
Card "Network"   Facts: private name, tailnet address, home address, Wake-on-LAN (Enabled / Not available)
Card "Old copies" (only when any): rows "{App} – {size} – moved {date}" [Delete]
Card "Make this the home machine"   (helpers, Always on only) → Phase 8 dialog
Card "Remove Power PC" (danger): "Move its apps to other machines first." [Remove machine]
                                  when it holds apps: the button is disabled, with the count
   For an offline machine: [Forget Power PC] with a warning (lost apps → restore from backup)
```

### 12.7 Alerts (`ctl/alerts/checks.py`, `ctl/machines/upkeep.py`)

Use the existing `alerts.tell` and raise-once machinery.

| Key | To | When | Text |
| --- | --- | --- | --- |
| `machine:offline:<id>` | admins | `offline` for 10 minutes | "{Machine} isn't answering" / "It isn't asleep, so it may be switched off, unplugged or stuck." |
| `machine:wake-failed:<id>` | admins | wake job failed | "{Machine} didn't wake" |
| `machine:sleep-refused:<id>` | admins | 3 refusals in a day | "{Machine} keeps refusing to sleep" |
| `machine:wake-request:<id>:<uid>` | admins | a member asks | "{Person} wants {Machine} on" / "to use {App}". The alert link goes to `/asleep/<id>?app=…`. |
| `machine:awake:<id>:<uid>` | the asker | after a wake | "{Machine} is awake" / "{App} is ready." |
| `machine:version:<id>` | admins | agent update failed | "{Machine} needs updating" |
| `machine:backup-late:<id>` | admins | Phase 9 | — |

### 12.8 Tests, commit, live checks

- Tests:
  - `should_sleep` table tests (each busy reason, the minimum on-time, keep-awake);
  - magic-packet bytes;
  - wake flow with a fake agent client (timeout puts it back to asleep);
  - the routes `handle_errors` block;
  - `/machine-asleep` refusing a foreign `return`;
  - the Turn off dialog;
  - the alert keys.
- Commit: "machines: other machines sleep when idle and administrators wake them".
- Live checks:
  1. set the big machine (once joined, or the small one for testing) to Sleeps;
  2. Test sleep and wake;
  3. open an asleep app: the asleep page, then wake from the dashboard, then the redirect;
  4. as a member, Ask: the admin gets a phone notification;
  5. leave it idle for the set time; it sleeps.

### 12.9 Notes from building Phase 6 (for later phases)

- **Idle** (`ctl/machines/power.py`, agent `/v1/idle`). The agent counts only direct connections to its apps' ports
  (from `projects/<app>/.placed.json`, written by `project.render` for an app on another machine); everything home
  sends arrives from loopback or home's tailnet address and is left out. Home adds jobs, `keep_awake_until` and
  `link.last_use(machine)`: the modification time of `projects/mu3lab-link/logs/<machine id>.log`, which home's link
  writes for every request to that machine's apps except Mu3Lab's own probes (`User-Agent: Mu3Lab-Probe`, set by
  `service_state` and `app_widgets`). The request itself isn't logged. **Known limit:** a long stream through home is
  logged only when it ends, so mid-stream only the "working hard" processor rule keeps the machine awake. Calls
  through the `aliases` container (container to container) aren't logged: Phase 7 decides about LiteLLM's checks.
- **Upkeep** asks a Sleeps machine that is on how busy it is at most every 5 minutes, inside the existing machine look
  (no new loop), and queues a `sleep` job (actor `machine-upkeep`). It leaves machines alone while any machine job is
  active and for a day after 3 refusals. An `asleep` machine that answers is marked `on` (someone woke it by hand)
  and the people who asked are told, as after a wake job (`power.after_waking`).
- **Routes.** `sleep` and `test-wake` refuse like `PATCH power=sleeps` (home, no Wake-on-LAN, another network), plus
  `not_on` and `machine_busy`; `keep-awake` stores UTC ISO or `"always"`. Job error codes `wake_failed`,
  `sleep_refused`, `power_failed`. Jobs carry no machine id, so the machine page finds its failed wake by the job's
  sentence (a shortcut).
- **Asleep page.** The `handle_errors` block also sends `X-Mu3Lab-Return` (the original address);
  `ctl/machines/asleep_page.safe_return` keeps it only for https on the tailnet name, and the dashboard's
  `AsleepPage.safeReturn` checks again. The page is 502 with a strict CSP. When Authentik is down, `forward_auth`'s 502
  also shows this page (it names only the app and machine).
- **Turn off** sleeps only other machines set to Sleeps (30 s each, in parallel); always-on machines stay on, since
  they may not be wakeable, and the dialog names them.
- **Machine page** (`MachinePage.tsx`, `MachineCards.tsx`): header state and Wake, Power card (helpers only), the 12.4
  help after a failed wake, Apps, Hardware, Network and Old copies cards. Not built: the apps' data size (no field),
  Make home (Phase 8), Remove/Forget for a machine with apps (Phase 9).

---

## 13. Phase 7: AI and chat across machines

- **LiteLLM** (`ctl/integrations/litellm.py` and the provider routing rule
  `ctl/rules/provider_routing.py`): for local models served by an app on a machine with
  `power == "sleeps"`:
  - set the deployment's `cooldown_time` to 60 s and `allowed_fails` to 1, so an asleep machine
    costs one fast failure (the link refuses in under 2 s) and then cools down;
  - add `fallbacks: [{"<local model group>": ["<default hosted model group>"]}]` when a hosted
    provider is configured (FreeLLMAPI ready);
  - turn off LiteLLM background health checks for those deployments.

  Read the LiteLLM docs for the exact keys in the pinned version before writing them; the
  reliability doc is listed under sources.
- **Chat model lists** (`ctl/integrations/openwebui.py`, `lobehub.py`, `librechat.py`,
  `ctl/chat/chat_ops.py`): the existing "(stopped)" naming for assistants whose app is stopped also
  covers the asleep state, giving "(asleep)". Check `chat_live_status` code paths (`openwebui.py`
  line ~68 builds the note) and add `asleep` beside `stopped`.
- **Local models page** (`ctl/ai/local_models.py`, `ctl/ai/model_fit.py`):
  - model fit uses the GPU memory of **the machine running Ollama** (`machine.facts`);
  - downloads of models go to that machine through the Ollama API on its link port, which already
    works through `127.0.0.1:11434` on home;
  - the page shows "On {Machine}".
- **Voice** (`ctl/ai/voice_settings.py`, Speaches): it already reaches Speaches on `127.0.0.1`,
  which works through the link. When the machine is asleep, the voice page shows "Speech runs on
  {Machine}, which is asleep."
- Tests: the rendered LiteLLM config for a sleeping-machine model; the "(asleep)" names.
- Commit: "machines: chat keeps working while the AI machine sleeps".

### 13.1 Notes from building Phase 7 (for later phases)

- **LiteLLM** (`ctl/ai/local_models.py`, `ctl/engine/core_wiring.py`). The keys are LiteLLM's per-deployment
  `model_info`: `{allowed_fails: 1, cooldown_time: 60, disable_background_health_check: true}`
  (`local_models.AWAY`), and `router_settings.fallbacks`. They apply when the runner (or the speech app) runs on
  **any machine other than home**, not only one set to Sleeps: an always-on machine can be off too, and keying it
  to placement means a power change never has to re-render LiteLLM. Fallbacks (`mu3lab-chat` and `mu3lab-fast`
  to `mu3lab-outside`) only when chat is "local first" with outside providers allowed; local only and the private
  `mu3lab-local` choice never leave the household. Voice already tries its routes in order. LiteLLM's background
  health checks are off by default (no `background_health_checks` in our config), so nothing polls a sleeping
  machine; `disable_background_health_check` keeps it so if anyone turns them on.
- **Re-rendering.** LiteLLM's manifest `integrates_with: model_runner` (no settings), so installing, removing or
  moving Ollama re-renders LiteLLM through `rewire_consumers` (moves already call it for each moved app).
- **Use through `aliases` (12.9's open point).** Chat reaches a remote Ollama or Speaches container to container,
  through the `aliases` container, which home's link didn't log, so a machine could sleep in the middle of a chat.
  The aliases sites of apps with the `model_runner` or `speech` capability now log to
  `logs/<machine>.aliases.log` (same probe skip, request deleted), and `link.last_use` takes the newer of the
  two logs. Other apps' container calls are still not logged, because some poll on a timer (ContextForge checks
  every connector hourly) and would keep a machine awake for nobody. The `aliases` container gains
  `DAC_OVERRIDE` to write into the logs folder, which belongs to Mu3Lab's user.
- **"(asleep)".** `chat_ops.asleep_apps` (apps on an `asleep`/`going_to_sleep` machine, with its name); the
  assistant's status is `asleep` (after `stopped`), its menu name "(asleep)", and its instructions say who
  wakes which machine. The three Chat page reports show it as paused. `power.refresh_chat` syncs chat after a
  sleep and after waking, only when an app with an assistant runs there; chat's hourly sync catches anything missed.
- **Local models and voice pages.** `AiModels.runner_machine/runner_asleep` and `VoiceSpeech.machine/asleep`.
  Model fit for a runner on another machine uses its reported `MachineFacts` (total memory, graphics memory) less
  the cautious peaks of the apps placed there; home's measurements are not used. Not done: `on_disk` and Speaches'
  downloaded check still read home's disk (Phase 9, 15.3), so while a remote runner is stopped or asleep the page
  shows nothing downloaded.

---

## 14. Phase 8: make another machine the home machine

This is the owner's own path. Their install runs on the big machine today, and the small one must
become home. Ordinary new households install on the always-on computer first and never need this,
so it stays out of sight: it is only on a machine's page, for an Always-on machine.

### 14.1 Plan (`ctl/machines/make_home.py` `plan(target) -> MakeHomePlan`)

- **Moves to the new home** (required):
  - Mu3Lab's state (`state/`, the DB and `secrets.key`);
  - the foundation apps (Caddy data volume, Authentik, Vaultwarden);
  - Kopia (server and repository);
  - every app with `placement.machine == "home"`;
  - the dashboard build (rebuilt there).
- **Can come along** (checkboxes, all unticked: the person chooses): every other app on the old
  home. For example, for this owner: Immich, Jellyfin, Nextcloud.
- **Stays on the old machine**, which becomes an extra machine: everything not ticked. For example,
  Ollama, Speaches.
- **Sizes:** each item, plus the target's free space per drive. The backup repository gets a drive
  picker on the new home (Kopia repo can be large), or the choice "Start new backups on the new
  home (the old backups stay on {old}, readable while it's on)".
- **Blockers:**
  - the target sleeps or isn't on;
  - versions differ;
  - not enough space;
  - any running job;
  - no successful backup of everything in the last 24 hours. "Back up now" is offered: it runs the
    whole Kopia schedule once.
- **Address step** (see 14.3): "Keep the same address (recommended)" or "Use {target}'s address".

### 14.2 The job (`make_home`)

Run as `mu3lab-make-home` systemd unit, like `ctl/power.py` changes, because it stops the dashboard
that asked for it. Progress is written to `state/make-home.json` and shown by a full-screen overlay
modeled on `PowerOverlay.tsx`.

1. **Prepare**, nothing stopped:
   1. render everything moving **for the target** (Phase 3 rendering with target facts);
   2. download images on the target;
   3. install the dashboard and control services on the target **disabled**. The target has the
      checkout and venv already (it joined). Add a `ctl/install` step function `prepare_home()`
      that installs `mu3lab-ctl.service` and `mu3lab-worker.service` user units without enabling
      them, and builds the dashboard.
2. **First copy** of every moving item, everything still running (`transfer.copy`).
3. **Pause** (from here, people see "Mu3Lab is moving to {target} — back in about {n} minutes" on
   every route):
   1. the old home's wake page takes Caddy's ports (reuse `power_wake`, with a "moving" message
      variant);
   2. stop moving apps;
   3. stop Authentik and Vaultwarden;
   4. stop ctl and worker;
   5. stop Caddy.
4. **Final copy and compare** of everything moving, `state/` included (SQLite copied with the
   backup API as `platform_backup._sqlite_copy` does, not raw file copy).
5. **Address** (14.3).
6. **Start on the target:**
   1. Tailscale Serve entries for every private port (re-run the install `serve` steps on the
      target);
   2. Caddy;
   3. Authentik;
   4. Vaultwarden;
   5. enable and start ctl and worker;
   6. the moved apps.

   Then:
   - in the moved state DB, set `machines` roles: target `home`, old home `helper` with its LAN
     facts;
   - `app_machines` rows for what stayed are written;
   - the old machine gets an agent: run `ctl/install/join.py` `agent_service` there. The job runs
     on the target now and reaches the old one by SSH through a temporary context created from the
     target's side. **This step needs care:** the old home's key must be authorized on the
     target, and the target's on the old one, with the restriction. Write a dedicated function and
     test its argv.
7. **Verify** from the target: dashboard health, Authentik sign-in check
   (`ctl/lifecycle/signin_check.py`), every route answering, Kopia server reachable.
8. **Done:** the old home's wake page is stopped, and its ctl and worker are disabled. A copy of
   its old `state/` stays in `state.previous-home/` (0700) until the admin deletes it (the
   machine's Old copies card). An alert to admins: "Mu3Lab's home is now {target}".

**Rollback** on any failure before step 6 completes:

1. stop whatever started on the target;
2. undo the address change (14.3);
3. on the old home, start Caddy, Authentik, Vaultwarden, ctl, worker and the apps (the old copies
   were never touched);
4. write the failure into `state/make-home.json` for the overlay: "Mu3Lab stayed on {old}: {reason}".

### 14.3 Keeping the same address

People's bookmarks, the installed dashboard app, phone apps (Immich, Nextcloud, Bitwarden) and the
Authentik OIDC redirect addresses all use `https://<home name>.<tailnet>.ts.net:<port>`.

- **Keep the same address** (recommended): swap the two machines' Tailscale names.
  - If the Tailscale API client has write access to device names (scope `devices:core` write; the
    outside-sharing client in `ctl/sharing/tailscale_share.py` has read only), Mu3Lab renames:
    1. old home → `<name>-old`;
    2. target → `<name>`;
    3. old → `<a name the admin picked, e.g. power-pc>`.
  - Otherwise, show the three steps with a link to `tailscale_share.machine_page()`-style admin
    URLs and poll until both new names are seen. In Tailscale's admin console the steps are
    Machines → … → Edit machine name.
  - Tailscale Serve certificates for the new name are fetched automatically on first use.
  - Ask for the Tailscale permission in the plan dialog: "To keep the same address, Mu3Lab needs
    permission to rename machines. [Grant] or [Rename them myself]."
- **Use {target}'s address**: everything re-renders with the new DNS name (it's a `Facts` input),
  and OIDC redirect URIs are re-registered (`ctl/household/authentik_blueprints.py`). The done
  screen shows the new address with a QR code (`components/QrCode.tsx`) and the list of things
  people must change by hand: phone apps, Bitwarden's server URL and bookmarks.

**Build the address step so Phase 10 can replace it.** Put it in one function,
`ctl/machines/home_address.py` `move_address(old, new, choice, log)`, with a rollback partner. Phase
10 adds a third choice there, the Tailscale service, without touching the make-home job. Use the
same copy, stop, start and verify helpers that Phase 10 will extract into `core_move.py` (16.7):
write them as separate functions from the start.

### 14.4 Dashboard

`MakeHomeDialog.tsx`, from the machine page card. Steps:

1. What moves (lists with sizes and checkboxes) and where the backups go.
2. The address choice.
3. Checks (blockers, "Back up now").
4. Confirm. Type the machine name to confirm, as the danger confirms elsewhere do; check
   `UninstallDialog.tsx`.

Then the overlay takes over until the new home answers. The overlay polls the **old** address
until it moves, then, with the same address, it simply reloads; with a new address it shows a
button to it.

### 14.5 Tests, commit, live checks

- Tests:
  - the plan (required, optional and stays lists; blockers; sizes);
  - step ordering with fakes;
  - rollback before step 6 restarts the old home in the right order;
  - the rename plan for both permission cases;
  - the SQLite copy uses the backup API.
- Commit: "machines: move Mu3Lab's home to another machine".
- Live checks (owner, after a fresh backup):
  1. make the small machine home;
  2. the same address works;
  3. sign in;
  4. every app opens;
  5. the big machine shows as an extra machine;
  6. set it to Sleeps;
  7. test wake.

### 14.6 Build design (2026-12-03, replaces the parts of 14.1–14.4 it contradicts)

**Owner's decision (2026-12-03): core only.** Make home moves Mu3Lab's state and the `home_only` apps
(foundation: Caddy, Authentik, Vaultwarden; plus `placement.machine: home`: Kopia). Every other app
stays on the old home, keeps running there through the pause, and becomes an app on another machine;
the person moves any of them afterwards with Move (Phase 4). There are **no "come along" checkboxes**.
The dialog lists what stays and says "Move them afterwards from each app's page if you want them on
{target}".

**Why the target is driven through its agent.** Home's SSH key on another machine is restricted to
`command="docker system dial-stdio"` (`ctl/install/join.py` `KEY_OPTIONS`): Docker only, never a shell.
So:

- files go to the target with `ctl/drives/transfer.py` (`copy`/`compare` between `Endpoint`s, root
  containers through the target's Docker context, as moves do);
- anything that must run **as the user on the target** (systemd user units, Tailscale Serve, the
  dashboard build, rendering projects with the target's own checkout path) runs there as
  `python -m ctl.machines.become_home <prepare|start|abort>`, started by the target's **agent** with
  `systemd-run --user --unit mu3lab-become-home …` and followed through the agent;
- the old home is local to the job, so its own changes are plain local calls.

**Pieces** (each its own module, so Phase 10 can reuse them):

- `ctl/machines/make_home.py`: `plan(target_id) -> MakeHomePlan` (what moves with sizes, what stays,
  the target's drives and free space, the backup choice, blockers, the address choices); `request(...)`
  validates and starts the job as the systemd unit `mu3lab-make-home` (like `ctl/power.py` does:
  `systemd-run --user`), `status()` reads `state/make-home.json`; `run()` is the job (below).
- `ctl/machines/core_move.py`: the helpers Phase 10 extracts: `core_items(paths, catalog)` (what moves:
  `state/` and, per `home_only` app, its `data/<app>` folders, named volumes via `moves.volumes`, and its
  `projects/<app>`), `copy_core(items, target, log, *, final)`, `compare_core(...)`, `stop_core(log)` /
  `start_core(log)` (reuse `ctl/power.py`'s ordering: Caddy last to stop... the core tiers only, never the
  apps that stay), `copy_state(paths, scratch)` (SQLite files `mu3lab.db`, `jobs.sqlite3` copied with the
  backup API like `platform_backup._sqlite_copy` into a scratch folder first, then that folder is what
  `transfer.copy` sends; never raw-copy a live database).
- `ctl/machines/home_address.py`: `move_address(old, new, choice, log)` and `undo_address(...)`.
  `choice` is `"keep"` (swap Tailscale names: old → `<name>-old`, target → `<name>`, old → the name the
  admin picked) or `"target"` (use the target's own name; everything re-renders with it and OIDC
  redirect URIs are registered again). Renaming uses Tailscale's API when the saved client
  (`ctl/sharing/tailscale_share.py`) has `devices:core` write; otherwise the dialog shows the three
  manual steps and the job waits (polling `tailscale status --json`, up to 30 minutes) until both new
  names are seen. Pure `rename_plan(...)` for tests.
- `ctl/machines/become_home.py` (runs **on the target**):
  - `prepare`: write the ctl, worker and wake user units (`ctl/install/services.write_service_units`)
    **without enabling them**, build the dashboard (`tools.dashboard build`), download the core's images.
    Progress in `state/become-home.json` there.
  - `start`, given a JSON file (0600) from the job with what only the old home knows: the old home's
    machine row values (LAN facts, host key), its new agent and link tokens, the address choice:
    0. home's `state/` arrives on the target as `state.incoming/` (copying over the target's own `state/`
       would delete the agent's `agent.json` and `agent.token`, and the job would lose the target). `start`
       moves the target's `state/` to `state.joined-previous/` and `state.incoming/` to `state/`, then copies
       `agent.json`, `agent.token` and `become-home.json` into the new `state/` so the agent keeps answering
       until step 7 disables it. `abort` reverses this (`state/` → `state.failed-home-<stamp>/`,
       `state.joined-previous/` → `state/`);
    1. in the copied `state/mu3lab.db`: target role `home`, old home role `helper` with its facts and
       `state` `on`; `app_machines` rows for every app that stayed (their machine is the old home);
       the secrets for the old home (`machine:<old id>` `agent_token`, `link_token`, `ssh_host_key`);
    2. re-key the Home boards (11.7): the old home id's personal and household board entries become
       the target's, and the target's become the old home's (a swap);
    3. SSH config, known hosts and the Docker context for the old home (and every other machine) from
       the target's side (`join._create_context` and friends);
    4. render every `home_only` app for this machine, Tailscale Serve for every private port (the
       install `*_serve` fixes and `fix_serve`), start Caddy, Authentik, Vaultwarden, Kopia in order,
       waiting for health;
    5. `daemon-reload`, enable and start ctl and worker; wait for `/health`;
    6. `link.refresh_all` so the stayed apps are reached on the old home; verify (`/health`, sign-in check
       `ctl/lifecycle/signin_check.py`, every route answers, Kopia server answers);
    7. disable this machine's own agent unit (home runs none), delayed so its answer gets out.
  - `abort`: stop whatever `start` started (ctl, worker, core containers), disable the units, reset
    Tailscale Serve, and move the copied `state/` aside to `state.failed-home-<stamp>/` (0700), so a
    later try starts clean. The old home's data is never touched by any of this.
- **Agent endpoints** (`ctl/machines/agent.py`, `agent_client.py`; home-only callers as today):
  `POST /v1/become-home/{prepare,start,abort}` (start takes the JSON body, written 0600, never logged),
  `GET /v1/become-home` (the progress record), and `PUT /v1/home` `{home_tailnet_ip}` for every
  **other** machine: it rewrites `agent.json` and the home key line's `from=` (`install_home_key`).

**The job** (`make_home.run`, on the old home, unit `mu3lab-make-home`; record `state/make-home.json`
with `step`, `detail`, `target`, `error`, `address` (the address people should use after)):

1. Prepare (nothing stopped): agent `prepare` on the target; first `copy_core` while running.
2. Pause: the wake page answers on Caddy's ports with the "moving" message (`ctl/power_wake.py`, a
   message variant); stop the core apps, ctl and worker (`stop_core`), never the apps that stay.
3. Final `copy_state` + `copy_core(final=True)` + `compare_core`; any difference fails.
4. The old home becomes a helper **locally**, without starting yet what would clash: write
   `state.helper/agent.json` (home = target's tailnet IP) and `agent.token`, authorize home's SSH key
   with `from=<target ip>`, write the agent unit (`ctl/install/join.fix_agent_service` logic). Other
   machines: `PUT /v1/home`.
5. Address: `move_address`.
6. Agent `start` on the target; follow `GET /v1/become-home` until done or failed (timeout 30 min).
7. Done: swap `state/` → `state.previous-home/` (0700) and `state.helper/` → `state/`, start the agent,
   stop the wake page, disable ctl and worker here, `tailscale serve reset` here. Alert (on the new home,
   by `become_home`): "Mu3Lab's home is now {target}".

**Rollback** for any failure before step 6 succeeds: agent `abort` on the target, `undo_address`,
other machines `PUT /v1/home` back, remove the helper files and the authorized key line, then
`start_core` here, stop the wake page, start ctl and worker. The record says
"Mu3Lab stayed on {old}: {reason}". A failure after step 6 succeeded is not rolled back: it is reported
with what to do by hand.

**Blockers** (plan): target not `on` or set to Sleeps; target not Always on; versions differ
(`agent_version` vs `join.release()`); any active job; no successful backup of everything in the last
24 hours (offer "Back up now"); not enough free space on the target's Mu3Lab drive for what moves;
the Kopia repository choice is missing; the Tailscale names would clash (a machine already called
`<name>-old`).

**Backups.** The Kopia repository is not part of `core_items` when it sits on a separate drive (it is
large). The dialog asks: copy it to a drive on {target} (drive picker, from the target's agent facts),
or "Start new backups on {target}; the old backups stay on {old}". Copying uses `transfer.copy` in the
first and final copies.

**Dashboard** (`MakeHomeDialog.tsx`, `MakeHomeOverlay.tsx`): as 14.4 without checkboxes. The overlay
follows `GET /api/v1/machines/make-home` while the old home answers, then the wake page's
`/api/v1/power` (the wake page serves the record's step and detail), then waits for the address to answer.

### 14.7 Notes from building Phase 8 (for later phases)

- **Built as 14.6**, in three commits (A1 plan/core copy/address/target side, A2 job/rollback/moving page,
  B dashboard). Nothing has run on real machines yet.
- **Handover agent.** Before the target starts, the old home runs a temporary agent unit
  `mu3lab-agent-handover` with `--state state.helper`, so the new home's `link.refresh_all` can reach it;
  step 7 swaps `state.helper/` in and installs the normal agent unit. `PUT /v1/home` also accepts the
  previous home address (`previous_home_tailnet_ip`), so a failed move can be told back.
- **Other machines must be on**: `request` refuses while any other machine isn't, since an asleep one can't
  be told the new home's address.
- **Rename permission** can't be read from Tailscale: `allow_rename` proves it by renaming the old home to its
  own name, and stores the answer; everything else counts as "cannot" (manual steps, the job polls).
- **Records.** `make-home.json` and `become-home.json` are never copied with the state; the new home starts
  with no move record (the overlay reloads once the wake page was seen and the record is empty).
- **A `start` that times out is not rolled back** (the target may still finish): the record says to open the
  new home's dashboard, or run `./start.sh` on the old one.
- **"Start new backups"** clears the backup pointer on the new home, so Kopia creates its repository as a fresh
  install does; the copied backup-status records still show the old times until the first new backup.
- `state.previous-home/` is on the old home's Old copies card (Phase 9 part A3): `become_home.switch_roles` notes it
  (`registry.note_previous_home`, record `machines` / `previous-home:<old id>`), `moves.previous_home_copy` measures it
  through the machine and the card shows it as `kind: "home"` (empty `app`); Delete posts
  `POST /machines/{id}/previous-home/delete` (job `delete-previous-home`, `moves.delete_previous_home`).
- Not done: the wake page refuses Turn on while a move is paused.

---

## 15. Phase 9: backups, updates and the remaining places

### 15.1 Backups of apps on other machines (`ctl/backup/*`, `platform/backup-client/`)

- **Kopia server on home becomes a repository server for other machines.** Kopia's server mode
  needs TLS. Generate a self-signed certificate at first need (`kopia server start --tls-generate-cert`
  or `openssl`), store it in the kopia-ui project, and record its SHA-256 fingerprint in
  SecretStore `backups` / `server_fingerprint`. The home link exposes the Kopia server port to other
  machines' links (inbound on home, outbound on each machine, alias `kopia` on their backend
  network).
- **One Kopia user per machine:** `kopia server user add mu3lab@<machine id> --user-password <random>`
  (SecretStore `machine:<id>` / `kopia_password`), then `kopia server refresh`.
- **`platform/backup-client`** (new, Kopia image pinned to the same version as kopia-ui) runs on
  each other machine. It is configured by `ctl/backup/backup_service.py` `reconcile` per machine:
  - `kopia repository connect server --url=https://kopia:51515 --server-cert-fingerprint=… --override-username=mu3lab --override-hostname=<machine id>`;
  - the same sources (`/data/<app>` for apps placed there), the same before/after actions,
    pointing at the home control port 7732's `/api/v1/backup-hooks/*` (8.5) through the link
    (outbound alias `mu3lab-hooks`);
  - the same schedule and retention policy.
  - The before-hook's database dumps already work, because they run `docker compose exec` with the
    app's context.
- **Snapshots listing** (`backups.snapshots`, `restore_folder`) reads both `mu3lab@<home>` and
  `mu3lab@<machine>` sources. Snapshot sources are keyed by app, so the same app moved between
  machines keeps one history: use `--override-hostname=mu3lab` for **all** machines (one Kopia
  identity namespace), with users only for authentication. Check that Kopia allows several users to
  write the same `user@host` source. If it doesn't, keep per-machine hostnames and make
  `snapshots(service_id)` merge the sources by app.
- **Wake for backups:** at the schedule time minus 2 minutes, upkeep wakes machines with
  `wake_for_backups` that are asleep, and they sleep again when idle (the backup counts as busy
  while it runs).
- **Restore** onto the app's machine: `restore_folder` with the backup-client on that machine.
  `ctl/lifecycle/restore.py` and `ctl/backup/rebuild.py` get a `machine`.
- **Alert:** `machine:backup-late:<id>` uses the existing lateness check per source, naming the
  machine.
- **Settings → Backups:** a machine label on each app row when there are several machines.
- **`install.sh --restore`** (rebuilding from backups on a new computer) restores the home, and the
  rebuilt home lists the old extra machines as `offline` with their apps "Lost". Each lost app's
  page offers "Restore onto…" (a machine picker) with the existing restore flow.

### 15.2 Updates

- `ctl/self_update.py`: after the home machine updates successfully, queue `update-agent` for every
  machine that is on. Machines that are asleep update when they next wake: upkeep compares versions
  after a wake and queues it before anything else runs there. `update-agent` holds
  `machine:<id>`, calls `agent.update(tag)`, waits for `health()` to show the new version, re-runs
  `link.apply`, then sets `state = on`.
- Until a machine's agent version equals home's, the move, install and update actions for that
  machine are refused with "{Machine} needs updating first", and the machine shows `Updating`.
- App updates on other machines (Phase 3 guard removed): downloads happen on the app's machine
  through contexts, as today. Its backup step uses the machine's backup-client.
- `ctl/updates/releases.py` and Settings → System "Mu3Lab updates" card: list each machine and its
  version ("Power PC — v0.2.0, updates when it next wakes").

### 15.3 Remaining code that touches the home disk for an app

Check each of these against an app placed on another machine. Route its file work through the
file-mover with the app's context, or refuse with a sentence:

| File | Treatment |
| --- | --- |
| `apps/nextcloud/hooks.py` `person_folder`, `ctl/imports/__init__.py` | The import's file reading runs where Nextcloud runs. If the target app (Immich) is on another machine than Nextcloud, refuse: "Move in needs Immich and Nextcloud on the same machine." |
| `ctl/sharing/nextcloud_shares.py` | Uses the Nextcloud API (works through the link). Any direct file access: through the file-mover on Nextcloud's machine. |
| `ctl/drives/storage.py` `nextcloud_volumes` | The shared folders live on Nextcloud's machine (the facts `media` list per machine). |
| `ctl/ai/model_runners.py`, `ctl/ai/voice_settings.py` | Data paths for model files are on the app's machine: use facts or the file-mover. |
| `ctl/rules/first_admin_from_env.py`, `initial_owner_guard.py` | Data checks through the file-mover with context, or via `compose exec`. |
| `ctl/api/routes/vault.py`, `ctl/install/identity.py` | Home-only (Vaultwarden is home-only): add an assert. |
| `ctl/lifecycle/compose_settings.py` | Overrides are part of the mirrored project: no change beyond the sync. |
| `apps/actual-budget/widgets.py` | Check its direct Docker call and pass the context. |
| `ctl/calendars/calendar_tools.py`, `nextcloud_calendar.py`, `ctl/chat/*` direct Docker calls | Pass the app's context. |
| `ctl/status/ports.py` | Ports per machine (Settings → Ports filtered by machine). |

Grep again at the end for `paths.data`, `paths.media`, `docker_cmd`, `actions.compose_` and
`Compose(` and confirm each call site is machine-aware or home-only by design. Add a comment
`# home only:` with the reason where it's home-only.

### 15.4 Removing and forgetting machines

- `remove` (machine on, no apps placed and no old copies, or the admin confirms deleting them):
  1. stop link and relay there;
  2. `agent.remove_key()`;
  3. delete the Docker context, known_hosts and ssh config block;
  4. delete SecretStore `machine:<id>` and the Kopia user;
  5. delete the row.

  The dialog says: "To remove Mu3Lab from the computer itself, run `./uninstall.sh` there."
- `forget` (machine offline): the same without contacting it. Its apps become `Lost`: `app_machines`
  rows stay pointing at a missing machine, and `display = needs_attention` with the reason "Its
  machine was removed. Restore it from a backup onto another machine." The app page gets
  **Restore onto…**.

### 15.5 Tests, commit, live checks

- Tests:
  - Kopia client config rendering;
  - backup wake timing;
  - agent update flow;
  - version-mismatch refusals;
  - remove and forget.
- Commit: "machines: backups, updates and removal for every machine".
- Live checks:
  1. the weekly backup runs on the big machine while it was asleep (it wakes, backs up and sleeps);
  2. restore one app on the big machine from Settings → Backups;
  3. update Mu3Lab: the big machine updates when it wakes.

### 15.6 Notes from building (2026-12-03)

Commits 4146543 (A1 backups), c655366 (A2 updates, remove, forget), 885c031 (A3 remaining places),
60d9aed (A4 owner decisions), 1b0724c (B dashboard).

- **Kopia identity: the fallback, not the shared namespace.** Kopia ties each server user to one
  `user@host` and refuses another user's writes to it (checked with the pinned 0.23.1 image). Each
  machine backs up as `mu3lab@machine-<id>`; `backups.snapshots` lists `--all` and merges hosts by app,
  so an app that moved keeps one history. Restores on any machine use the snapshot's content id.
- **The repository server is not behind the link.** Caddy would present its own certificate (breaking
  the pinned fingerprint) and Kopia can't send the link header. It is a second service of the Kopia
  app (`repository-server`, compose profile `machines`) on home's tailnet address, port 51516, TLS
  with a Python-made self-signed certificate (fingerprint in `backups`/`server_fingerprint`). No
  `kopia` alias. The backup hooks do go through the link: home's control port forwards
  `POST /api/v1/backup-hooks/*`, alias `mu3lab-hooks`; the hook token is shared by all machines.
- Machines without apps are not woken for backups; a source never backed up is not "late".
- A rebuild (`install.sh --restore`) marks old other machines offline, writes `lost_apps` in the
  marker and neither restores nor starts those apps.
- **Versions compare the exact release** (tag, else commit; `versions.home_version()`), the same thing
  join checks; `ctl.__version__` alone would call two commits equal. The agent's `health` reports it.
- `update-agent` is queued by upkeep's look (not by `self_update`): after home updates it restarts,
  and the next look sees the difference. Failures wait an hour; alert `machine:version:<id>`.
- Removal keeps the row (`machines.forgotten_at`, migration 0013) because of the foreign key.
  Owner decisions (2026-12-03): Remove deletes the machine's old copies as its first step;
  Forget sends media libraries on that machine back to home's folder flagged `lost_from`, with
  "Restore from backup" (newest complete media backup made there) or "Start empty"; a lost app can
  also be removed (records dropped, backups kept).
- `# home only:` comments (one per module where the whole module is home-only) instead of asserts,
  which would fail before the state database exists. `state.previous-home/` shows on the Old
  copies card (`kind: "home"`) with its own delete job.
- Not done: media libraries moved to another drive on a remote machine and default media folders
  without a location record are not backed up there; Nextcloud on another machine sees only its
  media, not home's Storage folders; the owner guard copies an app's whole database folder home on
  each check.

---

### 15.7 Notes from the live tests on two machines (2026-12-07 and 12-08)

Every installed app was moved to the second machine and back with `tools/machines_live.py`
(`roundtrip`, `restore`, `backup`, `person`); Jellyfin and the torrent apps then stayed there.
What each needed, all built in:

| App | What went wrong | Treatment |
|---|---|---|
| Any app that builds its sign-in return address from `X-Forwarded-Proto` (HomeBox) | each link hop rewrote it to http; Authentik refused | link Caddy `trusted_proxies` (private, tailnet) |
| Apps whose household accounts are made by a script inside the app (Beaver Habits) | the script ran on home | `Compose.run_script` uses the app's machine |
| Beaver Habits | one address it refuses (a made-up `kid@home.local`) stopped everyone after it | per-person accounts, refused ones named |
| Every app on another machine | backup client on the internal network only: never reached the repository server | client also on `mu3lab_frontend` |
| Every app on another machine | "not installed" (with Install) for up to 5 minutes after a move | the apps a machine job names get quick status checks |
| Audiobookshelf (any app with media libraries) | a library on that machine's main drive was never backed up there | library folders from `libraries.current`; client re-sent |
| Any app, Back up now | a client that didn't know the source yet took Kopia's 404 as a backup | Kopia's answer checked; client refreshed, asked again |
| Any app, Remove | the old copies of libraries stayed on the removed machine | Remove deletes them; Remove/Forget drop their records |
| Ollama (any app on a newer release from its makers) | "no CPU version here; update to the older approved one" | the same release looked up in the target's build |
| LobeChat | its sign-in check failed during a move | LobeChat 2.3 signs in at `/api/auth/sign-in/social`; the launcher used 2.2's path (broken at home too) |
| Any app on another machine | an app's own POST that hit a 5xx got Mu3Lab's asleep page (which refuses POSTs) | the asleep page answers GET/HEAD only |
| Apps whose services share generic Compose names (`app`, `edge`, `api`) | a link alias for a remote app took a local app's name | a name a local app uses is never an alias there |
| Jellyfin, Seerr | their home-network address changes with the machine; the Move dialog showed home's as blank | home's address read live in the layout |
| Jellyfin | a machine with only an Intel video engine converted video on the processor | Quick Sync (`video_device`, `video_engine`), untested on hardware |
| Nextcloud | libraries on another machine showed home's leftover copy | media share (SFTP) per machine, SFTP External storage folders |
| go2rtc, SearXNG, Firecrawl, Ollama, Speaches | no web page of their own | nothing: the live tool checks only addresses apps show |
| (tests) | `test_resource_locks` let the worker's disk clean-up run: it removed unused images on the computer running the suite | that thread is faked |

Machine-wide: a machine's hardware is read again after each start (a graphics driver installed
later shows); every machine's link and backup client follow Mu3Lab's release after an update;
home records its own hardware; a failed machine update says so instead of "try again"; other
machines update from GitHub only, so an unpushed commit on home blocks moves until it is pushed.

## 16. Phase 10: home follows the power

**Decided with the owner on 2026-12-09/10.** This replaces the first draft of this section (Tailscale
Services, automatic hand-over choices); where the old 16.x text and this one disagree, this one wins.

### 16.1 What it gives, in one paragraph

The **usual home** (a setting) serves the dashboard, sign-in, the vault and the front door. Another
machine can be set up to **stand in**: it keeps a copy of that core. When the usual home is off, an
administrator presses a button on the other machine's own page and it **serves the core in the meantime**,
together with the apps that live on it. When the usual home is back, what changed meanwhile is copied
back and the usual home serves again (asked or automatic: a setting). Taking over can also happen by
itself (a setting, 16.15). A planned **Move home** (the merged Phase 8 Make home) moves the core with a short pause and
no loss. Apps never move with the home: an app whose machine is off is Off.

### 16.2 Words

| Word | Meaning |
| --- | --- |
| usual home | `machines.preferred_home`; the machine home goes back to. Set in Settings. |
| home | the machine serving the core now (`machines.role = 'home'`), usual home or not |
| stand-in machine | a machine with `can_stand_in = 1`: it holds the standby copy |
| standby copy | on the stand-in machine, in Move home's places: home's `state/` as `state.incoming/`, the core apps' folders (with database dumps, without live database folders), volumes and projects |
| standing in | the stand-in machine serves because home was silent: an admin pressed the button, or it started by itself (16.15) |
| generation | `home_epoch.generation`, +1 at every move of the home; also `state/home-generation` |

### 16.3 Owner's rules

- **Energy:** nothing wakes a machine to copy; no replication daemon. Copies run only while the
  stand-in machine is awake anyway.
- **Standing in is asked for or automatic** (changed by the owner on 2026-12-17: "I should not have to go
  to some random IP address"). Asked: a button on the stand-in machine's own page, shown only after home has
  been silent for the chosen time (default 30 minutes), behind a passphrase. Automatic: 16.15.
- **Settings for everything** (16.10): how often the copy runs, what happens when the usual home is
  back, the silence time, moving home before a turn-off, the address, wake switches, wake for backups.
- **The address** `https://<name>.<tailnet>.ts.net` follows the home by **swapping Tailscale names**
  (Phase 8 `home_address` "keep"), only when the saved Tailscale key may rename machines (proved on
  the owner's tailnet 2026-12-09). Mu3Lab never asks a person to rename by hand. Without the permission
  the home serves at its **own address** (16.8) and Settings warns and suggests the permission.
- **Kopia stays with its repository drive.** It is not part of the core any more (Make home included).
- **No backup rule** for moving home: the old home keeps its core aside.
- **Turn off** is redesigned (16.11): per machine Keep on / Stop Mu3Lab / Sleep / Shut down, admins
  only; when the home goes off and another machine is on and ready, home moves there first (setting,
  default Always); if that move fails the whole turn-off is cancelled.

### 16.4 Data model (`ctl/store/migrations/0014_home_handover.sql`)

```sql
ALTER TABLE machines ADD COLUMN preferred_home INTEGER NOT NULL DEFAULT 0;  -- one row only
ALTER TABLE machines ADD COLUMN can_stand_in INTEGER NOT NULL DEFAULT 0;
ALTER TABLE machines ADD COLUMN standby_copy_at TEXT;          -- last successful copy into its standby folder
ALTER TABLE machines ADD COLUMN standby_copy_fingerprint TEXT; -- the fingerprint that copy had
ALTER TABLE machines ADD COLUMN standby_copy_generation INTEGER;
CREATE TABLE home_epoch (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    generation INTEGER NOT NULL,
    machine_id TEXT NOT NULL,
    since TEXT NOT NULL,
    reason TEXT NOT NULL          -- 'install' | 'move' | 'stand_in' | 'hand_back'
);
```

The migration marks the current home `preferred_home = 1` and inserts generation 1 for it.
`system_config` key `home_standby` (JSON, `ControlState.home_settings()` / `set_home_settings()`):

| Key | Values | Default |
| --- | --- | --- |
| `copy_every` | `move_only`, `weekly`, `daily`, `6h`, `hourly`, `15m` | `15m` |
| `hand_back` | `ask`, `auto` | `ask` |
| `stand_in_after_minutes` | 5, 15, 30, 60 | 30 |
| `stand_in_start` | `ask`, `auto` | `auto` |
| `move_before_turn_off` | `always`, `ask`, `never` | `always` |
| `hand_back_snoozed_until` | ISO time or absent | |

Standing in by itself is the default, so copies come every 15 minutes unless changed. Settings saved
before `stand_in_start` existed have no value for it: they get `auto`, and, if their copies were less
often than hourly, `15m` copies (`ControlState.home_settings`).

### 16.5 The standby copy (`ctl/machines/standby.py`)

- **Setup** (job `standby-setup`, admin): passphrase (scrypt hash written to the stand-in's
  `state/takeover.hash` through its agent, 0600; the passphrase is saved to the admin's vault as
  "Mu3Lab takeover passphrase"); room check; Phase 8 `become_home prepare` on the stand-in (units
  written but disabled, dashboard built, core images downloaded); **helper kit** on the home (below);
  then the first copy. `can_stand_in = 1`; if no machine is `preferred_home`, the home becomes it.
- **What is copied** (`core_move.core_items` minus Kopia): `state/` (databases through SQLite's backup
  API, `copy_state`), and for Caddy, Authentik and Vaultwarden their data folders with the live
  database folders left out (`database_dumps.kopia_rules`) after a fresh hot dump
  (`database_dumps.write`), their projects and named volumes. Destination: `standby/` on the stand-in,
  through `ctl/drives/transfer.py` (rsync in file-mover; only changes travel).
- **Fingerprint** (`fingerprint(paths) -> str`): sha256 over what matters, never over noise:
  Mu3Lab's tables except volatile ones (status, events, alerts, job history, caches); Vaultwarden
  users' `revision_date` and `security_stamp`; Authentik's users (with password hash and active flag),
  groups, memberships, applications, providers and authenticator devices (one `psql` query in the
  Authentik database container).
- **When** (`due(settings, machine, now)`, pure): the worker checks at the chosen interval and when the
  stand-in machine wakes. A copy runs only when the stand-in is `on`, the fingerprint differs from
  `standby_copy_fingerprint`, and the last copy is older than the interval. `move_only` never copies
  outside Move home and setup. **Refresh now** (admin) copies at once if the machine is on.
- **Helper kit:** the home writes `state/helper-kit/` (an `agent.json` naming the stand-in's tailnet
  address as home, and an agent token) and records the token in its secrets as
  `machine:<home id>` `agent_token`, and authorizes the stand-in's SSH key (Docker only, `from=` the
  stand-in) as Phase 8 `authorize_key` does. The copy carries the secret, so a stand-in can reach the
  usual home's agent once it steps down (16.7).

### 16.6 Move home (merged Make home)

Phase 8's job, renamed in the interface only (`make_home` stays the module): Move home to {machine}.
Changes:

- Kopia is no longer moved (no backup choice); the blocker on a recent backup is removed.
- The blocker "target must be Always on" goes: **the home never sleeps** (`should_sleep` returns
  "it's the home machine now"); the machine's own power habit applies again once it isn't home.
- The address choice comes from the rename permission: names swap when allowed, else the target's
  own address (16.8). No manual rename steps any more.
- A checkbox "Make {target} the usual home" (off by default).
- Generation +1 (`reason = 'move'`) written into the copied state and both machines'
  `state/home-generation`.
- After success the old home's live core becomes its standby copy when it `can_stand_in`.

**Hand back** when the usual home returns while another machine is home: with `hand_back = ask` admins
see "{usual} is back. Move home back to it?" (Move home back / Not now = 24 hours); with `auto` the
worker queues the Move home when the usual home has been on for 5 minutes and no job runs. The banner
appears only after the usual home was away (asleep, off, stopped or stepped down), never right after
a deliberate Move home.

### 16.7 Standing in, and the guard against two homes

- **The page** (`ctl/machines/agent.py`, `GET/POST /stand-in` on the stand-in's tailnet IP, port
  7734; plain HTML, no sign-in because Authentik is down): shown only when the home has not answered
  the agent's own check for `stand_in_after_minutes`. It names what the copy lacks ("Changes after
  {standby_copy_at} aren't in this copy: vault saves, new people, password changes, settings and board
  changes. App data isn't affected."). Passphrase checked against `state/takeover.hash` (scrypt,
  constant-time compare, 5 tries then 15 minutes). If the home still answers on the LAN (ping of its
  `lan_ip` or its link port) the page says "{home} is on but not answering properly. Fix or restart it
  instead." and continues only after a second confirmation.
- **Steps** (`ctl/machines/stand_in.py`, run as unit `mu3lab-stand-in`): generation +1 locally
  (`reason = 'stand_in'`); move `standby/` into the live places (state through `state.incoming`, then
  `database_dumps.prepare` + `load`); address (rename the silent home aside and take the name, or own
  address); Phase 8 `become_home start` with input built from the copy (the old home's row, its
  helper-kit token); mark the old home `offline`; alert admins "{stand-in} is serving Mu3Lab while
  {home} is off."
- **Guard** (`ctl/machines/home_guard.py`), run before `mu3lab-ctl`, `mu3lab-worker` (ExecStartPre),
  in `ctl/power.py` turn on and in `start.sh`: read `state/home-generation`; ask each other machine's
  agent (`/v1/health` now returns `generation` and `is_home`). If one is home with a higher
  generation, this machine **steps down**: `state/` → `state.diverged-<stamp>/`, `state/helper-kit/`
  → a fresh `state/`, stop its core containers and Tailscale Serve, disable ctl and worker, enable the
  agent. The serving home raises "{usual} came back after {stand-in} stood in. Its changes from
  {copy time} to {time} were kept aside, not merged." (Since 16.16 they are combined instead.) Nothing answering: start normally.

### 16.8 The address without rename permission

`home_address.address_mode()` is `swap` when `tailscale_share.can_rename_devices()`, else `own`. In
`own` mode a new home serves at its own name; every app on that machine is rendered again for that
address and its sign-in return address registered again (Phase 8 `target` choice); moving home back
does the same the other way. Settings shows the mode, a **Check rename permission** button (Phase 8
`allow_rename`), and what changes for people in `own` mode: other address, sign in once more there,
Bitwarden and other phone apps keep the main address.

**Offline screen** (`dashboard/src/shell/StatusScreens.tsx`): every load stores the known addresses
(`GET /api/v1/machines/home` → `addresses`, main first) in `localStorage`; **Try again** checks each
(a `no-cors` fetch of `/manifest.webmanifest`, 4 s each) and opens the first that answers. The stand-in's
address sends people back to the main one once home serves again.

### 16.9 Wake switches

- Facts gain `wowlan` (`supported` / `enabled` / `none`, from `iw phy … info` and `iw phy … wowlan show`)
  next to `wol`.
- The installer adds a root helper `/usr/local/libexec/mu3lab-wake` with a sudoers line for the install
  user allowing only `mu3lab-wake lan on|off` and `mu3lab-wake wifi on|off` (persisting through the
  existing `mu3lab-wol@` unit and a matching `mu3lab-wowlan` unit). Older machines get it at their next
  update.
- The same helper's `ssh on` installs OpenSSH on a home that never joined another and so has none. Setting a
  machine up to stand in and Move home run it first (2026-12-16): the other machine reaches Docker here over SSH.
- Machine page: Wake-on-LAN and Wake-on-Wi-Fi switches, greyed with how to enable when the hardware
  can't (BIOS names, "this Wi-Fi card can't wake the computer"), and **Test wake**.
- **Wake for backups** is offered on every machine, the home included.
- A machine that wakes only by Wi-Fi is never shut down by Mu3Lab: it sleeps.

### 16.10 Settings → Machines → Home and standby (admins)

Usual home · Copy to {stand-in} (interval) · When the usual home is back (Ask / Automatic) · Show the
stand-in button after (minutes) · Before turning off the home (Always / Ask / Never move home first) ·
Address (which machine holds the name, swap or own, Check rename permission, what changes) · per
stand-in machine: copy from {time}, "changes waiting for {machine} to wake", Refresh now, Turn off
standing in.

### 16.11 Turn off (`ctl/power.py`, `UserMenu.tsx`)

`POST /api/v1/power/plan {choices: {machine_id: keep|stop|sleep|shutdown}}` returns what will happen
(warnings: nothing left to wake Mu3Lab, no machine ready to stand in, a Wi-Fi-only machine sleeps
instead of shutting down) and `POST /api/v1/power/turn-off` the same body runs it as the existing
`mu3lab-power-off` unit:

1. if the home is not `keep` and `move_before_turn_off` allows and a ready stand-in machine is `keep`:
   Move home there first; a failure cancels everything;
2. other machines: `stop` stops Mu3Lab's containers there (recorded per machine, started again by
   **Start Mu3Lab**), `sleep` as Phase 6, `shutdown` through the agent (`systemctl poweroff`, polkit rule
   from the installer);
3. the (old) home last: `stop` is today's Turn off (wake page), `sleep`/`shutdown` after it.

Quick choices: Only this machine · All machines · Stop Mu3Lab everywhere.

### 16.12 API

| Route | Who | Returns |
| --- | --- | --- |
| `GET /api/v1/machines/home` | member | home, usual home, generation, address mode, addresses, stand-ins with copy times |
| `PUT /api/v1/machines/home-settings` | admin mutation | the settings of 16.4 |
| `POST /api/v1/machines/{id}/stand-in` | admin mutation | `{enabled, passphrase?}` → job |
| `POST /api/v1/machines/{id}/stand-in/refresh` | admin mutation | job |
| `POST /api/v1/machines/{id}/wake-switch` | admin mutation | `{kind: lan|wifi, on}` |
| `POST /api/v1/machines/{id}/mu3lab` | admin mutation | `{running}` start/stop Mu3Lab there |
| `POST /api/v1/power/plan`, `POST /api/v1/power/turn-off` | admin | 16.11 |
| `POST /api/v1/machines/hand-back/snooze` | admin mutation | |

Move home keeps the Phase 8 routes (`/machines/make-home…`).

### 16.13 Build order, tests, live checks

Built inline (owner, 2026-12-09), one commit per part: **A1** data, settings, standby setup and copy;
**A2** Move home changes and hand back; **A3** stand-in page, standing in, guard; **A4** own-address
mode, wake switches, Turn off back end; **B** dashboard and offline screen. Full suite at the end.

Tests: `due()` rules; fingerprint ignores noise and sees vault/sign-in changes; setup and copy order with
fakes; passphrase check and lockout; page refuses while home answers on the LAN; guard steps down on a
higher generation and starts with nothing answering; `should_sleep` false while home; Turn off plan
warnings and the move-first cancel; settings validation.

Live checks (owner, at the end): set up standing in; change a vault item and watch the copy follow;
Move home and back; Stop Mu3Lab on the Ryzen with home moving first; unplug the usual home, stand in
from the page, plug it back and see it step down and home move back; offline screen with both
addresses (own mode); wake switches and Test wake.

### 16.14 Notes from building

- **A1 (2026-12-10).** The standby copy is not a separate `standby/` folder: it lands where Move home's
  first copy does (`core_move.core_items`), so a later Move home sends only the changes. Live database
  folders stay behind (`database_dumps.ignored`); the hot dumps (`database_dumps.write`) travel instead.
  `helper-kit/` and `takeover.hash` are never copied (`core_move.VOLATILE`).
- The look runs on the machine upkeep thread (every 15-60 s, reads settings and machine rows only);
  the fingerprint is computed only when the interval passed or the stand-in woke since the last look.
  Vaultwarden is read in the dump helper container (its files belong to root); Authentik with one
  `psql` query; Mu3Lab's tables with a deny-list of noisy tables, columns and record scopes.
- **Phase 8 bug found and fixed:** `core_items` read foundation apps' volumes from `projects/<app>`,
  which holds only their settings (they run from the checkout's Compose file), so Make home would have
  failed at its first step. `moves.volumes` now reads sign-in, the vault, Kopia and Caddy with
  `docker compose config --no-interpolate` (names need none of their secrets).
- The takeover passphrase is kept encrypted on home (`machines`/`takeover_passphrase`) and saved to
  every administrator's vault by vault sync ("Mu3Lab takeover passphrase"); only its scrypt hash goes
  to the stand-in (`PUT /v1/stand-in`).
- Settings route is `PATCH /api/v1/machines/home-settings` (it also sets the usual home).
- **A2 (2026-12-10). Kopia, refined.** Backups assume Kopia runs on home (its hooks call
  `127.0.0.1:8787`, its sources are home's folders), so rather than rebuild them: a move **for a while**
  (stand-in, or Move home without "Make it the usual home") leaves Kopia stopped with its repository and
  backups wait (`records` `machines/backups-on` names where; Settings says so); a move **for good**
  (the checkbox) offers Phase 8's choice to copy the repository or start new backups. When home comes
  back to Kopia's machine, `become_home` starts Kopia there because its project is there.
- Move home: no "Always on" or recent-backup blockers; the address is `keep` (names swap, the old home
  takes the new home's old name) when Mu3Lab may rename, else `target`; the next generation and
  `usual`/`old_stands_in` travel in `start`'s input. When the target stood in, the old home becomes the
  stand-in: its passphrase hash goes into its new state and `state.previous-home/` becomes
  `state.incoming/`, which is where the next copy lands.
- Hand back (`ctl/machines/hand_back.py`) runs on the machine upkeep thread: the banner when the usual
  home came back *after* the last move (its `state_since` is later than `home_epoch.since`); "auto" asks
  `make_home.request` after five quiet minutes, at most once an hour. `POST /machines/hand-back/snooze`.
- **A3 (2026-12-10). Standing in.** The page is the agent's own (`ctl/machines/stand_in_page.py`), at
  `http://<stand-in's tailnet address>:7731/stand-in`, tailnet addresses only, no token. Silence is
  measured from the last request home's agent client made (home's upkeep asks every 15-60 s), so a
  machine that slept counts only the time it was awake. "Home still on the network" = its link port
  or its LAN SSH port accepts a connection. `ctl/machines/stand_in.py` builds `become_home.start`'s input
  from the copy alone; `become_home` with `stand_in` takes the name (renaming the silent home aside, or
  its own address), loads the dumps after rendering, marks the silent home offline, tolerates it not
  being linkable, keeps its own stand-in mark and raises "{stand-in} is serving Mu3Lab while {home} is off".
- The kit now also records home's SSH host key (`machine:<home>`/`ssh_host_key`), so the stand-in can pin
  it. After any move where the two swap, the new home writes a fresh kit for the stand-in.
- **Guard.** A home answers `GET /api/v1/machines/generation` (no sign-in, through its link control port
  only). `ExecStartPre` of the ctl and worker units runs `home_guard check`: a newer generation on
  another machine launches `mu3lab-step-down` (core stopped, `state/` kept as `state.diverged-<time>`,
  the kit becomes `state/`, the agent unit installed and started) and the unit doesn't start. Any error
  in the guard starts normally. The units change, so the installer has to write them again
  (`./install.sh`). The serving home raises "came back after … stood in" when the agent reports `diverged`.
- `swap_home_machine` no longer sets the new home to Always on: a home never sleeps anyway, and its own
  habit applies again once it isn't home.
- **A4 (2026-12-10). Own address.** Phase 8's `target` choice rendered only the core for the new name.
  `ctl/machines/readdress.py` records the address apps were rendered for (`machines/rendered-address`);
  the machine upkeep queues a `readdress` job when the home serves at another one, which renders every
  installed app on a machine that is on and restarts only those whose files changed. Sign-in follows by
  the dashboard's start-up sync (its blueprints name the address).
- **Turn off** (`ctl/machines/turn_off.py`): `POST /api/v1/power/plan` and `/power/turn-off`
  `{choices, move_home}`. With a move first, the choices go into `records` `power/pending` (copied with
  the state); the new home's upkeep carries out the other machines' choices; any other home drops them
  with the alert "Turn off was cancelled". Without a move, `state/power-choices.json` tells the
  turn-off unit (`ctl.power run-off`) to do the other machines first, then the home: Keep ends there,
  Stop is today's turn-off with the wake page, Sleep and Shut down suspend or power off afterwards
  (the wake page answers again on waking). Stop Mu3Lab on another machine stops its containers through
  its Docker context and records them (`power/stopped:<id>`); `POST /machines/{id}/mu3lab {running}`
  (jobs `stop-mu3lab`, `start-mu3lab`). Shut down asks the agent (`POST /v1/power/off`, polkit
  `power-off`) and records the machine asleep.
- **Wake switches**: `deploy/mu3lab-wake` (root, only `status`, `lan on|off`, `wifi on|off`, allowed by
  `/etc/sudoers.d/mu3lab-wake`, checked with `visudo`) persists through `mu3lab-wol@` and NetworkManager's
  `wake-on-wlan`. The installer step `wake_switch` (home and joins) and the extended polkit rule
  (`suspend_permission`, now also on home) need `./install.sh` on each machine. Facts gain `wowlan` and
  `wake_switch`; `POST /machines/{id}/wake-switch {kind, on}` (home runs the helper itself).
- Not built: core images downloaded on the stand-in at every update (the stand-in pulls what it lacks
  when it starts the core); reading "a home still on the network" by ping (a TCP connect is used).
- **B (2026-12-10). Dashboard.** New files `features/machines/HomeStandby.tsx` (Home and standby panel on
  Settings › Machines, the "{usual home} is back" banner inside `MachineBanner` and on the Machines page,
  the stand-in card with its passphrase dialog, the wake switches card, the "Mu3Lab is stopped here"
  callout) and `TurnOffDialog.tsx` (one choice per machine that is on, quick choices, the plan and its
  warnings from `/power/plan`; one machine keeps the plain confirm). Make home became **Move home** on
  any machine that isn't home, with "Make {machine} the usual home" (backups offered only then) and no
  address step. The switcher marks the home with a house. The offline screen remembers the addresses
  from `GET /machines/home` (`localStorage` `mu3lab.addresses`) and Try again opens the first that
  answers.

### 16.15 Standing in by itself (2026-12-17)

`stand_in_start = auto` (Settings › Machines › Home and standby, "If the home goes off without warning").
People keep their one address: it opens from the stand-in some minutes after the home went off.

- **Who decides.** The stand-in's agent (`Agent.consider_standing_in`), on its existing 10-second sampling
  thread. While home is heard from it compares two clocks and nothing else; after five silent minutes it looks
  once a minute. It reads the settings from its copy, so changing them queues a copy at once.
- **When.** Home silent for `stand_in_after_minutes`, this machine online in Tailscale with its API reachable,
  a key that may rename machines, no other machine serving already, and one of:
  - **the home says so itself**: its wake page answers `off` with `replaceable`, which `./stop.sh` sets. Turning
    off from the dashboard doesn't: there the person chose for each machine, and home moved first or was meant
    to stay off;
  - **its computer is off**: no answer on its link port or its LAN SSH port, and Tailscale's own service says it
    is offline (`tailnet_online`). Tailscale is the third party that sees both machines from outside, so it is
    the tie-breaker and no extra device is needed.

  A home whose computer is on but whose Mu3Lab is broken is never replaced by itself: that stays the button.
- **The address or nothing.** If the names can't be swapped, an automatic takeover is undone (nobody would
  find it elsewhere).
- **Trying again.** A takeover that is undone gives the copy back (`standing-in.copy` keeps its database as it
  came, made before the folders change places) and the names (`standing-in.names.json`, written before the first
  rename and kept until they are really back; the agent retries once a minute). It is tried again after 15
  minutes, at most 3 times until home speaks. One cut off by a power cut is undone when the agent starts
  (`become_home.interrupted`, `mend_folders`), and the dashboard doesn't start as home meanwhile.
- **While it runs** the agent says `taking_over`. A home that comes back in the middle waits, keeps its jobs and
  files away from that machine, and steps down only once the takeover is certain.
- **Found on the real machines (2026-12-17).** The copied database held the old home's running copy job, which the
  new home then ran onto itself: jobs that come with the copy are cancelled. A second takeover on the same
  machine was refused because of its own settings kept from the first (`state.joined-previous`): they are
  cleared. An ordinary machine can have an empty `mu3lab.db`, so a home's state is known by the home it names.
  A machine that hands home over is due a fresh copy at once, because standing in starts from dumps.
- **Copies.** Switching it on makes the copy run every 15 minutes when it ran less than hourly; still only
  when something changed. What changed after the last copy is combined later (16.16).
- **The home that comes back.** Its start-up guard now waits up to a minute for the network when it has a
  stand-in. A home that was only cut off, and so never restarted, asks its stand-in's generation whenever
  the stand-in's agent stops answering (`home_guard.give_way`). A computer that starts with Mu3Lab turned off
  asks once, from the wake page (`home_guard.rejoin`). Each of them steps down, and then starts again its own
  apps that were running when Mu3Lab was turned off (never the core).
- **Not covered.** Backups wait while a stand-in serves, as before (Kopia stays with its repository), so the vault
  and sign-in it serves aren't backed up meanwhile. Nothing warns when copies have been failing for long.

### 16.16 Separate versions, combined when the machines meet (2026-12-22)

The owner's two computers are rarely on together. Found on them: after the small computer stood in, the usual
home never took over again. Standing in worked one way only (`old_stands_in` was false), so the old home got no
copy, no passphrase hash and no kit, and its agent said nothing. Rather than need a recent copy, each machine now
keeps its own version of the core, whichever is on serves from what it has, and both are combined when they meet.

- **Stepping down** (`home_guard.step_down`, `ctl/machines/own_version.py`). The databases are dumped, and the
  whole state becomes `state.incoming/` with the newer home as its home: exactly what standing in starts from.
  `own-version/` in it holds what the other machine reads: `mu3lab.db`, `vault.sqlite3`, `people.json` and
  `about.json`. The names in Tailscale are read then, because they changed hands. If any of it fails, the state is
  kept aside as `state.diverged-<time>`, as before.
- **Both ways.** Standing in marks the old home as able to stand in (`old_stands_in`). A home that took over
  before this is mended once by `upkeep._stand_in_too`. A machine keeps its agent token for good.
- **The start both had.** A machine that takes over from a copy keeps it as `state/split-base/` with the two
  machines it is about (`pair.json`). It is what tells a deletion from an addition. A new copy, or a sync, ends it.
  Without it nothing counts as deleted.
- **Combining** (`ctl/machines/sync.py`), before a standby copy and before Move home, since both replace what the
  machine holds. The agent's health says `own_version`. Both versions are saved first in
  `state.before-sync-<time>/{ours,theirs}` (the last two are kept). There is no undo button.
  - **Vault** (`vault_merge.py`, run in the helper container while Vaultwarden is stopped): item by item, the newer
    wins, a change beats a deletion. Attachments and Send files are added.
  - **People** (`people_merge.py`, one Postgres transaction): field by field; the newer password; someone switched off
    or removed on either side stays off; second factors and recovery codes travel along. Service accounts don't.
  - **Settings and apps** (`settings_merge.py`): boards, look, settings and connections row by row. An app comes whole,
    with its secrets, and stays on the machine it runs on. One set up on both keeps home's; the other's data stays
    where it is. What a machine saw or did (status, history, jobs) is never combined.
- **What is asked.** A vault password changed on both, or one person with an account on each: only a person can say
  which one they know. Nothing is changed and nothing is copied until an administrator chooses under Home and
  standby (`POST /machines/{id}/sync-answers`). Meanwhile each machine can still take over from its own version.
- **Not combined.** An app's own data: it lives on one machine. Changes made to one item on both sides: the older
  edit is only in the saved version.

### 16.17 Starting alone after a switch (2026-12-24)

Two cases 16.16 left open, both when the computers never met after home changed hands.

- **The replaced home starts alone.** It serves from what it has, but its name in Tailscale is still with the
  machine that stood in. `address_back.take_back` swaps the names again and sets this home's generation two higher
  (the other's is one higher than what this one had), so the other steps down when they meet. It runs in the guard
  before the dashboard starts, from the wake page (without the new generation: that serves nothing), and in the
  worker for when Tailscale couldn't be reached at the start; until then the apps aren't set up for the other
  address. The name is taken only from one of Mu3Lab's machines, and only when that one is off by Tailscale's word
  and silent on the home network, says it is an ordinary machine, or shows its wake page. A name an administrator
  chose by hand stays. Without a key that may rename, 16.8 applies as before.
- **Home moved, and the old home was turned off before the new one sent it a copy** (Turn off from the dashboard).
  The old home now makes its own core that copy as Move home's last step (`make_home._dump`, `_keep_copy`), so it
  can stand in at once. If its databases can't be saved, the move still finishes and it waits for a copy as before.
  Its agent says `handing_over` until the step is done: the new home turns it off, and copies to it, only then
  (after 30 minutes regardless).

**Found on the real machines (2026-12-24).** The takeover's last check asked once whether Authentik guards Kopia's
page, a minute after Authentik had started; it takes minutes, so the machine with Kopia undid every takeover. That
check now only says so. While it was being undone, the worker took the address back again: `take_back` now leaves
the names alone until a takeover is certain. A core app's chat connectors stop and start with it.

Also found then: opening the private addresses asked Docker about every app on the silent machine (6 minutes with
28 apps); commands for a machine known to be off fail at once now. Turn off from the dashboard moved home but turned
nothing off: the old home's worker dropped the waiting choices while the move was still copying. Every copy carried
6 GB of Kopia's cache and logs, checked byte by byte while Mu3Lab was paused; those stay where they are.

A computer turned off from the dashboard with no other one on still starts with the wake page: someone presses
Turn on.

---

## 17. Later (not in this plan)

- **Moving a media library to another machine** in one step, from Settings → Storage. Today a library moves to
  another machine only with its apps (section 10); on its own it moves between the drives of one machine.
- **Immich machine learning on the big machine, with local fallback** (Immich tries ML URLs in
  order). It would be an "app part" placed separately from its app, so it needs `placement` per
  Compose service. Worth it once the basics are proven.
- **Wake on request** as a per-machine option, if the owner changes their mind. The asleep page
  already has the right shape; a "wake automatically" setting would make the dashboard redirect
  wake without asking.
- **Machines on another network** (a friend's house, a VPS): they can't wake, and their traffic
  takes the internet path. They would be Always on only.
- **Arm machines** (Raspberry Pi as the home machine): the platform decision says x86-64 only for
  v1.

---

## 18. Architecture model (`docs/architecture/workspace.dsl`)

Add to the model in the phase where each piece lands:

- Component `machines` "Machines": "Other computers: joining, where each app runs, moving apps,
  sleep and wake, the machine link." Code `ctl/machines/*,ctl/drives/transfer.py`.
- Containers:
  - `link` "Machine link" (Caddy, "Infrastructure"): "Makes an app on another machine answer on
    this machine's loopback and Docker networks, and accepts only the other machines' token."
    Code `platform/machine-link/*`.
  - `agent` "Machine agent" (Python, "Infrastructure"): "On each other machine: facts, project
    files, idleness, suspend, updates." Code `ctl/machines/agent.py`.
  - `backupclient` "Backup client" (Kopia, "Optional"). Code `platform/backup-client/*`.
- Person-facing system: describe Mu3Lab as "on one or more computers in the home".
- Relationships:
  - api → machines ("Manages machines, moves and power through")
  - jobs → machines ("Runs joins, moves, wake and sleep in")
  - machines → engine ("Renders and starts apps for a machine through")
  - machines → backups ("Copies data with")
  - machines → alerts ("Tells administrators about machines through")
  - machines → agent ("Asks facts, idleness and sleep of", "HTTP over Tailscale")
  - machines → docker ("Runs Compose on other machines through", "Docker over SSH")
  - machines → link ("Configures")
  - ingress → link ("Reaches apps on other machines through")
  - link → apps ("Forwards to")
  - backupclient → kopia ("Backs up other machines to")
  - status → machines ("Reads machine states from")
  - installer → machines ("Joins a computer to a home with")
  - Phase 10: machines → tailscale ("Moves the home address with", "Tailscale Services"); agent
    ("Shows the takeover page when the home machine is gone"). Update the `ingress` container
    description to "on the home machine of the moment".
- Keep `actions.context_resolver` as a hook so `host` doesn't reach up to `machines`.
- `make architecture-check` must pass at each commit.

---

## 19. Documentation

- `docs/user-guide.md`: a new chapter "Several machines" covering:
  - when to add one;
  - adding one (the command);
  - Always on vs Sleeps when idle;
  - the switcher;
  - waking and asking to wake;
  - moving an app (what moves with it, old copies);
  - what phone and TV apps see while a machine sleeps;
  - making another machine the home;
  - removing one;
  - Phase 10: letting another machine take over as home, moving home before turning a machine off,
    taking over after an outage (the passphrase, what can be lost) and moving home back.
- `docs/architecture.md`: section 1 topology gets the home/other-machine picture (4.1). Sections 4,
  5, 8 and 10 each get a paragraph on machines.
- `README.md`: one line in features.
- `install.sh --help`: `--join`.

---

## 20. Risks and how the plan handles them

| Risk | Handling |
| --- | --- |
| A move half-done leaves an app nowhere | The app keeps running on the source until the final copy matches. Rollback starts it on the source. The old copy is kept until deleted. |
| The home machine fails | It's the single brain by design (no quorum games). Recovery is `install.sh --restore` onto another computer from backups; the other machines then show Offline until the rebuilt home reconnects them. Make "Rejoin" an action on an offline machine after a restore: it re-runs join with a fresh code. |
| Version skew between machines | Joining and every action check versions. Agents update on wake before anything else runs. |
| Docker over SSH quirks (the CLI may probe more than `dial-stdio`) | Verify in Phase 2 with the forced command. If the CLI needs more, authorize a tiny wrapper script that only allows `docker system dial-stdio` and `docker version --format …`, and log anything else it refuses. |
| Something on the tailnet reaches a link or agent port | Token plus address checks on every listener; rotate on remove. |
| Wake-on-LAN unreliable | Test sleep and wake at join and on demand, wake timeout and alert, BIOS help. Wi-Fi machines are always on. |
| A background call keeps a machine awake forever | Mu3Lab's own calls are marked and ignored. The idle report lists the busy reasons, shown on the machine page ("Awake because: people connected to Jellyfin"). |
| Make-home goes wrong | Old home untouched until success; full rollback; a fresh backup is required first. |
| Too much work for one go | Ten phases, each committed and usable on its own. The owner can stop after Phase 4 (two Always-on machines, apps placed and moved) and still have value. Phase 10 waits for the owner's tests of 1–9. |
| Two machines both act as home (Phase 10) | Generation number on every machine; a machine that finds a higher generation, or the service advertised elsewhere, steps down and keeps its changes aside. Takeover is manual and refused while the other machine still answers on the home network. |
| A takeover loses recent changes (Phase 10) | The takeover page says exactly what is lost, from the copy's time, and offers a newer Kopia backup when there is one. App data isn't part of the core copy, so it isn't affected. |
| Tailscale Services changes, or tagging breaks outside sharing | Checked before Phase 10 starts (16.3). The device-name address of Phases 1–9 keeps working without Services. |

---

## 21. Summary of files

**New**

- `ctl/machines/__init__.py`, `registry.py`, `placement.py`, `join.py`, `agent.py`,
  `agent_client.py`, `link.py`, `power.py`, `moves.py`, `make_home.py`, `jobs.py`, `upkeep.py`
- `ctl/drives/transfer.py`
- Phase 10:
  - `ctl/machines/handover.py`, `core_move.py`, `home_address.py`, `home_guard.py`
  - `ctl/store/migrations/0014_home_handover.sql`
  - `dashboard/src/features/machines/HomeStandbyDialog.tsx`, `HandoverDialog.tsx`
  - tests `tests/test_home_handover.py`, `test_home_guard.py`
- `ctl/install/join.py`
- `ctl/store/migrations/0011_machines.sql`
- `ctl/api/routes/machines.py`
- `deploy/mu3lab-agent.service`
- `platform/machine-link/docker-compose.yml` (+ rendered Caddyfile per machine)
- `platform/backup-client/docker-compose.yml`
- `dashboard/src/features/machines/`: `MachineSwitcher.tsx`, `MachinesSettings.tsx`,
  `MachineDetail.tsx`, `AddMachineDialog.tsx`, `MoveAppDialog.tsx`, `AsleepPage.tsx`,
  `MakeHomeDialog.tsx`, `machines.css`, and tests
- `dashboard/src/features/home/board/MachineWidget.tsx`
- Tests:
  - `tests/test_machine_context.py`, `test_machines_registry.py`, `test_machine_placement.py`
  - `test_machine_join.py`, `test_machine_agent.py`, `test_machine_link.py`
  - `test_machine_moves.py`, `test_machine_power.py`, `test_make_home.py`
  - `test_machine_backups.py`

**Changed**

- `ctl/host/actions.py`
- `ctl/engine/`: `project.py`, `service_state.py`, `install.py`, `routes.py`, `image_*`,
  `download_manager.py`, `update_downloads.py`, `rewire.py`
- `ctl/status/`: `display.py`, `reconciler.py`, `host.py`, `resource_usage.py`, `ports.py`
- `ctl/drives/`: `libraries.py`, `storage.py`, `disk_cleanup.py`
- `ctl/lifecycle/`: `uninstall.py`, `update.py`, `restore.py`, `compute_switch.py`
- `ctl/backup/*`
- `ctl/sharing/tailnet_relay.py`
- `ctl/power.py`
- `ctl/self_update.py`
- `ctl/worker.py`
- `ctl/store/control_state.py`
- `ctl/manifest/models.py`, `ctl/manifest/catalog.py`
- `ctl/api/`: `models.py`, `service_view.py`, `routes/snapshot.py`, `__init__.py`
- `ctl/home/home_board.py`, `home_widgets.py`
- `ctl/integrations/`: `litellm.py`, `openwebui.py`, `lobehub.py`, `librechat.py`
- `ctl/rules/provider_routing.py`
- `ctl/ai/local_models.py`, `model_fit.py`
- `ctl/install/steps.py`, `ctl/bootstrap/terminal.py`
- `install.sh`
- the app manifests listed in 5.3
- dashboard:
  - `Sidebar.tsx`, `CommandPalette.tsx`, `UserMenu.tsx`
  - `state/dashboard.tsx`, `App.tsx`
  - `SettingsPage.tsx`, `sections.ts`
  - `AppsPage.tsx`, `AppDetailPage.tsx`, `AppDetailsCard.tsx`, `InstallPlanDialog.tsx`, `steps.ts`
  - `HomePage.tsx`, `useBoard.ts`, `AppsWidget.tsx`, `AppWidget.tsx`, `ResourcesWidget.tsx`,
    `widgets.tsx`, `cards.ts`
  - `SystemSettings.tsx`, `StorageSettings.tsx`, `PortsSettings.tsx`, `BackupsSettings.tsx`
  - `components/Status.tsx`
- Phase 10: `ctl/host/actions.py` (service serve), `ctl/install/tailscale.py`, `ctl/engine/service_state.py`,
  `ctl/engine/update_downloads.py`, `ctl/power.py`, `ctl/machines/agent.py` (takeover page, generation),
  `ctl/machines/power.py` (no sleep while home), the Kopia manifest (`follows_repository`), `UserMenu.tsx`,
  `MachinesSettings.tsx`, `MachineDetail.tsx`, `MachineSwitcher.tsx`
- docs: `docs/architecture/workspace.dsl`, `docs/user-guide.md`, `docs/architecture.md`,
  `README.md`

---

## Sources

- Tailscale Services: <https://tailscale.com/kb/1552/tailscale-services>, <https://tailscale.com/docs/features/tailscale-services>, `tailscale serve` CLI <https://tailscale.com/docs/reference/tailscale-cli/serve>
- Komodo: <https://komo.do/docs/connect-servers>, <https://komo.do/docs/deploy/compose>, <https://komo.do/docs/intro>
- Portainer agents and environments: <https://docs.portainer.io/faqs/troubleshooting/agents-and-environment-management>, <https://virtualizationhowto.com/2022/12/portainer-agent-manage-remote-docker-environment>
- Coolify multi-server: <https://coolify.io/docs/knowledge-base/server/multiple-servers>; Dokploy remote servers: <https://docs.dokploy.com/docs/core/remote-servers>, <https://docs.dokploy.com/docs/core/multi-server>
- Proxmox two-node quorum: <https://forum.proxmox.com/threads/how-to-shutdown-unused-node-without-quorum-problems.117788/>, <https://dev.to/futhgar/proxmox-cluster-quorum-how-many-nodes-do-you-actually-need-3jpc>
- Proxmox Datacenter Manager 1.0: <https://proxmox.com/en/about/company-details/press-releases/proxmox-datacenter-manager-1-0>, <https://www.virtualizationhowto.com/2025/12/proxmox-datacenter-manager-just-went-ga-and-it-changes-everything/>
- Unraid Connect: <https://docs.unraid.net/unraid-connect/overview-and-setup>, <https://forums.unraid.net/topic/151891-unraid-connect-missing-servers/>
- ZimaOS multiple devices: <https://shop.zimaspace.com/pages/zimaclient-multiple-zimaos-devices-switching>
- Olares worker nodes: <https://docs.olares.com/manual/best-practices/install-olares-multi-node.html>
- Plex server switching complaints: <https://forums.plex.tv/t/cant-switch-servers/456729>, <https://forums.plex.tv/t/bug-cant-get-rid-of-offline-servers-in-ios-app/857730>
- Sablier: <https://github.com/sablierapp/sablier>, <https://hub.docker.com/r/sablierapp/sablier>
- Wake-on-LAN proxies: <https://github.com/dulli/caddy-wol>, <https://plugins.traefik.io/plugins/642498d26d4f66a5a8a59d25/wake-on-lan>, <https://github.com/hvs-consulting/wol-proxy>, <https://tvup.github.io/idle-less>
- Tailscale and Wake-on-LAN: <https://tailscale.com/blog/wake-on-lan-tailscale-upsnap>, <https://hub.docker.com/r/andygrundman/tailscale-wakeonlan>
- Linux Wake-on-LAN persistence: <https://wiki.archlinux.org/title/Wake-on-LAN>, <https://wiki.debian.org/WakeOnLan>
- Immich remote machine learning: <https://docs.immich.app/guides/remote-machine-learning>
- LiteLLM reliability and fallbacks: <https://docs.litellm.ai/docs/proxy/reliability>, <https://docs.litellm.ai/docs/router/learn/reliability>
- Kopia repository server: <https://kopia.io/docs/repository-server/>
- Dockge agents: <https://github.com/louislam/dockge>
- Phase 10 research (2026-12-02):
  - Tailscale pricing (Services not listed; Personal plan, 50 tagged resources): <https://tailscale.com/pricing>
  - Authentik is PostgreSQL-only since 2025.10: <https://goauthentik.io/blog/2025-11-13-we-removed-redis/>
  - Litestream v0.5 (rejected: checks every second by default): <https://fly.io/blog/litestream-v050-is-here/>, <https://litestream.io/docs/migration/>
  - pg_auto_failover (rejected: needs a monitor node; upstream quiet): <https://github.com/citusdata/pg_auto_failover/blob/master/CHANGELOG.md>
  - Keepalived (rejected: Tailscale Services covers the address): <https://www.redhat.com/sysadmin/keepalived-basics>
