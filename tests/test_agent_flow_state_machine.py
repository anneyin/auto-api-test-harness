"""AgentFlow 状态机与 ``run_flow`` 离线单测（DeterministicMockModel，100% 零网络）。

覆盖：
1. 6 条阶段迁移 ANALYZE → AWAIT_CONFIRM → AUTHOR → EXECUTE → VERIFY → REPORT → DONE。
2. 唯一确认点在 ANALYZE 之后：拒绝即中止且不触达 AUTHOR。
3. 错误分类：ARCH_VIOLATION / ASSERTION_WEAKENED / EVIDENCE_MISSING / AGENT_DEGRADED
   不计重试直接中止；TEST_FAILURE 计重试并回到 AUTHOR，超过 FlowBudget.max_retries 即中止。
4. ``transition`` 纯函数：无 I/O、不改入参、同输入同输出。
5. ``ah agent loop <project> --requirement ... [--yes]`` CLI 离线集成。
6. 中止路径（确认被拒 / 作者失败 / 重试超预算）同样落盘 flow.json，保留失败证据。
"""

from __future__ import annotations

import ast
import dataclasses
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import ah.agent_loop.flow as flow
from ah.agent_loop import DeterministicMockModel
from ah.agent_loop.flow import (
    Analysis,
    ErrorClass,
    ExecutionResult,
    FlowBudget,
    FlowEvent,
    FlowState,
    InvalidTransitionError,
    Phase,
    run_flow,
    transition,
)
from ah.cli import main as cli_main

REQUIREMENT = "补一条 limit=1 的订单列表用例"

_PROPOSAL = {
    "case_name": "list-orders-limit-1",
    "method": "GET",
    "path": "/orders",
    "request": {"method": "GET", "path": "/orders", "params": {"limit": 1}},
    "assert_": {"status_code": 200, "jsonpath": {"$.length": 1}},
    "tags": ["data:prod-sample"],
    "modeling_notes": [],
}

_IO_NAMES = {
    "open", "requests", "subprocess", "os", "pathlib", "Path", "io", "shutil", "socket",
    "httpx", "http", "write_text", "write_bytes", "unlink", "mkdir", "remove", "system",
    "popen", "exec", "eval", "input", "print", "__import__",
}


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    """AnalyzerAgent 会解析模型，钉住 LLMOFF 保证自测零网络。"""
    monkeypatch.setenv("LLMOFF", "1")


def _accept(_analysis: Analysis) -> bool:
    return True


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


def _copy_demo(tmp_path: Path) -> str:
    """把 projects/demo 复制到 tmp，避免 CLI 测试往真实项目目录写产物。"""
    src = Path(__file__).resolve().parents[1] / "projects" / "demo"
    dst = tmp_path / "demo"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("report", "__pycache__"))
    return str(dst)


def _executor(*outcomes: ExecutionResult):
    """返回 (调用记录, 执行器)；每次调用取一个结果，用尽后重复最后一个。"""
    calls: list[Analysis] = []

    def execute(analysis: Analysis) -> ExecutionResult:
        calls.append(analysis)
        return outcomes[min(len(calls), len(outcomes)) - 1]

    return calls, execute


def _verify_state(**kwargs) -> FlowState:
    state = FlowState(**kwargs)
    for event in (
        FlowEvent.ANALYZE_DONE,
        FlowEvent.CONFIRM,
        FlowEvent.AUTHOR_DONE,
        FlowEvent.EXECUTE_DONE,
    ):
        state = transition(state, event)
    assert state.phase is Phase.VERIFY
    return state


def _prompt_of(call: dict) -> str:
    """把 MockModel 记录的 input 还原成可检索的 prompt 文本。"""
    payload = call["input"]
    if isinstance(payload, str):
        return payload
    return json.dumps(payload, ensure_ascii=False, default=str)


# ---------- 1. 纯函数 transition：6 条阶段迁移 ----------


@pytest.mark.parametrize(
    ("phase", "event", "expected"),
    [
        (Phase.ANALYZE, FlowEvent.ANALYZE_DONE, Phase.AWAIT_CONFIRM),
        (Phase.AWAIT_CONFIRM, FlowEvent.CONFIRM, Phase.AUTHOR),
        (Phase.AUTHOR, FlowEvent.AUTHOR_DONE, Phase.EXECUTE),
        (Phase.EXECUTE, FlowEvent.EXECUTE_DONE, Phase.VERIFY),
        (Phase.VERIFY, FlowEvent.VERIFY_PASSED, Phase.REPORT),
        (Phase.REPORT, FlowEvent.REPORT_DONE, Phase.DONE),
    ],
)
def test_forward_phase_transitions(phase, event, expected):
    state = FlowState(phase=phase, retries=2, errors=(ErrorClass.TEST_FAILURE,))
    nxt = transition(state, event)
    assert nxt.phase is expected
    assert nxt is not state
    assert (nxt.retries, nxt.errors) == (state.retries, state.errors)


def test_transition_is_pure_without_io():
    tree = ast.parse(Path(flow.__file__).read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "transition")
    names = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    names |= {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)}
    assert not names & _IO_NAMES

    state = _verify_state(retries=1)
    assert transition(state, ErrorClass.TEST_FAILURE) == transition(
        state, ErrorClass.TEST_FAILURE
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        state.phase = Phase.DONE


# ---------- 2. 唯一确认点与非法事件 ----------


def test_confirmation_is_the_only_gate_after_analyze():
    waiting = FlowState(phase=Phase.AWAIT_CONFIRM)
    assert transition(waiting, FlowEvent.REJECT) == FlowState(phase=Phase.ABORTED)
    for phase in Phase:
        if phase is Phase.AWAIT_CONFIRM:
            continue
        with pytest.raises(InvalidTransitionError):
            transition(FlowState(phase=phase), FlowEvent.CONFIRM)
    with pytest.raises(InvalidTransitionError):
        transition(FlowState(phase=Phase.AUTHOR), FlowEvent.REJECT)


def test_terminal_phases_reject_every_event():
    for phase in (Phase.DONE, Phase.ABORTED):
        for event in (FlowEvent.CONFIRM, FlowEvent.REPORT_DONE, ErrorClass.TEST_FAILURE):
            with pytest.raises(InvalidTransitionError):
                transition(FlowState(phase=phase), event)
    with pytest.raises(InvalidTransitionError):
        transition(FlowState(), "confirm")


# ---------- 3. 错误分类与重试上限 ----------


def test_test_failure_retries_until_budget_then_aborts():
    state = _verify_state()
    path = []
    for _ in range(3):
        state = transition(state, ErrorClass.TEST_FAILURE)
        path.append(state)
    assert [s.phase for s in path] == [Phase.AUTHOR, Phase.AUTHOR, Phase.ABORTED]
    assert [s.retries for s in path] == [1, 2, 2]
    assert path[-1].errors == (ErrorClass.TEST_FAILURE,) * 3


@pytest.mark.parametrize(
    "error",
    [
        ErrorClass.ARCH_VIOLATION,
        ErrorClass.ASSERTION_WEAKENED,
        ErrorClass.EVIDENCE_MISSING,
        ErrorClass.AGENT_DEGRADED,
    ],
)
def test_non_retryable_errors_abort_without_counting_retry(error):
    state = _verify_state(retries=1, errors=(ErrorClass.TEST_FAILURE,))
    nxt = transition(state, error)
    assert nxt == FlowState(
        phase=Phase.ABORTED, retries=1, errors=(ErrorClass.TEST_FAILURE, error)
    )


# ---------- 4. run_flow：DeterministicMockModel 驱动完整闭环 ----------


def test_run_flow_completes_six_transitions_with_single_confirmation(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])
    confirmations: list[Analysis] = []
    calls, execute = _executor(ExecutionResult(passed=3, summary="3 passed"))

    result = run_flow(
        project,
        REQUIREMENT,
        model=model,
        confirm=lambda analysis: confirmations.append(analysis) or True,
        execute=execute,
    )

    assert result.history == (
        Phase.ANALYZE,
        Phase.AWAIT_CONFIRM,
        Phase.AUTHOR,
        Phase.EXECUTE,
        Phase.VERIFY,
        Phase.REPORT,
        Phase.DONE,
    )
    assert result.state == FlowState(phase=Phase.DONE)
    assert confirmations == [result.analysis]
    assert [c.name for c in result.analysis.cases] == ["list-orders"]
    assert len(calls) == 1
    assert result.proposal == _PROPOSAL
    assert result.executions == (ExecutionResult(passed=3, summary="3 passed"),)
    assert len(model.calls) == 1
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "DONE"
    assert report["history"] == [p.value for p in result.history]
    assert report["executions"][-1]["passed"] == 3
    assert report["report_path"] == str(result.report_path)


def test_run_flow_declined_at_confirmation_never_calls_author(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])
    calls, execute = _executor(ExecutionResult(passed=1))

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=lambda _a: False, execute=execute
    )

    assert result.state == FlowState(phase=Phase.ABORTED)
    assert result.history == (Phase.ANALYZE, Phase.AWAIT_CONFIRM, Phase.ABORTED)
    assert result.proposal is None and result.executions == ()
    assert calls == [] and model.calls == []


@pytest.mark.parametrize(
    ("budget", "turns", "expected_reason", "expected_error"),
    [
        (
            FlowBudget(),
            [{"json": {**_PROPOSAL, "assert_": {"status_code": 200}}}],
            "output_guardrail_blocked",
            ErrorClass.ARCH_VIOLATION,
        ),
        (
            FlowBudget(max_turns=1),
            [{"tool_calls": [{"name": "get_execution_summary", "arguments": {}}]}] * 2,
            "max_turns_exceeded",
            ErrorClass.AGENT_DEGRADED,
        ),
    ],
    ids=["guardrail-blocked-green-shell", "max-turns-degraded"],
)
def test_run_flow_author_failure_aborts_without_retry(
    tmp_path, budget, turns, expected_reason, expected_error
):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=turns)
    calls, execute = _executor(ExecutionResult(passed=1))

    result = run_flow(
        project,
        REQUIREMENT,
        budget=budget,
        model=model,
        confirm=_accept,
        execute=execute,
    )

    assert result.state == FlowState(
        budget=budget, phase=Phase.ABORTED, errors=(expected_error,)
    )
    assert result.state.retries == 0
    assert result.history == (Phase.ANALYZE, Phase.AWAIT_CONFIRM, Phase.AUTHOR, Phase.ABORTED)
    assert calls == [] and result.proposal is None
    assert expected_reason in result.reason


def test_run_flow_retries_within_budget_then_completes(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}, {"json": _PROPOSAL}])
    failed = ExecutionResult(failed=1, failures=("proj::test_a",), summary="1 failed")
    passed = ExecutionResult(passed=2, summary="2 passed")
    calls, execute = _executor(failed, passed)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert result.state == FlowState(phase=Phase.DONE, retries=1, errors=(ErrorClass.TEST_FAILURE,))
    assert result.history == (
        Phase.ANALYZE,
        Phase.AWAIT_CONFIRM,
        Phase.AUTHOR,
        Phase.EXECUTE,
        Phase.VERIFY,
        Phase.AUTHOR,
        Phase.EXECUTE,
        Phase.VERIFY,
        Phase.REPORT,
        Phase.DONE,
    )
    assert len(calls) == 2
    assert result.executions == (failed, passed)
    assert len(model.calls) == 2


def test_retry_reenters_author_with_prior_failures(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}, {"json": _PROPOSAL}])
    failed = ExecutionResult(failed=1, failures=("proj::test_a",), summary="1 failed")
    passed = ExecutionResult(passed=2, summary="2 passed")
    calls, execute = _executor(failed, passed)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert result.state.phase is Phase.DONE
    assert len(calls) == 2
    assert len(model.calls) == 2
    assert "proj::test_a" not in _prompt_of(model.calls[0])
    retry_prompt = _prompt_of(model.calls[1])
    assert "proj::test_a" in retry_prompt
    assert "上一轮执行：0 passed / 1 failed / 0 skipped" in retry_prompt
    assert "失败用例：proj::test_a" in retry_prompt


def test_retry_prompt_reports_summary_when_no_failures(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}, {"json": _PROPOSAL}])
    skipped = ExecutionResult(skipped=2, summary="0 passed, 0 failed, 2 skipped")
    passed = ExecutionResult(passed=1, summary="1 passed")
    calls, execute = _executor(skipped, passed)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert result.state.phase is Phase.DONE
    assert len(calls) == 2
    retry_prompt = _prompt_of(model.calls[1])
    assert "上一轮执行：0 passed / 0 failed / 2 skipped" in retry_prompt
    assert "失败用例：（无）" in retry_prompt


def test_author_invalid_output_aborts_as_agent_degraded(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}, {"text": "not a proposal"}])
    failed = ExecutionResult(failed=1, failures=("proj::test_a",), summary="1 failed")
    calls, execute = _executor(failed)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.TEST_FAILURE, ErrorClass.AGENT_DEGRADED)
    assert len(calls) == 1
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "ABORTED"
    assert report["errors"] == ["TEST_FAILURE", "AGENT_DEGRADED"]
    assert len(report["executions"]) == 1
    assert "model output invalid" in report["reason"]


def test_runner_exception_retries_then_aborts(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}] * 3)
    calls: list[Analysis] = []

    def execute(analysis: Analysis) -> ExecutionResult:
        calls.append(analysis)
        raise subprocess.TimeoutExpired(cmd="pytest", timeout=600)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.TEST_FAILURE,) * 3
    assert result.state.retries == 2
    assert len(calls) == 3
    assert all("suite runner failed: TimeoutExpired" in e.summary for e in result.executions)
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "ABORTED"
    assert report["errors"] == ["TEST_FAILURE"] * 3
    assert len(report["executions"]) == 3


@pytest.mark.parametrize(
    "outcome",
    [
        ExecutionResult(failed=1, failures=("proj::test_a",), summary="1 failed"),
        ExecutionResult(skipped=2, summary="0 passed, 0 failed, 2 skipped"),
    ],
    ids=["always-failing", "nothing-executed"],
)
def test_run_flow_aborts_once_retry_budget_is_exceeded(tmp_path, outcome):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}] * 3)
    calls, execute = _executor(outcome)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert result.state == FlowState(
        phase=Phase.ABORTED, retries=2, errors=(ErrorClass.TEST_FAILURE,) * 3
    )
    assert result.history[-2:] == (Phase.VERIFY, Phase.ABORTED)
    assert result.history.count(Phase.EXECUTE) == 3
    assert result.history.count(Phase.AUTHOR) == 3
    assert len(calls) == 3
    assert len(model.calls) == 3
    assert result.proposal == _PROPOSAL
    assert result.reason == outcome.summary


# ---------- 5. 中止路径同样落盘 flow.json ----------


def test_run_flow_declined_at_confirmation_writes_aborted_report(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}])

    result = run_flow(project, REQUIREMENT, model=model, confirm=lambda _a: False)

    assert result.report_path.is_file()
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "ABORTED"
    assert report["errors"] == []
    assert report["history"] == ["ANALYZE", "AWAIT_CONFIRM", "ABORTED"]


def test_run_flow_budget_exhausted_report_keeps_test_failure(tmp_path):
    project = _project(tmp_path)
    model = DeterministicMockModel(turns=[{"json": _PROPOSAL}] * 3)
    outcome = ExecutionResult(failed=1, failures=("proj::test_a",), summary="1 failed")
    calls, execute = _executor(outcome)

    result = run_flow(
        project, REQUIREMENT, model=model, confirm=_accept, execute=execute
    )

    assert len(calls) == 3
    assert result.report_path.is_file()
    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    assert report["phase"] == "ABORTED"
    assert report["errors"] == ["TEST_FAILURE"] * 3
    assert report["retries"] == 2
    assert report["reason"] == outcome.summary
    assert len(report["executions"]) == 3


# ---------- 6. CLI：ah agent loop ----------


def test_cli_agent_loop_runs_offline_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LLMOFF", "1")
    monkeypatch.setenv("AH_LOCAL_OBS", "0")
    project = _copy_demo(tmp_path)

    code = cli_main(
        ["agent", "loop", project, "--requirement", "补充订单列表用例", "--yes", "--json"]
    )

    assert code == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["phase"] == "ABORTED"
    assert payload["retries"] == 0 and payload["errors"] == ["EVIDENCE_MISSING"]
    assert payload["history"] == [
        "ANALYZE", "AWAIT_CONFIRM", "AUTHOR", "EXECUTE", "VERIFY", "ABORTED",
    ]
    execution = payload["executions"][-1]
    assert execution["failed"] == 0 and execution["passed"] > 0
    assert execution["verification_status"] == "TEST_ONLY"
    assert payload["proposal"]["modeling_notes"]
    assert payload["report_path"].startswith(str(tmp_path))
    assert Path(payload["report_path"]).is_file()


def test_cli_agent_loop_without_yes_stops_at_confirmation(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("LLMOFF", "1")
    monkeypatch.setenv("AH_LOCAL_OBS", "0")
    project = _copy_demo(tmp_path)

    code = cli_main(["agent", "loop", project, "--requirement", "补充订单列表用例", "--json"])

    assert code == 2
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["phase"] == "ABORTED"
    assert payload["errors"] == [] and payload["executions"] == []
    assert payload["history"] == ["ANALYZE", "AWAIT_CONFIRM", "ABORTED"]
    assert "是否继续" in captured.err
    assert payload["report_path"].startswith(str(tmp_path))
    assert Path(payload["report_path"]).is_file()


def test_cli_agent_loop_requires_requirement(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        cli_main(["agent", "loop", "demo"])
    assert exc.value.code == 2
    assert "--requirement" in capsys.readouterr().err
