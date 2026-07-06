"""Tests for Claude Code hook handlers and their installation.

run_hook accepts an explicit payload dict so tests never touch stdin.
Handlers print JSON to stdout — captured via capsys.
"""

from __future__ import annotations

import json
from pathlib import Path

from relic.agent_config import _remove_claude_hooks, _write_claude_hooks
from relic.hooks import run_hook


def _hook_json(capsys) -> dict:
    out = capsys.readouterr().out
    return json.loads(out) if out.strip() else {}


class TestSessionStartHook:
    def test_emits_additional_context_with_briefing(self, tmp_project: Path, capsys):
        assert run_hook("session-start", {}) == 0
        data = _hook_json(capsys)
        ctx = data["hookSpecificOutput"]["additionalContext"]
        assert data["hookSpecificOutput"]["hookEventName"] == "SessionStart"
        assert "relic_query" in ctx  # usage reminder
        assert "graph_summary" in ctx  # briefing

    def test_no_index_still_emits_reminder(self, tmp_path: Path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        assert run_hook("session-start", {}) == 0
        ctx = _hook_json(capsys)["hookSpecificOutput"]["additionalContext"]
        assert "relic_search" in ctx


class TestPreGrepHook:
    def test_identifier_pattern_denied_once(self, tmp_project: Path, capsys):
        run_hook("pre-grep", {"tool_name": "Grep", "tool_input": {"pattern": "PaymentProcessor"}})
        data = _hook_json(capsys)
        assert data["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "relic_search" in data["hookSpecificOutput"]["permissionDecisionReason"]

        # Same pattern again — allowed through (no output)
        run_hook("pre-grep", {"tool_name": "Grep", "tool_input": {"pattern": "PaymentProcessor"}})
        assert _hook_json(capsys) == {}

    def test_regex_pattern_allowed(self, tmp_project: Path, capsys):
        run_hook("pre-grep", {"tool_input": {"pattern": r"def \w+\(.*\):"}})
        assert _hook_json(capsys) == {}

    def test_short_pattern_allowed(self, tmp_project: Path, capsys):
        run_hook("pre-grep", {"tool_input": {"pattern": "ab"}})
        assert _hook_json(capsys) == {}

    def test_no_index_allowed(self, tmp_path: Path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        run_hook("pre-grep", {"tool_input": {"pattern": "PaymentProcessor"}})
        assert _hook_json(capsys) == {}


class TestPostEditHook:
    def test_stale_index_reindexed(self, tmp_project: Path):
        (tmp_project / "src" / "fresh_hook.py").write_text("def fresh_hook():\n    return 1\n", encoding="utf-8")
        from relic import freshness as fresh_mod

        fresh_mod.invalidate()
        assert run_hook("post-edit", {"tool_name": "Edit", "tool_input": {"file_path": "src/fresh_hook.py"}}) == 0
        fresh_mod.invalidate()
        f = fresh_mod.freshness(Path("."), Path(".knowledge"), Path("relic.yaml"))
        assert f["stale"] is False

    def test_no_index_is_noop(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert run_hook("post-edit", {}) == 0


class TestUnknownHook:
    def test_unknown_name_exits_zero(self, capsys):
        assert run_hook("does-not-exist", {}) == 0
        assert _hook_json(capsys) == {}


class TestHookInstallation:
    def test_install_writes_all_three_events(self, tmp_path: Path):
        assert _write_claude_hooks(tmp_path) == "installed"
        config = json.loads((tmp_path / ".claude" / "settings.json").read_text())
        assert set(config["hooks"]) >= {"SessionStart", "PostToolUse", "PreToolUse"}
        session = config["hooks"]["SessionStart"][0]
        assert session["matcher"] == "startup|resume|compact"
        assert session["hooks"][0]["command"] == "relic hook session-start"

    def test_install_is_idempotent(self, tmp_path: Path):
        _write_claude_hooks(tmp_path)
        _write_claude_hooks(tmp_path)
        config = json.loads((tmp_path / ".claude" / "settings.json").read_text())
        assert len(config["hooks"]["PreToolUse"]) == 1

    def test_install_preserves_foreign_hooks_and_keys(self, tmp_path: Path):
        settings = tmp_path / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(
            json.dumps(
                {
                    "permissions": {"allow": ["Bash(ls:*)"]},
                    "hooks": {
                        "PreToolUse": [
                            {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-linter"}]}
                        ]
                    },
                }
            )
        )
        _write_claude_hooks(tmp_path)
        config = json.loads(settings.read_text())
        assert config["permissions"] == {"allow": ["Bash(ls:*)"]}
        commands = [h["command"] for e in config["hooks"]["PreToolUse"] for h in e["hooks"]]
        assert "my-linter" in commands
        assert "relic hook pre-grep" in commands

    def test_remove_strips_only_relic_entries(self, tmp_path: Path):
        settings = tmp_path / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(
            json.dumps(
                {
                    "hooks": {
                        "PreToolUse": [
                            {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-linter"}]}
                        ]
                    }
                }
            )
        )
        _write_claude_hooks(tmp_path)
        assert _remove_claude_hooks(tmp_path) == "removed"
        config = json.loads(settings.read_text())
        assert "SessionStart" not in config.get("hooks", {})
        commands = [h["command"] for e in config["hooks"]["PreToolUse"] for h in e["hooks"]]
        assert commands == ["my-linter"]

    def test_remove_deletes_file_when_nothing_left(self, tmp_path: Path):
        _write_claude_hooks(tmp_path)
        assert _remove_claude_hooks(tmp_path) == "removed"
        assert not (tmp_path / ".claude" / "settings.json").exists()
