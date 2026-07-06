"""Doctor — verify the relic installation actually works end to end.

Motivating failure: a session in relic's own repo where the MCP server was
silently absent (stale binary on PATH, leftover mcpServers key in
.claude/settings.json, unapproved project server) while every config file
*looked* right. Each check returns a status plus the command that fixes it.

Statuses: ok / warn / fail / skip (skip = not applicable here).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from relic import style
from relic.agent_config import RELIC_BLOCK_START

KNOWLEDGE_DIR = Path(".knowledge")


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail | skip
    detail: str
    fix: str = ""


def _check_index(project_root: Path) -> Check:
    pkl = project_root / ".knowledge" / "index.pkl"
    if not pkl.exists():
        return Check("index", "fail", "no .knowledge/index.pkl", "run: relic index")
    try:
        from relic.freshness import freshness

        config = project_root / "relic.yaml"
        f = freshness(project_root, project_root / ".knowledge", config if config.exists() else None)
        if f.get("stale"):
            return Check(
                "index",
                "ok",
                f"present, {f.get('files_changed', '?')} file(s) changed since last index "
                "(auto-reindex will refresh on next query)",
            )
        return Check("index", "ok", "present and fresh")
    except Exception as exc:
        return Check("index", "warn", f"present but freshness check failed: {exc}")


def _check_binary(project_root: Path) -> Check:
    exe = shutil.which("relic")
    if not exe:
        return Check("binary", "fail", "no `relic` on PATH", "install: uv tool install relic-graph")
    try:
        proc = subprocess.run(  # noqa: S603
            [exe, "hook", "--help"],
            capture_output=True,
            timeout=10,
            text=True,
        )
        if proc.returncode != 0:
            return Check(
                "binary",
                "fail",
                f"{exe} is an older relic without the `hook` command — installed hooks will error",
                "upgrade: uv tool install --force relic-graph (or -e . from the repo)",
            )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return Check("binary", "warn", f"could not verify {exe}: {exc}")
    return Check("binary", "ok", exe)


def _check_mcp_registration(project_root: Path) -> Check:
    mcp_json = project_root / ".mcp.json"
    if not mcp_json.exists():
        return Check("mcp registration", "fail", "no .mcp.json", "run: relic --init claude")
    try:
        config = json.loads(mcp_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        return Check("mcp registration", "fail", f".mcp.json unreadable: {exc}", "run: relic --init claude")
    if "relic" not in config.get("mcpServers", {}):
        return Check("mcp registration", "fail", "no relic entry in .mcp.json", "run: relic --init claude")
    return Check("mcp registration", "ok", ".mcp.json has relic (project scope)")


def _check_stale_settings_key(project_root: Path) -> Check:
    settings = project_root / ".claude" / "settings.json"
    if not settings.exists():
        return Check("settings.json", "ok", "no stale keys")
    try:
        config = json.loads(settings.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return Check("settings.json", "warn", ".claude/settings.json unreadable")
    if "relic" in config.get("mcpServers", {}):
        return Check(
            "settings.json",
            "warn",
            "mcpServers.relic in .claude/settings.json — Claude Code ignores it (reads .mcp.json); "
            "the stale key masks whether the real registration works",
            "delete the mcpServers key from .claude/settings.json",
        )
    return Check("settings.json", "ok", "no stale keys")


def _check_hooks(project_root: Path) -> Check:
    settings = project_root / ".claude" / "settings.json"
    if not settings.exists():
        return Check("hooks", "warn", "no .claude/settings.json — hook suite not installed", "run: relic --init claude")
    try:
        config = json.loads(settings.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return Check("hooks", "warn", ".claude/settings.json unreadable", "run: relic --init claude")
    hooks = config.get("hooks", {})
    installed = {
        event
        for event, entries in hooks.items()
        if any(
            "relic hook" in h.get("command", "")
            for e in entries
            if isinstance(e, dict)
            for h in e.get("hooks", [])
            if isinstance(h, dict)
        )
    }
    expected = {"SessionStart", "PostToolUse", "PreToolUse"}
    missing = expected - installed
    if missing:
        return Check("hooks", "warn", f"missing: {', '.join(sorted(missing))}", "run: relic --init claude")
    return Check("hooks", "ok", "session-start, post-edit, pre-grep installed")


def _check_instructions(project_root: Path) -> Check:
    claude_md = project_root / "CLAUDE.md"
    if not claude_md.exists() or RELIC_BLOCK_START not in claude_md.read_text(encoding="utf-8"):
        return Check("instructions", "warn", "no relic block in CLAUDE.md", "run: relic --init claude")
    return Check("instructions", "ok", "relic block present in CLAUDE.md")


def _check_claude_connection(project_root: Path) -> Check:
    """Ask the Claude Code CLI whether the relic MCP server is actually connected.

    Config files can all be right while the server is unapproved or failing to
    spawn — this is the only check that catches that class of problem.
    """
    claude = shutil.which("claude")
    if not claude:
        return Check("claude mcp", "skip", "claude CLI not on PATH")
    try:
        proc = subprocess.run(  # noqa: S603
            [claude, "mcp", "list"],
            capture_output=True,
            timeout=30,
            text=True,
            cwd=project_root,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return Check("claude mcp", "skip", f"claude mcp list failed: {exc}")
    out = (proc.stdout or "") + (proc.stderr or "")
    if "relic" not in out:
        return Check(
            "claude mcp",
            "fail",
            "relic not listed by `claude mcp list` — registered but not loaded",
            "approve the project server: run /mcp inside Claude Code, or reset with `claude mcp reset-project-choices`",
        )
    lowered = out.lower()
    if "failed" in lowered and "relic" in lowered:
        return Check("claude mcp", "fail", "relic listed but failing to connect", "check: relic mcp starts cleanly")
    return Check("claude mcp", "ok", "relic connected")


def run_doctor(project_root: Path, *, connect_check: bool = True) -> list[Check]:
    checks = [
        _check_index(project_root),
        _check_binary(project_root),
        _check_mcp_registration(project_root),
        _check_stale_settings_key(project_root),
        _check_hooks(project_root),
        _check_instructions(project_root),
    ]
    if connect_check:
        checks.append(_check_claude_connection(project_root))
    return checks


_ICONS = {"ok": "[green]✓[/green]", "warn": "[yellow]⚠[/yellow]", "fail": "[red]✗[/red]", "skip": "[dim]-[/dim]"}


def render_doctor(checks: list[Check], console) -> int:
    """Print results; return exit code (1 if any check failed)."""
    console.print(style.header("doctor"))
    width = max(len(c.name) for c in checks) + 2
    for c in checks:
        console.print(f"   {_ICONS[c.status]}  [bold]{c.name.ljust(width)}[/bold]{c.detail}")
        if c.fix and c.status in ("warn", "fail"):
            console.print(f"      [dim]fix: {c.fix}[/dim]")
    failed = sum(1 for c in checks if c.status == "fail")
    warned = sum(1 for c in checks if c.status == "warn")
    console.print()
    if failed:
        console.print(style.error(f"{failed} check(s) failed, {warned} warning(s)"))
        return 1
    if warned:
        console.print(f"   [yellow]⚠[/yellow]  {warned} warning(s) — relic works but not at full strength")
        return 0
    console.print("   [green]✓[/green]  all checks passed")
    return 0
