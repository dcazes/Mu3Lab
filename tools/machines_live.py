"""Live check of Mu3Lab on several machines, through the real API: move apps, add people, back up.

It talks to the control plane on 127.0.0.1:8787 the way the front door forwards a signed-in
administrator (the front door's key and a session made up for the check), so it runs only on home and
changes the real install. Use test apps and remove the test people afterwards. From the checkout, with
the installed environment (it imports ctl; it never rebuilds .venv):

  .venv/bin/python tools/machines_live.py check  wallos homebox
  .venv/bin/python tools/machines_live.py move   <machine-id> wallos homebox
  .venv/bin/python tools/machines_live.py backup wallos
  .venv/bin/python tools/machines_live.py restore wallos
  .venv/bin/python tools/machines_live.py roundtrip <machine-id> <report.json> mealie grocy
  .venv/bin/python tools/machines_live.py person add|remove

Each check prints PASS or FAIL; the exit code is 1 when any failed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ctl.engine.service_state import tailnet_dns_name
from ctl.store.env_secrets import platform_values, read_runtime_env

BASE = "http://127.0.0.1:8787"
SESSION = "mu3lab-live-check"
# A reserved domain nobody receives mail for; Mu3Lab sends none anyway.
PEOPLE = ("mu3lab-live-test@example.com",)
failures: list[str] = []


def call(method: str, path: str, body: Any = None) -> tuple[int, Any]:
    env, host = platform_values(), tailnet_dns_name()
    csrf = hmac.new(env["MU3LAB_CTL_TOKEN"].encode(), SESSION.encode(), hashlib.sha256).hexdigest()
    headers = {
        "x-mu3lab-proxy-token": env["MU3LAB_INGRESS_TOKEN"],
        "x-authentik-jwt": SESSION,
        "x-authentik-username": "akadmin",
        "x-authentik-uid": "akadmin",
        "x-authentik-name": "Live check",
        "x-authentik-groups": "authentik Admins|mu3lab-operators",
        "x-mu3lab-csrf": csrf,
        "origin": f"https://{host}",
        "host": host,
        "content-type": "application/json",
        "idempotency-key": f"live-{time.time_ns()}",
    }
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(BASE + path, method=method, headers=headers, data=data)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"null")


def ok(passed: bool, what: str) -> bool:
    print(("  PASS " if passed else "  FAIL ") + what, flush=True)
    if not passed:
        failures.append(what)
    return passed


def wait_job(job_id: str, timeout: float = 3600) -> dict:
    deadline, last = time.time() + timeout, None
    while time.time() < deadline:
        _status, answer = call("GET", f"/api/v1/jobs/{job_id}")
        job = answer["job"]
        if (job["state"], job["detail"]) != last:
            last = (job["state"], job["detail"])
            print("  job:", *last, flush=True)
        if job["state"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(5)
    raise TimeoutError(job_id)


def wait_for(what: str, test, timeout: float = 600) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if test():
                return ok(True, what)
        except (OSError, ValueError):
            pass  # asked again until the deadline
        time.sleep(15)
    return ok(False, what)


def http_status(url: str) -> int | str:
    try:
        with urllib.request.urlopen(url, timeout=20, context=ssl.create_default_context()) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError as error:
        return f"error: {error}"


def running_on(machine: str, home: str) -> set[str]:
    command = ["docker"] + ([] if machine == home else ["--context", f"mu3lab-{machine}"])
    out = subprocess.run([*command, "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=60)
    return set(out.stdout.split())


def check(apps: list[str]) -> None:
    _status, answer = call("GET", "/api/v1/machines")
    home, machines = answer["home"], [machine["id"] for machine in answer["machines"]]
    services = {service["id"]: service for service in call("GET", "/api/v1/services")[1]["services"]}
    running = {machine: running_on(machine, home) for machine in machines}
    for app in apps:
        service, prefix = services[app], f"mu3lab-{app}-"
        where = service.get("machine") or home
        print(f"{app}: on {where}")
        ok(any(name.startswith(prefix) for name in running[where]), f"{app} has containers running on {where}")
        for other in machines:
            if other != where:
                ok(not any(name.startswith(prefix) for name in running[other]), f"{app} runs nothing on {other}")
        ok(service.get("health_state") == "healthy", f"{app} is healthy ({service.get('detail')})")
        # Only an app with a page of its own has an address (go2rtc, for one, has none).
        if url := str(service.get("url") or ""):
            code = http_status(url + "/")
            ok(isinstance(code, int) and code < 500, f"{app} private address {url} answers ({code})")


def move(target: str, apps: list[str]) -> None:
    for app in apps:
        status, plan = call("GET", f"/api/v1/services/{app}/move-plan?machine={target}")
        if not ok(status == 200 and not plan.get("blockers"), f"{app} can move to {target} ({plan.get('blockers')})"):
            continue
        status, answer = call("POST", f"/api/v1/services/{app}/move", {"machine": target})
        if ok(status == 200, f"{app} move accepted"):
            job = wait_job(answer["job"]["id"])
            ok(job["state"] == "succeeded", f"{app} moved to {target} ({job['detail']})")
    time.sleep(20)  # the status snapshot catches up after a move
    check(apps)


def _action(app: str, action: str) -> str:
    """Run a lifecycle action and wait; "" when it worked, else what went wrong."""
    status, answer = call("POST", f"/api/v1/services/{app}/actions", {"action": action})
    if status != 200:
        return str(answer.get("error") or answer)
    job = wait_job(answer["job"]["id"])
    return "" if job["state"] == "succeeded" else str(job["detail"])


def _settle(apps: list[str], timeout: float = 600) -> None:
    """Wait until the status checks have seen these apps healthy (or the timeout passes)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        services = {service["id"]: service for service in call("GET", "/api/v1/services")[1]["services"]}
        if all(services[app].get("health_state") == "healthy" for app in apps):
            return
        time.sleep(15)


def roundtrip(target: str, apps: list[str], report: Path) -> None:
    """Each app (with the apps that move with it): healthy at home, moved to ``target``, checked, moved back, checked.

    Apps that were stopped are started for the test and stopped again after. Results go to ``report``
    (JSON, one entry per app), so a long run can be read while it goes and resumed after a stop.
    """
    results = json.loads(report.read_text()) if report.is_file() else {}
    _status, answer = call("GET", "/api/v1/machines")
    home = answer["home"]
    for app in apps:
        if results.get(app, {}).get("done"):
            continue
        entry: dict[str, Any] = {"started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        failed_before = len(failures)
        services = {service["id"]: service for service in call("GET", "/api/v1/services")[1]["services"]}
        status, plan = call("GET", f"/api/v1/services/{app}/move-plan?machine={target}")
        group = list(plan.get("group") or [app]) if status == 200 else [app]
        entry |= {"group": group, "bytes": plan.get("total_bytes"), "gpu_switch": plan.get("gpu_switch")}
        stopped = [member for member in group if services[member].get("health_state") != "healthy"]
        print(f"\n=== {app}: group {group}, {plan.get('total_bytes', 0) // 2**20} MB, stopped {stopped}", flush=True)
        for member in stopped:
            if problem := _action(member, "start"):
                entry.setdefault("start_failed", {})[member] = problem
        if entry.get("start_failed"):
            ok(False, f"{app}: starting at home first: {entry['start_failed']}")
        else:
            _settle(group)
            check(group)
            move(target, [app])
            entry["there"] = [item for item in failures[failed_before:]]
            move(home, [app])
        for member in stopped:
            if problem := _action(member, "stop"):
                entry.setdefault("stop_failed", {})[member] = problem
        entry["failures"] = failures[failed_before:]
        entry["done"] = True
        for member in group:
            results[member] = entry
        report.write_text(json.dumps(results, indent=1))


def backup(apps: list[str]) -> None:
    for app in apps:
        before = len(call("GET", f"/api/v1/services/{app}/backups")[1].get("backups") or [])
        status, answer = call("POST", f"/api/v1/services/{app}/backups")
        if not ok(status == 200, f"{app} backup started ({answer.get('detail') or answer.get('error')})"):
            continue
        found: list = []

        def newer(app: str = app, found: list = found, before: int = before) -> bool:
            found[:] = call("GET", f"/api/v1/services/{app}/backups")[1].get("backups") or []
            return len(found) > before

        if wait_for(f"{app} has a new backup", newer, timeout=900):
            print("   newest:", found[0]["time"], "from", found[0].get("machine_id") or "home")


def on_machine(app: str, script: str) -> str:
    """Run ``script`` as root over the app's data folder (/d), on the machine the app runs on."""
    _status, answer = call("GET", "/api/v1/machines")
    service = next(item for item in call("GET", "/api/v1/services")[1]["services"] if item["id"] == app)
    where = service.get("machine") or answer["home"]
    command = ["docker"] + ([] if where == answer["home"] else ["--context", f"mu3lab-{where}"])
    out = subprocess.run(
        [*command, "run", "--rm", "-v", f"/srv/mu3lab/data/{app}:/d", "alpine:3", "sh", "-c", script],
        capture_output=True,
        text=True,
        timeout=300,
    )
    return out.stdout.strip()


def restore(app: str) -> None:
    """Back up, change the data, restore that backup: the change must be gone and the app healthy."""
    on_machine(app, "echo kept > /d/.mu3lab-live-check-kept")
    backup([app])
    newest = (call("GET", f"/api/v1/services/{app}/backups")[1].get("backups") or [{}])[0]
    on_machine(app, "echo gone > /d/.mu3lab-live-check-gone")
    name = next(item["name"] for item in call("GET", "/api/v1/services")[1]["services"] if item["id"] == app)
    status, answer = call(
        "POST", f"/api/v1/services/{app}/actions", {"action": "restore", "confirm": name, "snapshot_id": newest["id"]}
    )
    if ok(status == 200, f"{app} restore of {newest.get('short_id')} accepted ({answer.get('error', '')})"):
        job = wait_job(answer["job"]["id"])
        ok(job["state"] == "succeeded", f"{app} restored ({job['detail']})")
    files = on_machine(app, "ls -A /d")
    ok(".mu3lab-live-check-kept" in files, f"{app}: what the backup held is back")
    ok(".mu3lab-live-check-gone" not in files, f"{app}: what changed after the backup is gone")
    on_machine(app, "rm -f /d/.mu3lab-live-check-kept /d/.mu3lab-live-check-gone")
    time.sleep(20)
    check([app])


def homebox_members() -> set[str]:
    """The emails in HomeBox's shared inventory, asked on home's port (through the link when it runs elsewhere)."""
    key = read_runtime_env(Path("/srv/mu3lab/projects/homebox/.env")).get("HOMEBOX_MU3LAB_KEY", "")
    request = urllib.request.Request(
        "http://127.0.0.1:7745/api/v1/groups/members", headers={"Authorization": f"Bearer {key}"}
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return {str(member.get("email", "")).lower() for member in json.loads(response.read())}


def worker_said(text: str, since: str) -> bool:
    command = ["journalctl", "--user", "-u", "mu3lab-worker", "--since", since, "--no-pager"]
    return text in subprocess.run(command, capture_output=True, text=True).stdout


def person(action: str) -> None:
    installed = {
        service["id"] for service in call("GET", "/api/v1/services")[1]["services"] if service.get("compose_present")
    }
    if action == "add":
        since = time.strftime("%Y-%m-%d %H:%M:%S")
        for email in PEOPLE:
            status, answer = call("POST", "/api/v1/people", {"name": "Live Test", "email": email, "role": "member"})
            ok(status == 200, f"{email} added ({(answer.get('person') or {}).get('username') or answer})")
            if "homebox" in installed:
                wait_for(
                    f"HomeBox added {email} to the shared inventory", lambda email=email: email in homebox_members()
                )
        if "beaver-habits" in installed:
            wait_for(
                "Beaver Habits accounts match the household",
                lambda: worker_said("Beaver Habits accounts now match", since),
            )
        return
    for found in call("GET", "/api/v1/people")[1]["people"]:
        if found.get("email") in PEOPLE and found.get("active"):
            status, answer = call("POST", f"/api/v1/people/{found['username']}/deactivate", {})
            ok(status == 200, f"{found['username']} deactivated")


if __name__ == "__main__":
    verb, *rest = sys.argv[1:] or ["help"]
    actions = {
        "check": lambda: check(rest),
        "move": lambda: move(rest[0], rest[1:]),
        "backup": lambda: backup(rest),
        "restore": lambda: restore(rest[0]),
        "roundtrip": lambda: roundtrip(rest[0], rest[2:], Path(rest[1])),
        "person": lambda: person(rest[0]),
    }
    if verb not in actions:
        sys.exit(__doc__)
    actions[verb]()
    print("\n" + ("ALL PASSED" if not failures else f"{len(failures)} FAILED:\n  " + "\n  ".join(failures)))
    sys.exit(1 if failures else 0)
