from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, ClassVar
from urllib.parse import urlparse
from uuid import UUID

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from opik_mcp.error_kinds import ErrorKind

# Workspace name used when none is configured — mirrors the Opik Python SDK
# (`OPIK_WORKSPACE_DEFAULT_NAME = "default"`). Correct for local/OSS, which has
# exactly one workspace by this name.
#
# On cloud it is NOT rejected, despite `default` being refused on the session /
# OAuth consent paths (`RemoteAuthService.isDefaultWorkspace`). The API-key path
# goes to react-service, which reads it as "this account's default workspace" —
# verified live: `Comet-Workspace: default` and the account's own default name
# return the identical project set. So the fallback works, but it silently picks
# a workspace rather than the named one a user may have meant.
DEFAULT_WORKSPACE = "default"

# Config-snippet placeholders users paste without filling in. `${…}` is the
# VS Code / shell form (`${input:OPIK_WORKSPACE}`), `<…>` is the one our own
# README uses (`<your-workspace>`), plus the mustache and Windows forms.
#
# This is not cosmetic. The workspace name is sent verbatim as `Comet-Workspace`
# on every data call, so an unfilled placeholder cannot resolve to a workspace
# the caller can reach. Analytics found ~41 such installs within a day of the
# identity change shipping, all of them failing against opaque upstream errors.
_TEMPLATE_WRAPPERS = (("${", "}"), ("<", ">"), ("{{", "}}"), ("%", "%"))

# Bare, unbraced shell forms: `$OPIK_WORKSPACE` and the Kubernetes `$(VAR)`.
# UPPERCASE is required and is the whole point of the pattern. Workspace names
# are unconstrained — opik-backend enforces no charset, length or reserved list
# beyond `default`, and `$` is a legal URI sub-delim, so `$acme` is a name
# somebody can be using today. Matching every `$`-prefixed value would turn that
# working install into a hard failure on every tool call. An env-var-shaped name
# is the narrow case worth catching; anything else is left alone.
_BARE_SHELL_VAR = re.compile(r"^\$(?:[A-Z_][A-Z0-9_]*|\([A-Z_][A-Z0-9_]*\))$")


def looks_unsubstituted(value: str) -> bool:
    """True for an obviously unfilled config placeholder.

    Two rules. A value that both opens and closes with a wrapper pair
    (``${…}``, ``<…>``, ``{{…}}``, ``%…%``), and an env-var-shaped bare shell
    reference (``$OPIK_WORKSPACE``, ``$(OPIK_WORKSPACE)``), which has no closing
    marker to match on.

    Deliberately narrow: a false positive breaks an install that works today,
    which is far worse than missing an exotic shape. Workspace names carry no
    charset restriction anywhere in the product, so both rules are written to
    leave anything plausibly real alone — see ``_BARE_SHELL_VAR``.
    """
    candidate = value.strip()
    if _BARE_SHELL_VAR.match(candidate):
        # `$OPIK_WORKSPACE` / `$(OPIK_WORKSPACE)` — never expanded. The braced
        # `${…}` form is covered by the wrapper rule below.
        return True
    return any(
        len(candidate) > len(open_) + len(close)
        and candidate.startswith(open_)
        and candidate.endswith(close)
        for open_, close in _TEMPLATE_WRAPPERS
    )


# Cloud-Comet hostnames. Strict equality (matching the opik SDK) — ``staging.
# comet.com`` / ``enterprise.example.com`` count as self-hosted so dashboards
# don't mix prod-cloud failures with on-prem ones.
_CLOUD_HOSTS: frozenset[str] = frozenset({"www.comet.com", "comet.com"})
# Loopback hostnames a developer points at for a docker-compose / local-dev stack.
_LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1"})


class MissingConfigError(RuntimeError):
    """Raised when a call is attempted without the required env vars.

    Deterministic and classifiable (the server is missing api_key/workspace),
    so it buckets as ``validation`` rather than ``unknown`` — it's a malformed
    setup the user can fix, not an unexpected fault.
    """

    error_kind: ClassVar[ErrorKind] = "validation"
    http_status: ClassVar[int | None] = 400


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False, populate_by_name=True)

    opik_api_key: str | None = None
    # Workspace name. OPIK_WORKSPACE is the primary env var (matches the Opik
    # SDK and opik-mcp's OPIK_ convention); COMET_WORKSPACE is a deprecated
    # backward-compat fallback. Kept ``str | None`` (not defaulted) so the
    # analytics `has_workspace` flag still reflects whether the user set one;
    # the "default" fallback is applied at the resolve sites, not here.
    comet_workspace: str | None = Field(
        default=None,
        validation_alias=AliasChoices("opik_workspace", "comet_workspace"),
    )
    # Optional workspace UUID. Stamped into analytics events as
    # `workspace_id` when set so BI can JOIN on a stable identifier instead
    # of the workspace name (which is mutable). Unset means the field is
    # omitted from events; a future iteration can resolve it from the
    # backend at startup.
    comet_workspace_id: str | None = None
    comet_url_override: str = "https://www.comet.com"

    # Optional override for the Opik REST base. If unset, derived from
    # comet_url_override + "/opik/api". Set this for non-standard deployments
    # where Opik lives on a different host or path than the Comet UI.
    opik_url: str | None = None

    # Default project hint surfaced to the LLM via the instructions blob.
    # Tools remain stateless — the LLM is responsible for passing
    # `project_name` on each call. Unset = no hint, LLM must discover or ask.
    # We use names (not UUIDs) to match the Opik Python/TS SDKs, which expose
    # only `project_name` on every write path. The backend's write DTOs treat
    # `project_id` as READ_ONLY on traces/spans.
    opik_default_project_name: str | None = None

    # OAuth Authorization Server URL — advertised as ``authorization_servers``
    # in ``/.well-known/oauth-protected-resource`` per RFC 9728. The MCP host
    # follows this URL to discover the AS metadata and run the OAuth dance.
    # Required for hosts to bootstrap OAuth; unset = discovery doc unavailable.
    opik_mcp_as_url: str | None = None

    # Canonical public URI of this resource server — advertised as
    # ``resource`` in the protected-resource metadata. Typically the public
    # ingress URL where MCP hosts reach this opik-mcp instance.
    opik_mcp_resource_uri: str | None = None

    # Timeout for the one-shot OAuth token introspection (POST /opik/auth-oauth)
    # used to resolve the authorized workspace name for the per-session
    # ``initialize`` instructions blob. Bounded so a slow/unreachable backend
    # cannot stall the MCP handshake — the call fails soft (the blob falls back
    # to the static workspace), so a short ceiling is safe.
    opik_mcp_oauth_introspect_timeout_s: float = 5.0

    # How long a "valid" answer from that introspection is trusted before the
    # next request on the same OAuth bearer asks opik-backend again (OPIK-8252).
    # Bounds two things at once: the backend load added by validating every
    # request, and the window in which a token that expired or was revoked is
    # still forwarded (it then meets the backend's own 401 and the entry is
    # dropped, so the window ends on the first failing call). When the backend
    # reports ``expires_at`` the entry is capped at that instant regardless.
    opik_mcp_oauth_validation_cache_ttl_s: float = 30.0

    opik_mcp_log_level: str = "INFO"
    opik_mcp_transport: str = "stdio"
    opik_mcp_host: str = "127.0.0.1"
    opik_mcp_port: int = 8080

    # HTTP path the streamable-MCP transport is mounted at (default "/mcp").
    # The advertised resource URI and the served path must be the same string,
    # so when fronted by a path-prefix proxy that can't rewrite (e.g. an ALB
    # routing /opik/api/v1/mcp straight to this Service), set this to that full
    # path — matching OPIK_MCP_RESOURCE_URI's path.
    opik_mcp_http_path: str = "/mcp"

    # DNS-rebinding protection for the streamable HTTP transport (the MCP SDK's
    # production-recommended posture; Bearer auth is the primary control, this
    # is defense-in-depth). ON by default. The default allow-lists cover only
    # localhost — when hosted behind a public host, add it to
    # OPIK_MCP_ALLOWED_HOSTS (e.g. "dev.comet.com,dev.comet.com:*"). Browser MCP
    # clients (e.g. claude.ai) also need their Origin in OPIK_MCP_ALLOWED_ORIGINS;
    # CLI/desktop clients send no Origin and are unaffected. Env values may be a
    # comma-separated string. Disable only as a deliberate per-env trade-off.
    opik_mcp_dns_rebinding_protection: bool = True
    # Comma-separated (str, not list, so a plain Helm env value works — a
    # list[str] field would be JSON-decoded by pydantic-settings). Read via the
    # allowed_hosts_list / allowed_origins_list properties.
    opik_mcp_allowed_hosts: str = "127.0.0.1:*,localhost:*,[::1]:*"
    opik_mcp_allowed_origins: str = "http://127.0.0.1:*,http://localhost:*,http://[::1]:*"

    opik_mcp_reload: bool = False

    @field_validator("opik_mcp_http_path", mode="before")
    @classmethod
    def _require_leading_slash(cls, v: Any) -> Any:
        # Starlette routes must be absolute; fail loudly at startup rather than
        # mount the transport at a path no client can reach.
        if isinstance(v, str) and v and not v.startswith("/"):
            raise ValueError(f"OPIK_MCP_HTTP_PATH must start with '/': got {v!r}")
        return v

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [h.strip() for h in self.opik_mcp_allowed_hosts.split(",") if h.strip()]

    @property
    def allowed_origins_list(self) -> list[str]:
        return [o.strip() for o in self.opik_mcp_allowed_origins.split(",") if o.strip()]

    @field_validator("comet_workspace_id", mode="before")
    @classmethod
    def _validate_workspace_uuid(cls, v: Any) -> Any:
        # Loud at startup beats silently mis-stamping every event with a
        # garbage workspace id — see comment on the field.
        if v is None or v == "":
            return None
        try:
            UUID(str(v))
        except ValueError as e:
            raise ValueError(
                f"COMET_WORKSPACE_ID={v!r} is not a valid UUID; "
                "set it to the workspace UUID or leave it unset"
            ) from e
        return str(v)

    # Analytics / telemetry
    opik_mcp_analytics_enabled: bool = True
    opik_mcp_analytics_url: str = "https://stats.comet.com/notify/event/"
    opik_mcp_analytics_environment: str = "prod"
    opik_mcp_analytics_connect_timeout_s: float = 5.0
    opik_mcp_analytics_total_timeout_s: float = 10.0
    # Propagated as `event_properties.source`. The comet-stats receiver uses
    # this to mark `on_prem=False` and skip IP enrichment; matches the
    # `OLLIE_SOURCE` convention (codepanels injects `comet.com` at deploy
    # time for ollie-assist). Defaulting to `comet.com` reflects that
    # opik-mcp Phase 1 ships as a cloud-Comet client. On-prem installs
    # should override to "" (omit the field) or to their own domain.
    opik_mcp_analytics_source: str = "comet.com"
    # The feedback tool delivers through the analytics endpoint, so it is
    # advertised only when analytics is on too. This switch hides it alone.
    opik_mcp_feedback_enabled: bool = True

    # Sentry error tracking. Separate from analytics on purpose: analytics
    # ships low-cardinality buckets to the BI funnel; Sentry ships stack
    # traces for the bugs that need a human. Users can opt out of either
    # one independently (mirrors the opik SDK's `sentry_enable` flag).
    opik_mcp_sentry_enabled: bool = True

    # Hardcoded DSN for the opik-mcp Sentry project. Public ingest key, not
    # a secret — it identifies the destination project, never grants reads.
    #
    # ``ClassVar`` is deliberate: it tells pydantic-settings to treat this
    # as a class-level constant and skip env-binding. Without it, anyone
    # could redirect their (or a coworker's) crash reports to an
    # attacker-controlled Sentry project by setting ``OPIK_MCP_SENTRY_DSN``.
    # The only supported opt-out is ``OPIK_MCP_SENTRY_ENABLED=false``.
    opik_mcp_sentry_dsn: ClassVar[str] = (
        "https://0b191296a0c2e1369da34e7d8fa85322@o168229.ingest.us.sentry.io/4511450607910912"
    )

    # Tool-call tracing (``tool_tracing.py``): one Opik trace per tool call, with
    # no input or output. On when the key is set. It is not OPIK_API_KEY, so the
    # traces can go to a different workspace than the data the tools read.
    opik_mcp_api_key: str | None = None
    opik_mcp_workspace: str | None = None
    opik_mcp_tracing_url: str = "https://www.comet.com/opik/api"
    opik_mcp_project_name: str = "opik-mcp"
    # Every tool then requires an ``intent`` argument, which the trace keeps.
    opik_mcp_intent: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


#: Where an error that needs a setup change points: the local server's settings,
#: the hosted server's setup, and picking the workspace.
DOCS_LOCAL_SERVER = "https://www.comet.com/docs/opik/mcp-server/advanced-setup#local-server"
DOCS_HOSTED_SERVER = "https://www.comet.com/docs/opik/mcp-server/advanced-setup#hosted-server"
DOCS_WORKSPACE = (
    "https://www.comet.com/docs/opik/mcp-server/faq"
    "#it-sees-no-data-or-data-from-the-wrong-workspace"
)


def unfilled_workspace_error(value: str, source: str) -> MissingConfigError:
    """The one message for an unfilled workspace, wherever it is noticed.

    Every call into Opik reaches the backend with a ``Comet-Workspace`` header
    resolved by ``client.base.resolve_opik_config``; this is the wording it
    raises so the message does not depend on which tool the user called.
    """
    return MissingConfigError(
        f"{source} is {value!r}, which looks like a config placeholder that was "
        "never filled in. Set it to your workspace name — the segment in your "
        "Opik URL after /opik/, e.g. https://www.comet.com/opik/acme-ai/... -> acme-ai. "
        f"See {DOCS_WORKSPACE}"
    )


# Named for the error message. Pydantic resolves the alias for us and does not
# report which spelling matched, so name both rather than guess wrong.
WORKSPACE_ENV_VARS = "OPIK_WORKSPACE (or COMET_WORKSPACE)"


def opik_rest_base(settings: Settings) -> str | None:
    """Resolve Opik's REST API base URL from settings, or ``None`` if unconfigured.

    Single source of truth for the rule: an explicit ``OPIK_URL`` override wins;
    otherwise derive from ``COMET_URL_OVERRIDE + "/opik/api"``. Shared by
    ``resolve_opik_config`` (which treats ``None`` as a fatal misconfig) and
    ``identity.oauth.introspect_oauth_token`` (which treats ``None`` as "skip,
    fall back to the static workspace"), so both agree on where Opik lives.
    """
    if settings.opik_url:
        return settings.opik_url.rstrip("/")
    if settings.comet_url_override:
        return f"{settings.comet_url_override.rstrip('/')}/opik/api"
    return None


def installation_type(settings: Settings) -> str:
    """Classify the Opik destination as ``cloud`` / ``local`` / ``self-hosted``.

    Mirrors the opik SDK's taxonomy (``opik.environment.get_installation_type``)
    so dashboards across opik-mcp and opik share tag values. Lives here (a leaf
    module) so both ``error_tracking`` (Sentry tag) and ``analytics.boot_props``
    (BI) can use it without an import cycle.

    Precedence: ``opik_url`` (explicit Opik base) wins; otherwise derive from
    ``comet_url_override`` (combined with ``/opik/api`` elsewhere). An empty
    config falls through to ``self-hosted`` rather than guessing ``cloud`` — a
    misconfigured install is closer to a custom deploy than to prod-Comet.
    """
    raw = settings.opik_url or settings.comet_url_override or ""
    if not raw:
        return "self-hosted"
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    host = (parsed.hostname or "").lower()
    if host in _CLOUD_HOSTS:
        return "cloud"
    if host in _LOCAL_HOSTS:
        return "local"
    return "self-hosted"
