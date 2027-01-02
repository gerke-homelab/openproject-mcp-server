# Changelog

## [5.0.0](https://github.com/gerke-homelab/openproject-mcp-server/compare/v4.1.0...v5.0.0) (2027-01-02)


### ⚠ BREAKING CHANGES

* **tools:** A failed tool call is an MCP error result (isError: true), and its text no longer begins with "❌ Error:".
* **server:** offer write tools only after an opt-in (WP-934) ([#199](https://github.com/gerke-homelab/openproject-mcp-server/issues/199))
* **tools:** tool results have no structuredContent; read the text content.
* **tools:** pause_reminders takes an object in place of a boolean, update_my_preferences no longer accepts comment_sort_descending, and a null in update_project clears the field or is refused.
* **tools:** update_activity no longer accepts "internal", and update_my_preferences no longer accepts "wants_newsletters".
* **deps:** Python 3.10 is no longer supported.

### Features

* **deps:** require Python 3.11 and update all dependencies (WP-1917) ([#169](https://github.com/gerke-homelab/openproject-mcp-server/issues/169)) ([ff2926b](https://github.com/gerke-homelab/openproject-mcp-server/commit/ff2926b8d9d5f91d8baf194dd9af1a4647cb7bee))
* **server:** offer write tools only after an opt-in (WP-934) ([#199](https://github.com/gerke-homelab/openproject-mcp-server/issues/199)) ([b47ca16](https://github.com/gerke-homelab/openproject-mcp-server/commit/b47ca16dfeda1294a301720027e77a10f73949d3))
* **server:** serve remote users over HTTP with OAuth login (WP-2455) ([#185](https://github.com/gerke-homelab/openproject-mcp-server/issues/185)) ([547048c](https://github.com/gerke-homelab/openproject-mcp-server/commit/547048c249c699f663732d0c46eafe27ec04af86))
* **tools:** brief on many work packages from one list (WP-1919) ([#191](https://github.com/gerke-homelab/openproject-mcp-server/issues/191)) ([ac62498](https://github.com/gerke-homelab/openproject-mcp-server/commit/ac62498a23f0442e58eb4744b50a792eae47ebe4))
* **tools:** create with parent and relations, update with comment (WP-2962) ([#180](https://github.com/gerke-homelab/openproject-mcp-server/issues/180)) ([2cfc80a](https://github.com/gerke-homelab/openproject-mcp-server/commit/2cfc80a4b99503b25e65553ef8eeb50391888481))
* **tools:** mark failed tool calls as MCP errors (WP-1722) ([#200](https://github.com/gerke-homelab/openproject-mcp-server/issues/200)) ([3fa8ff3](https://github.com/gerke-homelab/openproject-mcp-server/commit/3fa8ff332ef077c494def1f11b4814993c54b6bf))
* **tools:** say what an empty search left out ([f5fcb7e](https://github.com/gerke-homelab/openproject-mcp-server/commit/f5fcb7eff449dde197bbd0f2b0546d27db5711fd))
* **tools:** say what an empty search left out (WP-1919) ([#189](https://github.com/gerke-homelab/openproject-mcp-server/issues/189)) ([f5fcb7e](https://github.com/gerke-homelab/openproject-mcp-server/commit/f5fcb7eff449dde197bbd0f2b0546d27db5711fd))
* **tools:** validate filter inputs and explain refused filters (WP-1012) ([#173](https://github.com/gerke-homelab/openproject-mcp-server/issues/173)) ([4569674](https://github.com/gerke-homelab/openproject-mcp-server/commit/45696746d98814238b903321d0192f2f16765828))


### Bug Fixes

* **api:** do not resend a write whose result is unknown (WP-2848) ([#176](https://github.com/gerke-homelab/openproject-mcp-server/issues/176)) ([374300b](https://github.com/gerke-homelab/openproject-mcp-server/commit/374300b5bcfc8268781af316f8bd566f9c125143))
* **api:** name the open blocker when a close is refused (WP-1095) ([#168](https://github.com/gerke-homelab/openproject-mcp-server/issues/168)) ([6e914ae](https://github.com/gerke-homelab/openproject-mcp-server/commit/6e914aeccf6b6e89fb9836d240445bb7c8da1e51))
* **api:** report lost values on every write (WP-918) ([#196](https://github.com/gerke-homelab/openproject-mcp-server/issues/196)) ([7f2fe82](https://github.com/gerke-homelab/openproject-mcp-server/commit/7f2fe82e9ce675a289fdd534f627730e47978ef6))
* **api:** translate row offset to page number for pagination ([#59](https://github.com/gerke-homelab/openproject-mcp-server/issues/59)) ([f14bbe1](https://github.com/gerke-homelab/openproject-mcp-server/commit/f14bbe1c77fbdb508266df75022849e19744e3df))
* **api:** verify TLS against the OS trust store ([#139](https://github.com/gerke-homelab/openproject-mcp-server/issues/139)) ([bb9abde](https://github.com/gerke-homelab/openproject-mcp-server/commit/bb9abdeadbab7f369a74158bf03687c6c4e84929))
* **ci:** stop pr-title runs cancelling each other ([#141](https://github.com/gerke-homelab/openproject-mcp-server/issues/141)) ([3ed2dff](https://github.com/gerke-homelab/openproject-mcp-server/commit/3ed2dffbcfd41ca3450720232849ec8ae8c61066))
* **config:** resolve the MCP server path from REPO_ROOT ([#138](https://github.com/gerke-homelab/openproject-mcp-server/issues/138)) ([ae6a07f](https://github.com/gerke-homelab/openproject-mcp-server/commit/ae6a07fa77094a37ed8602c24dbcc4015eb3dc4b))
* **deps:** bump pygments past the GUID-regex ReDoS ([#87](https://github.com/gerke-homelab/openproject-mcp-server/issues/87)) ([4bb43f9](https://github.com/gerke-homelab/openproject-mcp-server/commit/4bb43f9557966d5780b03bebd964fcc65712bc43))
* **deps:** fastmcp 4 and mcp 2 together ([#135](https://github.com/gerke-homelab/openproject-mcp-server/issues/135)) ([57b5a59](https://github.com/gerke-homelab/openproject-mcp-server/commit/57b5a59e6a91ccb1aab16a686e3ece96102612cf))
* **deps:** rpds-py and beartype releases that run on Python 3.15 ([#133](https://github.com/gerke-homelab/openproject-mcp-server/issues/133)) ([c2d576b](https://github.com/gerke-homelab/openproject-mcp-server/commit/c2d576b640f2d7cf989a6eaa20cf6411bc854585))
* **tools:** clear work package fields on explicit null (WP-1009) ([#170](https://github.com/gerke-homelab/openproject-mcp-server/issues/170)) ([3c52c91](https://github.com/gerke-homelab/openproject-mcp-server/commit/3c52c913562bccf557bf802dd2eeafd05cc1f071))
* **tools:** count the last day and later-changed work in weekly reports (WP-2322) ([#179](https://github.com/gerke-homelab/openproject-mcp-server/issues/179)) ([4dfd3ff](https://github.com/gerke-homelab/openproject-mcp-server/commit/4dfd3ff0f1180c171c3b0d5c7cbfc4f305add4d1))
* **tools:** name relation targets and stop cutting lists silently (WP-1916) ([#171](https://github.com/gerke-homelab/openproject-mcp-server/issues/171)) ([7560627](https://github.com/gerke-homelab/openproject-mcp-server/commit/75606275b100c83996e827b09bf51f56a5911f1d))
* **tools:** refuse attachment content that is not base64 (WP-917) ([#198](https://github.com/gerke-homelab/openproject-mcp-server/issues/198)) ([75db800](https://github.com/gerke-homelab/openproject-mcp-server/commit/75db800fae46daa7ebdb5a43abe1f39f9c9aaa29))
* **tools:** report a background delete only when it is done (WP-5990) ([#197](https://github.com/gerke-homelab/openproject-mcp-server/issues/197)) ([1dda7d6](https://github.com/gerke-homelab/openproject-mcp-server/commit/1dda7d64556e2a41142f248558696e49e75b9ce5))
* **tools:** right order and closed state in work package lists (WP-7550) ([#194](https://github.com/gerke-homelab/openproject-mcp-server/issues/194)) ([758100c](https://github.com/gerke-homelab/openproject-mcp-server/commit/758100c924570129ba3173ec18732c9de7d7965c))
* **tools:** send project status and reminder pause in the API's shape (WP-2323) ([#175](https://github.com/gerke-homelab/openproject-mcp-server/issues/175)) ([b3fdfb4](https://github.com/gerke-homelab/openproject-mcp-server/commit/b3fdfb4def7a30447b0aec3f07c5a6612738063c))
* **tools:** stop writes that OpenProject drops silently (WP-918) ([#172](https://github.com/gerke-homelab/openproject-mcp-server/issues/172)) ([981a816](https://github.com/gerke-homelab/openproject-mcp-server/commit/981a816d21ccc7303567eaa84ae6fd8aa5e54aba))


### Performance Improvements

* **api:** end a hanging tool call after 50 s (WP-1919) ([#182](https://github.com/gerke-homelab/openproject-mcp-server/issues/182)) ([b627f32](https://github.com/gerke-homelab/openproject-mcp-server/commit/b627f32b45cb81f402dbeba5d6fc2d126ed36ec9))
* **api:** read a saved query without its results (WP-1919) ([#186](https://github.com/gerke-homelab/openproject-mcp-server/issues/186)) ([a3a2ce9](https://github.com/gerke-homelab/openproject-mcp-server/commit/a3a2ce981dfce1745b226625feda84a360cd5a83))
* **api:** read only the printed fields of work package lists ([cf26953](https://github.com/gerke-homelab/openproject-mcp-server/commit/cf2695361dd2d335739c2605c69d588bcc0cd11c))
* **api:** read only the printed fields of work package lists (WP-1919) ([#190](https://github.com/gerke-homelab/openproject-mcp-server/issues/190)) ([cf26953](https://github.com/gerke-homelab/openproject-mcp-server/commit/cf2695361dd2d335739c2605c69d588bcc0cd11c))
* **api:** send fewer requests and connections per tool call (WP-932) ([#181](https://github.com/gerke-homelab/openproject-mcp-server/issues/181)) ([56f44bf](https://github.com/gerke-homelab/openproject-mcp-server/commit/56f44bf8fd6c5bcaa7bcbe51323e326d429a55f8))
* **tools:** answer a new comment without repeating it ([ae2c7e2](https://github.com/gerke-homelab/openproject-mcp-server/commit/ae2c7e2a728504d4fa96409471926c349109a5c1))
* **tools:** answer a new comment without repeating it (WP-1919) ([#188](https://github.com/gerke-homelab/openproject-mcp-server/issues/188)) ([ae2c7e2](https://github.com/gerke-homelab/openproject-mcp-server/commit/ae2c7e2a728504d4fa96409471926c349109a5c1))
* **tools:** send each tool result once, as plain text (WP-1919) ([#178](https://github.com/gerke-homelab/openproject-mcp-server/issues/178)) ([ea04771](https://github.com/gerke-homelab/openproject-mcp-server/commit/ea04771dd9e2fad8beb2fe8c81e11aa69140236d))
* **tools:** shorten long comment histories in get_work_package (WP-1919) ([#177](https://github.com/gerke-homelab/openproject-mcp-server/issues/177)) ([ace4572](https://github.com/gerke-homelab/openproject-mcp-server/commit/ace45729441b9cf7069d52171a508a9ee1efb9a1))


### Documentation

* **docs:** compile packages at install, not at first start (WP-1919) ([#187](https://github.com/gerke-homelab/openproject-mcp-server/issues/187)) ([ba0c054](https://github.com/gerke-homelab/openproject-mcp-server/commit/ba0c05499bd6377778659fb592884fc3cc903842))

## [4.1.0](https://github.com/gerket/openproject-mcp-server/compare/v4.0.0...v4.1.0) (2026-06-27)


### Features

* **tools:** add get_work_package tool ([#930](https://github.com/gerket/openproject-mcp-server/issues/930)) ([#52](https://github.com/gerket/openproject-mcp-server/issues/52)) ([9a8379f](https://github.com/gerket/openproject-mcp-server/commit/9a8379f2a1c210db3c172fffc43025eef02d897b))
* **tools:** add list_capabilities and describe_tool discovery tools ([#53](https://github.com/gerket/openproject-mcp-server/issues/53)) ([24be632](https://github.com/gerket/openproject-mcp-server/commit/24be6328aaf3ce93ef0312a5c2b5b7196e097bc9))


### Bug Fixes

* **api:** wrap bare-string long-text custom fields using form schema ([#50](https://github.com/gerket/openproject-mcp-server/issues/50)) ([5359309](https://github.com/gerket/openproject-mcp-server/commit/5359309617afc5aef54fc9f0250cb78672da5e85))

## [4.0.0](https://github.com/gerket/openproject-mcp-server/compare/v3.0.0...v4.0.0) (2026-06-20)


### ⚠ BREAKING CHANGES

* **server:** fastmcp 3.0 removed the include_tags and exclude_tags constructor arguments, changed the mcp.tool decorator to return plain functions instead of FunctionTool wrappers, and replaced the get_tools method with list_tools. All call sites and test patterns were migrated to the new API.

### Features

* **ci:** require scope in all PR titles, force 4.0.0 release ([#31](https://github.com/gerket/openproject-mcp-server/issues/31)) ([eef1ca2](https://github.com/gerket/openproject-mcp-server/commit/eef1ca2966c262fbc7f478890222b6e5c3c42f93))
* **server:** upgrade to fastmcp 3.x ([#22](https://github.com/gerket/openproject-mcp-server/issues/22)) ([46329d8](https://github.com/gerket/openproject-mcp-server/commit/46329d8d9064b35bc5854051f9ab3bca8179749f))


### Bug Fixes

* **ci:** upgrade release-please-action to v5 (node24), drop invalid package-name input ([#28](https://github.com/gerket/openproject-mcp-server/issues/28)) ([70a85d0](https://github.com/gerket/openproject-mcp-server/commit/70a85d0467b404471a0c718d7bbfe294f9466eab))
* **release:** add packages section with include-component-in-tag false ([#34](https://github.com/gerket/openproject-mcp-server/issues/34)) ([2a22cda](https://github.com/gerket/openproject-mcp-server/commit/2a22cdaf0d3564ad01fb2396f2a6a94b14309ce8))
* **release:** set manifest version to 3.0.0 to match last tag ([#33](https://github.com/gerket/openproject-mcp-server/issues/33)) ([d080c15](https://github.com/gerket/openproject-mcp-server/commit/d080c15ce02c1b65b666478692ebf4bd08a6db81))
* **release:** set PR title pattern to use release scope ([#48](https://github.com/gerket/openproject-mcp-server/issues/48)) ([1269ad7](https://github.com/gerket/openproject-mcp-server/commit/1269ad71f1caa40ad6d3f05e03659975602f09b9))


### Documentation

* **docs:** document BREAKING CHANGE footer convention for major releases ([#46](https://github.com/gerket/openproject-mcp-server/issues/46)) ([f30b3dd](https://github.com/gerket/openproject-mcp-server/commit/f30b3dd629e338ee37d71d4323819b195f1e4ac3))
* **docs:** never enable auto-merge when opening a PR ([#35](https://github.com/gerket/openproject-mcp-server/issues/35)) ([02384b0](https://github.com/gerket/openproject-mcp-server/commit/02384b04eadd4d45c7911de69c67a8e8424948e6))

## [3.0.0] — 2026-06-20

Complete rewrite from a single-file monolith to a modular 25-module server.

### Added
- **120 tools** across 25 modules covering the full actionable OpenProject v3 API
- **Tag-based filtering** — `read`/`write`, category, `admin`, `core`/`situational`, composite tags; control exposed tools with `OPENPROJECT_MCP_INCLUDE_TAGS` / `OPENPROJECT_MCP_EXCLUDE_TAGS`
- **`admin` permission tag** — hide admin-only tools from non-admin tokens with `OPENPROJECT_MCP_EXCLUDE_TAGS=admin`
- **`storage` category tag** — hide file-server tools on instances without OneDrive/Nextcloud
- Phase E: user management (`create_user`, `update_user`), principals, placeholder users, preferences
- Phase F: documents (list/get/update), file storages, file links (list/get/create/delete), project-storage links
- Phase G: work package categories, views
- Phase D: custom actions (list/get/execute), version lifecycle (update/delete)
- Phase C: saved queries (full CRUD + star/unstar), env-var tag filtering
- Phase B: watchers, activity editing, available assignees, reminders
- **192 unit tests** + **79 live integration tests** with a one-time setup script (`scripts/setup_test_project.py`)
- Integration test bot user (`mcp-test-bot`) for notification testing
- `api_paths` session fixture — skips tests with spec-based messages for absent endpoints
- Release workflow (`.github/workflows/release.yml`)

### Changed
- Modular architecture: `src/tools/` (25 modules) replacing single-file implementation
- `uv` replaces pip; `uv run openproject-mcp` is the canonical run command
- Tests restructured: `tests/unit/` (192 tests) + `tests/integration/` (79 tests)
- `get_time_entry_activities` now uses form schema (no `/time_entries/activities` endpoint in v3)
- `get_memberships` filter fixed: `user` → `principal`
- `update_activity` payload fixed: `{"comment": "string"}` not `{"comment": {"raw": "..."}}`
- Server startup: import errors propagate immediately — no silent partial loading

### Removed
- Single-file `openproject-mcp.legacy.py` (135KB)
- Non-functional entry point scripts (`openproject-mcp-http.py`, `-sse.py`, `-fastmcp.py`)
- `requirements.txt` — `pyproject.toml` is the source of truth
- Cost entry tools (`list_cost_types`, `list_cost_entries`, create/update/delete) — endpoints not in core v3 API; replaced with `list_budgets` + `get_budget`

### Fixed
- `conftest.py` default project slug `"infrastructure"` → `"mcp-test"`
- Stale `--ignore=test_live_integration.py` in `pyproject.toml` addopts
- `check_permissions` now tagged `core`/`core-read`
- `assign_work_package`, `unassign_work_package` now tagged `situational`
- `mark_notification_read`, `generate_this_week_report`, `generate_last_week_report` now tagged `situational`

## [2.0.0] — 2026-06-19

Initial modular rewrite — CI, pytest, pre-commit, packaging, tag system introduced.

## [1.0.0] — 2026-06-16

Original single-file implementation (`openproject-mcp.legacy.py`).
