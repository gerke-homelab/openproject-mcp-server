# OpenProject MCP Server

A [Model Context Protocol](https://modelcontextprotocol.io/) (MCP) server providing comprehensive integration with the [OpenProject](https://www.openproject.org/) API v3. Enables Claude and other MCP-compatible LLMs to read and manage projects, work packages, users, queries, file links, notifications, time entries, and more.

![status](https://img.shields.io/badge/status-stable-brightgreen) ![Python](https://img.shields.io/badge/python-3.11%2B-blue) ![Tests](https://img.shields.io/badge/tests-192%20unit%20%7C%2079%20integration-brightgreen)

---

## Tools summary

123 tools across 26 modules, tagged for granular access control.

| Module | Count | Key tools | Resource tag(s) |
|---|---|---|---|
| `work_packages` | 18 | list, search, create, update, delete, assign, comment, activities, types, statuses, priorities, overdue, due_soon, unassigned, recently_created, high_priority, nearly_complete | `work-packages`, `activities`, `types`, `statuses`, `priorities` |
| `projects` | 7 | list, get, create[admin], update, delete[admin], add_subproject, get_subprojects | `projects` |
| `versions` | 4 | list, create, update, delete | `versions` |
| `hierarchy` | 3 | set_parent, remove_parent, list_children | `hierarchy` |
| `relations` | 5 | list, get, create, update, delete | `relations` |
| `watchers` | 7 | list, available_watchers, add, remove, get_activity, update_activity, available_assignees | `watchers`, `work-packages`, `activities` |
| `reminders` | 2 | list, create | `reminders` |
| `custom_actions` | 3 | list, get, execute | `custom-actions` |
| `queries` | 8 | list, get, get_default, create, update, delete, star, unstar | `queries` |
| `users` | 11 | list, get, create[admin], update[admin], list_roles, get_role, list_principals, list_project_members, list_user_projects, get_my_preferences, update_my_preferences | `users`, `roles`, `principals`, `memberships`, `preferences` |
| `placeholder_users` | 5 | list, get, create, update, delete[admin] | `placeholder-users` |
| `memberships` | 5 | list, get, create, update, delete | `memberships` |
| `groups` | 2 | list, get | `groups` |
| `time_entries` | 5 | list, create, update, delete, list_activities | `time-entries`, `time-entry-activities` |
| `notifications` | 3 | list, mark_read, mark_all_read | `notifications` |
| `attachments` | 4 | upload, list, get, delete | `attachments` |
| `news` | 5 | list, get, create, update, delete | `news` |
| `documents` | 3 | list, get, update | `documents` |
| `wiki` | 1 | get (integer ID only — API stub) | `wiki` |
| `storages` | 7 | list_storages, get_storage, list_project_storages, list/get/create/delete file_links | `storages`, `file-links` |
| `categories` | 2 | list, get | `categories` |
| `views` | 2 | list, get | `views` |
| `costs` | 2 | list_budgets, get_budget | `budgets` |
| `weekly_reports` | 4 | generate, this_week, last_week, raw_data | `reports` |
| `connection` | 2 | test_connection, check_permissions | `system` |
| `server_info` | 2 | list_capabilities, describe_tool | `system` |

> **Note on `[admin]` tools:** tools marked `[admin]` require OpenProject administrator role. They are all write tools, so they are off by default. A deployment that enables writes without an administrator token can hide them with `OPENPROJECT_MCP_EXCLUDE_TAGS=admin`.

---

## Quick start

### Prerequisites

- Python 3.11+
- [uv](https://docs.astral.sh/uv/) package manager
- An OpenProject instance (cloud or self-hosted)
- An OpenProject API token — User menu → Account settings → Access tokens → + API Token

### Install and run

```bash
git clone https://github.com/gerket/openproject-mcp-server.git
cd openproject-mcp-server
uv sync --compile-bytecode

# Run the server (stdio transport for Claude Code)
OPENPROJECT_URL=https://your-instance.openproject.com \
OPENPROJECT_API_KEY=your-api-token \
uv run openproject-mcp
```

To update, install the new dependencies before the next start:

```bash
git pull
uv sync --compile-bytecode
```

Without `--compile-bytecode`, Python compiles all packages in the first start after an install or update. That start can then take longer than an MCP client waits.

### Claude Code setup

Add to your project `.mcp.json` or global `~/.claude/settings.json`:

```json
{
  "mcpServers": {
    "openproject": {
      "command": "uv",
      "args": ["run", "--project", "/path/to/openproject-mcp-server", "openproject-mcp"],
      "env": {
        "OPENPROJECT_URL": "https://your-instance.openproject.com",
        "OPENPROJECT_API_KEY": "your-api-token"
      }
    }
  }
}
```

The server is read-only until you add `"OPENPROJECT_MCP_ENABLE_WRITE": "true"` to `env`. See [Write access](#write-access).

### Remote access with OAuth

The server can also run as an HTTP service for Claude on the web and mobile, Claude Code,
VS Code and chosen GitHub Actions jobs. People log in at your identity provider, and each
call reaches OpenProject as that person, without an API key. See
[Remote access over HTTP](docs/remote-access.md) for the setup and the security model.

---

## Configuration

| Environment variable | Required | Description |
|---|---|---|
| `OPENPROJECT_URL` | ✅ | Base URL of your OpenProject instance |
| `OPENPROJECT_API_KEY` | ✅ (stdio) | API token from Account settings → Access tokens. HTTP mode refuses it |
| `OPENPROJECT_PROXY` | — | HTTP proxy URL (e.g. `http://proxy.company.com:8080`) |
| `OPENPROJECT_CA_BUNDLE` | — | PEM bundle trusted in addition to the OS trust store. Set it only where the OS store lacks the CA (Linux containers, CI) |
| `OPENPROJECT_MCP_ENABLE_WRITE` | — | `true` offers the write tools. Default: `false`, a read-only server. See [Write access](#write-access) |
| `OPENPROJECT_MCP_INCLUDE_TAGS` | — | Comma-separated tags — only expose matching tools |
| `OPENPROJECT_MCP_EXCLUDE_TAGS` | — | Comma-separated tags — hide matching tools |
| `OPENPROJECT_MCP_TOOL_TIMEOUT` | — | Time limit in seconds for one tool call, over all its requests and retries (default `50`, at least `10`). See [Time limit](#time-limit) |
| `LOG_LEVEL` | — | `DEBUG`, `INFO` (default), `WARNING`, `ERROR` |

HTTP mode has more settings: see [Remote access over HTTP](docs/remote-access.md#settings).

TLS certificates are verified against the operating system's trust store (macOS
keychain, Windows certificate store, or the system CA bundle on Linux), through
[`truststore`](https://pypi.org/project/truststore/). A private CA that the OS
already trusts needs no configuration, whichever Python build runs the server.

### Write access

> **Migration (breaking):** before version 5.0.0, write tools were active by default.
> If you use them, set `OPENPROJECT_MCP_ENABLE_WRITE=true`.

The server offers only tools that read, until `OPENPROJECT_MCP_ENABLE_WRITE=true` turns
on the tools that create, change or delete data. The tag filters cannot turn them on:
with `OPENPROJECT_MCP_INCLUDE_TAGS=versions-write` alone, the server offers no tool.
They narrow the choice after the switch is on. `list_capabilities` shows if the server is
read-only.

The switch limits what an MCP client can do. It does not limit the API token.

### Errors

> **Migration (breaking):** before version 5.0.0, a failed call was a normal result with
> a text that began with `❌ Error:`. Check `isError` in place of that text.

A failed call has `isError: true` in the MCP result, and its text says what failed and
why. This includes arguments that the tool refuses.

**Read the text before you repeat a write.** A write that did only a part of its work is
also an error, because the caller did not get what it asked for. Examples are a work
package that was created without one of its relations, and a value that OpenProject did
not store. The text then says what exists now, and which call completes the work. The
same applies to a write without a usable answer: it starts with `Tried to` in place of
`Failed to`.

### Time limit

`OPENPROJECT_MCP_TOOL_TIMEOUT` is the only time setting. It limits a whole tool
call, and each request in the call takes its time from it:

- A read that gets no answer in 60% of the limit is sent again in the time that
  is left.
- A write is never cut off to send it again, so it can use all the time that is
  left. It starts only if at least 6 s are left: 1 s for the connection and 5 s
  for the answer.
- An upload of a file has at least 60 s, also if the limit is shorter.

Raise the limit if one large upload or one slow request stops at it. Many MCP
clients give up after 60 s, so raise the tool timeout of your client too.

---

## Tool filtering with tags

> **Migration (breaking):** the `core` / `situational` profile tags and their
> `*-read` / `*-write` derivatives have been removed in favor of per-endpoint
> resource tags. If you previously used `OPENPROJECT_MCP_INCLUDE_TAGS=core-read`,
> list the resources you need (e.g., `work-packages,projects`). The server is
> read-only by default, see [Write access](#write-access).

Every tool carries up to 5 tags. Setting `OPENPROJECT_MCP_INCLUDE_TAGS` / `OPENPROJECT_MCP_EXCLUDE_TAGS` controls which tools are registered with the MCP client, improving Claude's tool selection accuracy by reducing noise.

### When to filter

Claude Code loads only the tool names at the start and fetches a definition when it
needs one, so a filter saves little there. A client that sends every definition to the
model with each request (for example Claude Code with `ENABLE_TOOL_SEARCH=false`, or
claude.ai with tool access set to "Always available") gains the most: use the everyday
recipe below, and add the resource tags you need.

### Tag types

| Tag | Values | Purpose |
|---|---|---|
| Access | `read`, `write` | Whether the tool reads or mutates data |
| Resource | 34 endpoint tags: `work-packages`, `activities`, `relations`, `hierarchy`, `watchers`, `types`, `statuses`, `priorities`, `projects`, `categories`, `versions`, `queries`, `views`, `users`, `groups`, `roles`, `memberships`, `placeholder-users`, `principals`, `preferences`, `time-entries`, `time-entry-activities`, `budgets`, `attachments`, `documents`, `news`, `wiki`, `storages`, `file-links`, `notifications`, `reminders`, `custom-actions`, `reports`, `system` | The API endpoint the tool targets — one per tool |
| Composite | `<resource>-read`, `<resource>-write` (e.g., `versions-read`, `time-entries-write`) | Select a resource AND an access level in one include filter |
| Permission | `admin` | Tools requiring OpenProject admin role |
| Name | `list_work_packages`, `create_query`, etc. | Exact function name — cherry-pick individual tools |

### Filtering examples

```bash
# All resources, reads only: default when no env var is set

# Full access
OPENPROJECT_MCP_ENABLE_WRITE=true

# Work packages + projects, reads only
OPENPROJECT_MCP_INCLUDE_TAGS=work-packages,projects

# Work packages + projects, reads and writes
OPENPROJECT_MCP_ENABLE_WRITE=true
OPENPROJECT_MCP_INCLUDE_TAGS=work-packages,projects

# Everything except admin operations
OPENPROJECT_MCP_ENABLE_WRITE=true
OPENPROJECT_MCP_EXCLUDE_TAGS=admin

# Mixed: read versions but write time entries (composites)
OPENPROJECT_MCP_ENABLE_WRITE=true
OPENPROJECT_MCP_INCLUDE_TAGS=versions-read,time-entries-write

# Everyday work-package tracking, for clients that load every tool at the start
OPENPROJECT_MCP_ENABLE_WRITE=true
OPENPROJECT_MCP_INCLUDE_TAGS=work-packages,activities,relations,hierarchy,types,statuses,priorities,projects,versions,users,system

# Hide storage tools (no file server configured)
OPENPROJECT_MCP_EXCLUDE_TAGS=storages,file-links
```

Three parameters do the write of another tool: `parent_id` and `relations` of `create_work_package`, and `comment` of `update_work_package`. Each one is available only if its own tool is active: `set_work_package_parent` (`hierarchy`), `create_work_package_relation` (`relations`) or `add_work_package_comment` (`activities`). Otherwise it is not in the definition, and the server refuses it. With `OPENPROJECT_MCP_INCLUDE_TAGS`, add these tags to get the parameters.

### Discovery tools

Two `system` tools help you inspect what's available:
- **`list_capabilities`** — returns a filter-aware summary of active tools (grouped by category, one-line descriptions) and inactive tools (read-only server, or tag filters). Includes the tag reference and configuration examples.
- **`describe_tool(tool_names: list[str])`** — returns full documentation for one or more tools by name, including inactive/filtered-out tools. The only way to inspect a tool that's been disabled.

---

## Running tests

```bash
# Unit tests (network-free, 192 tests)
uv sync --dev
uv run pytest

# Live integration tests against a real instance
# Run the one-time setup script first:
OPENPROJECT_URL=https://your-instance OPENPROJECT_API_KEY=your-token \
uv run python scripts/setup_test_project.py

# Then run the suite:
uv run pytest tests/integration -m integration -v

# Single module:
uv run pytest tests/integration/test_versions.py -m integration -v
```

See `docs/integration-test-setup.md` for the full click-ops checklist required to enable all 79 integration test scenarios.

---

## Notes on specific modules

**Custom actions:** `GET /custom_actions` (collection) returns 404 on Community Edition. Use `get_custom_action(id)` with a known ID discovered from the admin UI. `execute_custom_action` works on all editions.

**Costs / budgets:** The v3 API exposes budgets read-only (`list_budgets`, `get_budget`). Cost entry management (`/cost_types`, `/cost_entries`) is not in the core v3 spec — those endpoints return 404 on standard installations.

**Storage / file links:** Requires a file storage (OneDrive, Nextcloud) configured in Administration → File storages. Tools skip gracefully with informative messages when no storage is configured. Use `OPENPROJECT_MCP_EXCLUDE_TAGS=storages,file-links` to hide these tools on instances without file servers.

**Admin tools:** `create_user`, `update_user`, `delete_placeholder_user`, `create_project`, `delete_project` require administrator role. `delete_user` is not implemented — `DELETE /users/{id}` returns 403 via API regardless of role; use `update_user(status="locked")` to disable an account.

**Time entry activities:** The `/time_entries/activities` endpoint does not exist in v3. Activities are discovered via the create-form schema — the client fetches them automatically when needed.

**Custom fields:** Long-text/Markdown fields (`Formattable` type) are auto-wrapped to `{"raw": "..."}` by the client. A verify check raises loudly if a write is silently dropped.

**Attachments:** For work packages and wiki pages; the OpenProject API has no attachments of projects. An upload fails with error 500 if the attachment storage of the instance does not work.

---

## Architecture

```
src/
  client.py          — Async OpenProject API v3 client (aiohttp, retry/backoff)
  server.py          — FastMCP server + env-var tag filtering
  config.py          — HTTP mode settings and their checks
  remote.py          — HTTP mode: login, token exchange, one client per call
  login.py           — HTTP mode: FastMCP's OAuth proxy, adapted to a public address
  client_documents.py — HTTP mode: clients that a document on a known host describes
  limits.py          — HTTP mode: limits for every request
  log_format.py      — One record is one log line
  github_actions.py  — Which GitHub Actions jobs may read
  tools/             — One module per API domain
  utils/
    formatting.py    — Markdown formatters
    tool_errors.py   — Marks a failed tool call as an MCP error
    report_formatter.py — Weekly report generation
scripts/
  setup_test_project.py — One-time integration test environment setup
  smoke_test_image.py — Checks a built container image
tests/
  unit/              — Network-free unit tests
  integration/       — Live integration tests (pytest -m integration)
docs/
  integration-test-setup.md — Click-ops checklist for test environment
  remote-access.md   — HTTP mode for self-hosters
  superpowers/plans/ — Phase-by-phase API coverage master plan
```

All tools return formatted Markdown strings. A failed call raises `ToolError`, through `tool_errors(...)` in `src/utils/tool_errors.py`. The server dynamically computes the tool count at startup and logs it.

---

## API coverage

| Resource | Status | Notes |
|---|---|---|
| Work packages (full CRUD + filters) | ✅ | 18 tools |
| Projects, versions | ✅ | |
| Hierarchy, relations | ✅ | |
| Watchers, reminders, custom actions | ✅ | |
| Queries / saved views | ✅ | |
| Users, principals, placeholder users | ✅ | |
| Memberships, groups, roles | ✅ | |
| Time entries | ✅ | Activities via form schema |
| Notifications | ✅ | |
| Attachments | ✅ | |
| News, documents, wiki | ✅ | Documents: no create (API stub) |
| File storages, file links | ✅ | Requires configured storage |
| Categories, views | ✅ | Read-only |
| Budgets | ✅ (read-only) | No CRUD — v3 API is read-only for budgets |
| Cost entries | ❌ | Not in core v3 spec |
| Meetings, recurring meetings | ❌ | Planned — Phase I+ |
| Portfolios, programs | ❌ | EE-only paths |

---

## Contributing

```bash
uv sync --dev
uv run pre-commit install  # hooks: ruff, mypy, trailing whitespace, YAML/TOML
uv run pytest              # unit tests must pass before opening a PR
```

**Tag rule for new tools:** every `@tracked_tool` must carry `{access, resource, resource-access, tool_name}` (plus `admin` where applicable). Pick the one `resource` tag for the OpenProject endpoint the tool targets — the canonical list of 34 resources is `_CATEGORY_ORDER` in `src/tools/server_info.py`; `list_capabilities` shows the live grouping. The composite is `<resource>-<access>` (e.g. a `write` tool on `versions` carries `versions-write`).

`test_full_sweep` in `tests/unit/test_tags.py` enforces, per tool: exactly one access tag (`read`/`write`); exactly one resource tag; at least one composite whose suffix matches the access tag; and every composite's prefix equals the tool's resource tag. Resource tags map to API endpoints, not source modules — e.g. comment/activity tools across `work_packages.py` and `watchers.py` all use `activities`, and file-link tools in `storages.py` use `file-links`.
