"""Tests for the adoption metric — relic vs grep counts from transcripts."""

from __future__ import annotations

import json
from pathlib import Path

from relic.audit import _project_slug, compute_adoption


def _write_transcript(dir_: Path, name: str, tool_names: list[str]) -> None:
    lines = []
    for tool in tool_names:
        block = {"type": "tool_use", "name": tool, "input": {}}
        if tool == "Bash:grep":
            block = {"type": "tool_use", "name": "Bash", "input": {"command": "grep -rn foo ."}}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [block]}}))
    # Non-assistant noise lines must be skipped, not crash the parser
    lines.append(json.dumps({"type": "user", "message": {"content": "hello"}}))
    lines.append("not json at all")
    (dir_ / name).write_text("\n".join(lines), encoding="utf-8")


class TestComputeAdoption:
    def _setup(self, tmp_path: Path) -> tuple[Path, Path]:
        project = tmp_path / "proj"
        project.mkdir()
        claude_dir = tmp_path / "claude_projects"
        transcript_dir = claude_dir / _project_slug(project)
        transcript_dir.mkdir(parents=True)
        return project, claude_dir

    def test_counts_and_rate(self, tmp_path: Path):
        project, claude_dir = self._setup(tmp_path)
        tdir = claude_dir / _project_slug(project)
        _write_transcript(
            tdir,
            "a.jsonl",
            ["mcp__relic__relic_query", "mcp__relic__relic_search", "Grep", "Read"],
        )
        _write_transcript(tdir, "b.jsonl", ["Grep", "Glob", "Read", "Read", "Bash:grep"])

        result = compute_adoption(project, claude_dir=claude_dir)
        assert result is not None
        assert result["relic_calls"] == 2
        assert result["lookup_calls"] == 4  # Grep, Glob, shell grep via Bash, + one in a.jsonl
        assert result["read_calls"] == 3
        assert result["adoption_pct"] == 33  # 2 / (2 + 4)
        assert result["sessions_with_zero_relic"] == 1

    def test_no_transcript_dir_returns_none(self, tmp_path: Path):
        project = tmp_path / "proj"
        project.mkdir()
        assert compute_adoption(project, claude_dir=tmp_path / "missing") is None

    def test_empty_transcripts_return_none(self, tmp_path: Path):
        project, claude_dir = self._setup(tmp_path)
        tdir = claude_dir / _project_slug(project)
        (tdir / "empty.jsonl").write_text("", encoding="utf-8")
        assert compute_adoption(project, claude_dir=claude_dir) is None

    def test_slug_flattens_path(self, tmp_path: Path):
        assert "/" not in _project_slug(tmp_path)
        assert "." not in _project_slug(tmp_path)
