# Contributing

## Setup

```bash
git clone https://github.com/gerket/openproject-mcp-server.git
cd openproject-mcp-server
uv sync --dev
uv run pre-commit install
```

## Running tests

```bash
# Unit tests (no server required)
uv run pytest

# Live integration tests (requires a running OpenProject instance)
uv run python scripts/setup_test_project.py   # one-time setup
uv run pytest tests/integration -m integration -v

# The same, with the tests that change data outside the test project
# (see docs/integration-test-setup.md)
OPENPROJECT_TEST_INSTANCE_WRITES=1 uv run pytest tests/integration -m integration -v
```

## Coverage

```bash
uv run pytest --cov
```

One CI job measures branch coverage of `src/` with the unit tests and fails below
`fail_under` in `pyproject.toml`. When your tests raise the total, raise
`fail_under` to just below it. Do not lower it to make a change pass.

## Dependency audit

```bash
uv run python scripts/audit_dependencies.py                     # every locked package
uv run python scripts/audit_dependencies.py --base origin/main  # only what your branch adds
```

The script runs `pip-audit` on every package that `uv.lock` pins, for all
platforms and Python versions.

- **A pull request** fails only for an advisory that its own change to `uv.lock`
  adds. An advisory published for an old pin does not block other work.
- **The weekly run** of `dependency-audit.yml` on `main` fails for every advisory
  that is not accepted, with or without a fix. An external scheduler starts it
  through `workflow_dispatch`, because GitHub delays or drops `schedule:` runs.

Upgrade the package when a fix exists. Otherwise, accept the advisory in
`accepted-advisories.toml`. Replace the empty `advisory = []` with entries like
this; every field is required, and the entry stops counting after `expires`:

```toml
[[advisory]]
id = "PYSEC-0000-0"
package = "example"
reason = "The server never calls the vulnerable function."
link = "https://github.com/advisories/GHSA-xxxx-xxxx-xxxx"
expires = 2030-01-31
```

## Adding a tool

1. Find or create the module in `src/tools/` for the API domain
2. Add client methods to `src/client.py` — verify against `GET /api/v3/spec.json` on your instance first.
   A tool cannot call `client._request` (ruff `SLF001`). A method that writes calls `_verify_stored`
   on the answer, because OpenProject can answer with success and ignore a value
   (`test_client_writes_are_compared.py`)
3. Add the `@tracked_tool` decorator with all required tags (see tag convention below)
4. Register the module in `src/server.py`. Each public function in `src/tools/` must be a tool that
   `list_capabilities` shows (`test_tool_registration.py`): start the name of a helper with an
   underscore, or put it in `src/utils/`
5. Put the body of the tool in `with tool_errors("<what it does>"):`, and raise `ToolError` for a
   call that failed and for a write that did only a part of its work. Never return an error text: the
   client would read it as a result (`test_failed_calls_are_errors.py`)
6. Add unit tests in `tests/unit/` and integration tests in `tests/integration/`

## Tag convention

Every `@tracked_tool` must carry: `{access, resource, resource-access, tool_name}` (plus `admin` where applicable).

| Tag type | Values |
|---|---|
| Access | `read`, `write` (exactly one) |
| Resource | the API endpoint the tool targets — exactly one of 34 resource tags (`work-packages`, `relations`, `versions`, `memberships`, `time-entries`, `attachments`, … — see `_CATEGORY_ORDER` in `src/tools/server_info.py`) |
| Composite | `<resource>-read` / `<resource>-write`, matching the tool's resource and access (e.g. `versions-write`) |
| Permission | `admin` — tools requiring OpenProject administrator role |
| Name | the exact function name |

The `test_full_sweep` test in `tests/unit/test_tags.py` enforces, per tool: exactly one access tag; exactly one resource tag; at least one composite whose suffix matches the access tag; and every composite's prefix equals the tool's resource tag.

## Commit style

Conventional commits with a required scope: `feat(scope):`, `fix(scope):`, `chore(scope):`, etc.

Every commit on a PR needs a body after the subject that says what changed and
why: the squash merge builds the commit on `main` from the commit messages. A
body made only of `Key: value` trailers does not count, and `fixup!`, `squash!`
and `amend!` commits fail the check; run `git rebase --autosquash origin/main`
first. The `lint-title` job in `pr-title.yml` runs
`scripts/check_commit_bodies.py`; run it locally with
`python3 scripts/check_commit_bodies.py origin/main..HEAD`.

For breaking changes, put a `!` before the colon of the PR title, and add a `BREAKING CHANGE:` footer to
the commit message and the PR body:

```
feat(server)!: remove legacy auth endpoint

BREAKING CHANGE: The /auth/v1 endpoint has been removed. Use /auth/v2 instead.
```

Release Please reads the squash commit, which takes its subject from the PR title and its body from the
commit messages. It does not read the PR body.

**Scopes:**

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

## Releases

Release Please opens a release PR from the conventional commits on `main`.
Merging it creates the tag, the GitHub Release and the changelog entry. No
artifact is built or attached: the server is installed from a clone (see the
README).

The workflow acts as a GitHub App, because GitHub starts no checks on a PR that
a workflow's own `GITHUB_TOKEN` opens. The App trusts the run's OIDC token, so
this repository holds no key for it. The App accepts only
`.github/workflows/release-please.yml` on a push to `main`: a rename of that
file needs a change to the App's policy first. The job is skipped while the
`RELEASE_APP_CLIENT_ID` Actions variable is not set.

Every push to `main` rebuilds the release PR on the new tip, because `main`
accepts only an up-to-date branch. That push dismisses an earlier approval, so
approve the release PR right before you merge it. Do not push to its branch or
press **Update branch**: the last pusher's own approval does not count.

## Before opening a PR

```bash
uv run pytest --cov    # all unit tests must pass, above the coverage limit
uv run pre-commit run --all-files   # formatting + linting
```
