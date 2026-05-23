# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.3] - 2026-05-23

### Added

- **`relic_annotate action=delete`**: agents can now remove a specific annotation by (file, rule) without touching others.
- **Annotations in session_start**: `relic_session_start` now returns the full annotations block inline so agents regain constraint context after compaction without an extra tool call.

### Fixed

- **MCP tool count**: docstring, README, and audit output now correctly say "7 tools" (was "4 tools") — `relic_session_start`, `relic_checkpoint`, and `relic_annotate` were omitted.
- **Checkpoint sessions counter**: sessions incremented on load instead of save, causing the counter to stay at 1 across multiple saves. Now correctly increments on each `save` call.
- **Annotation path mismatch**: annotations saved with a `./` prefix (e.g. `./relic/cli.py`) were not matched against graph paths (`relic/cli.py`). `_norm()` now strips leading `./` and `/`.
- **MCP checkpoint schema**: `done`, `in_progress`, `constraints`, and `next_steps` items had no explicit properties — agents guessed field names and produced garbage like `| medium | medium`. Full item schemas added.
- **Empty `checkpoints/` directory**: `_checkpoint_path()` was calling `mkdir` eagerly on reads, creating the directory even when no named checkpoint existed. `mkdir` now only runs in `_write()`.
- **`task_name` as routing key**: passing only `task_name` (without `task`) now routes to the correct named checkpoint file instead of always writing the default `checkpoint.toon`.

## [0.9.2] - 2026-05-19

### Added

- **Boot animation**: `relic init` and `relic --version` (on TTY) play a short chain-draw animation — two hexagons linked by a chain, closing into a loop, flashing, then settling into the brand mark with version and tagline.
- **Index progress counter**: `relic index` and `relic init` show a live `done/total` file counter with the current filename while building the graph instead of a plain spinner.
- **`relic stats` index age**: new `index_age` field shows how stale the on-disk graph is (e.g. "3m ago", "1h 20m ago").
- **`relic checkpoint load --pretty`**: rich rendering for checkpoints — sections for done, in-progress (with ASCII progress bars), constraints, and next steps.
- **`relic checkpoint list` empty-state hint**: when no checkpoints exist, prints `relic checkpoint save --name <task>` as a reminder.
- **Annotations wrapping**: long annotation rules wrap at terminal width instead of overflowing.

### Fixed

- **Progress bar terminal corruption**: `BarColumn` left stray ANSI codes on wide terminals and rendered unfilled portion in red. Replaced with `MofNCompleteColumn` (e.g. `42/55`) — clean, no color issues.

## [0.9.1] - 2026-05-19

### Fixed

- **`relic checkpoint list` crash**: `style.BRAND` attribute does not exist; replaced with `style.MARK`. Discovered during dogfood testing immediately after 0.9.0 release.

## [0.9.0] - 2026-05-19

### Added

- **Session memory — checkpoint system**: agents working on long PRs across multiple sessions and context compactions no longer lose task state. `relic_session_start` (new MCP tool, MUST call at conversation start) restores phase, done files, in-progress focus, discovered constraints, and next steps in one ~450-token call.
- **`relic_checkpoint` MCP tool**: `save` (delta merge — done/constraints additive, in_progress/next_steps replace), `load`, `close` (deletes checkpoint + logs one line), `list`. Named tasks via `task=NAME` for parallel work.
- **`relic_annotate` MCP tool**: attach a constraint or note to a file — surfaces automatically in every future `relic_query` for that file. `permanent=true` for codebase invariants (survive checkpoint close indefinitely); default is task-scoped (cleaned up on `relic_checkpoint close`).
- **Annotations surface in `relic_query`**: `relic_query <file>` now appends an `annotations[N]{scope,rule,added}` TOON block when annotations exist for that file.
- **CLI commands**: `relic checkpoint save|load|close|list|log`, `relic annotate <file> <rule> [--permanent]`, `relic annotations [file]`.
- **Storage**: `.knowledge/checkpoint.toon` (default), `.knowledge/checkpoints/NAME.toon` (named), `.knowledge/checkpoint_log.toon` (closed-task history), `.knowledge/annotations.toon`. All TOON format, no JSON or Markdown.
- **CLAUDE.md rules updated**: `relic_session_start`, `relic_checkpoint save/close`, and `relic_annotate` rules added to all agent config templates.

### Changed

- `TAX_HEALTHY` raised 1800→2100, `TAX_WARN` raised 2400→2800 to reflect 7 MCP tools (~1950 token baseline).

## [0.8.3] - 2026-05-11

### Fixed

- **`relic audit` sampling**: switched from in-degree (hub files) to out-degree (files that import many things) so savings estimates reflect where relic actually helps most. Hub files at depth=2 produced inflated TOON sizes that made savings look negative on large codebases like ansible.
- **`relic audit` depth mismatch**: sample depth changed from 2 to 1, aligning the TOON token count with the manual baseline (focus file + direct imports). Depth=2 unfairly inflated the TOON without a matching increase in the manual comparison.

## [0.8.2] - 2026-05-11

### Fixed

- **Treesitter optional import crash**: `relic index` no longer crashes with `ModuleNotFoundError: No module named 'tree_sitter_language_pack'` on codebases containing C#, Kotlin, Scala, PHP, or Swift files when the `relic-graph[treesitter]` extra is not installed. Parser registration is now silently skipped if the package is absent.

## [0.8.1] - 2026-05-11

### Fixed

- **`relic benchmark --vs ripgrep` verdict**: no longer contradicts itself — shows "relic wins" when token savings are positive regardless of codebase size; small codebase shown as a note, not an override.
- **`relic audit` negative savings**: explains why net savings can be negative (hub files pull large subgraphs) instead of showing a confusing red number with no context.

### Added

- **CI release guard**: PRs that bump `pyproject.toml` version without updating `CHANGELOG.md` now fail CI with a clear error.
- **Smoke tests**: `relic centrality`, `relic cycles`, `relic impact`, `relic diff`, and `relic viz` added to the e2e CI smoke suite.

## [0.8.0] - 2026-05-11

### Added

- **`relic centrality`**: PageRank + betweenness centrality on the file dependency graph. Pure-Python power iteration — no scipy/numpy required. Identifies load-bearing files before refactoring.
- **`relic viz`**: self-contained D3.js v7 force-directed knowledge graph in the browser. Node size = PageRank, color = community (Nord palette), edge opacity = evidence quality. Click node → blast-radius overlay; double-click → 2-hop focus mode with auto-zoom; filter by language/community/subproject with auto-pan.
- **`relic cycles`**: circular dependency detection via `nx.simple_cycles()`. Chains shown shortest first. MCP shorthand: `relic_query "cycles"`.
- **`relic uninit <agent|all>`**: removes relic MCP registration and instruction block — reverses `relic --init`.
- **`relic uninstall [--yes]`**: full project cleanup — uninits all agents, removes `.knowledge/`, then uninstalls `relic-graph` via pip or uv.
- **`relic benchmark --vs ripgrep`**: compares `relic_query` vs ripgrep token cost for a symbol search, with verdict based on codebase size.
- **Multi-file audit sampling**: `relic audit` now samples top-5 files by import count instead of 1, giving a representative savings estimate.
- **Small codebase advisory**: `relic index` warns when codebase < 40 files and suggests `relic uninit`.
- **MCP config fix**: `relic --init claude` now correctly writes to `.mcp.json` (project-scope). The previous target `.claude/settings.json` was silently ignored by Claude Code for MCP server registration.

### Fixed

- **`nx.pagerank` numpy dependency**: replaced with pure-Python power iteration — no scipy or numpy required.

## [0.7.0] - 2026-05-10

### Added

- **`relic centrality`**: PageRank + betweenness centrality weights on the file dependency graph (released as part of Phase 10, consolidated into 0.8.0).
- **`relic viz`**: interactive D3.js knowledge graph (released as part of Phase 10, consolidated into 0.8.0).

## [0.6.0] - 2026-05-09

### Added

- **Edge evidence labels**: every import/use/call/extend edge carries an `evidence` attribute — `ast` (Python), `treesitter` (Go/Rust/Java/C#/Kotlin/Scala/PHP/Swift), `regex` (TypeScript/JavaScript), `convention` (test mapping). Agents can see how trustworthy each edge is.
- **Community detection**: Louvain clustering on the file import graph. Each file node gets a `community` integer. `relic communities` CLI command shows community tables; communities surface as architecture boundaries.
- **`relic impact TARGET`**: transitive blast-radius — every file that transitively imports/uses/calls TARGET. MCP shorthand: `relic_query "impact:TARGET"`.
- **`relic path SOURCE DEST`**: shortest dependency path between two files or symbols. MCP shorthand: `relic_query "SOURCE->DEST"`.
- **Languages batch 2**: C# (`.cs`), Kotlin (`.kt`, `.kts`), Scala (`.scala`), PHP (`.php`), Swift (`.swift`) via `tree-sitter-language-pack` (requires `relic-graph[treesitter]`).
- **Static doc indexing**: Markdown H1/H2 headings, OpenAPI/Swagger endpoints (`GET /path`), JSON Schema `definitions`/`$defs`, `pyproject.toml` package + scripts, `package.json` name + scripts — all indexed as symbols.
- **`relic communities` CLI command**: shows file clusters discovered by Louvain graph clustering.

## [0.5.1] - 2026-05-09

### Fixed

- **`relic index` / `index.toon`**: `full_index_to_toon` now includes `intent` column in the symbols table (`{name,type,file,line,signature,intent}`). Previously only `relic_query` showed intent; the human-readable flat index omitted it.

## [0.5.0] - 2026-05-09

### Added

- **Symbol intent**: first line of docstring or leading comment per symbol stored
  as an `intent` field (max 80 chars). Visible in `relic_query` exports table
  (`exports[N]{name,type,line,signature,intent}`) and `relic_search` results.
- **Decorator index**: decorator names and literal arguments indexed per symbol
  (max 5). Surfaces in `relic_query` as a `decorators[N]{symbol,decorator,args}`
  table. Decorator-matched search results show `via=decorator:<name>`.
- **String literal index**: string constants ≥ 8 chars inside function bodies
  indexed in an inverted lookup (max 20 per symbol, max 200 chars each). Search
  by quoting the query: `relic_search '"payment failed"'`. Results in a
  `literal_matches[N]{value,symbol,file,line}` table.
- **Cost header**: every MCP response emits a second header line
  `cost{response_tokens,focus_file_tokens}`. Agents use `focus_file_tokens` to
  apply the SKIP rule without an extra roundtrip.
- **Tiered agent rules**: MUST/SHOULD/SKIP tiers replace the flat MUST list.
  `relic_query` is skippable for small isolated files (< 200 tokens, 0 callers).
  `relic_query <symbol>` demoted from MUST to SHOULD.
- **`relic audit --usage`**: shows per-tool MCP call counts from
  `.knowledge/usage.json`, written by the MCP server after each call.
- **`relic_query include_intent` parameter**: opt-in `include_intent=false` drops
  the `intent` column from exports (saves ~10% tokens on very large graphs).
- **Tree-sitter semantic fields**: Go, Rust, and Java parsers now extract `intent`
  (leading `///` / `//` / Javadoc comment) and decorators / `#[attrs]` /
  `@Annotations` alongside symbol definitions.
- **Rich markup stripping**: string literal indexer strips `[bold red]...[/bold red]`
  markup before storing, preventing terminal control sequences from leaking into
  search results.

## [0.4.2] - 2026-05-07

### Added

- **Incremental reindex**: `relic_reindex` stat-sweeps the project tree and
  reparses only files whose mtime changed since the last index. Sub-second on
  large monorepos. Backed by a new `.knowledge/mtimes.json` sidecar (atomic
  writes).
- **Freshness header**: every MCP response is prefixed with
  `index{age_s,stale,files_changed}`. Agents read it to decide when to call
  `relic_reindex`. Cached for 2 s so back-to-back calls in the same turn pay
  the stat-sweep cost only once.

### Changed

- **`relic_reindex` MCP tool** is now incremental-only. If no index exists yet
  the call returns a clear error asking the user to run `relic index` once
  manually — the MCP server intentionally does not perform full cold-start
  rebuilds (they would blow past client request timeouts on large repos).

### Removed

- **`relic_stats` MCP tool**: removed. Freshness rides on every response
  header instead. The `relic stats` CLI command is unchanged for human use.
- **`relic watch` CLI command + `relic/watcher.py`**: removed. With incremental
  reindex and the freshness header, the agent owns staleness — a separate
  background watcher process (and the `watchdog` dependency) is no longer
  needed.

## [0.4.1] - 2026-05-06

### Fixed

- Absolute GitHub URLs in README so PyPI renders images and links correctly.

## [0.4.0] - 2026-05-06

### Added

- **Calls / called-by edges**: `calls` and `called_by` TOON tables show which
  functions call which, at the symbol level, without reading source files.
- **Tree-sitter support** (optional `relic-graph[treesitter]` extra): Go, Rust,
  and Java source files are now indexed via `tree-sitter-language-pack` —
  structs, interfaces, functions, enums, traits, methods, and import edges.
- **`relic --init <agent>`**: writes agent instructions and MCP server
  registration in one command for Claude Code, Cursor, GitHub Copilot, and
  OpenAI Codex. Re-running is safe — updates existing block without duplicating.
- **`.relicignore`**: glob-based exclusion file (same syntax as `.gitignore`)
  to skip generated, vendored, or noisy directories from indexing.
- **`relic index` delta + skip stats**: shows new/removed files, changed
  symbols, skipped directories, and `.relicignore` exclusion counts after each
  full rebuild.
- **Zero-config**: all commands work without a `relic.yaml` — subproject labels
  are optional. Every source file with a recognized extension is indexed
  automatically.
- **`max_neighbor_symbols` + `exclude_tests` params** on `relic_query`: cap
  neighbor symbol count and filter test-file symbols from output to reduce
  token cost on large graphs.

### Changed

- TOON `exports` table gained `signature` column (was already in v0.2.0 output
  but column header was implicit).
- `relic index` now prints a structured delta instead of a raw file list.

## [0.2.3] - 2026-05-05

### Fixed

- `relic --version` now reads version dynamically from package metadata instead of a hardcoded string.
- `relic --update` uv fallback uses `uv tool upgrade` instead of invalid `uv tool install --upgrade`.

## [0.2.2] - 2026-05-05

### Fixed

- Added `readme` and `license` fields to pyproject.toml so PyPI renders the project page correctly.

## [0.2.1] - 2026-05-05

### Changed

- Package renamed to `relic-graph` for PyPI distribution.
- `relic --update` now upgrades from PyPI instead of GitHub.
- Dependency floors bumped: networkx >=3.6.1, mcp >=1.27.0, ruff >=0.15.12.

## [0.2.0] - 2026-05-04

### Added

- **Function signatures**: Symbol nodes carry full signatures extracted from
  Python AST and TypeScript regex. Agents see parameter types, return types,
  and arity without reading source files.
- **Test file mapping**: Convention-based `tested_by`/`tests` edges
  (`test_foo.py`, `foo.test.ts`, `__tests__/`). Agents stop grepping for
  test files — the graph already knows.
- **Python class inheritance**: `extends` edges from `ast.ClassDef.bases`.
- **Batch query**: `relic_query "A B C"` returns one merged TOON instead of
  three separate calls. Cuts round-trips and header overhead.
- **Symbol-scoped query**: `relic_query Class.method` resolves dotted notation
  to the specific symbol, producing a smaller TOON than querying the whole file.
- **Blast radius / callers**: `uses` edges track `from X import Y` at symbol
  level. TOON output includes a `callers` section showing which files reference
  each exported symbol.
- **`relic diff`**: Compares on-disk source state against the last indexed graph.
  Shows new files, deleted files, and changed symbols so agents know whether to
  reindex.
- **Smart update**: `relic --update` now installs the latest GitHub release tag
  instead of tracking `main`.

## [0.1.0] - 2025-05-03

### Added

- **Core**: Static knowledge graph built from Python and TypeScript/JS
  source files using NetworkX. No LLM calls, no network access.
- **CLI commands**: `relic init`, `relic index`, `relic query`, `relic search`,
  `relic stats`, `relic watch`, `relic coverage`, `relic audit`,
  `relic benchmark`.
- **MCP server**: Four tools — `relic_query`, `relic_search`, `relic_reindex`,
  `relic_stats` — served over stdio for agent integration.
- **TOON output**: Token-Oriented Object Notation for compact, LLM-friendly
  graph serialization (300-1,200 tokens vs 5,000-40,000 for raw file reads).
- **Agent config**: `relic --init <agent>` writes instructions and MCP
  registration for Claude Code, Cursor, Copilot, and Codex.
- **Filesystem watcher**: `relic watch` auto-rebuilds the index on file
  changes with configurable debounce.
- **Coverage report**: `relic coverage` shows indexed vs skipped files with
  skip reasons (no parser, too large, symlink).
- **Token audit**: `relic audit` measures relic's own token footprint
  (instructions + MCP descriptions + sample query).
- **Benchmark**: `relic benchmark <file>` compares manual file reads vs
  relic-assisted TOON context.
- **CLI theme**: Nord-inspired colour palette with `⬢` brand mark, styled
  output via Rich.
- **Self-update**: `relic --update` pulls latest from GitHub and reinstalls.
- **Token budget tests**: Regression tests enforce instruction (≤ 800 tokens)
  and MCP description (≤ 500 tokens) budgets.
- **Cache stability tests**: MCP `list_tools()` output is byte-identical
  across calls with no dynamic content leakage.

[unreleased]: https://github.com/Swanand58/relic/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/Swanand58/relic/compare/v0.5.1...v0.6.0
[0.5.1]: https://github.com/Swanand58/relic/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/Swanand58/relic/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/Swanand58/relic/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/Swanand58/relic/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/Swanand58/relic/compare/v0.2.3...v0.4.0
[0.2.3]: https://github.com/Swanand58/relic/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/Swanand58/relic/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/Swanand58/relic/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/Swanand58/relic/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/Swanand58/relic/releases/tag/v0.1.0
