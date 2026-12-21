# API & agents

## Create and manage a token

Under **Settings → API access**, create a named token, select a permission preset or custom capabilities, choose its allowed chats and feeds, and set its expiry and optional reminder. The presets are Read-only observer, Subscription manager, AI assistant, Operations, and Full management. Capabilities can be adjusted individually. A module's write capability includes its read capability. Operations such as deletion, replay and restart have independent capabilities.

The complete secret is shown once at creation and rotation. Tokens can be disabled, revoked, or edited at any time. Rotation supports a grace period of 0 seconds, one hour, or 24 hours to let clients switch credentials. Changing capabilities or scopes, or disabling the token, immediately ends the grace period. Per-token request history records time, route, status, IP, and other metadata.

Both chat and feed restrictions apply. A feed-restricted token has limited ability to add new feeds, import OPML or manage chats directly. Shared-feed rule changes and shared fetches require access to every affected chat. Explicitly granted global capabilities apply to the entire instance. A full backup export additionally requires unrestricted chat and feed scopes.

Existing read and subscription read/write tokens retain their original contract and scope. New capabilities require an explicit grant.

## Discover capabilities

Use the HTTP header `Authorization: Bearer <token>`. Represent Telegram chat IDs as strings and feed IDs as integers in JSON.

| Method and path | Purpose |
| --- | --- |
| `GET /api/session` | Current token's `permission`, `capabilities`, `targets`, `feeds`, `expires_at` (Unix seconds), and server version. Fine-grained tokens report `permission: custom`. A null `targets` or `feeds` means unrestricted access within that scope. |
| `GET /api/openapi.json` | OpenAPI 3.1 definition of the installed Agent API, including request/response schemas, `x-required-capability` and alternative/conditional capability requirements. |

Any valid token can read these endpoints. OpenAPI describes the installed operations available for delegation. Compare it with `/api/session` to discover your actual grant. `x-capabilities` and `x-global-capabilities` list the fine-grained capabilities and the global subset. An empty `x-required-capability` requires authentication alone. Where `x-alternative-capabilities` is supplied, any listed alternative also satisfies the route-level check. `x-conditional-capabilities` adds permission or scope checks for matching request bodies. Legacy tokens receive the original API contract.

## Delegated operations

| Capability | Main operations |
| --- | --- |
| `subscriptions:read` | `GET /api/subscriptions`, `/api/subscriptions/{id}`, `/api/subscriptions/opml`, `/api/targets/{id}/opml`, `/api/feeds/{id}/recipients` |
| `subscriptions:write` | `POST /api/subscriptions`, `/api/targets/{id}/opml`, `PATCH /api/subscriptions/{id}`, `POST /api/subscriptions/batch`, `PUT /api/feeds/{id}/recipients` (append) |
| `targets:read` | `GET /api/targets`, `/api/targets/{id}/activity` (activity requires chat-level access) |
| `targets:write` | `POST /api/targets`, `/api/targets/{id}/refresh`, `PATCH /api/targets/{id}` |
| `articles:read` | `GET /api/subscriptions/{id}/articles` |
| `logs:read` | `GET /api/diagnostics`, `/api/fetch-runs`, `/api/feeds/{id}/diagnostics`, `/api/feeds/{id}/fetch-runs` |
| `statistics:read` | `GET /api/status`, `/api/dashboard`, `/api/statistics` |
| `fetch:run` | `GET/POST /api/subscriptions/{id}/fetch-now` (`mode: updates`), `POST /api/subscriptions/fetch-now/batch`, `GET /api/fetch-jobs/{id}`, `/api/fetch-batches/{id}` |
| `delivery:test` | `GET/POST /api/subscriptions/{id}/fetch-now` (`mode: test_latest`), `GET /api/fetch-jobs/{id}` (test jobs) |
| `guard:read` | `GET /api/guard`, `/api/guard/feeds/{id}`, `/api/guard/runs/{id}` |
| `guard:write` | `PATCH /api/guard/feeds/{id}`, `POST /api/guard/runs/{id}` (`action: ignore`) |
| `guard:replay` | `POST /api/guard/runs/{id}` (`action: replay`) |
| `settings:read` / `settings:write` | `GET` / `PATCH /api/settings` (global subscription rules) |
| `notifications:read` / `notifications:write` | `GET` / `PATCH /api/notifications`, `GET /api/notifications/history`. Editing global guard policy additionally requires `guard:write` and unrestricted chat/feed scopes. |
| `notifications:test` | `POST /api/notifications/test` |
| `runtime:read` / `runtime:write` | `GET` / `PATCH /api/runtime-config` (non-sensitive runtime options listed in OpenAPI) |
| `subscriptions:delete` | `DELETE /api/subscriptions/{id}`, batch delete (also needs `subscriptions:write`) |
| `recipients:replace` | `PUT /api/feeds/{id}/recipients` (`mode: replace`, also needs `subscriptions:write`). Batch recipient removal also needs `subscriptions:delete`. |
| `targets:ban` / `targets:leave` | `PATCH /api/targets/{id}/role` (ban), `POST /api/targets/{id}/leave` |
| `system:restart` | `POST /api/system/restart` |
| `backups:read` / `backups:export` | `GET /api/backups`, `POST /api/backups/export` (full-instance export excluding optional sensitive components) |

`POST /api/subscriptions/batch` handles up to 100 subscriptions per request. It supports pause, resume, delete, interval changes (`action: interval`) and `action: settings` with `changes` for subscription settings and recipients. Batch removal of recipients requires both deletion and replacement capabilities. `mode: replace` changes editable relationships within the authorized scope and preserves other relationships.

Token administration, account security, role elevation, backup restore and sensitive credential configuration require the web console administrator's browser session.

## Command-line client

The bundled CLI uses only the Python standard library. Save the token to a private file owned by the current user with mode `0600`, or supply it using the `RSSTT_TOKEN` environment variable or `--token-stdin`. Remote requests require HTTPS.

```sh
export RSSTT_URL=https://rss.example.com
python -m src.management.agent_cli --token-file ~/.rsstt-token --permissions
python -m src.management.agent_cli --token-file ~/.rsstt-token --openapi
python -m src.management.agent_cli --token-file ~/.rsstt-token '/api/subscriptions?size=20'
```

Writes return a redacted local plan by default, without contacting the server. Add `--apply` to execute. Deletions, recipient replacements and removals also require `--confirm-delete`. Manual fetches, test deliveries, guard reviews, bans, chat departures, restarts, backup exports and notification tests require `--confirm-risk`. Supply the corresponding request-body fields defined in OpenAPI, such as `confirm: true` or the chat ID when leaving a chat.

```sh
printf '%s\n' '{"state":0}' > change.json
python -m src.management.agent_cli --token-file ~/.rsstt-token \
  --method PATCH --data change.json /api/subscriptions/1
# Review the local plan, then apply it
python -m src.management.agent_cli --token-file ~/.rsstt-token \
  --method PATCH --data change.json --apply /api/subscriptions/1
```

CLI errors preserve the HTTP status, error code and missing capability, and redact free-text diagnostics. For `401 UNAUTHENTICATED`, check token status, expiry or rotation. `403 INSUFFICIENT_PERMISSION` includes the missing `required_permission`, and `403 SCOPE_DENIED` indicates an operation outside the allowed scope. `404 NOT_FOUND` can also indicate an object hidden from the current token. Legacy tokens continue to report `403 FORBIDDEN` for denied operations.

Successful responses contain the authorized API data, including potentially private RSS URLs and backup contents. Store request files and output securely.
