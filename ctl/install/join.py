"""The install steps only a computer joining an existing Mu3Lab runs (docs/multi-machine-plan.md, 8.3).

``./install.sh --join HOME/CODE`` reuses the ordinary steps for Tailscale, Docker and the folders,
then runs these: secure remote access, Wake-on-LAN, permission to sleep, the program home talks to,
and finally asking home to let this computer in. Every step can be run again after any failure and
repairs what it finds, never duplicating anything: the SSH key line, the token, the unit and the
settings file are each replaced, not added to. Joining only connects the computer; nothing is moved
or installed on it here.
"""

from __future__ import annotations

import contextlib
import glob
import ipaddress
import json
import os
import re
import secrets
import shutil
import subprocess
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ctl.engine import service_state
from ctl.host import actions, privilege, process
from ctl.host.runtime import RuntimePaths
from ctl.install import common, services
from ctl.machines import KEY_MARKER, LINK_CONTROL_PORT, PROTOCOL
from ctl.machines import join as home_join

AGENT_UNIT = "mu3lab-agent.service"
SSHD_CONFIG = Path("/etc/ssh/sshd_config")
WOL_UNIT = Path("/etc/systemd/system/mu3lab-wol@.service")
POLKIT_RULE = Path("/etc/polkit-1/rules.d/50-mu3lab-suspend.rules")
# The key line's restriction (plan 4.2): only home's tailnet address, and only Docker's own stdio bridge.
KEY_OPTIONS = 'restrict,from="{home_ip}",command="docker system dial-stdio"'
NO_WAKE = "This computer can't be woken over the network, so it can only be Always on."
JOINED = "Joined. Finish in the dashboard: Settings → Machines."
# MU3LAB_JOIN when plain ./install.sh runs on a computer that joined earlier: the same steps, no new code.
AGAIN = "again"
SET_UP_AGAIN = "This computer is set up again. It still belongs to the Mu3Lab on your other computer."
JOIN_TIMEOUT = 60

Log = Callable[[str], None]


def _row(name: str, ready: bool, detail: str, state_when_missing: str = "missing") -> dict:
    return common._row(name, "ok" if ready else "missing", detail, "ready" if ready else state_when_missing)


def _paths() -> RuntimePaths:
    return RuntimePaths()


def target() -> str:
    """The ``HOME/CODE`` the person typed, from ``MU3LAB_JOIN``."""
    return os.environ.get("MU3LAB_JOIN", "")


def result() -> str:
    """What the finished run says: joined now, or set up again."""
    return SET_UP_AGAIN if target() == AGAIN else JOINED


def split_target(value: str) -> tuple[str, str]:
    """``("home-name", "CODE")`` from ``home-name/CODE``, or ``("", "")`` when it isn't of that form."""
    name, _, code = value.strip().rpartition("/")
    name = name.removeprefix("https://").removeprefix("http://").strip("/ ").rstrip(".")
    if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", name) or not re.fullmatch(r"[A-Za-z0-9-]{8,40}", code.strip()):
        return "", ""
    return name, code.strip()


# ---------------------------------------------------------------- OpenSSH


def _sshd_values(config: Path, keyword: str, seen: set[Path] | None = None) -> list[str]:
    """Values of ``keyword`` in the sshd settings that apply to everyone, in the order sshd reads them.

    ``Include`` lines are followed where they stand, and a ``Match`` block ends the part that
    applies to everyone. sshd uses the first value it meets.
    """
    seen = seen if seen is not None else set()
    if config in seen:
        return []
    seen.add(config)
    try:
        lines = config.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found: list[str] = []
    for raw in lines:
        parts = raw.split("#", 1)[0].split(None, 1)
        if len(parts) != 2:
            continue
        word, value = parts[0].lower(), parts[1].strip()
        if word == "match":
            break
        if word == "include":
            for pattern in value.split():
                base = pattern if pattern.startswith("/") else str(config.parent / pattern)
                for path in sorted(glob.glob(base)):
                    found += _sshd_values(Path(path), keyword, seen)
        elif word == keyword.lower():
            found.append(value.lower())
    return found


def _sshd_effective(keyword: str) -> str | None:
    """The value sshd itself would use (``sshd -T``), or None when it can't be asked.

    ``sshd -T`` is how sshd reports its own settings after every include and default. It usually
    needs root to read the host keys, so as a normal user it often can't answer; then the files
    are read instead (``_sshd_values``).
    """
    binary = shutil.which("sshd") or ("/usr/sbin/sshd" if Path("/usr/sbin/sshd").exists() else None)
    if not binary:
        return None
    try:
        result = subprocess.run([binary, "-T"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        word, _, value = line.strip().partition(" ")
        if word.lower() == keyword.lower():
            return value.strip().lower()
    return None


def pubkey_login_disabled(config: Path = SSHD_CONFIG, *, ask_sshd: bool = True) -> bool:
    """Whether sshd has key sign-in turned off: sshd's own answer when it gives one, else the files."""
    if ask_sshd and config == SSHD_CONFIG:
        effective = _sshd_effective("PubkeyAuthentication")
        if effective is not None:
            return effective == "no"
    values = _sshd_values(config, "PubkeyAuthentication")
    return bool(values) and values[0] == "no"


PUBKEY_OFF = (
    "SSH on this computer has key sign-in turned off. In /etc/ssh/sshd_config (or the file in /etc/ssh/sshd_config.d/ "
    'that holds it), change the line "PubkeyAuthentication no" to "PubkeyAuthentication yes", run '
    "sudo systemctl restart ssh, then run the command again."
)


SSH_MISSING = (
    "The other machine needs a secure connection (OpenSSH) to this computer, and Mu3Lab couldn't install it. "
    "On this computer, run: sudo apt install openssh-server. Then try again."
)


def check_ssh_server(ctx: dict) -> dict:
    if not common._dpkg_present("openssh-server"):
        return _row("ssh_server", False, "OpenSSH isn't installed yet.")
    if pubkey_login_disabled():
        return common._row("ssh_server", "missing", PUBKEY_OFF, "disabled")
    return _row("ssh_server", True, "OpenSSH is installed.")


def fix_ssh_server(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("ssh_server")
    if check.get("state") == "disabled":
        return {"ok": False, "error": PUBKEY_OFF}
    updated = actions.apt_update(log)
    if not updated["ok"]:
        return common._propagate(updated)
    installed = actions.apt_install(["openssh-server"], log)
    if not installed["ok"]:
        return common._propagate(installed)
    # Ubuntu and Debian both name the service "ssh"; enabling it again changes nothing.
    return common._propagate(actions.systemctl_enable_now("ssh.service", log))


def ready_ssh_server(log: Callable[[str], None]) -> str:
    """Install the SSH server on this home if it has none, without a password; returns why not ("" when ready).

    Joining installs it on every other machine, but a home only needs it once it swaps roles with one:
    the new home reaches Docker here over SSH. The root helper does it (``WAKE_HELPER``).
    """
    check = check_ssh_server({})
    if check.get("state") == "disabled":
        return PUBKEY_OFF
    if check["status"] == "ok":
        return ""
    log("Installing the secure connection (OpenSSH) on this computer.")
    try:
        result = subprocess.run(
            ["sudo", "-n", str(WAKE_HELPER), "ssh", "on"], capture_output=True, text=True, timeout=600, check=False
        )
        output, failed = (result.stdout + result.stderr).strip(), result.returncode != 0
    except (OSError, subprocess.TimeoutExpired) as exc:
        output, failed = str(exc), True
    log(output[-2000:])
    return SSH_MISSING if failed else ""


# ---------------------------------------------------------------- Wake-on-LAN


def _is_wireless(iface: str) -> bool:
    return (Path("/sys/class/net") / iface / "wireless").is_dir()


def _wake_interface() -> str:
    """The default route's interface, or "" when there is none."""
    address = service_state.home_address()
    return address.device if address else ""


def supports_magic_packet(ethtool_output: str) -> bool:
    """Whether ``ethtool``'s "Supports Wake-on:" letters include ``g`` (magic packet)."""
    for line in ethtool_output.splitlines():
        label, _, letters = line.strip().partition(":")
        if label.strip() == "Supports Wake-on":
            return "g" in letters.strip()
    return False


def wol_unit_text() -> str:
    return (
        "# Written by Mu3Lab (ctl/install/join.py): lets this computer be woken over the network.\n"
        "[Unit]\n"
        "Description=Mu3Lab: turn on Wake-on-LAN for %i\n"
        "After=network.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        "RemainAfterExit=yes\n"
        "ExecStart=/usr/sbin/ethtool -s %i wol g\n\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )


def _settings(paths: RuntimePaths) -> dict[str, Any]:
    try:
        value = json.loads((paths.state / "agent.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def write_settings(paths: RuntimePaths, **values: Any) -> None:
    """Add to ``state/agent.json``, keeping what it holds, and swap the file in whole (never half-written)."""
    merged = _settings(paths) | values
    paths.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = paths.state / "agent.json.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(merged, handle, indent=2, sort_keys=True)
    os.replace(temporary, paths.state / "agent.json")


def check_wake_on_lan(ctx: dict) -> dict:
    ready = _settings(_paths()).get("wol") in {"enabled", "none"}
    return _row("wake_on_lan", ready, "Wake-on-LAN has been looked at." if ready else "Not checked yet.")


def fix_wake_on_lan(check: dict, ctx: dict) -> dict:
    """Make Wake-on-LAN last across reboots when the network card can do it; record ``wol`` either way.

    Wi-Fi, no wired card or a card without magic-packet support records ``wol=none`` with a warning,
    which is not a failure: the computer can still join, it just can only be Always on.
    """
    log = ctx["log_fn"]("wake_on_lan")
    iface = _wake_interface()
    if not iface or _is_wireless(iface):
        log(NO_WAKE)
        write_settings(_paths(), wol="none")
        return {"ok": True}
    if not shutil.which("ethtool"):
        installed = actions.apt_install(["ethtool"], log)
        if not installed["ok"]:
            return common._propagate(installed)
    code, output = privilege._exec(["ethtool", iface])
    if code != 0 or not supports_magic_packet(output):
        # Reading the card's wake setting can need root.
        asked = privilege.run_privileged(["ethtool", iface], log)
        output = str(asked.get("output", ""))
    if not supports_magic_packet(output):
        log(NO_WAKE)
        write_settings(_paths(), wol="none")
        return {"ok": True}
    wrote = actions.write_root_file(str(WOL_UNIT), wol_unit_text(), log)
    if not wrote["ok"]:
        return common._propagate(wrote)
    reloaded = privilege.run_privileged(["systemctl", "daemon-reload"], log)
    if not reloaded["ok"]:
        return common._propagate(reloaded)
    started = actions.systemctl_enable_now(f"mu3lab-wol@{iface}.service", log)
    if not started["ok"]:
        return common._propagate(started)
    write_settings(_paths(), wol="enabled")
    return {"ok": True}


# ---------------------------------------------------------------- permission to suspend


def polkit_rule(user: str) -> str:
    return (
        "// Written by Mu3Lab (ctl/install/join.py): lets Mu3Lab's program on this computer put it to sleep or shut it down.\n"
        "polkit.addRule(function(action, subject) {\n"
        '    if ((action.id == "org.freedesktop.login1.suspend" ||\n'
        '         action.id == "org.freedesktop.login1.suspend-multiple-sessions" ||\n'
        '         action.id == "org.freedesktop.login1.power-off" ||\n'
        '         action.id == "org.freedesktop.login1.power-off-multiple-sessions") &&\n'
        f'        subject.user == "{user}") {{\n'
        "        return polkit.Result.YES;\n"
        "    }\n"
        "});\n"
    )


def _user() -> str:
    import getpass

    return getpass.getuser()


def _polkit_rule_on_disk() -> bool:
    # /etc/polkit-1/rules.d is root's and polkitd's (0750): the person running setup often cannot read it,
    # so an unreadable rule means "not shown", not "missing".
    try:
        return POLKIT_RULE.read_text(encoding="utf-8") == polkit_rule(_user())
    except OSError:
        return False


def _may_suspend(action: str = "org.freedesktop.login1.suspend") -> bool:
    """Ask polkit whether this user may suspend (or ``action``). Nothing is asked of the person and nothing sleeps."""
    try:
        result = subprocess.run(
            ["pkcheck", "--action-id", action, "--process", str(os.getpid())],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def check_suspend_permission(ctx: dict) -> dict:
    # Turn off may also shut a machine down (plan 16.11): both must be allowed.
    ready = _polkit_rule_on_disk() or (_may_suspend() and _may_suspend("org.freedesktop.login1.power-off"))
    return _row(
        "suspend_permission", ready, "Permission to sleep is set." if ready else "Permission to sleep is missing."
    )


def fix_suspend_permission(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("suspend_permission")
    wrote = actions.write_root_file(str(POLKIT_RULE), polkit_rule(_user()), log, mode="644")
    if not wrote["ok"]:
        return common._propagate(wrote)
    # Whether the rule works is shown by asking without doing it; a computer without this check still has the rule.
    dry_run, output = privilege._exec(["systemctl", "suspend", "--dry-run"])
    log(f"systemctl suspend --dry-run: {output.strip() or dry_run}")
    return {"ok": True}


# ---------------------------------------------------------------- wake switches (plan 16.9)

WAKE_HELPER = Path("/usr/local/libexec/mu3lab-wake")
WAKE_SUDOERS = Path("/etc/sudoers.d/mu3lab-wake")
WAKE_ARGUMENTS = ("status", "lan on", "lan off", "wifi on", "wifi off", "ssh on")


def wake_helper_text() -> str:
    return (Path(__file__).resolve().parents[2] / "deploy" / "mu3lab-wake").read_text(encoding="utf-8")


def wake_sudoers(user: str) -> str:
    """Only the helper, only with these arguments, without a password."""
    commands = ", ".join(f"{WAKE_HELPER} {arguments}" for arguments in WAKE_ARGUMENTS)
    return f"# Written by Mu3Lab (ctl/install/join.py): the wake switches in Settings > Machines, and SSH for swapping roles.\n{user} ALL=(root) NOPASSWD: {commands}\n"


def _may_switch_wake() -> bool:
    try:
        result = subprocess.run(
            ["sudo", "-n", str(WAKE_HELPER), "status"], capture_output=True, timeout=20, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def check_wake_switch(ctx: dict) -> dict:
    try:
        current = WAKE_HELPER.read_text(encoding="utf-8") == wake_helper_text()
    except OSError:
        current = False
    ready = current and _may_switch_wake()
    return _row("wake_switch", ready, "The wake switches can be used." if ready else "The wake switches aren't set up.")


def fix_wake_switch(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("wake_switch")
    wrote = actions.write_root_file(str(WAKE_HELPER), wake_helper_text(), log, mode="755")
    if not wrote["ok"]:
        return common._propagate(wrote)
    staged = str(WAKE_SUDOERS) + ".new"
    wrote = actions.write_root_file(staged, wake_sudoers(_user()), log, mode="440")
    if not wrote["ok"]:
        return common._propagate(wrote)
    checked = privilege.run_privileged(["visudo", "-cf", staged], log)
    if not checked.get("ok"):
        privilege.run_privileged(["rm", "-f", staged], log)
        return {"ok": False, "error": "The permission for the wake switches couldn't be checked, so it wasn't added."}
    moved = privilege.run_privileged(["mv", staged, str(WAKE_SUDOERS)], log)
    return {"ok": True} if moved.get("ok") else common._propagate(moved)


# ---------------------------------------------------------------- the program home talks to


def token_path(paths: RuntimePaths) -> Path:
    return paths.state / "agent.token"


def ensure_token(paths: RuntimePaths) -> str:
    """The agent's token: the one already on disk, else 32 new random bytes in hex (0600)."""
    path = token_path(paths)
    with contextlib.suppress(OSError):
        existing = path.read_text(encoding="utf-8").strip()
        if re.fullmatch(r"[0-9a-f]{64}", existing):
            path.chmod(0o600)
            return existing
    token = secrets.token_hex(32)
    paths.state.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name("agent.token.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    os.replace(temporary, path)
    return token


def check_agent_service(ctx: dict) -> dict:
    root = ctx["root"]
    try:
        unit_current = (services._unit_dir() / AGENT_UNIT).read_text(encoding="utf-8") == services._rendered_unit(
            root, AGENT_UNIT
        )
    except OSError:
        unit_current = False
    ready = unit_current and token_path(_paths()).is_file() and services._user_service_active(AGENT_UNIT)
    return _row("agent_service", ready, "Mu3Lab is running here." if ready else "Mu3Lab isn't running here yet.")


def fix_agent_service(check: dict, ctx: dict) -> dict:
    log = ctx["log_fn"]("agent_service")
    ensure_token(_paths())
    if error := services.write_unit(ctx["root"], AGENT_UNIT, log):
        return {"ok": False, "error": error}
    user = _user()
    if not services._linger_enabled(user):
        lingered = privilege.run_privileged(["loginctl", "enable-linger", user], log)
        if not lingered["ok"]:
            return common._propagate(lingered)
    privilege._exec(["systemctl", "--user", "daemon-reload"])
    log("$ systemctl --user daemon-reload")
    code, output = privilege._exec(["systemctl", "--user", "enable", AGENT_UNIT])
    if code == 0:
        # Restart, not just start: after an update the running copy must be the one on disk.
        code, output = privilege._exec(["systemctl", "--user", "restart", AGENT_UNIT])
    log(output or f"(exit {code})")
    if code != 0:
        return {"ok": False, "error": f"could not start {AGENT_UNIT} (see log)"}
    return {"ok": True}


# ---------------------------------------------------------------- joining home


def authorized_keys_text(existing: str, home_key: str, home_ip: str) -> str:
    """``authorized_keys`` with home's key line, restricted, replacing any earlier line of home's.

    Home's line is the one that ends with ``KEY_MARKER``; every other line stays as it was. A key or
    address that isn't plainly one (an ed25519 key, an IP address) is refused with ValueError, so
    nothing from the answer can add options to the line.
    """
    parts = home_key.split()[:2]
    if len(parts) != 2 or not re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]{40,100}", " ".join(parts)):
        raise ValueError("home's SSH key isn't an ed25519 key")
    home_ip = str(ipaddress.ip_address(home_ip))
    key = " ".join([*parts, KEY_MARKER])
    line = f"{KEY_OPTIONS.format(home_ip=home_ip)} {key}\n"
    kept = [item for item in existing.splitlines(keepends=True) if item.split()[-1:] != [KEY_MARKER]]
    if kept and not kept[-1].endswith("\n"):
        kept[-1] += "\n"
    return "".join([*kept, line])


def install_home_key(home_key: str, home_ip: str, ssh_dir: Path | None = None) -> None:
    folder = ssh_dir or Path.home() / ".ssh"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / "authorized_keys"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    temporary = path.with_name("authorized_keys.mu3lab")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(authorized_keys_text(text, home_key, home_ip))
    os.replace(temporary, path)


def find_home(name: str) -> str:
    """Home's tailnet address, looked up among this computer's Tailscale peers by DNS name; "" if absent."""
    try:
        proc = process.completed(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=10)
        data = json.loads(proc.stdout) if proc.returncode == 0 else {}
    except (OSError, ValueError):
        return ""
    peers = data.get("Peer") if isinstance(data, dict) else None
    for peer in (peers or {}).values() if isinstance(peers, dict) else []:
        if str(peer.get("DNSName", "")).rstrip(".").lower() != name.lower():
            continue
        addresses = [str(item) for item in peer.get("TailscaleIPs") or [] if ":" not in str(item)]
        return addresses[0] if addresses else ""
    return ""


def _facts_report(paths: RuntimePaths) -> dict[str, Any]:
    """What this computer tells home: the same answer its own program gives to ``/v1/facts``."""
    from ctl.machines.agent import Agent

    return Agent(paths).facts()


def _post(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=JOIN_TIMEOUT) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        value = json.loads(raw or b"{}")
    except ValueError:
        value = {}
    return status, value if isinstance(value, dict) else {}


def check_join_home(ctx: dict) -> dict:
    """Done only once home said yes during this run.

    Never done from an earlier run: home may have forgotten this computer since, so every run asks
    again. Home answers a computer it already holds with a sentence, which is shown as it is. Plain
    ./install.sh on a computer that belongs to a home (``AGAIN``) asks nothing.
    """
    if target() == AGAIN:
        return _row("join_home", True, "This computer already belongs to your Mu3Lab.")
    return _row("join_home", bool(ctx.get("joined_home")), "This computer hasn't been accepted by home yet.")


def fix_join_home(check: dict, ctx: dict) -> dict:
    """Ask home to let this computer in, then keep home's key and remember home."""
    log = ctx["log_fn"]("join_home")
    paths = _paths()
    home_name, code = split_target(target())
    if not home_name:
        return {"ok": False, "error": "The part after --join should look like home-name.your-tailnet.ts.net/CODE."}
    home_ip = find_home(home_name)
    if not home_ip:
        return {
            "ok": False,
            "error": f"This computer can't see {home_name} on your Tailscale network. "
            "Check that both computers are signed in to the same Tailscale account, then run the command again.",
        }
    try:
        facts = _facts_report(paths)
        body = {
            "code": code,
            "protocol": PROTOCOL,
            "version": home_join.release(ctx["root"]),
            "node_id": service_state.tailnet_node_id(),
            "hostname": _hostname(),
            "agent_token": ensure_token(paths),
            "facts": facts,
        }
    except OSError as exc:
        return {"ok": False, "error": f"This computer couldn't prepare its report: {exc}"}
    log(f"Asking {home_name} to let this computer in.")
    try:
        status, answer = _post(f"http://{home_ip}:{LINK_CONTROL_PORT}/api/v1/machines/join", body)
    except (urllib.error.URLError, OSError, TimeoutError):
        return {
            "ok": False,
            "error": f"{home_name} isn't taking new computers right now. Get a new code from Settings → Machines "
            "and run the command again.",
        }
    if status != 200:
        message = str(answer.get("message") or answer.get("error") or "")
        return {"ok": False, "error": message or f"{home_name} didn't accept this computer (it answered {status})."}
    try:
        install_home_key(str(answer["home_ssh_key"]), str(answer["home_tailnet_ip"]))
        write_settings(
            paths,
            home_tailnet_ip=str(answer["home_tailnet_ip"]),
            home_dns_name=str(answer["home_dns_name"]),
            machine_id=str(answer["machine_id"]),
        )
    except (KeyError, OSError, ValueError) as exc:
        return {"ok": False, "error": f"{home_name} accepted this computer, but its answer couldn't be saved: {exc}"}
    ctx["joined_home"] = True
    log(JOINED)
    return {"ok": True, "detail": JOINED}


def _hostname() -> str:
    import socket

    return socket.gethostname()
