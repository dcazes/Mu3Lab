"""Typed contents of an app manifest (``apps/<id>/app.yaml``).

One manifest fully describes one app: what it is, how Mu3Lab reaches it, how
people sign in to it, which generated settings it needs, and which shared
rules (``ctl.rules``) apply to it. Every model forbids unknown keys, so a typo
in a manifest fails loudly instead of being ignored.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

APP_ID = re.compile(r"^[a-z0-9][a-z0-9-]{1,30}$")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
Port = Annotated[int, Field(ge=1, le=65535)]


def _https(url: HttpUrl) -> HttpUrl:
    if url.scheme != "https":
        raise ValueError("link must use HTTPS")
    return url


# Links people are sent to (app stores, project pages) must never be plain HTTP.
HttpsUrl = Annotated[HttpUrl, AfterValidator(_https)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- How Mu3Lab reaches the app on this computer --------------------------------------


class Health(Model):
    """A loopback probe that says the app is up."""

    kind: Literal["http", "tcp"] = "http"
    path: str = "/"
    port: Port | None = None  # defaults to service.local_port
    headers: dict[str, str] = Field(default_factory=dict)

    @field_validator("path")
    @classmethod
    def _absolute(cls, value: str) -> str:
        if not value.startswith("/"):
            raise ValueError("health path must start with /")
        return value


class ExtraPort(Model):
    """Another port the app's compose file publishes, beside ``local_port``.

    ``loopback`` ports are for this computer only (an extra route's upstream,
    MQTT, a health port). ``tailnet`` ports listen on this server's tailnet
    address only, for traffic HTTPS routes cannot carry, such as WebRTC media;
    the compose file binds them to ``${MU3LAB_TAILNET_IP}``. ``home`` ports
    listen on this server's home-network address only, for an app the owner
    keeps off the tailnet (Jellyfin, for the household's TVs); the compose file
    binds them to ``${MU3LAB_HOME_IP}``, and the app checks logins itself.
    """

    port: Port
    purpose: str
    protocol: Literal["tcp", "udp"] = "tcp"
    listen: Literal["loopback", "tailnet", "home"] = "loopback"


class ServiceSpec(Model):
    local_port: Port
    # Every other host port the compose file publishes; the catalog rejects any it does not list.
    extra_ports: tuple[ExtraPort, ...] = ()
    health: Health = Health()
    start_timeout_seconds: int = Field(default=120, ge=10, le=3600)
    stoppable: bool = True
    # Said in the Stop confirmation when stopping this app affects more than the app itself.
    stop_warning: str = ""
    uses_gpu: bool = False

    @model_validator(mode="after")
    def _distinct_ports(self) -> ServiceSpec:
        # A home-network port may reuse the loopback port number: they listen on different addresses.
        ports = [
            (self.local_port, "tcp", "loopback"),
            *((extra.port, extra.protocol, extra.listen) for extra in self.extra_ports),
        ]
        if len(ports) != len(set(ports)):
            raise ValueError("service ports must be distinct")
        if len([extra for extra in self.extra_ports if extra.listen == "home" and extra.protocol == "tcp"]) > 1:
            raise ValueError("an app has at most one home-network address (one tcp home port)")
        return self

    @property
    def home_port(self) -> int | None:
        """The port people open on the home network (``http://<home address>:<port>``), if the app has one."""
        return next(
            (extra.port for extra in self.extra_ports if extra.listen == "home" and extra.protocol == "tcp"), None
        )


# --- Private address (Tailscale Serve → Caddy → app) ------------------------------------


class BlockedPath(Model):
    path: str
    message: str
    status: int = 403


class TokenBypass(Model):
    """Requests carrying their own API token skip the Authentik gate (phone apps).

    An empty ``header`` means the app checks credentials on every request to
    ``path`` itself (Subsonic phone apps send them in the query string).
    """

    path: str
    header_prefix: str
    header: str = "Authorization"

    @model_validator(mode="after")
    def _prefix_needs_header(self) -> TokenBypass:
        if not self.header and self.header_prefix:
            raise ValueError("a token bypass without a header cannot have a header prefix")
        return self


class Redirect(Model):
    """Send a path elsewhere on the same address, e.g. away from an app's own password form."""

    path: str
    to: str
    status: Literal[301, 302, 307, 308] = 302


class UpstreamBasicAuth(Model):
    """Caddy signs in to the app with its own login once Authentik has admitted the visitor.

    Both values are the app's generated settings. The header is built when Caddy
    starts and reaches it as an environment value, never written into the Caddyfile.
    """

    user_env: str
    password_env: str


class Route(Model):
    https_port: Port  # Tailscale Serve port on the tailnet hostname
    caddy_port: Port = Field(ge=19460, le=19499)  # loopback Caddy listener
    # Required, so no app is published ungated by leaving it out (review A-L2).
    # open: plain proxy (the app signs people in itself, e.g. native OIDC).
    # gate: Authentik's outpost must admit the visitor first.
    # trusted_header: gate, then Caddy passes the verified username to the app.
    access: Literal["open", "gate", "trusted_header"]
    copy_identity_headers: tuple[str, ...] = ()
    trusted_header: str = "Remote-User"
    # What the trusted header carries: the Authentik username, or the email for
    # apps that identify people by email (Beaver Habits).
    trusted_value: Literal["username", "email"] = "username"
    token_bypass: TokenBypass | None = None
    blocked_paths: tuple[BlockedPath, ...] = ()
    redirects: tuple[Redirect, ...] = ()
    forwarded_host: Literal["host", "hostport"] = "hostport"
    # Who Authentik admits, through a gate or to an OIDC app: everyone in the household, or administrators only.
    audience: Literal["household", "operators"] = "household"
    upstream_basic_auth: UpstreamBasicAuth | None = None
    # The app forbids framing (X-Frame-Options) but is the household chat inside the
    # dashboard: let the dashboard, and only the dashboard, frame it. Only for apps that
    # send no Content-Security-Policy of their own, which this replaces.
    dashboard_frame: bool = False
    # Foundation routes (dashboard, Authentik, Vaultwarden) are hand-reviewed in
    # apps/ingress/Caddyfile; every other route is generated from its manifest.
    generated: bool = True


class ExtraRoute(Route):
    """Another private address for the same app, proxied to one of its loopback ``extra_ports``.

    For apps with more than one browser-facing part (LiveKit: the voice page,
    its signalling server and an admin page). The dashboard shows each as a
    link labelled ``label`` beside the app's main Open button.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,20}$")
    # Plain words: it also names the route's sign-in provider in Authentik.
    label: str = Field(pattern=r"^[A-Za-z0-9 .-]{1,40}$")
    local_port: Port
    # False for an address only programs use (LiveKit's signalling server): no link on the app's page.
    link: bool = True


# --- Sign-in --------------------------------------------------------------------------


class OidcEnv(Model):
    """Where the app reads its OIDC client settings."""

    client_id: str
    client_secret: str
    discovery_url: str = ""


class JsonLaunch(Model):
    """The app's login page starts sign-in with a JSON request that returns Authentik's address."""

    path: str
    body: dict[str, Any]  # "{origin}" in a string value becomes the app's private address
    # GET sends ``body`` as query parameters (ContextForge's /auth/sso/login).
    method: Literal["POST", "GET"] = "POST"
    url_key: tuple[str, ...]
    # Serve a same-origin page at the launch path that runs this POST in the
    # browser, for apps whose own login page would otherwise ask first.
    launcher: bool = False
    session_check_path: str = ""  # already signed in? then the launcher just opens the app


class FormLaunch(Model):
    """The app's sign-in page holds a small form that starts Authentik sign-in when submitted.

    Rails apps (Dawarich) need a POST carrying the page's own anti-forgery
    token, so a plain link cannot start sign-in. Mu3Lab serves a launch page
    that loads ``page``, submits the form whose action is ``action``, and the
    app then hands over to Authentik.
    """

    page: str = Field(pattern=r"^/[\w\-./]*$")
    action: str = Field(pattern=r"^/[\w\-./]*$")


class LinkLaunch(Model):
    """The app's sign-in page holds a link to Authentik carrying a one-time state the page just saved.

    Wallos builds that link afresh on each visit and remembers its state in the
    session, so Mu3Lab cannot link to Authentik itself. Mu3Lab serves a launch
    page that loads ``page`` and follows the link on it that leads to
    Authentik's authorize address on this server.
    """

    page: str = Field(pattern=r"^/[\w\-./]*$")


class FirstRunCheck(Model):
    """A JSON endpoint whose fields prove the app skipped its own first-run setup."""

    path: str
    expect: dict[str, Any]
    message: str


class RoleClaim(Model):
    """A claim naming the person's role in the app's own words, served as its own scope.

    The app requests the scope named ``claim`` (Audiobookshelf asks for its
    group claim by name) and receives the same-named claim.
    """

    claim: str = Field(pattern=r"^[a-z][a-z0-9_]{1,40}$")
    admin: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,40}$")  # for Mu3Lab operators
    user: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,40}$")  # for everyone else in the household
    multi: bool = True  # a list of one role, for apps that read a group list


class Oidc(Model):
    client_id: str
    redirect_paths: tuple[str, ...]
    role_claim: RoleClaim | None = None
    launch_path: str
    # Where Mu3Lab's sign-in check starts, when the launch path hands over to Authentik from the browser's
    # own scripts (which the check cannot run): the app's server-side sign-in address. Default: launch_path.
    check_path: str = ""
    # How a browser starts sign-in: follow redirects, POST JSON, submit a CSRF form, or follow a page's link.
    launch: Literal["redirect", "json_post", "csrf_form", "form_post", "link"] = "redirect"
    json_launch: JsonLaunch | None = None
    form_launch: FormLaunch | None = None
    link_launch: LinkLaunch | None = None
    env: OidcEnv
    first_run_checks: tuple[FirstRunCheck, ...] = ()
    initial_owner_env: str = ""  # env var holding the only username allowed on first sign-in
    # The app passes each person's Authentik access token on to ContextForge (LibreChat's tool calls).
    forwards_sign_in: bool = False

    @model_validator(mode="after")
    def _launch_details(self) -> Oidc:
        if (self.launch == "json_post") != (self.json_launch is not None):
            raise ValueError("json_post launch needs json_launch details, and only it may have them")
        if (self.launch == "form_post") != (self.form_launch is not None):
            raise ValueError("form_post launch needs form_launch details, and only it may have them")
        if (self.launch == "link") != (self.link_launch is not None):
            raise ValueError("link launch needs link_launch details, and only it may have them")
        return self


class SignIn(Model):
    # oidc: the app's own Authentik single sign-on.
    # gate: Authentik guards the address; the app keeps its own login (saved to the vault).
    # trusted_header: Authentik guards the address and tells the app who you are.
    # local: the app's own login, never Authentik-gated (Authentik, Vaultwarden).
    # none: nobody signs in (an API or an internal service).
    method: Literal["oidc", "gate", "trusted_header", "local", "none"]
    # The identity provider itself opens using the current shared sign-in session.
    session_provider: bool = False
    oidc: Oidc | None = None
    note: str = ""

    @model_validator(mode="after")
    def _oidc_details(self) -> SignIn:
        if self.session_provider and self.method != "local":
            raise ValueError("a session provider must use local sign-in")
        if (self.method == "oidc") != (self.oidc is not None):
            raise ValueError("sign_in.oidc is required for method oidc and forbidden otherwise")
        return self


class Account(Model):
    """How the app's first owner account comes to exist."""

    mode: Literal["none", "oidc_first_login", "trusted_header", "environment_bootstrap", "api_bootstrap"] = "none"
    needs_owner: bool = True  # False for an internal service account, rather than a person.
    user_action: str = ""
    # A generated login the person never sees, saved to their vault for Bitwarden to fill.
    save_login_to_vault: bool = False


# --- Generated settings -----------------------------------------------------------------


class Secret(Model):
    """A value generated once and then kept for the life of the app's data."""

    env: str
    kind: Literal["token", "base64", "hex", "fixed", "rsa_jwk", "argon2"] = "token"
    length: int = Field(default=36, ge=8, le=128)
    source_env: str = ""  # source secret for argon2, generated earlier
    value: str = ""  # for kind fixed: a non-secret default kept once chosen

    @field_validator("env")
    @classmethod
    def _env_name(cls, value: str) -> str:
        if not ENV_NAME.fullmatch(value):
            raise ValueError(f"invalid environment variable name {value!r}")
        return value


class ConfigField(Model):
    """A setting the owner may change from the dashboard."""

    key: str
    env: str
    type: Literal["string", "boolean", "integer", "enum", "secret"]
    label: str = ""
    default: str | bool | int | None = None
    # The default when the app runs its GPU build (service.uses_gpu and a docker-compose.<mode>.yml).
    gpu_default: str | bool | int | None = None
    required: bool = False
    options: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _defaults_are_options(self) -> ConfigField:
        if self.type == "enum":
            for value in (self.default, self.gpu_default):
                # A default naming a fact ({{country_code}}) is checked when it is rendered.
                if value is not None and "{{" not in str(value) and str(value) not in self.options:
                    raise ValueError(f"{self.key}: default {value!r} is not one of its options")
        return self


# --- Rules (shared behaviors; see ctl/rules) ---------------------------------------------


class RuleRef(Model):
    """One shared rule the app follows, with app-specific settings."""

    rule: str
    with_: dict[str, Any] = Field(default_factory=dict, alias="with")

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


# --- Chat -------------------------------------------------------------------------------


class Faq(Model):
    question: str
    answer: str


class Assistant(Model):
    title: str
    description: str
    # The app's own rules; ctl/ai/agent_context.py adds the rest of the assistant's context.
    instructions: str
    # What the main assistant brings here first when another installed app could do it too.
    first_for: str = Field(default="", max_length=120)
    # Who may use it: the whole household, or administrators only (an infrastructure app's
    # read-only assistant, which shows the whole server's people, sign-ins or backups).
    audience: Literal["household", "operators"] = "household"
    # Questions people ask about the app itself, answered without tools.
    faq: tuple[Faq, ...] = ()
    # Up to four suggested first questions, shown on a new chat with this assistant.
    starters: tuple[Annotated[str, Field(min_length=1, max_length=120)], ...] = Field(default=(), max_length=4)


class HomeWidgetKey(Model):
    """A key the widget needs that Mu3Lab cannot make itself (one only the app's own settings show).

    The person pastes it once in the widget's settings; Mu3Lab keeps it in its secret store and never
    shows it again."""

    label: str = Field(min_length=1, max_length=60)
    help: str = Field(min_length=1, max_length=240)


class HomeWidgetSpec(Model):
    """A Home board widget this app offers. ``apps/<id>/widgets.py`` reads its data: a function named
    after ``id`` (dashes as underscores) that takes a ``ctl.home.app_widgets.WidgetContext``."""

    id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    title: str = Field(min_length=1, max_length=40)
    description: str = Field(min_length=1, max_length=160)
    # Who may add it: the whole household, or administrators only (server-wide figures).
    audience: Literal["household", "operators"] = "household"
    # How often the board asks for new figures; Mu3Lab keeps an answer this long, so several
    # screens showing the same widget ask the app once.
    refresh_seconds: int = Field(default=300, ge=10, le=3600)
    # False for figures Mu3Lab keeps itself, which it can show while the app is stopped.
    needs_running: bool = True
    # Each person's own figures, read with their own key (their chat connector's, or ``key``).
    personal: bool = False
    key: HomeWidgetKey | None = None
    # Smallest and largest size, and the size it starts at: (columns of 12, rows).
    smallest: tuple[int, int] = (2, 2)
    largest: tuple[int, int] = (12, 8)
    start: tuple[int, int] = (4, 3)
    # How the dashboard draws it: figures and a list (the usual), or a view of its own, whose data
    # the reader returns under ``view`` (ctl/home/app_widgets.py).
    view: Literal["figures", "notes", "slideshow", "journal", "dreams", "budget", "player"] = "figures"
    # The ready-made pages it is on (ctl/home/home_board.py); left out: the one for its app's category.
    pages: tuple[Literal["today", "household", "media", "system"], ...] | None = None


class Chat(Model):
    assistant: Assistant | None = None
    connectors: tuple[str, ...] = ()  # folder names under apps/<id>/connectors/


class ModelRunner(Model):
    """For a model runner (capability ``model_runner``): which API Mu3Lab drives (ctl.ai.model_runners)."""

    engine: Literal["ollama_api"]


class CredentialField(Model):
    key: str
    env: str
    type: Literal["string", "secret"]
    label: str
    required: bool = True
    prefix: str = ""


class CredentialScript(Model):
    """A script, kept in the connector's folder, run inside the app to mint the connector's credential.

    The script prints ``MU3LAB_OUTPUT <key>=<value>`` lines; nothing else it
    prints is kept, so account details never reach a log.
    """

    service: str  # the app's compose service to run it in
    script: str  # file name inside the connector folder
    interpreter: tuple[str, ...]  # e.g. ["python", "manage.py", "shell"]; the script arrives on stdin
    # Pass the installing owner's username as the script's only argument, so it can
    # find the owner's account even after other household members become admins.
    owner_username: bool = False
    # Or the owner's email, for apps that identify people by email.
    owner_email: bool = False
    # Optional script, in the same folder and interpreter, that deletes the credential when the
    # connector is switched off. Only for credentials minted for Mu3Lab alone, never a phone's.
    revoke_script: str = ""


class ReviewedUpdate(Model):
    version: str
    folder: str
    release_url: HttpsUrl


class Connector(Model):
    """A reviewed chat connector (MCP server) for one app, in apps/<id>/connectors/<id>/."""

    id: str
    name: str
    preferred: bool = False
    provenance: Literal["official", "community", "mu3lab-adapter"]
    repository: HttpsUrl
    revision: str
    package: str = ""
    transport: Literal["streamable-http"] = "streamable-http"
    endpoint: HttpUrl
    local_health: HttpUrl
    credentials: tuple[CredentialField, ...] = ()
    provision: CredentialScript | None = None
    # Or Mu3Lab mints the credential itself, through the app's API with a login Mu3Lab already
    # holds (``connector_credentials`` in apps/<id>/hooks.py), when no script inside the app can.
    provision_hook: bool = False
    provision_note: str = ""
    review_note: str = ""
    secrets: tuple[Secret, ...] = ()
    # Shared Mu3Lab files copied into the connector's project, e.g. the generic adapter.
    include: tuple[str, ...] = ()
    reviewed: bool = False  # a review.yaml sits next to it: the tools ContextForge starts it with
    reviewed_update: ReviewedUpdate | None = None
    # The app serves MCP itself (``endpoint`` is the app's own service): no connector container
    # to build, start or stop, and the app joins mu3lab_mcp_upstream so ContextForge can reach it.
    builtin: bool = False
    # Fixed headers sent with every call besides the credential, e.g. X-Forwarded-Proto for an app
    # that redirects plain HTTP because it expects to sit behind an HTTPS proxy.
    headers: dict[str, str] = Field(default_factory=dict)
    # The app keeps each person's data private, so everyone gets their own key, connector copy and
    # ContextForge server rather than one shared assistant (ctl/chat/person_connectors.py). Its provision
    # script takes the person's username or email.
    per_person: bool = False

    @model_validator(mode="after")
    def _one_provisioner(self) -> Connector:
        if self.provision is not None and self.provision_hook:
            raise ValueError("a connector is provisioned by a script or by its app's hooks, not both")
        if (
            self.per_person
            and self.provision is not None
            and not (self.provision.owner_username or self.provision.owner_email)
        ):
            raise ValueError("a per-person connector's provision script must take the person's username or email")
        return self

    @property
    def auto_provision(self) -> bool:
        return self.provision is not None or self.provision_hook


# --- Phones -----------------------------------------------------------------------------


class MobileClient(Model):
    id: str
    name: str
    kind: Literal["native", "pwa", "web"]
    support: Literal["official", "community", "experimental"]
    platforms: tuple[Literal["ios", "android", "web"], ...]
    install: dict[Literal["ios", "android", "web"], HttpsUrl] = Field(default_factory=dict)
    homepage: HttpsUrl | None = None
    source: HttpsUrl | None = None
    setup: Literal["server_url", "pwa", "web", "api_token", "device_qr", "developer_mode"]
    summary: str
    caveat: str = ""
    fallback: bool = False
    steps: tuple[str, ...] = Field(min_length=1)


class Mobile(Model):
    primary: str
    clients: tuple[MobileClient, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _primary_declared(self) -> Mobile:
        ids = [client.id for client in self.clients]
        if len(ids) != len(set(ids)) or self.primary not in ids:
            raise ValueError("mobile client ids must be unique and include the primary")
        return self


# --- Working with other apps -----------------------------------------------------------


class Integration(Model):
    """Settings that depend on whether an app providing a capability is installed.

    ``env`` applies while a provider is installed; its values may read the
    provider's own settings as ``{{provider:<ENV>}}``. ``absent_env`` applies
    otherwise. Installing or removing the provider re-renders this app.
    """

    capability: str
    env: dict[str, str] = Field(default_factory=dict)
    absent_env: dict[str, str] = Field(default_factory=dict)

    @field_validator("env", "absent_env")
    @classmethod
    def _env_names(cls, value: dict[str, str]) -> dict[str, str]:
        bad = [name for name in value if not ENV_NAME.fullmatch(name)]
        if bad:
            raise ValueError(f"invalid environment variable names: {', '.join(bad)}")
        return value


# --- Backups ---------------------------------------------------------------------------


class BackupSpec(Model):
    """Whether the app's data folders are backed up.

    Leave an app out only when its data can be fetched again and holds nothing
    people made (downloaded AI models, caches); ``reason`` is shown to them.
    """

    include: bool = True
    reason: str = ""
    # Data folders (by name) left out because they are downloaded again (a map index); still removed on uninstall.
    skip: tuple[str, ...] = ()
    # Folders inside the app's data (under the data root, like ``romm/redis``) the app builds
    # again by itself. Live databases (their dumps are saved) and Redis, Valkey and RabbitMQ folders
    # are left out without being listed (``ctl.backup.database_dumps``). ``*`` stands for any one folder.
    ignore: tuple[Annotated[str, Field(pattern=r"^[a-z0-9-]+(/[A-Za-z0-9._*-]+)+$")], ...] = ()


# --- Media libraries -------------------------------------------------------------------


class MediaFolder(Model):
    """A library under the media root (``/srv/mu3lab/media/<name>``) that people fill themselves.

    Compose files mount it as ``${MU3LAB_MEDIA_<NAME>}``. Uninstall never deletes
    it. Backups hold every library as one ``media`` source, apart from any app,
    and Nextcloud shows each one as a shared folder. An app with media offers
    ``media_folders``, so Nextcloud re-renders when such an app comes or goes.
    """

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    purpose: str
    # Who sees it in Nextcloud: everyone, or Mu3Lab administrators only (Nextcloud's admin group).
    audience: Literal["everyone", "operators"] = "everyone"

    @property
    def env(self) -> str:
        return "MU3LAB_MEDIA_" + self.name.upper().replace("-", "_")

    @property
    def title(self) -> str:
        """What people call the library: "add-torrents" is "Add torrents"."""
        return self.name.replace("-", " ").capitalize()


# --- Machines ---------------------------------------------------------------------------


class Placement(Model):
    """Where an app may run when Mu3Lab has more than one machine (docs/multi-machine-plan.md §6)."""

    # "home": only on the home machine (sign-in, the vault, backups, what everything else calls).
    # Tier foundation is always home whatever this says: read ``AppManifest.home_only``.
    machine: Literal["home", "any"] = "any"
    # Apps that must run on the same machine as this one (they share a private network or files).
    # The relation is symmetric: the catalog adds the reverse side, and a move moves the whole group.
    with_apps: tuple[str, ...] = ()
    # Shown in the move dialog when moving changes something people notice.
    move_note: str = ""
    # The app shows the media libraries on its own machine (as shared folders), so a library that moves
    # away from that machine disappears from it; the move dialog says so.
    shows_media: bool = False

    @field_validator("with_apps")
    @classmethod
    def _app_ids(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        bad = [app_id for app_id in value if not APP_ID.fullmatch(app_id)]
        if bad:
            raise ValueError(f"with_apps holds app ids, not {', '.join(bad)}")
        return value


# --- Display ---------------------------------------------------------------------------


class Ui(Model):
    available: bool = True
    label: str = "Open"  # the dashboard's button text for opening the app
    path: str = ""
    unavailable_reason: str = ""
    # Compose services worth naming on the app's page, by service name (Dawarich's Photon).
    parts: dict[str, str] = Field(default_factory=dict)


# --- The manifest -----------------------------------------------------------------------


class LibrarySpec(Model):
    """A big folder of people's own files inside the app's data (Immich's photos), which Settings >
    Storage can move to another drive (ctl/drives/libraries.py). Media libraries (``media:``) move
    the same way without being listed here."""

    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    title: str  # what people call it: "Photos and videos"
    # Its folder inside the app's data folder (``data_dir``), for example "library".
    path: str = Field(pattern=r"^[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$")


class ImportSpec(Model):
    """Data a person can bring in from another service (ctl/imports): an export they made there,
    which they put in their Nextcloud and the app's hooks read (``AppHooks.run_import``)."""

    id: str = Field(pattern=r"^[a-z0-9-]+$", max_length=40)
    title: str  # the service it comes from: "Google Photos"
    summary: str  # what arrives, and where
    # How to make the export there, one step each.
    how: tuple[str, ...]
    # The export's files: zip archives.
    accepts: Literal["zip"] = "zip"


class Guests(Model):
    """This app may be given to people outside the household (ctl/household/guests.py).

    Opt-in per app, for apps where a new sign-in sees nothing private: a guest signs in through
    Authentik like anyone, and the app makes them an ordinary account of their own.
    """

    # What a guest sees once signed in, shown when an administrator ticks the app for them.
    sees: str


class AppManifest(Model):
    id: str
    name: str
    # foundation: installed by ./install.sh. core: installed by core setup.
    # optional: the owner installs and removes it from the dashboard.
    tier: Literal["foundation", "core", "optional"]
    group: Literal["apps", "ai", "infrastructure"]
    # Where Apps > Discover lists the app; the dashboard names and orders these (lib/services.ts).
    category: Literal["finance", "home", "media", "documents", "places", "knowledge", "automation", "ai", "system"]
    # Apps that only work together (Home's stacks, e.g. Torrenting); the dashboard names and
    # orders these (lib/services.ts) and shows how many of each stack are running.
    stack: Literal["streaming", "torrenting", "chat", "voice"] | None = None
    tagline: str
    summary: str
    version: str  # the maintainer-approved release; image digests live in docker-compose.yml
    upstream: str  # GitHub owner/repo for release notes
    # Image tags that do not simply hold the release number, by Compose service, for newer releases
    # each server finds itself (ctl/lifecycle/upstream.py): "{version}" is the number, "*" a build
    # counter whose highest value wins, e.g. LinuxServer's "{version}-ls*".
    upstream_tags: dict[str, str] = Field(default_factory=dict)
    capabilities: tuple[str, ...] = ()
    # A helper for one Home widget (e.g. "camera"): not listed in Apps or Discover. The widget's
    # setup installs it, and Mu3Lab starts it while the widget is in use and stops it after.
    serves_widget: str = ""
    # Widgets it adds to the Home board's "Add widget" list while it is installed.
    widgets: tuple[HomeWidgetSpec, ...] = ()
    depends_on: tuple[str, ...] = ()
    data_dir: str = ""  # folder under /srv/mu3lab/data; defaults to the app id
    media: tuple[MediaFolder, ...] = ()
    libraries: tuple[LibrarySpec, ...] = ()
    backup: BackupSpec = BackupSpec()
    placement: Placement = Placement()
    service: ServiceSpec
    route: Route | None = None
    # More private addresses, each with its own tailnet port, Caddy listener and access rule.
    extra_routes: tuple[ExtraRoute, ...] = ()
    sign_in: SignIn
    guests: Guests | None = None
    imports: tuple[ImportSpec, ...] = ()
    account: Account = Account()
    secrets: tuple[Secret, ...] = ()
    env: dict[str, str | dict[str, Any] | list[Any]] = Field(default_factory=dict)
    # Values assigned instead of ``env``'s while the app runs that build (a docker-compose.<mode>.yml,
    # ctl/host/compute.py), e.g. Immich converting videos on the NVIDIA card. Each name also has its CPU
    # value in ``env``, so switching back to the CPU build puts it back.
    build_env: dict[str, dict[str, str]] = Field(default_factory=dict)
    configuration: tuple[ConfigField, ...] = ()
    integrates_with: tuple[Integration, ...] = ()
    rules: tuple[RuleRef, ...] = ()
    chat: Chat = Chat()
    model_runner: ModelRunner | None = None
    mobile: Mobile | None = None
    ui: Ui = Ui()
    resource_guidance: str = ""
    setup_action: str = ""

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not APP_ID.fullmatch(value):
            raise ValueError("app id must be lowercase letters, digits and hyphens")
        return value

    @field_validator("env")
    @classmethod
    def _env_names(cls, value: dict[str, Any]) -> dict[str, Any]:
        bad = [name for name in value if not ENV_NAME.fullmatch(name)]
        if bad:
            raise ValueError(f"invalid environment variable names: {', '.join(bad)}")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> AppManifest:
        for mode, values in self.build_env.items():
            if mode == "cpu" or not self.service.uses_gpu:
                raise ValueError("build_env is for the GPU builds of an app that uses the GPU")
            missing = sorted(set(values) - set(self.env))
            if missing:
                raise ValueError(f"build_env {mode}: give {', '.join(missing)} a CPU value in env too")
        if any(extra.listen == "home" for extra in self.service.extra_ports):
            # Nothing guards the home network but the app's own login.
            if self.sign_in.method != "local":
                raise ValueError("an app on the home network signs people in itself (sign_in.method local)")
            # Its tailnet address, if it has one, is Authentik's to guard first (Seerr): the app's
            # own login then follows, the same at home and on the tailnet.
            if self.route is not None and not self.gated:
                raise ValueError("an app on the home network has a tailnet route only behind Authentik's gate")
            if self.extra_routes:
                raise ValueError("an app on the home network has at most one tailnet route")
        if len({item.id for item in self.imports}) != len(self.imports):
            raise ValueError("import ids must be unique")
        if self.guests is not None and (
            self.route is None
            or self.route.audience != "household"
            or self.sign_in.method not in {"oidc", "gate", "trusted_header"}
            or any(extra.listen == "home" for extra in self.service.extra_ports)
            or "chat" in self.capabilities
        ):
            # A guest must be stopped by Authentik at the app's own address, like everyone else.
            raise ValueError("guests need a household tailnet route signed in through Authentik")
        if self.sign_in.method in {"gate", "trusted_header"} and (self.route is None or self.route.access == "open"):
            raise ValueError("gated sign-in needs a route whose access is gate or trusted_header")
        if self.route and self.route.access == "trusted_header" and self.sign_in.method != "trusted_header":
            raise ValueError("a trusted_header route needs trusted_header sign-in")
        for route in (self.route, *self.extra_routes):
            if route and route.upstream_basic_auth and route.access == "open":
                # The login it adds would be handed to anyone who reached the address.
                raise ValueError("upstream_basic_auth needs a route Authentik guards")
        if self.extra_routes:
            if self.route is None:
                raise ValueError("extra_routes need a main route")
            names = [route.name for route in self.extra_routes]
            if len(names) != len(set(names)):
                raise ValueError("extra route names must be unique")
            routes = (self.route, *self.extra_routes)
            for field in ("https_port", "caddy_port"):
                ports = [getattr(route, field) for route in routes]
                if len(ports) != len(set(ports)):
                    raise ValueError(f"each route needs its own {field}")
            upstreams = [self.service.local_port, *(route.local_port for route in self.extra_routes)]
            if len(upstreams) != len(set(upstreams)):
                raise ValueError("each route needs its own local_port")
            loopback = {extra.port for extra in self.service.extra_ports if extra.listen == "loopback"}
            for route in self.extra_routes:
                if route.local_port not in loopback:
                    raise ValueError(
                        f"extra route {route.name!r} needs its local_port in service.extra_ports (loopback)"
                    )
                if route.access == "trusted_header":
                    # One app, one trusted identity header: only its main route may carry it.
                    raise ValueError("an extra route cannot use trusted_header access")
        secret_names = [secret.env for secret in self.secrets]
        if len(secret_names) != len(set(secret_names)):
            raise ValueError("secret env names must be unique")
        clash = set(secret_names) & set(self.env)
        if clash:
            raise ValueError(f"env values may not overwrite generated secrets: {', '.join(sorted(clash))}")
        if ("model_runner" in self.capabilities) != (self.model_runner is not None):
            raise ValueError("a model runner (capability model_runner) declares model_runner.engine, and only it")
        if self.id in self.placement.with_apps:
            raise ValueError("placement.with_apps lists other apps, not the app itself")
        if (
            self.tier == "foundation"
            and self.placement.machine != "home"
            and "machine" in self.placement.model_fields_set
        ):
            raise ValueError("a foundation app stays on the home machine (placement.machine home)")
        return self

    @property
    def data_folder(self) -> str:
        return self.data_dir or self.id

    @property
    def gated(self) -> bool:
        """Authentik admits people at the tailnet address first (gate or trusted_header).

        Usually the same as ``sign_in.method`` gate or trusted_header; an app on the home network
        keeps its own login (``local``) and may still be gated on the tailnet.
        """
        return self.route is not None and self.route.access in {"gate", "trusted_header"}

    @property
    def removable(self) -> bool:
        return self.tier == "optional"

    @property
    def home_only(self) -> bool:
        """It never leaves the home machine.

        Foundation apps (Caddy, Authentik, Vaultwarden) are what make a machine the home machine, so
        their tier says it without each manifest repeating it; other apps say ``placement.machine``.
        """
        return self.tier == "foundation" or self.placement.machine == "home"
