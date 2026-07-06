"""Claude Code hook handlers — structural enforcement for relic adoption.

Prose rules in CLAUDE.md decay as the context window fills; hooks fire on
every matching event for the whole session. Each handler reads the hook
payload from stdin (JSON), writes a hook response to stdout (JSON or
nothing), and always exits 0 — a broken hook must never block the user.

Wired by `relic --init claude` into .claude/settings.json:

  SessionStart (startup|resume|compact) → relic hook session-start
      Injects the graph briefing + a short usage reminder as
      additionalContext. The compact matcher is the important one: it
      re-teaches relic right after compaction, exactly where prose
      instructions get lost.

  PostToolUse (Edit|Write|MultiEdit) → relic hook post-edit
      Incremental reindex after file edits, so the index is already
      fresh even if the agent never issues another relic call.

  PreToolUse (Grep|Glob) → relic hook pre-grep
      When the pattern looks like a plain identifier, deny the grep once
      with a pointer to relic_search. Each pattern is only ever nudged
      once per project (state in .knowledge/nudged_patterns.json) so a
      deliberate re-grep always goes through.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

KNOWLEDGE_DIR = Path(".knowledge")
NUDGE_STATE_FILE = KNOWLEDGE_DIR / "nudged_patterns.json"
NUDGE_STATE_MAX = 200

_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{2,}$")

USAGE_REMINDER = (
    "relic tools are active. relic_query <file-or-symbol> before editing an "
    "unfamiliar file; relic_search <name> instead of grep for symbol lookups; "
    "relic_query 'impact:<symbol>' before renames. The index auto-refreshes — "
    "no reindex calls needed."
)


def _read_payload(payload: dict | None) -> dict:
    if payload is not None:
        return payload
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _emit(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj))


# ---------------------------------------------------------------------------
# session-start
# ---------------------------------------------------------------------------


def _session_start(payload: dict) -> None:
    parts = [USAGE_REMINDER]
    try:
        from relic.mcp_server import _briefing_body

        briefing = _briefing_body(None)
        if briefing.strip():
            parts.append(briefing)
    except Exception:
        pass  # no index yet — the reminder alone is still useful
    _emit(
        {
            "hookSpecificOutput": {
                "hookEventName": "SessionStart",
                "additionalContext": "\n\n".join(parts),
            }
        }
    )


# ---------------------------------------------------------------------------
# post-edit
# ---------------------------------------------------------------------------


def _post_edit(payload: dict) -> None:
    if not (KNOWLEDGE_DIR / "index.pkl").exists():
        return
    try:
        from relic.freshness import freshness
        from relic.indexer import incremental_index

        config = Path("relic.yaml") if Path("relic.yaml").exists() else None
        f = freshness(Path("."), KNOWLEDGE_DIR, config)
        if f.get("indexed") and f.get("stale"):
            incremental_index(Path("."), KNOWLEDGE_DIR, config)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# pre-grep
# ---------------------------------------------------------------------------


def _load_nudged() -> list[str]:
    try:
        if NUDGE_STATE_FILE.exists():
            data = json.loads(NUDGE_STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
    except (json.JSONDecodeError, OSError):
        pass
    return []


def _save_nudged(patterns: list[str]) -> None:
    try:
        KNOWLEDGE_DIR.mkdir(exist_ok=True)
        NUDGE_STATE_FILE.write_text(json.dumps(patterns[-NUDGE_STATE_MAX:]), encoding="utf-8")
    except OSError:
        pass


def _pre_grep(payload: dict) -> None:
    if not (KNOWLEDGE_DIR / "index.pkl").exists():
        return  # nothing to redirect to

    pattern = str((payload.get("tool_input") or {}).get("pattern", ""))
    # Only plain identifiers — regexes, globs, and phrases are grep's home turf.
    if not _IDENTIFIER_RE.match(pattern):
        return

    nudged = _load_nudged()
    if pattern in nudged:
        return  # nudge once per pattern, then always allow

    nudged.append(pattern)
    _save_nudged(nudged)
    _emit(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    f"relic_search '{pattern}' answers symbol lookups from the knowledge "
                    "graph in ~200 tokens (callers, signatures, definition site included). "
                    "Try it first; if it misses, rerun this grep — it will not be blocked again."
                ),
            }
        }
    )


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------

_HANDLERS = {
    "session-start": _session_start,
    "post-edit": _post_edit,
    "pre-grep": _pre_grep,
}


def run_hook(name: str, payload: dict | None = None) -> int:
    """Run a hook handler. Always returns 0 — hooks must never block the user."""
    handler = _HANDLERS.get(name)
    if handler is None:
        return 0
    try:
        handler(_read_payload(payload))
    except Exception:
        pass
    return 0
