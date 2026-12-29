# hosted-auth

## Purpose

hosted-auth is the HTTP app the Docker image serves. It checks the bearer on
each request, validates OAuth tokens against opik-backend, serves the OAuth
discovery documents and records who the caller is. Open it to learn what a host
sees when a token is missing, expired or an API key, and where to change that.

## What it does now

### Two kinds of bearer

Every request to the MCP path needs `Authorization: Bearer <token>`. A token
that starts with `OAUTH_ACCESS_TOKEN_PREFIX` (in `src/opik_mcp/identity/context.py`)
is an OAuth token. Any other bearer is an API key.

| | OAuth token | API key |
|---|---|---|
| Checked by opik-mcp | Introspected on every request, with a short cache | `GET /v1/private/auth/workspace` on every request, with the same cache |
| Forwarded to opik-backend | The full `Authorization` header | The full `Authorization` header |
| Workspace | Taken from the token by opik-backend; an inbound `Comet-Workspace` header is forwarded and checked against it | The inbound `Comet-Workspace` header, else `OPIK_WORKSPACE` (or `COMET_WORKSPACE`), else `default` |
| Dead credential | HTTP 401 `invalid_token`, so the host refreshes. A backend 401 on a data call first comes back as a tool error inside HTTP 200; the retry gets the 401 | HTTP 401 `invalid_token`; a key refused only inside the cache window first comes back as a tool error that says to check `OPIK_API_KEY` and `OPIK_WORKSPACE` |

Whether a hosted API-key call should fall back to `OPIK_WORKSPACE` is an open
question in [runtime](../runtime/design-doc.md#credential-and-workspace).

### What a host gets back

- Health, discovery and OAuth-flow paths need no auth, including anything
  under `/.well-known/` or `/mcp/.well-known/` (`_is_unauth_path`).
- Unless `OPIK_MCP_AUTH=none`, a missing header, a scheme other than `Bearer` or an empty token gets 401
  `{"error": "unauthorized"}`.
- An OAuth token that opik-backend calls dead gets 401 `invalid_token`, and
  nothing is forwarded. Hosts run the `refresh_token` grant on this code.
- Both 401s carry a `WWW-Authenticate` challenge whose `resource_metadata`
  is the protected-resource URL at the host root of `OPIK_MCP_RESOURCE_URI`,
  or the relative path when that is unset (`_resource_metadata_url`). The served
  app always sends it. A URL under the resource path would hit the auth middleware (#139).
- An API key opik-backend answers 401 for gets the same 401 `invalid_token`,
  and nothing runs: not `initialize`, not `tools/list`, not any tool. Tools that never call the backend (`send_feedback`,
  `read_skill`, `schema`) would otherwise answer any string. The check sends the
  workspace data calls will use, since opik-backend answers a missing one with
  403 before it looks at the key. Its 403 (a real key outside that workspace,
  as `{"code": 403, "message": …}`) is let through; each data call is refused.
  A 403 with any other body, such as a firewall page, is a refusal.
  Any other 4xx from the check (a 429, an oversized header) is a refusal too.
- A bearer of either kind that opik-backend could not check (a 5xx, a timeout,
  no REST base) gets 503 `temporarily_unavailable` with `Retry-After` and no
  challenge, so the host retries instead of re-authenticating. Nothing runs. A
  bearer accepted within the cache window keeps working.
- A bearer that cannot be sent as a header gets the `invalid_token` 401.
- `/.well-known/oauth-protected-resource` serves the RFC 9728 document. The
  paths in `_PROXIED_OAUTH_PATHS` are proxied to `OPIK_MCP_AS_URL`. Both
  answer 503 when that setting is unset.
- `/health/ready` sends a HEAD to `COMET_URL_OVERRIDE` (the default Comet URL if empty).
  With `OPIK_MCP_AUTH=none` it asks the Opik backend instead.
  A 5xx, a timeout or a network error is not ready; a malformed URL is a 500 on purpose.

### No auth, for open-source Opik

`OPIK_MCP_AUTH=none` is the mode the open-source Opik stack runs. Its backend
has no auth, so a request without `Authorization` is served and forwarded
without one; a request that carries a bearer takes the usual path. Any other
scheme, such as Basic from a proxy in front of Opik, counts as no credentials.
Each tool call uses the credentials of its own request, never the handshake's.

- Access is the same as the open-source REST API: anyone who can reach the
  server reaches the data.
- It refuses to start next to `OPIK_MCP_AS_URL`, so a copied value cannot open
  an OAuth deployment.
- It refuses to start with `OPIK_API_KEY` set, so no anonymous caller acts
  with the server's key.
- Links use `OPIK_MCP_PUBLIC_UI_URL` when set. Otherwise they use the address
  the request came in on: `X-Forwarded-Host` or `Host`, `X-Forwarded-Proto`,
  and `X-Forwarded-Prefix` for a Helm `rootPath` (`request_ui_base`). A value
  that is not a plain host or path is dropped. `OPIK_URL` is an in-cluster
  address no user can open.
- The Host check is off unless `OPIK_MCP_ALLOWED_HOSTS` is set, because users
  reach an install on addresses it cannot know (a LAN IP, any domain). The
  Origin check (`OPIK_MCP_ALLOWED_ORIGINS`) turns on and off with it.

### OAuth validation and refresh

- The cache in `src/opik_mcp/identity/store.py` is checked first. A miss
  posts the inbound header to `/opik/auth-oauth` under the Opik REST base
  (`introspect_oauth_token` in `src/opik_mcp/identity/oauth.py`).
- 200 is valid and 401 is invalid. Anything else (no REST base, network
  error, timeout, another status, a body that is not a JSON object) is
  unknown: the request gets the 503 above, nothing is cached, and a WARNING
  names the cause. A 403 or 404 is unknown and not a refusal of the token: it
  means the REST base does not lead to opik-backend, which refreshing cannot fix.
- A valid answer is cached for `OPIK_MCP_OAUTH_VALIDATION_CACHE_TTL_S`, never
  past `expires_at` minus `EXPIRY_SKEW_MARGIN_S`. A cached token whose
  `expires_at` has passed gets 401 without a backend call.
- A `resource` that differs from `OPIK_MCP_RESOURCE_URI` is logged and served.
- A backend 401 on a data call made with an OAuth token runs
  `note_backend_401` in `src/opik_mcp/client/errors/__init__.py`. It drops the cached
  validation, and the tool error (`OAUTH_TOKEN_EXPIRED_HINT`) tells the model
  to retry. The retry gets the `invalid_token` 401 and the host refreshes.

### Workspace name and caller identity

opik-mcp never chooses an OAuth call's workspace. opik-backend rejects a forwarded
header that does not match the token (`McpOAuthService.verifyWorkspaceHeaderMatchesToken`,
per the comment on `inbound_workspace`). The introspected name is display-only
(`resolved_workspace_name`); its precedence is in [tool-surface](../tool-surface/design-doc.md).

Caller identity feeds analytics and never decides access. The rule is in
`caller_identity_with_outcome` (`src/opik_mcp/identity/caller.py`): an OAuth
token uses what introspection stored for it, an inbound API key is a miss, and
stdio resolves the install's own key through `src/opik_mcp/identity/account.py`
on cloud Comet only.

### Refusal log

Every refused request writes one warning to the `opik_mcp.refusals` logger:
`refused reason=<reason> client=<address> peer=<address> user_agent="<…>"`.
It never carries the credential or the refused value. `client` is the last
`X-Forwarded-For` entry, the one the nearest proxy appended; `peer` is the
socket address. Reasons:

- An auth rejection, under the same bucket as the analytics event
  (`missing_header`, `token_rejected`, …).
- `unsafe_path`: an id holding a dot-segment, a control character or a URL
  scheme, or a path `_checked_url` refuses. A real client never sends one.
- `not_uuid`: an id that is not a UUID but reads as a name, such as a mistyped one.
  Both id reasons also cover ids refused before any backend call: a write's
  `target_id`, a `project_id` and a malformed `opik://` id.
- `credential_unchecked`: an API key or OAuth token refused with the 503 above.
  It has no analytics event, because the caller did nothing wrong.
- `feedback_rate_limited`: a caller over its feedback limit.

The log is for alerting on probing; the analytics event stays for BI.

## How it works

```
host -> AuthRejectionMiddleware -> BearerAuthMiddleware
        (shape check, OAuth validation, ContextVars set)
     -> MCP session manager -> session task
     -> install_request_auth_rebinding (ContextVars from this request)
     -> tool -> resolve_opik_config -> OpikClient -> opik-backend
```

- Assembly of the app and settings: `build_app` in `src/opik_mcp/server/app/factory.py`,
  the OAuth and HTTP fields of `Settings` in `src/opik_mcp/config.py`.
- Order of checks and the 401 bodies: `BearerAuthMiddleware.dispatch`.
- Validation and the cache: `_validate_oauth_bearer`, then the two modules above.
- A new proxied OAuth path: `_PROXIED_OAUTH_PATHS`.

Boundaries: [runtime](../runtime/design-doc.md) owns the outbound client and
`resolve_opik_config`, [analytics](../analytics/design-doc.md) the rejection
event and identity fields, [release](../release/design-doc.md) the image and
chart, [tool-surface](../tool-surface/design-doc.md) the instructions and links.

## Decisions

- opik-mcp mints no tokens and keeps no session store; opik-backend mints them. No ADR yet (OPIK-8497).
- API keys are checked before any tool runs, because some tools never reach
  opik-backend's auth filter. A key that could not be checked is refused, as
  those tools would answer it. That includes a missing REST base: no call could
  reach Opik then either. An accepted key is cached like an OAuth token.
  OAuth tokens are introspected because the MCP authorization spec requires a
  401 for an expired token, the host's only signal to refresh. A dead token
  used to come back inside HTTP 200, and users lost the connector about an
  hour after connecting (OPIK-8252, #182).
- An OAuth token that could not be checked gets a 503, never a 401, so a backend
  outage does not log out every host. opik-backend accepts these tokens on data
  calls only in the versions, and with the setting, that also serve introspection,
  so no working install lacks the endpoint. Only valid answers are cached, so a refreshed token works on first use (#182).
- Credentials are bound again on every `tools/call`, because the SDK forks the
  session task from `initialize` and a tool would forward the handshake's token
  after a refresh (#182).
- The introspected workspace name has its own ContextVar so it cannot reach
  the outbound `Comet-Workspace` header (#151).
- OAuth paths are proxied instead of redirected, because some host SDKs do not
  follow cross-origin redirects during discovery (#139).
- The audience check only logs. The AS and opik-mcp are configured
  separately, and a strict check could lock every host out in one deploy (#182).
- The no-auth mode is an explicit setting, not "no AS and no key": a missing
  value on an OAuth deployment must not open it (OPIK-8918).
- Credentials are kept only as SHA-256 digests in LRU maps, so the stores never hold a bearer in plaintext (#161).

### Traps

- OAuth detection exists twice, in `classify_bearer` and again inside
  `resolve_opik_config`. Both must match opik-backend's prefix. On a mismatch
  a real OAuth token takes the API-key path and the backend answers 403.
- The validation and identity stores are keyed by the bare token that
  `classify_bearer` returns. The session store is keyed by the full
  `Authorization` header. A lookup with the other input silently misses.
- `_validate_oauth_bearer` caches a valid answer before it compares
  `resource`. A rejecting audience check has to run before
  `remember_validation`, or the next request is served from cache.

## Proven by

- Shape checks, the 401 challenge and API keys initializing:
  `tests/identity/test_http_auth.py`, `tests/identity/test_oauth_passthrough_mode.py`.
- A refused API key gets 401 before any tool:
  `test_a_refused_api_key_gets_401_before_any_tool_can_run`; every tool and
  `tools/list`, for no header, a malformed one, a refused key and an accepted
  one: `tests/hermetic/test_http_tool_auth.py`.
- An API key that could not be checked gets the 503, one log line and no tool;
  a cached one keeps working: `tests/identity/test_api_key_check.py`.
- An API key keeps its wording on a backend 401:
  `test_upstream_401_in_api_key_mode_keeps_the_api_key_wording`.
- `invalid_token`, the 503, the cache and its eviction:
  `tests/identity/test_oauth_token_validation.py`, `tests/identity/test_oauth_identity.py`.
- A refreshed token is the one forwarded: `tests/identity/test_oauth_token_rotation.py`.
- Prefix detection: `test_resolve_opik_config_oauth_detection_is_prefix_not_substring`.
- Metadata, proxy and path bypass: `tests/identity/test_oauth_protected_resource.py`,
  `tests/identity/test_resource_metadata_url.py`, `tests/identity/test_oauth_redirect.py`.
- HTTP path, allow-lists, health: `tests/server/test_http_path_config.py`, `tests/server/test_health.py`.
- Digest keys, LRU bounds, session pairing: `tests/identity/test_credential_identity.py`.
- An inbound bearer never takes the operator's identity:
  `test_a_forwarded_api_key_bearer_is_not_resolved_as_our_own`;
  the install's own key: `tests/identity/test_account_identity.py`.
- Rejection buckets and skipped paths: `tests/analytics/test_auth_rejected.py`.
- The refusal log names the caller and never the token, and only a path-shaped id
  is `unsafe_path`: `tests/server/test_refusal_log.py`.
- No-auth mode, request-derived links, the Host check and the AS guard:
  `tests/server/test_no_auth_mode.py`; over a socket:
  `tests/hermetic/test_http_no_auth.py`.

## Log

- 2026-12-29: an API key or OAuth token that could not be checked is refused with 503 instead of served.
- 2026-12-22: each refused request writes one warning line with its reason and the caller's address, so probing can be alerted on.
- 2026-12-22: ids refused before a backend call (write `target_id`, `project_id`, `opik://` ids) are logged too.
- 2026-12-18: the key check always names a workspace, and only opik-backend's own JSON 403 counts as a real key.
- 2026-12-18: API keys are checked with opik-backend before any tool runs, so tools that never call it are not open to any string.
- 2026-12-14: `OPIK_MCP_AUTH=none` with request-derived links, for the server packaged with open-source Opik (OPIK-8918).
- 2026-09-23: the introspected workspace name also feeds UI links; no link when an OAuth caller's workspace is unknown (#201).
- 2026-09-04: expired OAuth tokens get 401 `invalid_token`, with a validation cache, so hosts refresh (#182).
- 2026-08-13: caller identity resolved for OAuth tokens and API keys, so events name the user (#161).
- 2026-06-18: OAuth detection matches the backend's token prefix, so real OAuth tokens take the OAuth path (#149).
- 2026-06-04: configurable transport path and Host and Origin allow-lists, for the hosted deployment (#143, #147).
- 2026-06-03: OAuth passthrough, RFC 9728 metadata and the AS proxy; dev-token mode removed, for hosted OAuth (#139).
