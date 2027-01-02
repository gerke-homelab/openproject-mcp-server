# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Install deps (dev group includes pytest, ruff, mypy, pre-commit)
uv sync --dev

# Unit tests (fast, no live server needed)
uv run pytest --tb=short -q

# Single test
uv run pytest tests/unit/test_connection_tools.py::test_test_connection -v

# Coverage of the unit tests; fails below `fail_under` in pyproject.toml
uv run pytest --cov

# Known advisories in every package that uv.lock pins
uv run python scripts/audit_dependencies.py

# Integration tests (requires OPENPROJECT_URL + OPENPROJECT_API_KEY in env or tests/integration/.env)
uv run pytest tests/integration -m integration -v

# Lint + format check
uv run ruff check .
uv run ruff format --check .

# Type check
uv run mypy src/

# Run the server locally (requires .env with OPENPROJECT_URL + OPENPROJECT_API_KEY)
uv run openproject-mcp
```

## uv + git worktrees

uv resolves the project root by walking up from `cwd` looking for `pyproject.toml` — not by git boundaries. When running from a worktree, it will walk up to the repo root and use the root `.venv`, which means you get the wrong Python environment.

**Always pass `--project` when running uv commands in a worktree:**

```bash
# From anywhere — forces uv to use the worktree's own venv
uv --project .worktrees/<name> sync --dev
uv --project .worktrees/<name> run pytest --tb=short -q

# Or cd into the worktree first, then invoke the worktree's venv directly
cd .worktrees/<name>
.venv/bin/python -m pytest --tb=short -q
```

The worktree will have its own `.venv` created by `uv sync` when `--project` points to it. Without this, test runs silently use the root environment and may test against the wrong package versions.

## Architecture

The server is a [FastMCP](https://github.com/jlowin/fastmcp) application. The initialization sequence in `src/server.py` matters:

1. `FastMCP` instance (`mcp`) is created
2. Tag-based filtering is applied via `mcp.enable()` / `mcp.disable()` (driven by `OPENPROJECT_MCP_INCLUDE_TAGS` / `OPENPROJECT_MCP_EXCLUDE_TAGS` env vars). Without `OPENPROJECT_MCP_ENABLE_WRITE=true`, every `write` tool is disabled, whatever the tags say
3. In stdio mode, `OpenProjectClient` is instantiated and stored as module-level `_client`
4. All tool modules are imported — the `@tracked_tool` decorators register tools with `mcp` as a side effect of import
5. `mcp.list_tools()` is called once to log the tool count

**HTTP mode:** `src/config.py` reads the settings and returns `None` for stdio. In HTTP mode `main()` builds `RemoteAccess` (`src/remote.py`), and `get_client()` returns a new client for each call, which acts as the logged-in user. Never cache or share that client or its token. `OpenProjectMCP.http_app()` refuses to run without a login. `src/limits.py` bounds every request, `src/login.py` adapts FastMCP's OAuth proxy and overrides some of its private methods: read those methods again when you update FastMCP. `src/client_documents.py` is the only code that requests a URL that a caller chose: keep its list of hosts, and its threads apart from all other work. See `docs/remote-access.md`.

**Adding a tool:** Create or edit a file in `src/tools/`, decorate the function with `@tracked_tool(tags={...})`, and add the module to the import block in `src/server.py`. Every tool must carry exactly one access tag (`read` or `write`) plus at least one category tag. `test_tags.py` enforces this.

**Tool pattern:** Each tool imports `mcp` and `get_client` from `src.server`. It calls `get_client()` at runtime (not import time) to get the `OpenProjectClient` instance. Tools use Pydantic models for complex inputs and return formatted strings. A failed call raises `ToolError`, never returns an error text: put the body of the tool in `with tool_errors("<what it does>"):` (`src/utils/tool_errors.py`). A write that did only a part of its work is a failed call too, and its text says what exists and what not to repeat. In `src/client.py`, raise `OpenProjectError` or a subclass for a failure that the caller must understand. Any exception but that one and `ValueError` counts as a defect: the caller gets only its type, and the log gets the rest.

**`OpenProjectClient` (`src/client.py`):** Async HTTP client wrapping OpenProject API v3. All API calls go through `_request()`. Handles auth (Basic with API key), optional proxy, optional custom CA bundle, pagination, and custom-field merging for work packages.

**`src/utils/formatting.py`:** Shared helpers that format API responses into markdown strings returned by tools.

## Environment variables

See `env_example.txt` for the full list. Required at runtime: `OPENPROJECT_URL`, and in stdio mode `OPENPROJECT_API_KEY`. Unit tests stub these out; integration tests need real values.

## Testing conventions

- **Unit tests** (`tests/unit/`): mock `get_client` at the tool module level (`patch("src.tools.<module>.get_client")`). Set `OPENPROJECT_URL` and `OPENPROJECT_API_KEY` env vars at module top before importing from `src`.
- **HTTP mode tests** (`tests/unit/test_remote_server.py`, `test_limits.py`, `test_github_actions.py`): run the real server process against the fakes in `fake_identity.py`, through `remote_harness.py`.
- **Integration tests** (`tests/integration/`): marked `@pytest.mark.integration`, use live fixtures from `conftest.py`. Never hardcode IDs — use the session-scoped fixtures (`project_id`, `wp_type_id`, etc.).
- CI and local both use `uv sync --dev` (dependency-groups key).

## CI gates

The required `test` check also needs the `coverage` and `dependency-audit` jobs in `ci.yml`. See "Coverage" and "Dependency audit" in `CONTRIBUTING.md` for the rules, and for how to accept an advisory in `accepted-advisories.toml`.

## Git workflow

All changes go through worktrees. Never edit files directly on any branch.

```bash
git worktree add .worktrees/<name> -b feature/<name> main
# work, commit
git push -u origin feature/<name>
gh pr create
# after merge:
git pull origin main
git worktree remove .worktrees/<name>
git branch -d feature/<name>
```

`.worktrees/` is gitignored.

**Never enable auto-merge when opening a PR.** PRs must be reviewed and merged manually by the user.

## Commit / PR title style

All PR titles must follow Conventional Commits with a required scope: `type(scope): description`. Enforced by `pr-title.yml`.

| Scope | When to use |
|---|---|
| `server` | FastMCP server init, tag filtering, startup |
| `api` | OpenProject API client (`src/client.py`) |
| `tools` | Any tool module in `src/tools/` |
| `ci` | GitHub Actions workflows |
| `deps` | Dependency bumps, `pyproject.toml`, `uv.lock` |
| `config` | Environment variables, configuration |
| `docs` | README, CONTRIBUTING, CLAUDE.md |
| `tests` | Test suite changes |
| `release` | Release tooling, versioning |
| `auth` | Authentication, API key handling |

For breaking changes, put a `!` before the colon of the PR title, and add a `BREAKING CHANGE:` footer to the commit message and the PR body. Release Please reads the squash commit, not the PR body:

```
feat(server)!: remove legacy auth endpoint

BREAKING CHANGE: The /auth/v1 endpoint has been removed.
```
