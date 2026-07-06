"""Tests for server-side session automation — auto-reindex, auto-briefing,
test-noise filtering, hub depth clamping, and flattened checkpoint entries.

These behaviors replace "MUST remember to call X" agent rules with
enforcement inside the MCP server, so they must work without any
cooperation from the calling agent.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import networkx as nx
import pytest

import relic.mcp_server as srv


@pytest.fixture(autouse=True)
def _reset_session_state(monkeypatch):
    """Session automation keys off process-lifetime globals — reset per test."""
    monkeypatch.setattr(srv, "_last_call_ts", 0.0)
    srv._pending_notes.clear()
    srv._invalidate_graph_cache()
    srv._freshness.invalidate()
    yield
    srv._pending_notes.clear()
    srv._invalidate_graph_cache()
    srv._freshness.invalidate()


class TestAutoBriefing:
    def test_first_call_carries_briefing(self, tmp_project: Path):
        out = asyncio.run(srv.call_tool("relic_query", {"target": "src/processor.py"}))
        text = out[0].text
        assert "session_briefing" in text
        assert "graph_summary" in text

    def test_second_call_has_no_briefing(self, tmp_project: Path):
        asyncio.run(srv.call_tool("relic_query", {"target": "src/processor.py"}))
        out = asyncio.run(srv.call_tool("relic_query", {"target": "src/processor.py"}))
        assert "session_briefing" not in out[0].text

    def test_explicit_session_start_is_not_double_briefed(self, tmp_project: Path):
        out = asyncio.run(srv.call_tool("relic_session_start", {}))
        text = out[0].text
        assert "graph_summary" in text
        assert "session_briefing (auto" not in text

    def test_rebriefs_after_idle_gap(self, tmp_project: Path, monkeypatch):
        asyncio.run(srv.call_tool("relic_query", {"target": "src/processor.py"}))
        # Simulate the client keeping the server alive across chats
        monkeypatch.setattr(srv, "_last_call_ts", srv._last_call_ts - srv.BRIEFING_IDLE_S - 1)
        out = asyncio.run(srv.call_tool("relic_query", {"target": "src/processor.py"}))
        assert "session_briefing" in out[0].text


class TestAutoReindex:
    def test_stale_index_refreshes_before_search(self, tmp_project: Path):
        (tmp_project / "src" / "brand_new.py").write_text(
            "def brand_new_symbol():\n    return 1\n", encoding="utf-8"
        )
        srv._freshness.invalidate()
        out = asyncio.run(srv.call_tool("relic_search", {"query": "brand_new_symbol"}))
        text = out[0].text
        assert "auto_reindex:" in text
        assert "brand_new_symbol" in text

    def test_fresh_index_is_not_reindexed(self, tmp_project: Path):
        out = asyncio.run(srv.call_tool("relic_search", {"query": "PaymentProcessor"}))
        assert "auto_reindex:" not in out[0].text

    def test_diff_does_not_auto_reindex(self, tmp_project: Path):
        (tmp_project / "src" / "later.py").write_text("def later():\n    return 2\n", encoding="utf-8")
        srv._freshness.invalidate()
        out = asyncio.run(srv.call_tool("relic_diff", {}))
        assert "auto_reindex:" not in out[0].text


class TestSearchTestFiltering:
    def _index_with_test_file(self, tmp_project: Path) -> None:
        (tmp_project / "src" / "test_processor.py").write_text(
            "def test_process():\n    assert True\n", encoding="utf-8"
        )
        from relic.indexer import run_index

        run_index(tmp_project, tmp_project / ".knowledge", tmp_project / "relic.yaml")
        srv._invalidate_graph_cache()
        srv._freshness.invalidate()

    def test_test_matches_hidden_by_default(self, tmp_project: Path):
        self._index_with_test_file(tmp_project)
        out = srv._handle_search({"query": "process"})
        text = out[0].text
        assert "test_processor.py" not in text
        assert "test match(es) hidden" in text

    def test_include_tests_shows_them(self, tmp_project: Path):
        self._index_with_test_file(tmp_project)
        out = srv._handle_search({"query": "process", "include_tests": True})
        text = out[0].text
        assert "test_processor.py" in text
        assert "test match(es) hidden" not in text


class TestHubDepthClamp:
    def _hub_graph(self, spokes: int) -> nx.DiGraph:
        G = nx.DiGraph()
        G.add_node("hub.py", ntype="file", path="hub.py", language="python")
        for i in range(spokes):
            p = f"spoke_{i}.py"
            G.add_node(p, ntype="file", path=p, language="python")
            G.add_edge(p, "hub.py", etype="imports")
        return G

    def test_hub_clamps_default_depth(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        out = srv._query_single(self._hub_graph(45), "hub.py", 2)
        assert "depth clamped to 1" in out

    def test_explicit_depth_3_overrides_clamp(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        out = srv._query_single(self._hub_graph(45), "hub.py", 3)
        assert "depth clamped" not in out

    def test_small_degree_not_clamped(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        out = srv._query_single(self._hub_graph(5), "hub.py", 2)
        assert "depth clamped" not in out

    def test_neighbor_table_capped(self, tmp_path: Path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        out = srv._query_single(self._hub_graph(45), "hub.py", 2)
        assert "less-connected neighbor(s) hidden" in out


class TestCheckpointStringEntries:
    def test_save_accepts_flat_strings(self, tmp_project: Path):
        out = srv._handle_checkpoint(
            {
                "action": "save",
                "task": "flat",
                "phase": "wiring",
                "done": ["src/a.py: added helper"],
                "in_progress": ["src/b.py: wiring callbacks"],
                "constraints": ["src/a.py: keep signature frozen"],
                "next_steps": ["write tests"],
            }
        )
        assert "checkpoint saved" in out[0].text

        loaded = srv._handle_checkpoint({"action": "load", "task": "flat"})
        text = loaded[0].text
        assert "src/a.py" in text
        assert "added helper" in text
        assert "wiring callbacks" in text
        assert "keep signature frozen" in text
        assert "write tests" in text

    def test_save_still_accepts_dict_entries(self, tmp_project: Path):
        out = srv._handle_checkpoint(
            {
                "action": "save",
                "task": "dicts",
                "done": [{"file": "src/c.py", "note": "legacy client"}],
            }
        )
        assert "checkpoint saved" in out[0].text
        loaded = srv._handle_checkpoint({"action": "load", "task": "dicts"})
        assert "legacy client" in loaded[0].text
