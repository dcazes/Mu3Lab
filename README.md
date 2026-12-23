<p align="center">
  <img src="docs/images/banner.svg" alt="Mu3Lab: a private home cloud with app-aware AI, on your own computer" width="100%">
</p>

# Mu3Lab

Mu3Lab turns a Linux computer into a private home cloud for your household: photos, files, films, music, recipes, budgets, passwords and an AI that can work with all of it. One installer sets everything up. After that, you run it from a web dashboard on your phone or computer, without editing configuration files.

Mu3Lab installs, connects, updates and backs up well-known open-source apps. Each app keeps its own screens and features.

> [!NOTE]
> Mu3Lab is in active development and has no tagged release yet. This README describes the code on `main`; not every app and hardware combination has been tested on a fresh install.

**Contents:** [What you get](#what-you-get) · [Apps](#apps) · [Dashboard](#the-dashboard) · [AI and chat](#ai-chat-and-voice) · [Household](#household-guests-and-sharing) · [Backups](#backups-and-storage) · [Several computers](#several-computers) · [How it works](#how-it-works) · [Requirements](#requirements) · [Install](#install) · [Good to know](#good-to-know-first) · [Updates and removal](#updates-turning-off-and-removal) · [Documentation](#documentation)

## What you get

- **Private by default.** Your devices reach everything over [Tailscale](https://tailscale.com), on private HTTPS addresses. You open no router ports.
- **One sign-in.** One account opens the dashboard and the apps that support it. Logins for the rest are saved to your own password vault, ready for Bitwarden to fill.
- **Apps on demand.** Install from a catalog of 39 apps, with download and disk estimates first. Start, stop, update, back up, repair and remove them from the dashboard.
- **A Home page you arrange.** Over 25 widgets plus one for most apps, ready-made pages, and themes.
- **AI that knows your apps.** Chat has an assistant per app, using outside AI providers or models on your own computer. You can also talk to it.
- **Automations.** Eleven ready-made ones, from filing receipts to a morning brief, and n8n for building your own.
- **Encrypted backups.** On a schedule, with one-button restore.
- **More than one computer.** Run apps on a second computer that sleeps when idle and wakes when needed.

## Apps

**Always installed**

| App | What it does |
| --- | --- |
| Caddy | Private HTTPS addresses for every app |
| Authentik | The one sign-in |
| Vaultwarden | Password vault for the Bitwarden apps |
| LibreChat | AI chat, with an assistant for each of your apps |
| ContextForge | Decides which app tools the assistants may use |
| LiteLLM | One gateway to every AI model |
| FreeLLMAPI | Pools free outside AI providers |
| Ollama | Runs AI models on your own computer |

**Optional** (✓ = has an AI chat assistant)

| | App | What it does | AI |
| --- | --- | --- | :---: |
| **Photos and media** | Immich | Photo and video backup from your phone | ✓ |
| | Jellyfin | Your own films and TV | ✓ |
| | Seerr | Ask for films and shows to watch | |
| | Navidrome | Your own music streaming | ✓ |
| | Audiobookshelf | Audiobooks and podcasts | ✓ |
| | RomM | Retro games, playable in the browser | ✓ |
| | qBittorrent | Downloads straight into your libraries, with an optional VPN | ✓ |
| | Sonarr, Radarr, Prowlarr | Follow shows, find films, manage torrent sites | |
| | Cleanuparr | Replaces stuck downloads | |
| **Files and documents** | Nextcloud | Files, calendars and contacts | ✓ |
| | Paperless-ngx | Searchable archive of scanned paperwork | ✓ |
| | Outline | Household wiki and notes | ✓ |
| **Home** | Mealie | Recipes, meal plans and shopping lists | ✓ |
| | Grocy | Pantry stock, shopping lists and chores | ✓ |
| | HomeBox | What you own, where it is, and its receipts | |
| | Baby Buddy | Baby feeding, sleep and diaper tracker | ✓ |
| | Beaver Habits | Daily habits and streaks | ✓ |
| | go2rtc | Live view of your front-door camera | |
| **Money** | Actual Budget | Envelope budgeting | ✓ |
| | Wallos | Subscriptions and what they cost | |
| **Places** | AdventureLog | Travel journal and trip planner | ✓ |
| | Dawarich | Your private location history | ✓ |
| **AI and search** | Speaches | Private speech-to-text and text-to-speech | |
| | LiveKit | Talk to your assistant by voice | |
| | SearXNG | Private web search for the assistants | |
| | Firecrawl | Turns web pages into text AI can read | ✓ |
| | SurfSense | AI research with cited sources | |
| **Tools** | n8n | Build automations that connect your apps | |
| | Kopia backups | Scheduled, encrypted backups | ✓ |

Every app is defined in its own folder under [`apps/`](apps), starting from its `app.yaml`.

## The dashboard

- **Home:** each person arranges their own widgets: weather, calendar, notes and journals, stocks, timers, camera, thermostat, budget, what's playing and more. Ready-made pages (Today, Household, Media, Computers) fill themselves from the apps you have. Widgets open on their last figures, say how old they are and which computer they run on, and keep showing them while that computer sleeps. A shared household page is there too.
- **Apps:** everything installed and everything you could install, with each app's health, updates, backups and phone apps.
- **Calendar:** one calendar per person, as a month or a list. It syncs with Nextcloud, and keeps working while Nextcloud is off or not installed.
- **People:** the household, guests, and files shared with people outside.
- **Automations:** Photo inbox, Bills, Renewals, Warranties, Morning brief, Meals, Ready to watch, Away mode, Journal review, Photo trips and Focus log. Each runs as the person who switched it on, and asks first unless told otherwise.
- **Appearance:** seven themes in light and dark, with your own accent colour, card style, spacing and text size.
- **On your phone:** add it to the home screen like an app and get notifications.

## AI, chat and voice

<p align="center">
  <img src="docs/images/chat-tools.svg" alt="Each app's assistant in LibreChat calls that app's virtual server in ContextForge, which forwards to the app's connector and then the app." width="100%">
</p>

Chat opens with the **Mu3Lab** assistant. It knows which apps you have and how they work, and points you to the right app's assistant for anything that needs your data.

- **Your data stays yours.** In apps with private accounts (photos, files, documents, travel, location, habits), each person's assistant acts as that person only. Shared apps, such as recipes and pantry, give everyone the same assistant.
- **You choose the tools.** Assistants reach apps only through [ContextForge](https://github.com/IBM/mcp-context-forge), where administrators pick each assistant's tools and see who called what.
- **You choose where AI runs.** Use outside providers, local models through Ollama, or switch to **Local only**. Local only covers Mu3Lab's AI requests; it doesn't stop web searches, downloads or an app's own outside connections.
- **Voice.** With LiveKit and Speaches installed, you can talk to the same assistants. Voice says what it will change and waits for your yes.

> [!IMPORTANT]
> In chat, tools that change app data run **without a separate approval step**. Turn off any you don't want in ContextForge.

## Household, guests and sharing

- **Members and administrators.** Invite people with a one-time link. Administrators manage apps, people and backups.
- **Guests.** Give someone outside the household their own account in Immich, Navidrome or Audiobookshelf, for a set time. They never see the dashboard, chat or vault.
- **File sharing.** Send Nextcloud files and folders to people outside over Tailscale, or collect files from them.
- **Moving in.** Import Google Photos into Immich, and Google Drive or Dropbox into Nextcloud, from the exports those services give you.
- **Moving out.** Export everything a person has as a zip, delete them from every app, and bring them back later from that export.

## Backups and storage

- **Scheduled backups** with [Kopia](https://kopia.io), from every 6 hours to weekly. They are encrypted, and cover Mu3Lab's settings, every app's data and the media libraries. Apps keep running meanwhile.
- **Restore** an app from its page; if a restore fails, the previous data is put back. App updates back up the app first.
- **Recovery sheet.** Save or print it and keep it somewhere else: without its password, backups can't be opened on a new computer.
- **Storage.** Put backups and big libraries on other drives, share folders with chosen people, and see what uses the space. Old app versions are cleared automatically.

> [!WARNING]
> Backups start on the same drive as your data. In **Settings → Backups**, move them to another drive or keep a second copy on another of your computers. Otherwise a failed drive loses both.

## Several computers

**Settings → Machines → Add a machine** gives you a command to run on another computer. Then choose which computer each app runs on, and move apps between them.

- One computer is **home**: it keeps the dashboard, sign-in, vault and backups. You can make another computer home later.
- An idle computer can sleep. Opening one of its apps offers a button that wakes it (Wake-on-LAN, so it must be on your home network).

Only computers in your household should join. If other people's devices are on your tailnet, read [Tailnet access rules](docs/tailnet-policy.md) first.

## How it works

<p align="center">
  <img src="docs/images/architecture.svg" alt="Devices connect through Tailscale to Caddy and Authentik. The Mu3Lab dashboard manages the apps. Chat reaches app tools through ContextForge and AI models through LiteLLM." width="100%">
</p>

Every request arrives through Tailscale, and Caddy sends it to the right app, with Authentik handling sign-in. Two background services run Mu3Lab itself: the control plane (Python, FastAPI), which serves the dashboard (React), and a worker that does the installing, updating and backing up. Each app runs in its own Docker Compose project, with its image pinned to an exact version. All data lives under `/srv/mu3lab`.

## Requirements

- An **x86-64** computer (Intel or AMD) with Ubuntu 22.04+, Debian 12+ or a version based on them, such as Linux Mint. ARM, including Raspberry Pi, isn't supported, and neither are Windows and macOS.
- A Linux account with `sudo` rights, an internet connection and a [Tailscale](https://tailscale.com) account.
- `git`, `curl`, `tar` and `sha256sum`.
- Enough memory and disk for the apps you choose. The dashboard shows estimates before each install.
- Optional: an NVIDIA graphics card with working drivers, for faster local AI and video.

## Install

<p align="center">
  <img src="docs/images/setup-flow.svg" alt="Setup steps: run the installer, create your account, approve in Tailscale, core apps start, sign in, follow Home's checklist." width="100%">
</p>

Run these as your normal user, not with `sudo`:

```bash
git clone https://github.com/dcazes/Mu3Lab.git
cd Mu3Lab
./install.sh
```

The installer asks for your computer password, then your name, email and a new Mu3Lab password, and walks you through Tailscale. Once you sign in, the AI apps keep downloading in the background while Home's checklist guides you through the rest.

If setup stops, fix what it names and run `./install.sh` again: it carries on where it stopped. Keep the `Mu3Lab` folder where it is, because the services run from it. The [user guide](docs/user-guide.md) explains every step.

## Good to know first

- **It changes the computer.** Setup may install or upgrade Docker and restart it, which affects other containers. It adds the Bitwarden extension to Chrome, Chromium and Brave through a browser policy, so they may say *Managed by your organization*. A dedicated computer is best.
- **It's for a household you trust.** Mu3Lab's services control Docker, which is as powerful as root on this computer. It isn't built to keep hostile users or apps apart.
- **You look after it.** There is no outside support or cloud copy. Set up backups before you rely on it.

## Updates, turning off and removal

- **Mu3Lab itself:** run `git pull`, then `./install.sh`. Installs from a tagged release can update from **Settings → Updates & power** instead.
- **Apps:** updates show up in the dashboard, and each one backs up the app first.
- **Turning it off:** **Turn off Mu3Lab** in the menu under your name stops everything except a small wake page with a button that turns it back on. In a terminal, use `./stop.sh` and `./start.sh`.
- **Removing it:** preview with `./uninstall.sh --dry-run`. `./uninstall.sh` deletes `/srv/mu3lab`, **including backups kept there, saved passwords and media**, so copy what you need first. Adding `--everything` also removes Docker (with any other containers), Tailscale and NVIDIA container support.

## Documentation

| Document | What it covers |
| --- | --- |
| [User guide](docs/user-guide.md) | Setup, daily use, backups and removal, in plain language |
| [Backups and recovery](docs/backup-recovery.md) | What is backed up, restoring, and recovering onto a new computer |
| [Tailnet access rules](docs/tailnet-policy.md) | Limiting who can reach your computers over Tailscale |
| [Architecture](docs/architecture.md) | How the installer, apps, sign-in, jobs, AI and backups work, with links to the code |
| [Chat connectors](docs/chat-connectors.md) | How assistants reach apps, and adding a connector |
| [Several computers](docs/multi-machine-plan.md) | The design behind running apps across computers |
| [App updates](docs/app-updates.md) | How app versions are checked and applied |
| [Development](docs/development.md) | Working on Mu3Lab and running its checks |

## License

Mu3Lab is licensed under [AGPL-3.0-or-later](LICENSE). The apps it installs keep their own licenses.
