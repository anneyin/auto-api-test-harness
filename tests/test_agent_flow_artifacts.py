"""AgentFlow 交接产物契约（ANALYZE / VERIFY）离线单测，零网络。

覆盖：
1. ``render_analysis_md`` / ``render_verification_md`` 输出固定章节。
2. ``validate_analysis``：steps 为空、未授权 MODIFY 判违规。
3. 未授权 MODIFY 时流程停在 AWAIT_CONFIRM，不进入 AUTHOR。
4. ANALYZE 落盘 ``_analysis.md``（含 REUSE / NEW 标记），VERIFY 落盘 ``_verification.md``。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ah.agent_loop import DeterministicMockModel
from ah.agent_loop.artifacts import (
    AnalysisArtifact,
    CaseAction,
    StepPlan,
    VerificationArtifact,
    render_analysis_md,
    render_verification_md,
    validate_analysis,
)
from ah.agent_loop.flow import Analysis, ExecutionResult, Phase, run_flow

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

_ANALYSIS_SECTIONS = (
    "## Requirement",
    "## Steps",
    "## Reuse Plan",
    "## Code Context",
    "## Risk Flags",
    "## Approved Modifications",
    "## Rejected Modifications",
)

_VERIFICATION_SECTIONS = (
    "## Verdict",
    "## Arch Review",
    "## Counts",
    "## Failures",
    "## Error Class",
    "## Evidence",
)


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


def _analysis_artifact() -> AnalysisArtifact:
    return AnalysisArtifact(
        requirement=REQUIREMENT,
        steps=[
            StepPlan(
                step=1,
                target="GET /orders",
                action=CaseAction.REUSE,
                existing="list-orders",
            ),
            StepPlan(step=2, target="GET /orders?limit=1", action=CaseAction.NEW, note="边界"),
            StepPlan(
                step=3,
                target="GET /orders?limit=0",
                action=CaseAction.MODIFY,
                existing="list-orders",
            ),
        ],
        reuse_plan={"REUSE": ["list-orders"], "NEW": ["GET /orders?limit=1"]},
        code_context="- list-orders: GET /orders",
        risk_flags=["limit 边界未确认"],
        approved_modifications=["GET /orders?limit=0"],
        rejected_modifications=[],
    )


# ---------- 1. render：固定章节 ----------


def test_render_analysis_md_contains_all_sections():
    md = render_analysis_md(_analysis_artifact())

    for section in _ANALYSIS_SECTIONS:
        assert section in md
    for action in ("REUSE", "NEW", "MODIFY"):
        assert action in md
    assert "limit 边界未确认" in md


def test_render_verification_md_contains_all_sections():
    md = render_verification_md(
        VerificationArtifact(
            verdict="FAIL",
            arch_review=False,
            passed=1,
            failed=2,
            skipped=0,
            failures=["proj::test_a", "proj::test_b"],
            error_class="TEST_FAILURE",
            evidence={"snapshot_id": "flow-proj", "attempt": 2},
        )
    )

    for section in _VERIFICATION_SECTIONS:
        assert section in md
    assert "FAIL" in md
    assert "proj::test_a" in md and "proj::test_b" in md
    assert "TEST_FAILURE" in md


# ---------- 2. validate_analysis 规则 ----------


def test_validate_analysis_flags_empty_steps_and_unauthorized_modify():
    assert validate_analysis(
        _analysis_artifact(),
        known_cases={"list-orders": "GET /orders"},
        approved_modifications=["GET /orders?limit=0"],
    ) == []

    empty = _analysis_artifact().model_copy(update={"steps": []})
    assert any("steps" in violation for violation in validate_analysis(empty))

    unauthorized = _analysis_artifact().model_copy(update={"approved_modifications": []})
    violations = validate_analysis(
        unauthorized,
        known_cases={"list-orders": "GET /orders"},
    )
    assert len(violations) == 1
    assert "MODIFY" in violations[0] and "approved_modifications" in violations[0]


# ---------- 3. 未授权 MODIFY：停在 AWAIT_CONFIRM，不进入 AUTHOR ----------


def test_unauthorized_modify_stops_at_await_confirm_without_author(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])
    confirmations: list[Analysis] = []
    executed: list[Analysis] = []

    result = run_flow(
        project,
        REQUIREMENT,
        model=model,
        confirm=lambda analysis: confirmations.append(analysis) or True,
        execute=lambda analysis: executed.append(analysis) or ExecutionResult(passed=1),
        build_analysis=lambda _analysis: _analysis_artifact().model_copy(
            update={"approved_modifications": []}
        ),
    )

    assert result.state.phase is Phase.AWAIT_CONFIRM
    assert result.history == (Phase.ANALYZE, Phase.AWAIT_CONFIRM)
    assert model.calls == [] and executed == [] and confirmations == []
    assert result.proposal is None and result.executions == ()
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "AWAIT_CONFIRM"
    assert "MODIFY" in report["reason"] and "approved_modifications" in report["reason"]
    assert (_artifact_dir(project) / "_analysis.md").is_file()


# ---------- 4. 交接产物落盘 ----------


def test_analysis_md_marks_reuse_and_new(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])

    result = run_flow(
        project,
        REQUIREMENT,
        model=model,
        confirm=lambda _analysis: True,
        execute=lambda _analysis: ExecutionResult(passed=2, summary="2 passed"),
    )

    analysis_md = (_artifact_dir(project) / "_analysis.md").read_text(encoding="utf-8")
    assert "REUSE" in analysis_md and "NEW" in analysis_md
    assert "list-orders" in analysis_md and REQUIREMENT in analysis_md
    assert result.state.phase is Phase.DONE


def test_verification_md_written_after_verify(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}] * 3)
    outcome = ExecutionResult(failed=1, failures=("proj::test_a",), summary="1 failed")

    result = run_flow(
        project,
        REQUIREMENT,
        model=model,
        confirm=lambda _analysis: True,
        execute=lambda _analysis: outcome,
    )

    verification_md = (_artifact_dir(project) / "_verification.md").read_text(encoding="utf-8")
    for section in _VERIFICATION_SECTIONS:
        assert section in verification_md
    assert "FAIL" in verification_md and "proj::test_a" in verification_md
    assert "TEST_FAILURE" in verification_md
    assert result.state.phase is Phase.ABORTED
