"""Tests for relic doctor — install verification checks."""

from __future__ import annotations

import json
from pathlib import Path

from relic.agent_config import init_agent
from relic.doctor import (
    _check_hooks,
    _check_index,
    _check_instructions,
    _check_mcp_registration,
    _check_stale_settings_key,
    run_doctor,
)


class TestIndividualChecks:
    def test_missing_index_fails(self, tmp_path: Path):
        c = _check_index(tmp_path)
        assert c.status == "fail"
        assert "relic index" in c.fix

    def test_fresh_index_ok(self, tmp_project: Path):
        assert _check_index(tmp_project).status == "ok"

    def test_missing_mcp_json_fails(self, tmp_path: Path):
        c = _check_mcp_registration(tmp_path)
        assert c.status == "fail"
        assert "relic --init claude" in c.fix

    def test_registered_mcp_ok(self, tmp_project: Path):
        init_agent("claude", tmp_project)
        assert _check_mcp_registration(tmp_project).status == "ok"

    def test_stale_settings_key_warns(self, tmp_path: Path):
        settings = tmp_path / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"mcpServers": {"relic": {"command": "relic"}}}))
        c = _check_stale_settings_key(tmp_path)
        assert c.status == "warn"
        assert ".mcp.json" in c.detail

    def test_no_settings_file_is_ok(self, tmp_path: Path):
        assert _check_stale_settings_key(tmp_path).status == "ok"

    def test_hooks_missing_warns(self, tmp_path: Path):
        c = _check_hooks(tmp_path)
        assert c.status == "warn"

    def test_hooks_installed_ok(self, tmp_project: Path):
        init_agent("claude", tmp_project)
        assert _check_hooks(tmp_project).status == "ok"

    def test_instructions_missing_warns(self, tmp_path: Path):
        assert _check_instructions(tmp_path).status == "warn"

    def test_instructions_present_ok(self, tmp_project: Path):
        init_agent("claude", tmp_project)
        assert _check_instructions(tmp_project).status == "ok"


class TestRunDoctor:
    def test_healthy_project_has_no_failures(self, tmp_project: Path):
        init_agent("claude", tmp_project)
        checks = run_doctor(tmp_project, connect_check=False)
        # binary check may warn in odd CI PATHs; nothing should hard-fail
        assert all(c.status != "fail" for c in checks if c.name != "binary")

    def test_connect_check_can_be_skipped(self, tmp_project: Path):
        checks = run_doctor(tmp_project, connect_check=False)
        assert all(c.name != "claude mcp" for c in checks)
