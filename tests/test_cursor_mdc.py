"""Tests for the Cursor .cursor/rules/relic.mdc migration (alwaysApply rules)."""

from __future__ import annotations

from pathlib import Path

from relic.agent_config import RELIC_BLOCK_START, init_agent, uninit_agent


class TestCursorMdc:
    def test_init_creates_mdc_with_frontmatter(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_agent("cursor", tmp_path)
        mdc = tmp_path / ".cursor" / "rules" / "relic.mdc"
        text = mdc.read_text(encoding="utf-8")
        assert text.startswith("---\n")
        assert "alwaysApply: true" in text
        assert RELIC_BLOCK_START in text

    def test_init_migrates_legacy_cursorrules_block(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        legacy = tmp_path / ".cursorrules"
        legacy.write_text(
            f"my own rules\n\n{RELIC_BLOCK_START}\nold relic block\n<!-- relic:end -->\n",
            encoding="utf-8",
        )
        init_agent("cursor", tmp_path)
        assert RELIC_BLOCK_START not in legacy.read_text(encoding="utf-8")
        assert "my own rules" in legacy.read_text(encoding="utf-8")
        assert (tmp_path / ".cursor" / "rules" / "relic.mdc").exists()

    def test_reinit_keeps_single_frontmatter(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_agent("cursor", tmp_path)
        init_agent("cursor", tmp_path)
        text = (tmp_path / ".cursor" / "rules" / "relic.mdc").read_text(encoding="utf-8")
        assert text.count("alwaysApply: true") == 1
        assert text.count(RELIC_BLOCK_START) == 1

    def test_uninit_deletes_mdc_we_created(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        init_agent("cursor", tmp_path)
        uninit_agent("cursor", tmp_path)
        assert not (tmp_path / ".cursor" / "rules" / "relic.mdc").exists()
