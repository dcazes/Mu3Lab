/*
 * Mu3Lab architecture model (C4), written in the Structurizr DSL.
 *
 * WHAT:  The intended shape of Mu3Lab: who uses it, the processes and apps it runs,
 *        and the parts of the control service and how they depend on each other.
 * WHY:   docs/architecture.md explains the design in prose; this model draws it, and
 *        `make architecture-check` compares the control-service parts below against the
 *        real code using graphify's map, so the drawing cannot quietly drift.
 * VIEW:  `make architecture` serves the diagrams at http://localhost:5180
 * CHECK: `make architecture-check` (needs `graphify update .` first)
 *
 * Each control-service component lists the files it owns in its "code" property
 * (comma-separated patterns, matched against repo paths; * also matches /).
 * Relationships between those components should match the code's own imports and
 * calls: the check lists dependencies the model is missing and ones the code no
 * longer has.
 */
workspace "Mu3Lab" "A private home cloud: household apps, sign-in, passwords, AI chat and backups on one server." {

    model {
        admin = person "Administrator" "Installs Mu3Lab, manages apps, people, storage and backups."
        member = person "Household member" "Uses the household apps, chat and their own files."
        guest = person "Outside guest" "Someone outside the household who opens Nextcloud links sent over Tailscale."

        tailscale = softwareSystem "Tailscale" "Private network, HTTPS certificates and machine sharing." "External"
        providers = softwareSystem "Inference providers" "Hosted AI model APIs reached through FreeLLMAPI." "External"
        registries = softwareSystem "GitHub and image registries" "Mu3Lab releases and app container images." "External"
        bitwarden = softwareSystem "Bitwarden clients" "Browser extension and phone apps that fill logins from Vaultwarden." "External"

        mu3lab = softwareSystem "Mu3Lab" "Runs the household's apps on one server and makes them work as one home cloud." {

            ingress = container "Ingress" "Takes Tailscale Serve traffic on host loopback and routes it to each app's port, with forward-auth gates." "Caddy" "Infrastructure"
            authentik = container "Authentik" "The one sign-in: household identities, groups, OIDC for apps, invitation links." "Authentik" "Foundation"
            vaultwarden = container "Vaultwarden" "Password vault; every generated app login lands in its person's vault." "Vaultwarden" "Foundation"

            dashboard = container "Dashboard" "Installable web app: Home board, apps, people, chat, settings." "TypeScript, React, Vite" "Web" {
                properties {
                    "code" "dashboard/src/*"
                }
            }

            ctl = container "Control service" "One Python package run as two user services: mu3lab-ctl (API) and mu3lab-worker (jobs and upkeep)." "Python 3.13, FastAPI" {

                api = component "Control API" "HTTP routes for the dashboard: authenticates Caddy's identity headers, checks roles and CSRF, queues work." "FastAPI" {
                    properties {
                        "code" "ctl/api/*,ctl/app.py"
                    }
                }
                jobs = component "Worker and jobs" "Durable jobs with leases, locks, process tracking, cancellation and the upkeep loops." "Python" {
                    properties {
                        "code" "ctl/worker.py,ctl/jobs.py,ctl/job_guard.py,ctl/job_processes.py,ctl/install_batches.py,ctl/resource_locks.py,ctl/history.py,ctl/actions.py,ctl/control_state.py"
                    }
                }
                catalog = component "App catalog" "Loads and validates every app.yaml; ports, routes and typed app settings." "Pydantic" "Shared" {
                    properties {
                        "code" "ctl/manifest/*,ctl/registry.py,ctl/platform_apps.py,ctl/app_settings.py,ctl/app_sizes.py,ctl/service_config.py,ctl/routes.py,ctl/ports.py"
                    }
                }
                engine = component "App engine" "Renders Compose projects, installs, starts, updates, restores and removes apps; reusable rules and per-app hooks." "Python, Docker Compose" {
                    properties {
                        "code" "ctl/engine/*,ctl/rules/*,ctl/lifecycle/*,ctl/service_ops.py,ctl/service_state.py,ctl/provisioning.py,ctl/core_setup.py,ctl/core_wiring.py,ctl/compute.py,ctl/servarr.py,ctl/download_manager.py,ctl/image_downloads.py,ctl/image_fetch.py,ctl/update_downloads.py,ctl/update_guard.py"
                    }
                }
                apphooks = component "App hooks and connectors" "Trusted per-app code: setup hooks, widgets and connector provisioning under apps/." "Python, JavaScript, Ruby" {
                    properties {
                        "code" "apps/*"
                    }
                }
                status = component "Status and health" "Observes containers, routes and sign-in; projects the six app states; logs and resource use." "Python" {
                    properties {
                        "code" "ctl/status/*,ctl/setup_checks.py,ctl/preflight.py,ctl/resource_usage.py,ctl/logs.py,ctl/dismissals.py"
                    }
                }
                store = component "State store" "SQLite with migrations, plus Fernet-encrypted scoped secrets." "SQLite, Fernet" "Shared" {
                    properties {
                        "code" "ctl/store/*,ctl/secrets.py,ctl/secret_file.py"
                    }
                }
                identity = component "Identity and access" "People, roles and revocation holds in Authentik; vault setup and login sync; browser extension policies." "Python" {
                    properties {
                        "code" "ctl/identity.py,ctl/access.py,ctl/people.py,ctl/authentik_blueprints.py,ctl/integrations/authentik.py,ctl/integrations/vaultwarden/*,ctl/vault_setup.py,ctl/vault_sync.py,ctl/browser_extension.py,ctl/recovery_sheet.py"
                    }
                }
                ai = component "AI and chat" "Model providers and local models, chat apps and assistants, ContextForge tools, voice." "Python" {
                    properties {
                        "code" "ctl/chat_*,ctl/contextforge*,ctl/mcp_*,ctl/local_models.py,ctl/model_fit.py,ctl/model_runners.py,ctl/provider_*,ctl/freellmapi_admin.py,ctl/librechat_ops.py,ctl/lobehub_ops.py,ctl/openwebui_ops.py,ctl/integrations/litellm.py,ctl/integrations/lobehub.py,ctl/integrations/librechat.py,ctl/integrations/openwebui*,ctl/agent_context.py,ctl/person_connectors.py,ctl/voice_*"
                    }
                }
                home = component "Home board" "Per-person widget boards, household board, search, cameras and thermostat." "Python" {
                    properties {
                        "code" "ctl/home_*,ctl/app_widgets.py,ctl/widget_fields.py,ctl/appearance.py,ctl/camera.py,ctl/thermostat.py"
                    }
                }
                calendar = component "Calendars" "Owner-scoped local calendars or Nextcloud CalDAV, and the calendar tools for chat." "Python" {
                    properties {
                        "code" "ctl/local_calendar.py,ctl/nextcloud_calendar.py,ctl/calendar_tools.py"
                    }
                }
                backups = component "Backups and storage" "Kopia schedule and hooks, hot database dumps, drives and shared folders, disk cleanup." "Python" {
                    properties {
                        "code" "ctl/backups.py,ctl/backup_*,ctl/database_dumps.py,ctl/platform_backup.py,ctl/storage.py,ctl/disk_cleanup.py"
                    }
                }
                sharing = component "Outside sharing" "Nextcloud links for people outside the household, delivered as Tailscale machine shares." "Python" {
                    properties {
                        "code" "ctl/outside_sharing.py,ctl/nextcloud_shares.py,ctl/tailscale_share.py,ctl/tailnet_relay.py"
                    }
                }
                updates = component "Updates and releases" "Mu3Lab's own tagged releases, self-update, rebuild and the dashboard build." "Python" {
                    properties {
                        "code" "ctl/releases.py,ctl/platform_releases.py,ctl/self_update.py,ctl/rebuild.py,ctl/dashboard_build.py"
                    }
                }
                host = component "Host and platform" "Runtime paths, Docker daemon settings, host facts, power and wake, subprocess limits, toolchain." "Python" "Shared" {
                    properties {
                        "code" "ctl/runtime.py,ctl/docker_config.py,ctl/hostinfo.py,ctl/power.py,ctl/power_wake.py,ctl/process.py,ctl/privilege.py,ctl/toolchain.py,ctl/bootstrap_state.py,ctl/__init__.py,ctl/integrations/__init__.py"
                    }
                }
                installer = component "Installer" "The ordered check-and-fix install steps behind install.sh, and its terminal prompts." "Python" {
                    properties {
                        "code" "ctl/install.py,ctl/bootstrap/*"
                    }
                }
            }

            db = container "State database" "mu3lab.db and secrets.key under /srv/mu3lab/state." "SQLite" "Database"
            docker = container "Docker Engine" "Runs every app as a Compose project on shared and private networks." "Docker" "Infrastructure"

            litellm = container "LiteLLM" "The one model endpoint for every chat app and assistant." "LiteLLM" "Core"
            freellmapi = container "FreeLLMAPI" "Routes requests to hosted inference providers." "FreeLLMAPI" "Core"
            ollama = container "Ollama" "Local chat and embedding models." "Ollama" "Core"
            contextforge = container "ContextForge" "The front door between chat and every app's MCP connector." "IBM ContextForge" "Core"
            chats = container "Chat apps" "Open WebUI, LobeChat and LibreChat." "" "Core"
            voice = container "Voice" "Speaches speech models and the LiveKit voice agent." "Speaches, LiveKit" "Optional"
            connectors = container "App connectors" "One MCP server per app, speaking to that app's own API." "MCP" "Optional"
            apps = container "Household apps" "Nextcloud, Immich, Jellyfin, Actual Budget, Outline, Paperless and the rest of the catalog." "" "Optional"
            kopia = container "Kopia server" "Encrypted, scheduled snapshots of app data and Mu3Lab's state." "Kopia" "Optional"
            relay = container "Tailnet relay" "Lets containers reach the server's own private HTTPS name." "Go" "Infrastructure" {
                properties {
                    "code" "platform/tailnet-relay/*"
                }
            }
            calendartools = container "Calendar tools" "MCP server giving chat the household calendars." "Python" "Infrastructure" {
                properties {
                    "code" "platform/calendar-tools/*"
                }
            }
        }

        # People and outside systems
        admin -> dashboard "Manages apps, people, storage and backups" "HTTPS over Tailscale"
        member -> dashboard "Opens Home, chat and their apps" "HTTPS over Tailscale"
        member -> chats "Chats with assistants" "HTTPS over Tailscale"
        member -> apps "Uses" "HTTPS over Tailscale"
        guest -> apps "Opens shared Nextcloud links" "Tailscale machine share"
        member -> bitwarden "Fills logins with"
        bitwarden -> vaultwarden "Syncs the vault from" "HTTPS"
        tailscale -> ingress "Forwards private HTTPS to" "Tailscale Serve"
        ingress -> authentik "Checks sign-in with" "Forward auth"
        ingress -> dashboard "Serves"
        ingress -> apps "Routes to"

        # Control service and its parts
        dashboard -> api "Reads snapshots and sends changes to" "JSON over HTTPS"
        api -> jobs "Queues work for"
        api -> status "Reads observations from"
        api -> identity "Manages people through"
        api -> ai "Configures chat and models through"
        api -> home "Serves boards from"
        api -> calendar "Serves calendars from"
        api -> backups "Runs backups and storage through"
        api -> sharing "Shares files through"
        jobs -> engine "Runs installs, updates and restores with"
        engine -> apphooks "Loads app-specific hooks from" "importlib" "Runtime"
        engine -> docker "Starts and stops Compose projects on" "docker compose"
        engine -> registries "Downloads images from" "HTTPS"
        status -> docker "Observes containers on"
        store -> db "Reads and writes" "SQLite"
        identity -> authentik "Creates people and invitations in" "Authentik API"
        identity -> vaultwarden "Saves logins to" "Bitwarden CLI"
        ai -> litellm "Configures models and keys in"
        ai -> contextforge "Registers app connectors in"
        ai -> chats "Sets up assistants in"
        sharing -> tailscale "Invites guests' machines through" "Tailscale API"
        sharing -> apps "Creates Nextcloud links in" "Nextcloud API"
        backups -> kopia "Schedules snapshots in" "Kopia API"
        updates -> registries "Checks Mu3Lab releases on" "GitHub"
        installer -> engine "Installs the core apps with"
        installer -> tailscale "Joins the server to"

        # Dependencies graphify found in the code (10+ direct links each). They are
        # drawn as "Uses" until someone writes what each one is for; pairs that point
        # both ways are tangles worth untying.
        apphooks -> engine "Uses"
        apphooks -> home "Builds widgets with"
        apphooks -> ai "Uses"
        apphooks -> identity "Uses"
        engine -> jobs "Reports progress and checks cancellation through"
        engine -> ai "Wires chat assistants and connectors through"
        engine -> identity "Registers sign-in and saves logins through"
        engine -> backups "Uses"
        engine -> status "Uses"
        api -> engine "Uses"
        ai -> jobs "Uses"
        ai -> engine "Uses"
        ai -> identity "Uses"
        installer -> jobs "Queues the core apps with"
        installer -> identity "Sets up the owner's sign-in and vault with"
        installer -> updates "Uses"
        backups -> jobs "Uses"
        backups -> engine "Uses"
        status -> engine "Uses"
        status -> jobs "Uses"
        status -> backups "Uses"
        jobs -> status "Uses"
        jobs -> backups "Uses"
        jobs -> ai "Uses"
        identity -> jobs "Uses"
        identity -> ai "Uses"
        identity -> engine "Uses"
        calendar -> ai "Uses"
        calendar -> jobs "Uses"
        updates -> installer "Uses"
        updates -> jobs "Uses"
        updates -> backups "Uses"
        home -> ai "Uses"

        # Known places where a shared layer depends on a part above it (drawn red).
        catalog -> engine "Reaches up into" "" "Reaches up"
        catalog -> jobs "Reaches up into" "" "Reaches up"
        catalog -> ai "Reaches up into" "" "Reaches up"
        host -> jobs "Reaches up into" "" "Reaches up"
        host -> status "Reaches up into" "" "Reaches up"
        host -> installer "Reaches up into" "" "Reaches up"
        host -> engine "Reaches up into" "" "Reaches up"
        store -> ai "Reaches up into" "" "Reaches up"

        # AI path
        chats -> litellm "Asks models through" "OpenAI API"
        chats -> contextforge "Calls app tools through" "MCP"
        voice -> litellm "Asks models through" "OpenAI API"
        litellm -> freellmapi "Hosted models through"
        litellm -> ollama "Local models through"
        freellmapi -> providers "Calls" "HTTPS"
        contextforge -> connectors "Forwards tool calls to" "MCP"
        contextforge -> calendartools "Forwards calendar tool calls to" "MCP"
        connectors -> apps "Calls each app's API"
        kopia -> apps "Snapshots data of"
        apps -> relay "Fetch sign-in metadata through"
        relay -> tailscale "Forwards to"
    }

    views {
        systemContext mu3lab "Context" "Who uses Mu3Lab and what it relies on." {
            include *
            autoLayout lr
        }

        container mu3lab "Containers" "The processes and apps running on the server." {
            include *
            autoLayout lr
        }

        component ctl "ControlService" "The parts of the control service and how they depend on each other. Grey parts are shared layers every part may use; red dashed arrows are places a shared layer reaches up." {
            include "element.type==Component"
            autoLayout tb 150 150
        }

        component ctl "ControlServiceOutside" "What each part of the control service talks to outside it." {
            include *
            exclude "relationship.tag==Reaches up"
            exclude "element.type==Component -> element.type==Component"
            autoLayout lr
        }

        styles {
            element "Element" {
                shape roundedbox
                background #ffffff
                color #1f2328
                stroke #8c959f
            }
            element "Person" {
                shape person
                background #0b5cad
                color #ffffff
                stroke #0b5cad
            }
            element "Software System" {
                background #1f6feb
                color #ffffff
            }
            element "External" {
                background #6e7781
                color #ffffff
                stroke #57606a
            }
            element "Container" {
                background #ddf4ff
                stroke #54aeff
            }
            element "Foundation" {
                background #fff8c5
                stroke #d4a72c
            }
            element "Core" {
                background #dafbe1
                stroke #4ac26b
            }
            element "Optional" {
                background #f6f8fa
                stroke #8c959f
            }
            element "Database" {
                shape cylinder
            }
            element "Web" {
                shape webbrowser
            }
            element "Component" {
                background #eef6ff
                stroke #54aeff
            }
            element "Shared" {
                background #f6f8fa
                stroke #8c959f
            }
            relationship "Reaches up" {
                color #cf222e
                style dashed
            }
            relationship "Runtime" {
                style dotted
            }
        }
    }

    configuration {
        scope softwaresystem
    }
}
