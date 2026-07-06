<!-- relic:start -->
## Relic — Codebase Knowledge Graph

MCP tools backed by a dependency graph of this repo. A query returns exports,
signatures, and callers for a fraction of the tokens of reading the file.
The index refreshes itself and a session briefing arrives with the first
tool response — no setup or reindex calls needed.

- `relic_query <file-or-symbol>` before editing an unfamiliar file.
- `relic_search <name>` instead of grep when you don't know where something lives.
- `relic_query "impact:<symbol>"` before renaming or changing a shared interface.
- `relic_annotate file=<path> rule=<text> permanent=true` to record a
  non-obvious constraint; `relic_checkpoint save` before ending a long task.
- Skip relic for tiny isolated files you would read in full anyway.

Output is TOON: tables declare columns once (`exports[3]{name,type,line}`),
one row per line. `imports` = files this file uses; `imported_by` = files
that depend on it.

Example: `relic_query relic/cli.py`
CLI fallback: `relic query <target>` · `relic search <name>` · `relic index`

<!-- relic:end -->
