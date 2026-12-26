"""AnalyzerAgent 接模型后的 ANALYZE 阶段单测（零网络）。

覆盖：
1. LLMOFF 下 AnalyzerAgent 走确定性兜底，产物与 ``_build_analysis_artifact`` 等价，流程仍 DONE。
2. AnalyzerAgent 产出的 artifact 四种动作标记齐全（REUSE / EXTEND / NEW / MODIFY）。
3. 分析器返回未授权 MODIFY 的 artifact 时停在 AWAIT_CONFIRM，不问确认、不调 AuthorAgent。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import ah.agent_loop.flow as flow
from ah.agent_loop import DeterministicMockModel
from ah.agent_loop.artifacts import render_analysis_md
from ah.agent_loop.flow import (
    Analysis,
    ErrorClass,
    ExecutionResult,
    Phase,
    run_flow,
)

REQUIREMENT = "给商品分页补边界用例"

_PROPOSAL = {
    "case_name": "list-orders-limit-1",
    "method": "GET",
    "path": "/orders",
    "request": {"method": "GET", "path": "/orders", "params": {"limit": 1}},
    "assert_": {"status_code": 200, "jsonpath": {"$.length": 1}},
    "tags": [],
    "modeling_notes": [],
}

_FULL_ARTIFACT = {
    "requirement": REQUIREMENT,
    "steps": [
        {
            "step": 1,
            "target": "GET /orders",
            "action": "REUSE",
            "existing": "list-orders",
            "note": "",
        },
        {
            "step": 2,
            "target": "GET /orders?page=2",
            "action": "EXTEND",
            "existing": "list-orders",
            "note": "补页码",
        },
        {
            "step": 3,
            "target": "GET /orders?limit=1",
            "action": "NEW",
            "existing": None,
            "note": "边界",
        },
        {
            "step": 4,
            "target": "GET /orders?limit=0",
            "action": "MODIFY",
            "existing": "list-orders",
            "note": "改断言",
        },
    ],
    "reuse_plan": {
        "REUSE": ["list-orders"],
        "EXTEND": ["GET /orders?page=2"],
        "NEW": ["GET /orders?limit=1"],
        "MODIFY": ["GET /orders?limit=0"],
    },
    "code_context": "- list-orders: GET /orders",
    "risk_flags": ["limit 下限未确认"],
    "approved_modifications": ["GET /orders?limit=0"],
    "rejected_modifications": [],
}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """AnalyzerAgent 会解析模型，钉住 LLMOFF 保证自测零网络。"""
    monkeypatch.setenv("LLMOFF", "1")


def _project(tmp_path: Path) -> str:
    data = tmp_path / "proj" / "data"
    data.mkdir(parents=True)
    (data / "orders.yaml").write_text(
        "name: list-orders\n"
        "request: {method: GET, path: /orders, params: {limit: 10}}\n"
        "assert: {status_code: 200, jsonpath: {$.length: 10}}\n",
        encoding="utf-8",
    )
    return str(tmp_path / "proj")


def _artifact_dir(project: str) -> Path:
    return Path(project) / "report" / "agent_flow"


def test_llmoff_analyzer_fallback_matches_deterministic_artifact(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])

    result = run_flow(
        project,
        REQUIREMENT,
        model=model,
        confirm=lambda _analysis: True,
        execute=lambda _analysis: ExecutionResult(passed=2, summary="2 passed"),
    )

    assert result.state.phase is Phase.DONE
    expected = render_analysis_md(flow._build_analysis_artifact(result.analysis))
    assert (_artifact_dir(project) / "_analysis.md").read_text(encoding="utf-8") == expected


def test_analyzer_agent_output_marks_all_four_actions(tmp_path):
    project = _project(tmp_path)
    analyzer_model = DeterministicMockModel(turns=[{"json": _FULL_ARTIFACT}])
    author_model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])

    result = run_flow(
        project,
        REQUIREMENT,
        model=author_model,
        analyzer_model=analyzer_model,
        confirm=lambda _analysis: True,
        execute=lambda _analysis: ExecutionResult(passed=1, summary="1 passed"),
        approved_modifications=["GET /orders?limit=0"],
    )

    assert len(analyzer_model.calls) == 1
    assert result.state.phase is Phase.DONE
    analysis_md = (_artifact_dir(project) / "_analysis.md").read_text(encoding="utf-8")
    for action in ("REUSE", "EXTEND", "NEW", "MODIFY"):
        assert action in analysis_md
    assert "GET /orders?limit=0" in analysis_md
    assert "limit 下限未确认" in analysis_md
    assert author_model.calls
    author_input = str(author_model.calls[0]["input"])
    assert "AnalyzerAgent 交接分析" in author_input
    assert "limit 下限未确认" in author_input


def test_analyzer_violating_artifact_stops_at_await_confirm(tmp_path):
    project = _project(tmp_path)
    unauthorized = {**_FULL_ARTIFACT, "approved_modifications": []}
    analyzer_model = DeterministicMockModel(turns=[{"json": unauthorized}])
    author_model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])
    confirmations: list[Analysis] = []
    executed: list[Analysis] = []

    result = run_flow(
        project,
        REQUIREMENT,
        model=author_model,
        analyzer_model=analyzer_model,
        confirm=lambda analysis: confirmations.append(analysis) or True,
        execute=lambda analysis: executed.append(analysis) or ExecutionResult(passed=1),
    )

    assert len(analyzer_model.calls) == 1
    assert result.state.phase is Phase.AWAIT_CONFIRM
    assert result.history == (Phase.ANALYZE, Phase.AWAIT_CONFIRM)
    assert author_model.calls == [] and executed == [] and confirmations == []
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "AWAIT_CONFIRM"
    assert "MODIFY" in report["reason"] and "approved_modifications" in report["reason"]


def test_analyzer_invalid_output_aborts_as_agent_degraded(tmp_path):
    project = _project(tmp_path)
    analyzer_model = DeterministicMockModel(turns=[{"text": "not an analysis artifact"}])
    author_model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])
    confirmations: list[Analysis] = []
    executed: list[Analysis] = []

    result = run_flow(
        project,
        REQUIREMENT,
        model=author_model,
        analyzer_model=analyzer_model,
        confirm=lambda analysis: confirmations.append(analysis) or True,
        execute=lambda analysis: executed.append(analysis) or ExecutionResult(passed=1),
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.AGENT_DEGRADED,)
    assert result.history == (Phase.ANALYZE, Phase.AWAIT_CONFIRM, Phase.ABORTED)
    assert author_model.calls == [] and executed == [] and confirmations == []
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "ABORTED"
    assert report["errors"] == ["AGENT_DEGRADED"]
    assert "model output invalid" in report["reason"]
