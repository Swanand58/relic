"""Token-budget regression tests.

These guard against future bloat in the two surfaces that ride along in
the agent's context every turn:

1. RELIC_INSTRUCTIONS — the block we paste into CLAUDE.md / .cursorrules
   / AGENTS.md / .github/copilot-instructions.md.
2. MCP tool definitions — the description + schema for each of the four
   relic_* tools, sent in the system prompt of every turn the agent has
   the relic MCP server registered.

Background: the public 90-day Claude Code instrumentation showed that
73% of tokens go to invisible chrome (CLAUDE.md bloat, MCP schemas, hooks,
skills) before the agent reads a single user message. Relic's pitch is
"save tokens" — it would be dishonest if relic itself were part of the
problem. These thresholds keep us honest.

Tightening a threshold is fine. Loosening one needs a deliberate reason
documented in the PR description.
"""

from __future__ import annotations

import asyncio

from relic.agent_config import RELIC_INSTRUCTIONS
from relic.benchmark import _tokens
from relic.mcp_server import list_tools

# Hard caps. The block shrank 995→~260 tokens once enforcement moved
# server-side (auto-reindex, auto-briefing) and into Claude Code hooks —
# every automated rule leaves the prose. MCP budget dropped 1400→1200
# after the checkpoint schema was flattened to string arrays.
INSTRUCTION_BUDGET = 300
MCP_TOTAL_BUDGET = 1200


class TestInstructionBudget:
    def test_under_budget(self):
        actual = _tokens(RELIC_INSTRUCTIONS)
        assert actual <= INSTRUCTION_BUDGET, (
            f"RELIC_INSTRUCTIONS is {actual} tokens, budget is "
            f"{INSTRUCTION_BUDGET}. Trim it or raise the budget on purpose."
        )

    def test_contains_required_guidance(self):
        # Trimming must not delete the load-bearing parts: the four
        # behaviors prose still owns after server-side automation.
        for marker in ("relic_query", "relic_search", "impact:", "TOON"):
            assert marker in RELIC_INSTRUCTIONS, f"missing guidance: {marker}"

    def test_no_rules_that_are_now_automated(self):
        # Reindex and session_start happen server-side; instructing the
        # agent to call them would be stale advice it can catch us on.
        assert "relic_reindex" not in RELIC_INSTRUCTIONS
        assert "relic_session_start" not in RELIC_INSTRUCTIONS
        assert "MUST" not in RELIC_INSTRUCTIONS


class TestMcpBudget:
    def _tools(self):
        return asyncio.run(list_tools())

    def test_total_under_budget(self):
        tools = self._tools()
        total = sum(_tokens(t.description or "") + _tokens(str(t.inputSchema)) for t in tools)
        assert total <= MCP_TOTAL_BUDGET, (
            f"MCP tool definitions total {total} tokens, budget is {MCP_TOTAL_BUDGET}. Trim a description or schema."
        )

    def test_no_tool_description_exceeds_quarter_of_budget(self):
        # Catch one tool eating most of the budget rather than the bloat
        # spreading evenly.
        per_tool_cap = MCP_TOTAL_BUDGET // 4
        for t in self._tools():
            cost = _tokens(t.description or "") + _tokens(str(t.inputSchema))
            assert cost <= per_tool_cap, f"{t.name} alone is {cost} tokens; per-tool cap is {per_tool_cap}."

    def test_all_tools_present(self):
        names = {t.name for t in self._tools()}
        assert names == {
            "relic_query",
            "relic_search",
            "relic_reindex",
            "relic_diff",
            "relic_checkpoint",
            "relic_session_start",
            "relic_annotate",
        }
