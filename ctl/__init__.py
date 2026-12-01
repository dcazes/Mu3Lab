"""Mu3Lab's control plane: the dashboard's API, the background worker and the installer.

Only the programs that something outside Python starts by name sit at the top of ``ctl/``,
so their names never move:

- ``app``: the dashboard's API (``uvicorn ctl.app:app``, mu3lab-ctl.service)
- ``worker``: jobs and upkeep (``python -m ctl.worker``, mu3lab-worker.service)
- ``install``: the install steps behind ``install.sh``
- ``power``, ``power_wake``: turning Mu3Lab off and on (start.sh, stop.sh, mu3lab-wake.service)
- ``self_update``, ``update_guard``: Mu3Lab's own updates; an older version runs these by name
  from the newer checkout, so they must stay where they are

Everything else lives in a package by subject:

- ``api``: HTTP routes, request and response models, sign-in and CSRF checks
- ``tasks``: the durable job queue, locks, child processes and the audit history
- ``catalog``, ``manifest``: the app catalog (app.yaml), ports, routes and settings
- ``engine``, ``rules``, ``lifecycle``: installing, starting, updating and removing apps
- ``status``: what is running and healthy, logs and resource use
- ``store``: the SQLite database and encrypted secrets
- ``host``: this machine (runtime paths, Docker settings, subprocesses, privileges)
- ``household``: people, roles, Authentik and the vault
- ``ai``, ``chat``: model providers, local models, voice, chat apps and their tools
- ``home``, ``calendars``: the Home board and calendars
- ``backup``, ``drives``: backups and rebuilds; drives, shared folders and free space
- ``sharing``: sending files to people outside the household
- ``updates``: Mu3Lab's releases and the dashboard build
- ``integrations``, ``bootstrap``: app APIs Mu3Lab calls, and the installer's terminal

DEBUG: ``python3 -c "import ctl; print(ctl.__version__)"`` from the repository root.
"""

__version__ = "0.1.0"
