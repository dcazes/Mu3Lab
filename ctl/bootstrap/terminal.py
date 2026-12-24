"""Mu3Lab :: ctl/bootstrap/terminal.py

WHAT: The installer the user sees. Runs every step of ctl/install/ in the
      terminal with one plain-language line per step. Everything a person must
      do happens in the first few minutes: choose their Mu3Lab name, email and
      password (or confirm them on a re-run), then approve this computer in
      Tailscale (the browser opens by itself and the installer continues on its
      own once approved). The rest runs unattended: it sets up the vault and
      sign-in, saves the owner's sign-in to their vault, checks that every
      private address really loads, and opens the dashboard for the owner to
      sign in. The core AI apps download and install in the background worker
      and the dashboard shows their progress, so setup ends without waiting
      for them.
WHY:  Anything that needs no decision should just happen; anything that does
      needs step-by-step instructions written for someone new to all of this,
      and must come first so the owner can walk away during the downloads.
RUN:  ./install.sh (which runs `python -m ctl.bootstrap.terminal`).
SECURITY: The password is read without echo, kept only in this process's
      memory, sent only to the local Vaultwarden and Authentik containers, and
      never written to disk or to the log.
DEBUG: Full command output goes to .state/install-<time>.log; the path is
      printed on failure. Re-running skips every finished step.
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from ctl.engine.service_state import tailscale_status
from ctl.host import bootstrap_state
from ctl.household import browser_extension
from ctl.install import common as install_common
from ctl.install import identity as install_identity
from ctl.install import ingress as install_ingress
from ctl.install import join as install_join
from ctl.install import runner as install_runner
from ctl.install import steps as install_steps

ROOT = Path(__file__).resolve().parents[2]
MIN_PASSWORD = 12
# How long to wait for the owner's first dashboard sign-in before reminding them.
SIGN_IN_REMINDER = 5 * 60
# Checks that pass without anything ever being installed; "already set up" would mislead.
NO_SKIP_NOTE = frozenset({"host_supported", "dashboard_src", "nvidia_toolkit", "browser_extension"})
# After this step finishes, nothing needs the owner until the final sign-in.
LAST_QUESTION_STEP = "tailscale_join"
# Shown only when rebuilding from backups (./install.sh --restore).
RESTORE_STEP = "restore_backup"
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+$")

BOLD, DIM, GREEN, RED, BLUE, RESET = "\033[1m", "\033[2m", "\033[32m", "\033[31m", "\033[34m", "\033[0m"
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


class Screen:
    """Prints steps; animates the running one when the output is a terminal."""

    def __init__(self, log_path: Path) -> None:
        self.tty = sys.stdout.isatty()
        self.lock = threading.Lock()
        self.current = ""
        self.activity = ""
        self.frame = 0
        self.log_file = log_path.open("a", encoding="utf-8")
        if self.tty:
            threading.Thread(target=self._animate, daemon=True).start()

    def color(self, code: str, text: str) -> str:
        return f"{code}{text}{RESET}" if self.tty else text

    def _clear(self) -> None:
        if self.tty and self.current:
            sys.stdout.write("\r\033[K")

    def _draw(self) -> None:
        if not (self.tty and self.current):
            return
        width = shutil.get_terminal_size((100, 20)).columns
        text = f"  {SPINNER[self.frame % len(SPINNER)]} {self.current}"
        if self.activity:
            text += self.color(DIM, f" — {self.activity}")
        visible = re.sub(r"\033\[[0-9;]*m", "", text)
        if len(visible) > width - 1:
            text = f"  {SPINNER[self.frame % len(SPINNER)]} {self.current}"[: width - 1]
        sys.stdout.write("\r\033[K" + text)
        sys.stdout.flush()

    def _animate(self) -> None:
        while True:
            time.sleep(0.12)
            with self.lock:
                self.frame += 1
                self._draw()

    def say(self, text: str = "") -> None:
        with self.lock:
            self._clear()
            print(text, flush=True)
            self._draw()

    def start(self, label: str) -> None:
        with self.lock:
            self.current, self.activity = label, ""
            if not self.tty:
                print(f"  … {label}", flush=True)
            self._draw()

    def progress(self, activity: str) -> None:
        with self.lock:
            self.activity = re.sub(r"\s+", " ", activity).strip()[:90]

    def finish(self, mark: str, text: str) -> None:
        with self.lock:
            self._clear()
            self.current, self.activity = "", ""
            print(f"  {mark} {text}", flush=True)

    def pause(self) -> None:
        """Stop animating so a prompt can use the terminal."""
        with self.lock:
            self._clear()
            self.current, self.activity = "", ""
            sys.stdout.flush()

    def log(self, step_id: str, line: str) -> None:
        self.log_file.write(f"[{time.strftime('%H:%M:%S')}] {step_id}: {line}\n")
        self.log_file.flush()


# --- Account --------------------------------------------------------------------


def _ask(prompt: str, secret: bool = False) -> str:
    try:
        return (getpass.getpass(prompt) if secret else input(prompt)).strip()
    except EOFError:
        raise SystemExit(
            "\nThe installer needs a terminal to ask questions. Run ./install.sh in a terminal window."
        ) from None


def ask_restore(screen: Screen) -> dict[str, Any]:
    """Where the copied backups are and their password, checked against the recovery sheet's code."""
    from ctl.backup import rebuild

    screen.pause()
    print(f"\n{BOLD}Rebuild from your backups{RESET}" if screen.tty else "\nRebuild from your backups")
    print("  You need your recovery sheet (or the 'Mu3Lab backup password' in Bitwarden)")
    print("  and a copy of the old computer's backups folder, /srv/mu3lab/backups/kopia.\n")
    while True:
        source, problem = rebuild.check_source(_ask("  Folder with the copied backups: "))
        if source:
            break
        print(f"  {problem}")
    while True:
        # Typed as printed, in groups of eight; spaces between groups are dropped (review C-L6).
        password = _ask("  Backup password (spaces between the groups are fine; nothing is shown as you type): ", True)
        password = "".join(password.split())
        if not password:
            continue
        code = rebuild.describe_password(password)
        answer = _ask(f"  Check code {code}. Is that the code on your recovery sheet? [y/n] ").lower()
        if answer.startswith("y"):
            break
        print("  Then a character was mistyped. Let's try again.")
    print()
    return {"source": source, "password": password}


def ask_new_account(screen: Screen) -> dict[str, str]:
    screen.pause()
    print(f"\n{BOLD}Create your Mu3Lab account{RESET}" if screen.tty else "\nCreate your Mu3Lab account")
    print("  You will use this email and password to sign in to Mu3Lab.")
    print("  The same password also unlocks your password vault (Vaultwarden),")
    print("  where Mu3Lab saves the logins for your apps.\n")
    name = _ask("  Your first name: ") or "Owner"
    while True:
        email = _ask("  Your email address: ").lower()
        if EMAIL_RE.match(email):
            break
        print("  That doesn't look like an email address. Example: alex@example.com")
    while True:
        password = _ask(
            f"  Choose a password (at least {MIN_PASSWORD} characters, nothing is shown as you type): ", True
        )
        if len(password) < MIN_PASSWORD:
            print(f"  Too short: use at least {MIN_PASSWORD} characters. A short sentence is easy to remember.")
            continue
        local = email.split("@")[0]
        if len(local) >= 4 and local in password.lower():
            print("  Please don't use your email address in the password.")
            continue
        if _ask("  Type the same password again: ", True) != password:
            print("  The two passwords were different. Let's try again.")
            continue
        break
    print()
    print("  Important: write this password down and keep it somewhere safe.")
    print("  If you forget it, the logins saved in your vault cannot be recovered.")
    _ask("  Press Enter when you have written it down... ")
    print()
    return {"name": name, "email": email, "password": password}


def vault_login_error(email: str, password: str) -> str:
    """Why the vault refused this login, or "" when it was accepted."""
    from ctl.integrations import vaultwarden as vaultwarden_api

    try:
        with vaultwarden_api.VaultSession(f"http://127.0.0.1:{install_common.VAULTWARDEN_PROXY_PORT}") as session:
            session.login(email, password)
    except vaultwarden_api.VaultError as exc:
        return str(exc)
    return ""


def ask_existing_account(screen: Screen, verify: bool = True) -> dict[str, str]:
    """Vault exists but Authentik still needs its owner: confirm the same login.

    With verify=False (the vault is not running yet) the answers are checked
    later, when the vault is up, by the caller.
    """
    screen.pause()
    print("\nSign in with your Mu3Lab account")
    print("  Enter the email and password you chose when you first installed Mu3Lab.\n")
    for _attempt in range(5):
        email = _ask("  Your email address: ").lower()
        password = _ask("  Your password (nothing is shown as you type): ", True)
        error = vault_login_error(email, password) if verify else ""
        if error:
            print(f"  {error} Please try again.\n")
            continue
        print()
        return {"name": email.split("@")[0], "email": email, "password": password}
    raise SystemExit("Too many attempts. Run ./install.sh again when you have your password.")


def sign_in_needs_owner(ctx: dict) -> bool:
    """True when a later step (starting or finishing Authentik) needs the owner's login."""
    try:
        return install_identity.check_authentik_setup(ctx).get("status") != "ok"
    except Exception:  # any doubt means asking now, not mid-install
        return True


# --- Tailscale ------------------------------------------------------------------------


def wait_for_tailscale(screen: Screen, job: dict, ctx: dict) -> None:
    step = next(item for item in job["steps"] if item["id"] == "tailscale_join")
    link = str((step.get("prompt") or {}).get("login_url") or "")
    meta = next(item for item in install_steps.active_steps() if item["id"] == "tailscale_join")
    screen.pause()
    if (step.get("prompt") or {}).get("connection_pending"):
        print("\nTailscale has started. Waiting for this device to be online with its private DNS name.")
        screen.start("Waiting for your private network connection")
    else:
        print("\nConnect this computer to Tailscale")
        print("  Tailscale is the free, private network that lets only your own devices")
        print("  reach Mu3Lab, from home or anywhere else.\n")
        print("  Your web browser is opening the Tailscale page. There:")
        print('    1. Sign in. No account yet? Choose "Sign up"; it is free.')
        print('    2. When Tailscale asks about this computer, click "Connect".')
        print("  You don't need to come back and press anything: this window continues")
        print("  by itself as soon as the computer is connected.\n")
        if link:
            print("  If the browser did not open, copy this link into it:")
            print(f"    {link}\n")
        else:
            print("  If no browser page opened, open a second terminal in this folder and run:")
            print("    ./tools/open_tailscale_login.sh\n")
        screen.start("Waiting for you to approve this computer in Tailscale")
    while not ctx["stopped"]():
        check = meta["check"](ctx)
        if check.get("status") == "ok":
            break
        time.sleep(3)
    screen.pause()


# --- After the foundation --------------------------------------------------------------


def save_logins(account: dict[str, str], host: str) -> tuple[bool, str]:
    from ctl.catalog.registry import load
    from ctl.household import vault_setup
    from ctl.integrations import vaultwarden as vaultwarden_api
    from ctl.store.control_state import ControlState

    items = vault_setup.desired_items(
        registry=load(),
        host=host,
        owner_uid="",
        username=account["email"],
        email=account["email"],
        authentik_password=account["password"],
    )
    try:
        with vaultwarden_api.VaultSession(f"http://127.0.0.1:{install_common.VAULTWARDEN_PROXY_PORT}") as session:
            session.login(account["email"], account["password"])
            result = vault_setup.seed(session, items)
    except vaultwarden_api.VaultError as exc:
        return False, str(exc)
    # "Seeded" tells the automatic vault sync the FreeLLMAPI login is already
    # in this person's vault; it is installed after setup hands off, so the
    # sync usually saves it later.
    state = ControlState.runtime()
    if state and any(item.mu3lab_id == "service:freellmapi" for item in items):
        state.mark_vault_seeded(account["email"])
    return True, f"{len(result.created) + len(result.updated)} logins saved"


def warm_up(url: str, timeout: float = 120, *, redirect_host: str = "") -> bool:
    """Require HTTPS success or an expected private Authentik redirect."""

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    opener = urllib.request.build_opener(NoRedirect)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=20) as response:
                if response.status == 200:
                    return True
        except urllib.error.HTTPError as exc:
            if (
                exc.code in (302, 303, 307, 308)
                and redirect_host
                # Authentik's own pages redirect with a relative Location
                # ("/flows/..."); resolve it against the URL that was asked.
                and install_ingress._authentik_redirect_is_expected(
                    urllib.parse.urljoin(url, exc.headers.get("Location") or ""), redirect_host
                )
            ):
                return True
        except OSError:
            pass
        time.sleep(3)
    return False


def tailnet_name() -> str:
    status = tailscale_status()
    if status["state"] != "connected":
        return ""
    name = str(status["dns_name"])
    return name if re.fullmatch(r"[A-Za-z0-9.-]+\.ts\.net", name) else ""


def verify_dashboard(screen: Screen, host: str, stopped, timeout: float | None = None) -> tuple[bool, str]:
    """Check routes, then wait for a fresh snapshot from a signed-in operator.

    The owner may have walked away during the downloads, so by default this
    waits for them however long it takes (Ctrl+C stops it safely) and only
    reminds them what to do after a few minutes.
    """
    if not host:
        return False, "Tailscale is not online with a private DNS name. Run ./install.sh again to reconnect."
    screen.start("Checking your private HTTPS addresses")
    for port in (
        install_common.AUTHENTIK_SERVE_PORT,
        install_common.VAULTWARDEN_SERVE_PORT,
        install_common.DASHBOARD_SERVE_PORT,
    ):
        url = install_common.tailnet_https_origin(host, port)
        if not warm_up(url, redirect_host=host):
            return False, f"The private address {url} did not become ready."
    screen.finish(screen.color(GREEN, "✓"), "Private HTTPS routes are answering")
    dashboard = install_common.tailnet_https_origin(host, install_common.DASHBOARD_SERVE_PORT)
    started = time.time()
    screen.say(f"\n  Open {dashboard} and sign in with your Mu3Lab account.")
    screen.say("  Setup finishes after your dashboard data loads successfully.")
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        try:
            webbrowser.open(dashboard)
        except (OSError, webbrowser.Error):
            screen.say("  The browser could not open automatically; use the address above.")
    screen.start("Waiting for you to sign in to your dashboard")
    begun = time.monotonic()
    reminded = False
    while True:
        waited = time.monotonic() - begun
        if timeout is not None and waited >= timeout:
            break
        if stopped():
            return False, "Dashboard verification was stopped."
        if bootstrap_state.dashboard_ready_since(started):
            screen.finish(screen.color(GREEN, "✓"), "Signed-in dashboard data loaded successfully")
            return True, ""
        if not reminded and waited >= SIGN_IN_REMINDER:
            reminded = True
            screen.say(f"\n  Still waiting for you to sign in at {dashboard}")
            screen.say("  If the dashboard shows an error, check journalctl --user -u mu3lab-ctl.")
            screen.say("  You can also press Ctrl+C and run ./install.sh later to finish this step.")
        time.sleep(2)
    return False, (
        "No successful signed-in dashboard load was received in time. "
        "If the dashboard shows an error, check journalctl --user -u mu3lab-ctl. "
        "Run ./install.sh again to retry verification."
    )


# --- Main --------------------------------------------------------------------------------


def run(restoring: bool = False) -> int:
    joining = install_steps.joining()
    if not sys.stdin.isatty():
        print("Run ./install.sh in a terminal window; it needs to ask you a few questions.")
        return 1
    if joining and restoring:
        print("--join can't be combined with --restore.")
        return 1
    log_dir = ROOT / ".state"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"install-{time.strftime('%Y%m%d-%H%M%S')}.log"
    screen = Screen(log_path)
    stop = threading.Event()
    account: dict[str, str] = {}
    verified = True
    # A rebuild brings back the old vault account, so no new one is created.
    # A computer joining an existing Mu3Lab has no account, rebuild or AI choice to ask about.
    fresh = not joining and not restoring and not install_identity._vaultwarden_account_exists()
    restore: dict[str, Any] = {}
    show_restore = False
    local_ai: dict[str, str] = {}
    if joining:
        print_join_intro(screen)
    else:
        # Every question is asked here, before anything is downloaded, so the
        # owner can walk away once Tailscale (the first step that needs them) is
        # connected.
        print_intro(screen, fresh)
        restore = ask_restore(screen) if restoring else {}
        from ctl.backup import rebuild

        # Shown when rebuilding, or to explain that an earlier rebuild did not finish.
        show_restore = restoring or rebuild.interrupted()
        if fresh:
            account.update(ask_new_account(screen))
        elif sign_in_needs_owner({"root": ROOT}):
            verify = install_identity.vaultwarden_health().get("state") == "ready"
            account.update(ask_existing_account(screen, verify=verify))
            verified = verify
        # Asked once, on a computer that has not chosen where its AI runs yet.
        # A rebuild brings back its own AI settings.
        local_ai = ask_local_ai(screen) if not restoring and _ai_unchosen() else {}

    def get_account() -> dict[str, str]:
        nonlocal verified
        if account and not verified:
            # Asked up front while the vault was not running; it is now.
            verified = True
            error = vault_login_error(account["email"], account["password"])
            if error:
                account.clear()
                screen.pause()
                print(f"\n  Your vault did not accept the email and password you entered: {error}")
        if not account:
            account.update(ask_existing_account(screen))
        return account

    job = install_runner.new_job()
    labels = {step["id"]: step["label"] for step in job["steps"]}
    shown_phases: set[str] = set()
    running = {"step": ""}

    def emit(event: dict) -> None:
        step_id = str(event.get("id", ""))
        if step_id == RESTORE_STEP and not show_restore:
            return  # an ordinary install never shows the rebuild step
        if event.get("type") == "step" and step_id in labels:
            status = event.get("status")
            if status == "installing":
                phase = install_steps.phase_of(step_id)
                if phase not in shown_phases:
                    shown_phases.add(phase)
                    screen.say("\n" + screen.color(BOLD, phase))
                running["step"] = step_id
                screen.start(labels[step_id])
            elif status == "ready":
                quiet = step_id in NO_SKIP_NOTE
                note = screen.color(DIM, " (already set up)") if event.get("skipped") and not quiet else ""
                label = bitwarden_line() if step_id == "browser_extension" else ""
                screen.finish(screen.color(GREEN, "✓"), (label or labels[step_id]) + note)
                if step_id == LAST_QUESTION_STEP and not joining:
                    print_walk_away(screen)
            elif status == "failed":
                screen.finish(screen.color(RED, "✗"), labels[step_id])
        elif event.get("type") == "log":
            screen.log(step_id or "install", str(event.get("line", "")))

    def log_fn(step_id: str):
        return lambda line: screen.log(step_id, line)

    def progress(step_id: str, update: dict) -> None:
        # Background downloads report while other steps run; show each step's own news only.
        if update.get("activity") and step_id == running["step"]:
            screen.progress(str(update["activity"]))

    ctx: dict[str, Any] = {
        "root": ROOT,
        "log_fn": log_fn,
        "inputs": job["inputs"],
        "wait_input": lambda _step_id: wait_for_tailscale(screen, job, ctx),
        "stopped": stop.is_set,
        "emit": emit,
        "progress": progress,
        "account": get_account,
        "restore": restore,
    }

    install_runner.run_job(job, ctx)
    screen.pause()
    if job["status"] != "ready":
        return report_failure(screen, job, log_path)
    if joining:
        return report_joined(screen)

    screen.say("\n" + screen.color(BOLD, "Finish setting up"))
    host = tailnet_name()
    if account and fresh:
        screen.start("Saving your sign-in to your vault")
        saved, message = save_logins(account, host)
        screen.finish(screen.color(GREEN, "✓") if saved else screen.color(RED, "!"), f"Vault: {message}")
    account.clear()

    ai_line = queue_local_ai(screen, local_ai) if local_ai else ""
    if ai_line:
        screen.finish(screen.color(GREEN, "✓"), ai_line)
    dashboard = f"https://{host}:{install_common.DASHBOARD_SERVE_PORT}/" if host else ""
    verified, error = verify_dashboard(screen, host, stop.is_set)
    if not verified:
        screen.finish(screen.color(RED, "✗"), "Dashboard verification did not finish")
        screen.say(f"  {error}")
        screen.log("dashboard_readiness", error)
        screen.say(f"  Installer log: {log_path}")
        return 1
    return report_success(screen, dashboard)


AI_ASKED = ("ai", "installer-asked")


def _ai_unchosen() -> bool:
    """No local chat model is chosen and the owner was not asked before (``./install.sh`` runs again)."""
    from ctl.ai import local_models
    from ctl.store import records

    try:
        return not local_models.settings()["chat_model"] and not records.get(*AI_ASKED)
    except Exception:
        return True


def ask_local_ai(screen: Screen) -> dict[str, str]:
    """The suggested local model for this computer, and whether to download it after setup.

    Asked with the other questions, before anything is downloaded. Returns the model's id when the
    owner accepts, else nothing; a computer without room for one is told to use outside providers.
    """
    from ctl.ai import local_models, model_fit

    try:
        fit = model_fit.report()
    except Exception as exc:  # never block an install on a measurement
        screen.log("local_ai", f"could not measure this computer: {exc}")
        return {}
    model = local_models.CHAT_BY_ID.get(fit["suggested"])
    screen.pause()
    print("\n  " + screen.color(BOLD, "AI on this computer"))
    if model is None:
        print(f"  {fit['reason']}")
        print("  After setup, connect one in the dashboard: Settings, then AI. Several are free.")
        return {}
    where = "its graphics card" if fit["fits"][model.id]["where"] == "gpu" else "its processor"
    print(f"  This computer can run {model.name} privately on {where}, with room left for your other apps.")
    print(f"  {model.note} It is a {model.download_gb} GB download, made in the background after setup.")
    print("  Chat then answers on this computer first; outside providers stay a choice for harder questions.")
    answer = _ask(f"  Download {model.name} after setup? [Y/n] ").lower()
    choice = {} if answer.startswith("n") else {"chat_model": model.id}
    try:
        from ctl.store import records

        records.put(*AI_ASKED, {"answer": "yes" if choice else "no", "model": model.id})
    except OSError:
        pass  # before the runtime folders exist; asking again on the next run is harmless
    return choice


def queue_local_ai(screen: Screen, choice: dict[str, str]) -> str:
    """Save "local first" with the chosen model and queue its download; returns a line for the owner."""
    from ctl.ai import local_models
    from ctl.tasks.jobs import JobConflict, JobStore

    model = local_models.CHAT_BY_ID.get(choice.get("chat_model", ""))
    store = JobStore.runtime()
    if model is None or store is None:
        return ""
    current = local_models.settings()
    chosen = local_models.validate(
        {
            "sources": ["local", "outside"],
            "chat_model": model.id,
            "embedding_model": current["embedding_model"],
            "runner": current["runner"],
        }
    )
    try:
        store.create(
            kind="wiring",
            service_id=local_models.SERVICE_ID,
            action="apply",
            actor="installer",
            actor_subject="installer",
            namespace="ai.models",
            request=chosen,
            params=local_models.as_params(chosen),
            detail="The installer set up local AI.",
        )
    except JobConflict:
        return "Your AI settings are already being changed; the dashboard shows the progress."
    except (OSError, ValueError) as exc:
        screen.log("local_ai", f"could not queue the model download: {exc}")
        return f"{model.name} was not queued; choose it in the dashboard under Settings, then AI."
    return f"{model.name} is downloading in the background; Settings, then AI, shows its progress."


def print_intro(screen: Screen, fresh: bool) -> None:
    screen.pause()
    if fresh:
        print("\n  Setup asks you a few things first: your first name, email and a password,")
        print("  then you connect this computer to Tailscale in your browser.")
        print("  After that it runs by itself, then opens your dashboard, where the AI apps")
        print("  finish downloading while you look around.")
    else:
        print("\n  Anything setup needs from you comes first; after that it runs by itself.")


def print_join_intro(screen: Screen) -> None:
    screen.pause()
    if install_join.target() == install_join.AGAIN:
        print("\n  This computer belongs to the Mu3Lab on your other computer, so only its own setup runs again.")
        return
    print("\n  Setup connects this computer to your Mu3Lab. It may ask you to approve this computer in")
    print("  Tailscale in your browser; after that it runs by itself. Nothing is moved or installed")
    print("  for your apps until you choose to, in the dashboard.")


def report_joined(screen: Screen) -> int:
    print()
    print(screen.color(BOLD, install_join.result()))
    return 0


def print_walk_away(screen: Screen) -> None:
    screen.say("")
    screen.say(screen.color(BOLD, "  That's everything setup needs from you for now."))
    screen.say("  The rest runs by itself: feel free to walk away.")
    screen.say("  When it is done, your dashboard opens in the browser; sign in there to finish.")


def bitwarden_line() -> str:
    """Name what was installed and where to find it, like the other finished steps."""
    browsers = browser_extension.status()["browsers"]
    if not browsers:
        return ""
    return f"Bitwarden password manager added to {' and '.join(browsers)} (the shield icon by the address bar)"


def report_failure(screen: Screen, job: dict, log_path: Path) -> int:
    failed = next((step for step in job["steps"] if step["status"] in ("failed", "waiting")), None)
    print()
    if failed and failed["status"] == "waiting":
        prompt = failed.get("prompt") or {}
        print(f"Setup needs one more thing: {prompt.get('title', failed['label'])}")
        if prompt.get("body"):
            print(f"  {prompt['body']}")
        if prompt.get("terminal_command"):
            print(f"  Run this in a terminal:\n    {prompt['terminal_command']}")
        print("  Then run ./install.sh again. Finished steps are skipped.")
        return 1
    print(f"Setup stopped at: {failed['label']}" if failed else "Setup stopped before its first step.")
    message = (failed or {}).get("error") or job.get("error") or ""
    if message:
        print(f"  Reason: {message}")
        screen.log(failed["id"] if failed else "install", message)
    print("  Nothing that was already installed has been undone.")
    if install_steps.joining():
        print("  Fix the reason above if it names one, then run the same command again. If home says the")
        print("  code was used or has expired, choose Add a machine in Settings → Machines for a new one.")
    else:
        print("  Fix the reason above if it names one, then run ./install.sh again;")
        print("  it continues where it stopped.")
    print(f"  Technical details were saved to: {log_path}")
    return 1


def report_success(screen: Screen, dashboard: str) -> int:
    print()
    print(screen.color(BOLD, "Mu3Lab is installed."))
    print()
    if dashboard:
        print("  Your dashboard (works on any of your devices signed in to Tailscale):")
        print(f"    {screen.color(BLUE, dashboard)}")
        print()
        print("  Sign in with the email and password you chose.")
        browsers = browser_extension.status()["browsers"]
        if browsers:
            print()
            print(f"  Bitwarden (fills in your passwords) was added to {' and '.join(browsers)}.")
            print("  If the browser was already open, close it and open it again. Then click the")
            print("  Bitwarden shield next to the address bar and sign in with the same email and password.")
        print()
        print("  Your AI apps are still downloading and installing in the background.")
        print("  The dashboard's Home page shows their progress and lists every next step;")
        print("  you can start on the ones that don't need them right away.")
    else:
        print("  Tailscale is not connected, so the dashboard address is unknown.")
        print("  Run ./install.sh again to finish connecting.")
    print()
    print("  To check or update Mu3Lab later, run ./install.sh again.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        return run(restoring="--restore" in args)
    except KeyboardInterrupt:
        print("\n\nStopped. Nothing is broken; run ./install.sh to continue where you left off.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
