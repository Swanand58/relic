"""MCP server — exposes relic knowledge graph as native tools for coding agents.

Seven tools:
  relic_session_start — restore task context at session start (call first, every time)
  relic_query         — dependency context for a file or symbol (call before editing)
  relic_search        — search symbols/files across the graph by name
  relic_reindex       — incremental rebuild after writing files
  relic_diff          — what changed since last index (new/deleted/changed files)
  relic_checkpoint    — save/load/close task state across sessions and compactions
  relic_annotate      — attach a constraint or note to a file path

Every response is prefixed with an `index{age_s,stale,files_changed}` header
so agents always know whether to call `relic_reindex` — there is no separate
"stats" tool to call.

Start with: relic mcp  (stdio transport, standard MCP protocol)

Configure in any MCP-compatible agent (.claude/settings.json, cursor settings, etc.):
    "mcpServers": {
        "relic": { "command": "relic", "args": ["mcp"] }
    }
"""

import asyncio
import json
import threading
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from relic import freshness as _freshness
from relic.checkpoint import (
    checkpoint_to_toon,
    close_checkpoint,
    list_checkpoints,
    load_checkpoint,
    save_checkpoint,
)
from relic.diff import compute_diff, diff_to_toon
from relic.indexer import incremental_index, load_graph
from relic.search import (
    available_subprojects,
    render_search_toon,
    search_graph,
    suggest_close_matches,
)
from relic.toon import candidates_to_toon, subgraph_to_toon

KNOWLEDGE_DIR = Path(".knowledge")
CONFIG_FILE = Path("relic.yaml")
USAGE_FILE = KNOWLEDGE_DIR / "usage.json"

server = Server("relic")

# ---------------------------------------------------------------------------
# In-memory graph cache (mtime-keyed, invalidated by reindex)
# ---------------------------------------------------------------------------

_G_CACHE: "object | None" = None  # nx.DiGraph at runtime
_G_CACHE_PATH: str = ""
_G_CACHE_MTIME: float = 0.0
_G_CACHE_LOCK = threading.Lock()


def _get_graph(knowledge_dir: Path) -> "tuple[object | None, str | None]":
    """Return (graph, None) from cache or disk, or (None, error_str) if missing."""
    global _G_CACHE, _G_CACHE_PATH, _G_CACHE_MTIME
    pkl = knowledge_dir / "index.pkl"
    _err = (
        "Error: no index found. Ask the user to run `relic index` "
        "in the project root once; subsequent reindexes are incremental."
    )
    if not pkl.exists():
        return None, _err
    try:
        abs_pkl = str(pkl.resolve())
        mtime = pkl.stat().st_mtime
    except OSError:
        return None, _err
    with _G_CACHE_LOCK:
        if _G_CACHE is not None and _G_CACHE_PATH == abs_pkl and mtime == _G_CACHE_MTIME:
            return _G_CACHE, None
        try:
            G = load_graph(knowledge_dir)
        except FileNotFoundError:
            return None, _err
        _G_CACHE = G
        _G_CACHE_PATH = abs_pkl
        _G_CACHE_MTIME = mtime
        return G, None


def _invalidate_graph_cache() -> None:
    global _G_CACHE
    with _G_CACHE_LOCK:
        _G_CACHE = None


# ---------------------------------------------------------------------------
# Session-level automation — auto-reindex on stale, auto-briefing on first call
#
# Both remove a "MUST remember to call X" rule from the agent instructions:
# enforcement that lives server-side works in every harness, hooks or not.
# ---------------------------------------------------------------------------

_session_lock = threading.Lock()
_last_call_ts: float = 0.0
_pending_notes: list[str] = []

# Stdio MCP servers are spawned per client session, so "first call in this
# process" ≈ "first call this session". Some clients keep the process alive
# across chats — re-brief after this much idle time.
BRIEFING_IDLE_S = 1800.0

# Tools that read the graph and benefit from a fresh index. relic_diff is
# excluded on purpose: its job is to show what changed *before* a reindex.
_AUTO_REINDEX_TOOLS = {"relic_query", "relic_search", "relic_session_start"}


def _add_note(text: str) -> None:
    with _session_lock:
        _pending_notes.append(text)


def _drain_notes() -> list[str]:
    with _session_lock:
        notes = list(_pending_notes)
        _pending_notes.clear()
        return notes


async def _auto_reindex_if_stale() -> None:
    """Reindex incrementally when the index is stale — no agent action needed."""
    try:
        f = _freshness.freshness(Path("."), KNOWLEDGE_DIR, _config_path())
    except Exception:
        return
    if not f.get("indexed") or not f.get("stale"):
        return
    try:
        _, summary = await asyncio.to_thread(incremental_index, Path("."), KNOWLEDGE_DIR, _config_path())
    except Exception:
        return  # header still reports stale; relic_reindex remains available
    _freshness.invalidate()
    _invalidate_graph_cache()
    changed = summary["added"] + summary["modified"] + summary["deleted"]
    _add_note(f"auto_reindex: {changed} file(s) updated in {summary['elapsed_s']:.2f}s")


def _maybe_queue_briefing(tool_name: str) -> None:
    """Queue the session briefing when this is the first call of a session."""
    global _last_call_ts
    import time as _time

    now = _time.time()
    with _session_lock:
        first_call = _last_call_ts == 0.0 or (now - _last_call_ts) > BRIEFING_IDLE_S
        _last_call_ts = now
    if not first_call or tool_name == "relic_session_start":
        return
    try:
        briefing = _briefing_body(None)
    except Exception:
        return
    _add_note("session_briefing (auto — first call this session):\n" + briefing)


# ---------------------------------------------------------------------------
# Usage tracking (in-process, persisted to .knowledge/usage.json)
# ---------------------------------------------------------------------------

_usage_lock = threading.Lock()
_USAGE_KEYS = (
    "query_count",
    "search_count",
    "reindex_count",
    "diff_count",
    "checkpoint_count",
    "annotate_count",
    "session_start_count",
    "total_response_tokens",
    "responses_under_200_tokens",
)


def _read_usage() -> dict:
    try:
        if USAGE_FILE.exists():
            return json.loads(USAGE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {k: 0 for k in _USAGE_KEYS}


def _write_usage(data: dict) -> None:
    try:
        KNOWLEDGE_DIR.mkdir(exist_ok=True)
        USAGE_FILE.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    except Exception:
        pass


def _track(call_type: str, response_tokens: int) -> None:
    with _usage_lock:
        data = _read_usage()
        count_key = f"{call_type}_count"
        if count_key in data:
            data[count_key] = data.get(count_key, 0) + 1
        data["total_response_tokens"] = data.get("total_response_tokens", 0) + response_tokens
        if response_tokens < 200:
            data["responses_under_200_tokens"] = data.get("responses_under_200_tokens", 0) + 1
        _write_usage(data)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _resolve_node(G, target: str) -> list[str]:
    """Find node IDs for a file path or symbol name.

    File-path resolution returns at most one match (paths are unique node IDs).
    Symbol-name resolution returns every matching symbol so callers can render
    a disambiguation list when more than one definition exists.

    Returns [] when nothing matches.
    """
    target_norm = target.lstrip("./")
    posix_norm = target_norm.replace("\\", "/")
    for candidate in [target, target_norm, posix_norm]:
        if candidate in G.nodes:
            return [candidate]
    matches: list[str] = []
    for n, d in G.nodes(data=True):
        if d.get("ntype") == "symbol" and d.get("name") == target:
            matches.append(n)
    return matches


def _bfs_subgraph(G, node_id: str, depth: int):
    """BFS traversal in both directions — returns subgraph within `depth` hops."""
    visited = {node_id}
    frontier = {node_id}
    for _ in range(depth):
        next_frontier = set()
        for n in frontier:
            next_frontier.update(G.predecessors(n))
            next_frontier.update(G.successors(n))
        next_frontier -= visited
        visited.update(next_frontier)
        frontier = next_frontier
    return G.subgraph(visited)


def _to_toon(
    subgraph,
    focus_path: str,
    *,
    exclude_tests: bool = False,
    max_neighbor_symbols: int = 0,
    include_intent: bool = True,
    max_neighbors: int = 0,
) -> str:
    file_nodes = [d for _, d in subgraph.nodes(data=True) if d.get("ntype") == "file"]
    symbol_nodes = [d for _, d in subgraph.nodes(data=True) if d.get("ntype") == "symbol"]
    import_edges = [(u, v) for u, v, d in subgraph.edges(data=True) if d.get("etype") == "imports"]
    define_edges = [(u, v) for u, v, d in subgraph.edges(data=True) if d.get("etype") == "defines"]
    extends_edges = [(u, v) for u, v, d in subgraph.edges(data=True) if d.get("etype") == "extends"]
    tested_by_edges = [(u, v) for u, v, d in subgraph.edges(data=True) if d.get("etype") == "tested_by"]
    uses_edges = [(u, v) for u, v, d in subgraph.edges(data=True) if d.get("etype") == "uses"]
    calls_edges = [(u, v) for u, v, d in subgraph.edges(data=True) if d.get("etype") == "calls"]
    return subgraph_to_toon(
        focus_path=focus_path,
        file_nodes=file_nodes,
        symbol_nodes=symbol_nodes,
        import_edges=import_edges,
        define_edges=define_edges,
        extends_edges=extends_edges,
        tested_by_edges=tested_by_edges,
        uses_edges=uses_edges,
        calls_edges=calls_edges,
        exclude_tests=exclude_tests,
        max_neighbor_symbols=max_neighbor_symbols,
        include_intent=include_intent,
        max_neighbors=max_neighbors,
    )


def _config_path() -> Path | None:
    return CONFIG_FILE if CONFIG_FILE.exists() else None


def _freshness_header() -> str:
    """Compute the current freshness header (cheap; cached for 2s)."""
    f = _freshness.freshness(Path("."), KNOWLEDGE_DIR, _config_path())
    return _freshness.header(f)


def _wrap(text: str, focus_file_tokens: int = 0, call_type: str = "query") -> list[TextContent]:
    """Prefix freshness + cost headers onto a response and box it as TextContent."""
    notes = _drain_notes()
    if notes:
        text = "\n\n".join(notes) + "\n\n" + text
    response_tokens = max(1, len(text) // 4)
    cost_line = f"cost{{response_tokens,focus_file_tokens}}: {response_tokens},{focus_file_tokens}"
    full_text = f"{_freshness_header()}\n{cost_line}\n{text}"
    _track(call_type, response_tokens)
    return [TextContent(type="text", text=full_text)]


# ---------------------------------------------------------------------------
# Tool registry
# ---------------------------------------------------------------------------


@server.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="relic_query",
            description=(
                "Call before editing an unfamiliar file or renaming a symbol. Returns exports, "
                "imports, callers, signatures in a fraction of the tokens of reading the file. "
                "Ambiguous symbol → candidate list; re-query with full file path. "
                "Supports: batch (space-separated), Class.method notation, "
                "'impact:X' blast-radius, 'A->B' shortest path, 'cycles' detection."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "File path, symbol name, Class.method, or space-separated targets.",
                    },
                    "depth": {
                        "type": "integer",
                        "description": "BFS hops (default 2; use 1 for barrel files).",
                        "default": 2,
                    },
                    "exclude_tests": {
                        "type": "boolean",
                        "description": "Drop test symbols from neighbor_symbols (default true).",
                        "default": True,
                    },
                    "max_neighbor_symbols": {
                        "type": "integer",
                        "description": "Cap neighbor_symbols to top N by connectivity (default 30, 0 = unlimited).",
                        "default": 30,
                    },
                    "include_intent": {
                        "type": "boolean",
                        "description": "Include docstring intent and decorators in exports (default true).",
                        "default": True,
                    },
                },
                "required": ["target"],
            },
        ),
        Tool(
            name="relic_search",
            description=(
                "CALL INSTEAD OF GREP when you don't know where something lives. "
                "Ranked: exact > prefix > substring, well-connected nodes first; "
                "test files hidden unless include_tests=true. "
                "Returns TOON. Use kind=file|symbol to narrow; subproject= for monorepos."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "File path or symbol name (case-insensitive).",
                    },
                    "kind": {
                        "type": "string",
                        "description": "Filter: file, symbol, or all.",
                        "enum": ["file", "symbol", "all"],
                        "default": "all",
                    },
                    "subproject": {
                        "type": "string",
                        "description": "Restrict to one subproject (if configured in relic.yaml).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Max results per category.",
                        "default": 20,
                    },
                    "include_tests": {
                        "type": "boolean",
                        "description": "Include matches from test files (default false).",
                        "default": False,
                    },
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="relic_reindex",
            description=(
                "Rarely needed — the server runs an incremental auto-reindex on a stale "
                "index before every query/search. Call only to force a rebuild "
                "(e.g. after bulk file moves). "
                "If no index exists, user must run `relic index` once first."
            ),
            inputSchema={
                "type": "object",
                "properties": {},
            },
        ),
        Tool(
            name="relic_diff",
            description=(
                "Shows what changed since last index: added/deleted/modified files with "
                "symbol-level diffs. Call when stale=true and you want to understand "
                "the changes before reindexing."
            ),
            inputSchema={
                "type": "object",
                "properties": {},
            },
        ),
        Tool(
            name="relic_checkpoint",
            description=(
                "CALL AFTER FINISHING EACH FILE — survives context compaction. "
                "save: merge progress delta (done[], in_progress[], constraints[], next_steps[], phase). "
                "load: restore state as TOON. close: mark task done. list: show all. "
                "done/constraints are additive; in_progress/next_steps replace."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["save", "load", "close", "list"]},
                    "task": {
                        "type": "string",
                        "description": "Named task key — omit for single default checkpoint.",
                    },
                    "task_name": {"type": "string", "description": "Alias for task."},
                    "phase": {"type": "string"},
                    "done": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": '"<file>: <note>" per completed file. Additive.',
                    },
                    "in_progress": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": '"<file>: <current focus>". Replaces previous list.',
                    },
                    "constraints": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": '"<file>: <rule>" invariants to remember. Additive.',
                    },
                    "next_steps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Next actions, most urgent first. Replaces previous list.",
                    },
                },
                "required": ["action"],
            },
        ),
        Tool(
            name="relic_session_start",
            description=(
                "FIRST CALL every session. Returns graph briefing (hot files, graph stats) "
                "plus task checkpoint state in one TOON. "
                "Replaces reading CLAUDE.md and multiple files manually. "
                "Pass task= to restore a named checkpoint."
            ),
            inputSchema={
                "type": "object",
                "properties": {"task": {"type": "string"}},
            },
        ),
        Tool(
            name="relic_annotate",
            description=(
                "CALL WHEN you re-read a section twice to understand it — annotate the why. "
                "Annotations surface in every future relic_query for that file. "
                "permanent=true: survives checkpoint close (codebase invariants). "
                "action=delete: remove exact rule."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "file": {"type": "string", "description": "File path (relative to project root)."},
                    "rule": {"type": "string", "description": "Constraint or note to attach or delete."},
                    "action": {
                        "type": "string",
                        "enum": ["add", "delete"],
                        "description": "add (default) or delete.",
                    },
                    "permanent": {"type": "boolean", "description": "Survive checkpoint close (default false)."},
                },
                "required": ["file", "rule"],
            },
        ),
    ]


# ---------------------------------------------------------------------------
# Tool dispatch
# ---------------------------------------------------------------------------


@server.call_tool()
async def call_tool(name: str, arguments: dict | None) -> list[TextContent]:
    args = arguments or {}
    if name in _AUTO_REINDEX_TOOLS:
        await _auto_reindex_if_stale()
    _maybe_queue_briefing(name)
    if name == "relic_query":
        return _handle_query(args)
    if name == "relic_search":
        return _handle_search(args)
    if name == "relic_reindex":
        return await _handle_reindex()
    if name == "relic_diff":
        return _handle_diff()
    if name == "relic_checkpoint":
        return _handle_checkpoint(args)
    if name == "relic_session_start":
        return _handle_session_start(args)
    if name == "relic_annotate":
        return _handle_annotate(args)
    raise ValueError(f"Unknown tool: {name}")


def _resolve_dotted(G, target: str) -> list[str]:
    """Resolve dotted notation like ``ClassName.method`` to a symbol node.

    Returns matching node IDs, or [] if no match.
    """
    if "." not in target:
        return []
    parts = target.split(".", 1)
    parent_name, child_name = parts[0], parts[1]

    for n, d in G.nodes(data=True):
        if d.get("ntype") != "symbol" or d.get("name") != child_name:
            continue
        file_path = d.get("path", "")
        parent_matches = [
            pn
            for pn, pd in G.nodes(data=True)
            if pd.get("ntype") == "symbol" and pd.get("name") == parent_name and pd.get("path") == file_path
        ]
        if parent_matches:
            return [n]

    for n, d in G.nodes(data=True):
        if d.get("ntype") != "symbol" or d.get("name") != child_name:
            continue
        if parent_name in d.get("path", ""):
            return [n]

    return []


def _focus_file_tokens(G, node_id: str) -> int:
    """Estimate on-disk token cost of the focus file (bytes ÷ 4)."""
    try:
        node_data = G.nodes.get(node_id, {})
        focus_path = node_data.get("path", node_id) if node_data.get("ntype") == "symbol" else node_id
        p = Path(focus_path)
        if not p.is_absolute():
            p = Path(".") / p
        if p.exists():
            return max(1, p.stat().st_size // 4)
    except Exception:
        pass
    return 0


def _handle_query(args: dict) -> list[TextContent]:
    target: str = args.get("target", "")
    depth: int = int(args.get("depth", 2))
    exclude_tests: bool = args.get("exclude_tests", True)
    max_neighbor_symbols: int = int(args.get("max_neighbor_symbols", 30))
    include_intent: bool = args.get("include_intent", True)

    if not target:
        return _wrap("Error: target is required.", call_type="query")

    # Shorthand: "impact:TARGET" → blast-radius analysis
    if target.startswith("impact:"):
        inner = target[len("impact:") :].strip()
        G, err = _get_graph(KNOWLEDGE_DIR)
        if err:
            return _wrap(err, call_type="query")
        from relic.impact import compute_impact, render_impact_toon

        result = compute_impact(G, inner, max_depth=depth)
        if result is None:
            return _wrap(f"Not found: '{inner}'. Use relic_search to explore.", call_type="query")
        return _wrap(render_impact_toon(inner, result), call_type="query")

    # Shorthand: "cycles" → circular dependency detection
    if target.strip().lower() == "cycles":
        G, err = _get_graph(KNOWLEDGE_DIR)
        if err:
            return _wrap(err, call_type="query")
        from relic.cycles import compute_cycles, render_cycles_toon

        cycles = compute_cycles(G)
        return _wrap(render_cycles_toon(cycles), call_type="query")

    # Shorthand: "A->B" → shortest path
    if "->" in target and not target.startswith("-"):
        parts = target.split("->", 1)
        src, dst = parts[0].strip(), parts[1].strip()
        G, err = _get_graph(KNOWLEDGE_DIR)
        if err:
            return _wrap(err, call_type="query")
        from relic.impact import compute_path, render_path_toon

        result = compute_path(G, src, dst)
        if result is None:
            return _wrap(f"No path found between '{src}' and '{dst}'.", call_type="query")
        return _wrap(render_path_toon(src, dst, result), call_type="query")

    G, err = _get_graph(KNOWLEDGE_DIR)
    if err:
        return _wrap(err, call_type="query")

    targets = target.split() if " " in target else [target]
    focus_tokens = _focus_file_tokens(G, targets[0])

    if len(targets) == 1:
        toon = _query_single(
            G,
            targets[0],
            depth,
            exclude_tests=exclude_tests,
            max_neighbor_symbols=max_neighbor_symbols,
            include_intent=include_intent,
        )
        # Reinforce token savings when relic clearly won vs Read
        response_tokens = max(1, len(toon) // 4)
        if focus_tokens > 500 and focus_tokens > response_tokens:
            saved = focus_tokens - response_tokens
            toon += f"\n\n# relic_query={response_tokens} tokens vs Read={focus_tokens} tokens (saved {saved})"
        return _wrap(toon, focus_file_tokens=focus_tokens, call_type="query")

    sections = [
        _query_single(
            G,
            t,
            depth,
            exclude_tests=exclude_tests,
            max_neighbor_symbols=max_neighbor_symbols,
            include_intent=include_intent,
        )
        for t in targets
    ]
    return _wrap("\n\n---\n\n".join(sections), focus_file_tokens=focus_tokens, call_type="query")


def _query_single(
    G,
    target: str,
    depth: int,
    *,
    exclude_tests: bool = False,
    max_neighbor_symbols: int = 0,
    include_intent: bool = True,
) -> str:
    """Resolve and render a single target as a TOON string (no header)."""
    matches = _resolve_dotted(G, target)
    if not matches:
        matches = _resolve_node(G, target)

    if not matches:
        suggestions = suggest_close_matches(G, target)
        msg = f"Not found: '{target}'."
        if suggestions:
            msg += "\n\nDid you mean?\n  " + "\n  ".join(suggestions)
        msg += "\n\nUse relic_search to explore, or relic_reindex if the file was added recently."
        return msg

    if len(matches) > 1:
        candidates = [G.nodes[n] for n in matches]
        return candidates_to_toon(target, candidates)

    node_id = matches[0]

    # Hub nodes explode at depth 2 — the response can cost more than reading
    # the file. Clamp the default depth; an explicit depth >= 3 overrides.
    clamp_note = ""
    degree = G.degree(node_id)
    if depth == 2 and degree > 40:
        depth = 1
        clamp_note = f"# hub node (degree {degree}) — depth clamped to 1; pass depth=3 to force a wider view"

    subgraph = _bfs_subgraph(G, node_id, depth)

    node_data = G.nodes[node_id]
    focus_path = node_data.get("path", node_id) if node_data.get("ntype") == "symbol" else node_id

    toon = _to_toon(
        subgraph,
        focus_path,
        exclude_tests=exclude_tests,
        max_neighbor_symbols=max_neighbor_symbols,
        include_intent=include_intent,
        max_neighbors=15,
    )

    # Append any annotations for the focus file
    from relic.annotations import annotations_to_toon

    ann = annotations_to_toon(focus_path)
    if ann:
        toon = toon + "\n\n" + ann

    if clamp_note:
        toon = clamp_note + "\n\n" + toon

    return toon


def _handle_search(args: dict) -> list[TextContent]:
    query: str = args.get("query", "")
    kind: str = args.get("kind", "all")
    subproject = args.get("subproject") or None
    limit: int = int(args.get("limit", 20))
    include_tests: bool = bool(args.get("include_tests", False))

    if not query:
        return _wrap("Error: query is required.", call_type="search")

    G, err = _get_graph(KNOWLEDGE_DIR)
    if err:
        return _wrap(err, call_type="search")

    if subproject:
        available = available_subprojects(G)
        if subproject not in available:
            avail_str = ", ".join(sorted(available)) or "(none indexed)"
            return _wrap(f"Error: no such subproject '{subproject}'. Available: {avail_str}.", call_type="search")

    file_matches, symbol_matches, literal_matches = search_graph(
        G,
        query,
        kind=kind,
        subproject=subproject,
        limit=limit,  # type: ignore[arg-type]
    )

    # Test files rank high by name similarity but are rarely what the agent
    # wants — hide them by default so the signal stays on source files.
    hidden = 0
    if not include_tests:
        from relic.indexer import _is_test_file

        kept_files = [d for d in file_matches if not _is_test_file(d.get("path", ""))]
        kept_symbols = [d for d in symbol_matches if not _is_test_file(d.get("path", ""))]
        hidden = (len(file_matches) - len(kept_files)) + (len(symbol_matches) - len(kept_symbols))
        file_matches, symbol_matches = kept_files, kept_symbols

    body = render_search_toon(query, file_matches, symbol_matches, literal_matches)
    if hidden:
        body += f"\n\n# {hidden} test match(es) hidden — pass include_tests=true to show"
    return _wrap(body, call_type="search")


async def _handle_reindex() -> list[TextContent]:
    config = _config_path()
    try:
        G, summary = await asyncio.to_thread(incremental_index, Path("."), KNOWLEDGE_DIR, config)
    except FileNotFoundError:
        return _wrap(
            "Error: no index found. Ask the user to run `relic index` "
            "in the project root once; subsequent reindexes are incremental.",
            call_type="reindex",
        )
    except Exception as exc:
        return _wrap(f"Reindex failed: {exc}", call_type="reindex")

    # Reindex changed the on-disk state — drop caches so next call reflects reality.
    _freshness.invalidate()
    _invalidate_graph_cache()

    file_count = sum(1 for _, d in G.nodes(data=True) if d.get("ntype") == "file")
    symbol_count = sum(1 for _, d in G.nodes(data=True) if d.get("ntype") == "symbol")
    edge_count = G.number_of_edges()

    body = (
        f"reindex: incremental in {summary['elapsed_s']:.2f}s\n"
        f"changed: +{summary['added']} new, ~{summary['modified']} modified, "
        f"-{summary['deleted']} deleted, ={summary['unchanged']} unchanged\n"
        f"files: {file_count}\nsymbols: {symbol_count}\nedges: {edge_count}"
    )
    return _wrap(body, call_type="reindex")


def _handle_diff() -> list[TextContent]:
    if not KNOWLEDGE_DIR.exists():
        return _wrap(
            "Error: no index found. Ask the user to run `relic index` "
            "in the project root once; subsequent reindexes are incremental.",
            call_type="diff",
        )
    try:
        result = compute_diff(Path("."), KNOWLEDGE_DIR, _config_path())
    except Exception as exc:
        return _wrap(f"Error computing diff: {exc}", call_type="diff")

    if not result["stale"]:
        return _wrap("status: up-to-date — no changes since last index", call_type="diff")
    return _wrap(diff_to_toon(result), call_type="diff")


def _coerce_checkpoint_entries(items: list | None, key_field: str, val_field: str) -> list[dict] | None:
    """Accept both '<key>: <value>' strings (current schema) and dicts (older clients)."""
    if items is None:
        return None
    out: list[dict] = []
    for it in items:
        if isinstance(it, dict):
            out.append(it)
        elif isinstance(it, str):
            key, _, val = it.partition(":")
            out.append({key_field: key.strip(), val_field: val.strip()})
    return out


def _handle_checkpoint(args: dict) -> list[TextContent]:
    action = args.get("action", "")
    task = args.get("task") or None

    if action == "load":
        cp = load_checkpoint(task)
        if not cp:
            label = f" '{task}'" if task else ""
            return _wrap(f"no active checkpoint{label} — call save to create one.", call_type="checkpoint")
        return _wrap(checkpoint_to_toon(cp), call_type="checkpoint")

    if action == "save":
        next_steps = args.get("next_steps")
        if next_steps is not None:
            next_steps = [
                e if isinstance(e, dict) else {"task": str(e).strip(), "priority": "medium"} for e in next_steps
            ]
        cp = save_checkpoint(
            task=task,
            phase=args.get("phase"),
            done=_coerce_checkpoint_entries(args.get("done"), "file", "note"),
            in_progress=_coerce_checkpoint_entries(args.get("in_progress"), "file", "focus"),
            constraints=_coerce_checkpoint_entries(args.get("constraints"), "file", "rule"),
            next_steps=next_steps,
            task_name=args.get("task_name"),
        )
        return _wrap(f"checkpoint saved: {cp.task} — {cp.phase or 'no phase set'}", call_type="checkpoint")

    if action == "close":
        existed = close_checkpoint(task)
        if not existed:
            label = f" '{task}'" if task else ""
            return _wrap(f"no active checkpoint{label} to close.", call_type="checkpoint")
        return _wrap("checkpoint closed and logged. .knowledge/checkpoint.toon deleted.", call_type="checkpoint")

    if action == "list":
        active = list_checkpoints()
        if not active:
            return _wrap("no active checkpoints.", call_type="checkpoint")
        lines = [f"active_checkpoints[{len(active)}]{{task,phase,path}}:"]
        for name, path, cp in active:
            phase = cp.phase if cp else ""
            lines.append(f"  {name},{phase},{path}")
        return _wrap("\n".join(lines), call_type="checkpoint")

    return _wrap(f"unknown action '{action}'. use: save | load | close | list", call_type="checkpoint")


def _handle_annotate(args: dict) -> list[TextContent]:
    file = args.get("file", "").strip()
    rule = args.get("rule", "").strip()
    action = args.get("action", "add").strip()
    permanent = bool(args.get("permanent", False))

    if not file or not rule:
        return _wrap("Error: file and rule are required.", call_type="annotate")

    if action == "delete":
        from relic.annotations import delete_annotation

        removed = delete_annotation(file, rule)
        if removed:
            return _wrap(f"deleted annotation: {file}\nrule: {rule}", call_type="annotate")
        return _wrap(f"not found: no annotation matching file={file} rule={rule}", call_type="annotate")

    from relic.annotations import add_annotation

    add_annotation(file, rule, permanent=permanent)
    scope = "permanent" if permanent else "task-scoped"
    return _wrap(f"annotated: {file}\nscope: {scope}\nrule: {rule}", call_type="annotate")


def _handle_session_start(args: dict) -> list[TextContent]:
    task = args.get("task") or None
    return _wrap(_briefing_body(task), call_type="session_start")


def _briefing_body(task: str | None) -> str:
    """Graph summary + hot files + checkpoint + annotations as one TOON string.

    Served by relic_session_start, and auto-prepended to the first tool
    response of a session so the briefing arrives even when the agent never
    calls session_start explicitly.
    """
    import time as _time
    from datetime import datetime

    lines: list[str] = []

    # Graph briefing — always, regardless of checkpoint state
    G, graph_err = _get_graph(KNOWLEDGE_DIR)
    if G is not None:
        file_count = sum(1 for _, d in G.nodes(data=True) if d.get("ntype") == "file")
        symbol_count = sum(1 for _, d in G.nodes(data=True) if d.get("ntype") == "symbol")
        edge_count = G.number_of_edges()
        codebase_size = G.graph.get("codebase_fit", {}).get("verdict", "unknown")
        lines.append(
            f"graph_summary{{files,symbols,edges,codebase_size}}: "
            f"{file_count},{symbol_count},{edge_count},{codebase_size}"
        )

        # Hot files: top 5 most depended-upon by other files (import in-degree)
        in_deg: dict[str, int] = {}
        for u, v, d in G.edges(data=True):
            if d.get("etype") == "imports":
                in_deg[v] = in_deg.get(v, 0) + 1

        if in_deg:
            file_nodes = [(n, d) for n, d in G.nodes(data=True) if d.get("ntype") == "file"]
            hot = sorted(file_nodes, key=lambda x: in_deg.get(x[0], 0), reverse=True)[:5]
            lines.append("")
            lines.append(f"hot_files[{len(hot)}]{{path,imported_by}}:")
            for n, _ in hot:
                lines.append(f"  {n},{in_deg.get(n, 0)}")
    else:
        lines.append(f"graph: {graph_err or 'not indexed — run relic index first.'}")

    lines.append("")

    # Checkpoint section
    cp = load_checkpoint(task)
    if cp:
        cp_body = checkpoint_to_toon(cp)
        if cp.updated:
            try:
                updated_dt = datetime.fromisoformat(cp.updated)
                age_s = int(_time.time() - updated_dt.timestamp())
                if age_s > 7200:
                    h = age_s // 3600
                    m = (age_s % 3600) // 60
                    cp_body += (
                        f"\n\nWARNING: checkpoint is {h}h {m}m old — verify next_steps still reflect current state."
                    )
            except ValueError:
                pass
        lines.append(cp_body)
    else:
        lines.append("no task checkpoint — use relic_checkpoint save task=<name> to start tracking progress.")

    # Annotations section
    from relic.annotations import list_annotations

    anns = list_annotations()
    if anns:
        ann_lines = [f"\nannotations[{len(anns)}]{{file,scope,rule}}:"]
        for a in anns:
            ann_lines.append(f"  {a['file']},{a['scope']},{a['rule']}")
        lines.append("\n".join(ann_lines))

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def run() -> None:
    """Start the MCP stdio server."""

    async def _serve() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )

    asyncio.run(_serve())
