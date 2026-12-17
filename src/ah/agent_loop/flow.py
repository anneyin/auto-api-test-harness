"""AgentFlow：需求驱动的受控测试闭环状态机。

ANALYZE → AWAIT_CONFIRM → AUTHOR → EXECUTE → VERIFY → REPORT → DONE

- :func:`transition` 是纯函数：仅由 ``(FlowState, event)`` 计算下一状态，无任何 I/O。
- :func:`run_flow` 承担副作用（确认交互、Agent 调用、执行套件、落盘报告），每个阶段
  结束后只通过 :func:`transition` 推进状态。
- 全流程唯一的确认点在 ANALYZE 之后；拒绝即中止，不会触达 AUTHOR。
- ``ARCH_VIOLATION`` / ``ASSERTION_WEAKENED`` / ``EVIDENCE_MISSING`` / ``AGENT_DEGRADED``
  不计重试直接中止；``TEST_FAILURE`` 计入重试并回到 AUTHOR（上一轮失败用例塞进 prompt），
  超过 ``FlowBudget.max_retries`` 即中止。
- CLI 退出码：``0`` = DONE；``2`` = ANALYZE 后确认被拒（含非交互 stdin，无 errors）；
  ``3`` = 带 errors 中止（不可重试错误，或 TEST_FAILURE 重试超预算）。
- 任何出口都会落盘 ``report/agent_flow/flow.json``（含 ABORTED），保留 errors / retries /
  reason / executions 作为失败证据。
- ANALYZE / VERIFY 各产出一份交接产物（``_analysis.md`` / ``_verification.md``）；
  ``validate_analysis`` 返回违规时停在 AWAIT_CONFIRM，不进入 AUTHOR。
- ANALYZE 产物由 AnalyzerAgent 生成（LLMOFF 走 ``default_mock_text`` 确定性产物）；
  分析器失败即 ``AGENT_DEGRADED`` 中止并落盘，不静默回落。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, Union

from agents import Model, ModelBehaviorError
from pydantic import ValidationError

from ah.evolution import load_project_cases, resolve_project_dir
from ah.harness.loader import Case
from ah.harness.tools import HarnessToolContext

from .analyzer import build_analysis_prompt, build_analyzer_agent
from .artifacts import (
    AnalysisArtifact,
    CaseAction,
    StepPlan,
    VerificationArtifact,
    render_analysis_md,
    render_verification_md,
    validate_analysis,
)
from .loop import AgentLoopRunner
from .runtime import build_model

_SUITE_TIMEOUT_SECONDS = 600
_REPORT_SUBDIR = "agent_flow"


class Phase(str, Enum):
    ANALYZE = "ANALYZE"
    AWAIT_CONFIRM = "AWAIT_CONFIRM"
    AUTHOR = "AUTHOR"
    EXECUTE = "EXECUTE"
    VERIFY = "VERIFY"
    REPORT = "REPORT"
    DONE = "DONE"
    ABORTED = "ABORTED"


class ErrorClass(str, Enum):
    ARCH_VIOLATION = "ARCH_VIOLATION"
    ASSERTION_WEAKENED = "ASSERTION_WEAKENED"
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    AGENT_DEGRADED = "AGENT_DEGRADED"
    TEST_FAILURE = "TEST_FAILURE"


class FlowEvent(str, Enum):
    ANALYZE_DONE = "analyze_done"
    CONFIRM = "confirm"
    REJECT = "reject"
    AUTHOR_DONE = "author_done"
    EXECUTE_DONE = "execute_done"
    VERIFY_PASSED = "verify_passed"
    REPORT_DONE = "report_done"


class InvalidTransitionError(ValueError):
    """当前阶段不接受该事件（状态机被错误事件驱动）。"""


@dataclass(frozen=True)
class FlowBudget:
    max_retries: int = 2
    max_turns: int = 6


@dataclass(frozen=True)
class FlowState:
    budget: FlowBudget = field(default_factory=FlowBudget)
    phase: Phase = Phase.ANALYZE
    retries: int = 0
    errors: tuple[ErrorClass, ...] = ()


_TERMINAL_PHASES = frozenset({Phase.DONE, Phase.ABORTED})
_NEXT_PHASE: dict[tuple[Phase, FlowEvent], Phase] = {
    (Phase.ANALYZE, FlowEvent.ANALYZE_DONE): Phase.AWAIT_CONFIRM,
    (Phase.AWAIT_CONFIRM, FlowEvent.CONFIRM): Phase.AUTHOR,
    (Phase.AWAIT_CONFIRM, FlowEvent.REJECT): Phase.ABORTED,
    (Phase.AUTHOR, FlowEvent.AUTHOR_DONE): Phase.EXECUTE,
    (Phase.EXECUTE, FlowEvent.EXECUTE_DONE): Phase.VERIFY,
    (Phase.VERIFY, FlowEvent.VERIFY_PASSED): Phase.REPORT,
    (Phase.REPORT, FlowEvent.REPORT_DONE): Phase.DONE,
}
_RETRY_PHASE = Phase.AUTHOR


def transition(state: FlowState, event: Union[FlowEvent, ErrorClass]) -> FlowState:
    """纯函数：返回应用 ``event`` 后的新状态，不修改入参、不做任何 I/O。"""
    if state.phase in _TERMINAL_PHASES:
        raise InvalidTransitionError(f"{state.phase.value} does not accept {event!r}")
    if isinstance(event, ErrorClass):
        if event is not ErrorClass.TEST_FAILURE:
            return replace(state, phase=Phase.ABORTED, errors=(*state.errors, event))
        retries = state.retries + 1
        if retries > state.budget.max_retries:
            return replace(state, phase=Phase.ABORTED, errors=(*state.errors, event))
        return replace(
            state, phase=_RETRY_PHASE, retries=retries, errors=(*state.errors, event)
        )
    if not isinstance(event, FlowEvent):
        raise InvalidTransitionError(f"unknown flow event: {event!r}")
    try:
        next_phase = _NEXT_PHASE[(state.phase, event)]
    except KeyError:
        raise InvalidTransitionError(
            f"{state.phase.value} does not accept {event.value}"
        ) from None
    return replace(state, phase=next_phase)


# ───────────────────────── run_flow：副作用驱动 ─────────────────────────


@dataclass(frozen=True)
class Analysis:
    project_dir: Path
    requirement: str
    cases: tuple[Case, ...]

    @property
    def snapshot_id(self) -> str:
        return f"flow-{self.project_dir.name}"


@dataclass(frozen=True)
class ExecutionResult:
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    failures: tuple[str, ...] = ()
    summary: str = ""


@dataclass(frozen=True)
class FlowResult:
    state: FlowState
    analysis: Analysis
    history: tuple[Phase, ...]
    proposal: Optional[dict[str, Any]] = None
    executions: tuple[ExecutionResult, ...] = ()
    report_path: Optional[Path] = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.analysis.snapshot_id,
            "project": self.analysis.project_dir.name,
            "requirement": self.analysis.requirement,
            "phase": self.state.phase.value,
            "retries": self.state.retries,
            "errors": [e.value for e in self.state.errors],
            "history": [p.value for p in self.history],
            "proposal": self.proposal,
            "executions": [asdict(e) for e in self.executions],
            "report_path": str(self.report_path) if self.report_path else None,
            "reason": self.reason,
        }


def analyze(project: str, requirement: str) -> Analysis:
    """确定性分析阶段：定位项目、加载现有用例，不触达模型。"""
    if not requirement.strip():
        raise ValueError("requirement must not be empty")
    project_dir = resolve_project_dir(project)
    cases = load_project_cases(project_dir / "data")
    return Analysis(
        project_dir=project_dir, requirement=requirement.strip(), cases=tuple(cases)
    )


def run_flow(
    project: str,
    requirement: str,
    *,
    auto_yes: bool = False,
    budget: Optional[FlowBudget] = None,
    model: Optional[Model] = None,
    analyzer_model: Optional[Model] = None,
    confirm: Optional[Callable[[Analysis], bool]] = None,
    execute: Optional[Callable[[Analysis], ExecutionResult]] = None,
    build_analysis: Optional[Callable[[Analysis], AnalysisArtifact]] = None,
) -> FlowResult:
    """按状态机跑完整闭环；``confirm`` 是全流程唯一的确认点（``auto_yes`` 直接放行）。"""
    analysis = analyze(project, requirement)
    state = FlowState(budget=budget or FlowBudget())
    history: list[Phase] = [state.phase]

    def step(current: FlowState, event: Union[FlowEvent, ErrorClass]) -> FlowState:
        nxt = transition(current, event)
        history.append(nxt.phase)
        return nxt

    state = step(state, FlowEvent.ANALYZE_DONE)
    if build_analysis is not None:
        artifact = build_analysis(analysis)
    else:
        artifact, failure = _analyze_with_agent(
            analysis, model=analyzer_model, max_turns=state.budget.max_turns
        )
        if artifact is None:
            state = step(state, ErrorClass.AGENT_DEGRADED)
            return _write_report(
                FlowResult(
                    state=state,
                    analysis=analysis,
                    history=tuple(history),
                    reason=failure,
                )
            )
    _write_analysis_artifact(analysis, artifact)
    violations = validate_analysis(artifact)
    if violations:
        return _write_report(
            FlowResult(
                state=state,
                analysis=analysis,
                history=tuple(history),
                reason="analysis contract violations: " + "; ".join(violations),
            )
        )
    decide = confirm or _confirm_from_terminal
    if not (auto_yes or decide(analysis)):
        state = step(state, FlowEvent.REJECT)
        return _write_report(
            FlowResult(state=state, analysis=analysis, history=tuple(history))
        )
    state = step(state, FlowEvent.CONFIRM)

    ctx = _build_context(analysis)
    author_model = model or build_model(
        "strong",
        default_mock_text=json.dumps(_offline_proposal(), ensure_ascii=False),
    )
    runner = execute or _run_project_suite
    executions: list[ExecutionResult] = []
    proposal: Optional[dict[str, Any]] = None
    prior_failures: tuple[str, ...] = ()
    prior_summary = ""
    reason = ""

    while state.phase in (Phase.AUTHOR, Phase.EXECUTE):
        if state.phase is Phase.AUTHOR:
            try:
                res = AgentLoopRunner(default_max_turns=state.budget.max_turns).run_author(
                    ctx,
                    _author_prompt(analysis, prior_failures, prior_summary),
                    max_turns=state.budget.max_turns,
                    model=author_model,
                )
            except ModelBehaviorError as exc:
                state = step(state, ErrorClass.AGENT_DEGRADED)
                return _write_report(
                    FlowResult(
                        state=state,
                        analysis=analysis,
                        history=tuple(history),
                        proposal=proposal,
                        executions=tuple(executions),
                        reason=f"model output invalid: {exc}",
                    )
                )
            if res.status != "completed":
                error = (
                    ErrorClass.ARCH_VIOLATION
                    if res.status == "blocked"
                    else ErrorClass.AGENT_DEGRADED
                )
                state = step(state, error)
                return _write_report(
                    FlowResult(
                        state=state,
                        analysis=analysis,
                        history=tuple(history),
                        proposal=proposal,
                        executions=tuple(executions),
                        reason=res.degraded_reason or res.status,
                    )
                )
            proposal = res.output
            state = step(state, FlowEvent.AUTHOR_DONE)
            continue

        try:
            execution = runner(analysis)
        except (subprocess.TimeoutExpired, OSError) as exc:
            execution = ExecutionResult(
                summary=f"suite runner failed: {type(exc).__name__}: {exc}"
            )
        executions.append(execution)
        state = step(state, FlowEvent.EXECUTE_DONE)
        verified = execution.failed == 0 and execution.passed > 0
        state = step(
            state, FlowEvent.VERIFY_PASSED if verified else ErrorClass.TEST_FAILURE
        )
        _write_verification_artifact(
            analysis,
            _build_verification_artifact(
                analysis, state, execution, attempt=len(executions)
            ),
        )
        if state.phase is Phase.ABORTED:
            reason = execution.summary or "no test executed"
        elif state.phase is Phase.AUTHOR:
            prior_failures = execution.failures
            prior_summary = (
                f"{execution.passed} passed / {execution.failed} failed"
                f" / {execution.skipped} skipped"
            )

    if state.phase is Phase.REPORT:
        state = step(state, FlowEvent.REPORT_DONE)
        return _write_report(
            FlowResult(
                state=state,
                analysis=analysis,
                history=tuple(history),
                proposal=proposal,
                executions=tuple(executions),
            )
        )
    return _write_report(
        FlowResult(
            state=state,
            analysis=analysis,
            history=tuple(history),
            proposal=proposal,
            executions=tuple(executions),
            reason=reason,
        )
    )


def _confirm_from_terminal(analysis: Analysis) -> bool:
    """交互式确认：非交互 stdin（EOF / 被捕获）一律视为拒绝。"""
    print(
        f"[ah agent loop] 项目 {analysis.project_dir.name} 已加载 "
        f"{len(analysis.cases)} 条用例，需求：{analysis.requirement}\n"
        "后续将执行 AUTHOR → EXECUTE → VERIFY → REPORT，是否继续？[y/N]",
        file=sys.stderr,
        flush=True,
    )
    try:
        answer = input()
    except (EOFError, OSError):
        return False
    return answer.strip().lower() in {"y", "yes"}


def _build_context(analysis: Analysis) -> HarnessToolContext:
    return HarnessToolContext(
        snapshot_id=analysis.snapshot_id,
        project_dir=analysis.project_dir,
        cases={c.name: c for c in analysis.cases},
        drafts_dir=analysis.project_dir / "drafts",
        report_dir=analysis.project_dir / "report",
    )


def _case_target(case: Case) -> str:
    method = str(case.request.get("method", "GET")).upper()
    return f"{method} {case.request.get('path', '')}".strip()


def _code_context(analysis: Analysis) -> str:
    return "\n".join(f"- {c.name}: {_case_target(c)}" for c in analysis.cases) or "（无）"


def _build_analysis_artifact(analysis: Analysis) -> AnalysisArtifact:
    """确定性构造 ANALYZE 交接产物：现有用例全部 REUSE，需求本身记一条 NEW。"""
    steps: list[StepPlan] = []
    reuse_plan: dict[str, list[str]] = {action.value: [] for action in CaseAction}
    for case in analysis.cases:
        steps.append(
            StepPlan(
                step=len(steps) + 1,
                target=_case_target(case),
                action=CaseAction.REUSE,
                existing=case.name,
            )
        )
        reuse_plan[CaseAction.REUSE.value].append(case.name)
    steps.append(
        StepPlan(
            step=len(steps) + 1,
            target=analysis.requirement,
            action=CaseAction.NEW,
            note="需求驱动的补测用例",
        )
    )
    reuse_plan[CaseAction.NEW.value].append(analysis.requirement)
    return AnalysisArtifact(
        requirement=analysis.requirement,
        steps=steps,
        reuse_plan=reuse_plan,
        code_context=_code_context(analysis),
    )


def _analyze_with_agent(
    analysis: Analysis,
    *,
    model: Optional[Model] = None,
    max_turns: int = 6,
) -> tuple[Optional[AnalysisArtifact], str]:
    """用 AnalyzerAgent 生成 ANALYZE 产物；失败返回 ``(None, 原因)``，绝不静默回落。

    LLMOFF 下的确定性产物来自 ``default_mock_text``，走不到失败分支。
    """
    offline = _build_analysis_artifact(analysis)
    agent_model = model or build_model(
        "strong", default_mock_text=offline.model_dump_json()
    )
    agent = build_analyzer_agent(agent_model)
    prompt = build_analysis_prompt(_code_context(analysis), analysis.requirement)
    try:
        res = AgentLoopRunner(default_max_turns=max_turns).run_sync(
            agent,
            prompt,
            context=_build_context(analysis),
            mode="react",
            max_turns=max_turns,
        )
    except ModelBehaviorError as exc:
        return None, f"model output invalid: {exc}"
    if res.status != "completed":
        return None, res.degraded_reason or res.status
    try:
        return AnalysisArtifact.model_validate(res.output), ""
    except ValidationError as exc:
        return None, f"analysis artifact invalid: {exc}"


def _build_verification_artifact(
    analysis: Analysis,
    state: FlowState,
    execution: ExecutionResult,
    *,
    attempt: int,
) -> VerificationArtifact:
    if execution.failed:
        verdict = "FAIL"
    elif execution.passed:
        verdict = "PASS"
    else:
        verdict = "UNVERIFIED"
    return VerificationArtifact(
        verdict=verdict,
        arch_review=ErrorClass.ARCH_VIOLATION not in state.errors,
        passed=execution.passed,
        failed=execution.failed,
        skipped=execution.skipped,
        failures=list(execution.failures),
        error_class=state.errors[-1].value if state.errors else None,
        evidence={
            "snapshot_id": analysis.snapshot_id,
            "attempt": attempt,
            "junit_xml": str(
                analysis.project_dir / "report" / _REPORT_SUBDIR / "junit.xml"
            ),
        },
    )


def _artifact_path(analysis: Analysis, name: str) -> Path:
    report_dir = analysis.project_dir / "report" / _REPORT_SUBDIR
    report_dir.mkdir(parents=True, exist_ok=True)
    return report_dir / name


def _write_analysis_artifact(analysis: Analysis, artifact: AnalysisArtifact) -> Path:
    path = _artifact_path(analysis, "_analysis.md")
    path.write_text(render_analysis_md(artifact), encoding="utf-8")
    return path


def _write_verification_artifact(
    analysis: Analysis, artifact: VerificationArtifact
) -> Path:
    path = _artifact_path(analysis, "_verification.md")
    path.write_text(render_verification_md(artifact), encoding="utf-8")
    return path


def _author_prompt(
    analysis: Analysis,
    prior_failures: tuple[str, ...] = (),
    prior_summary: str = "",
) -> str:
    existing = "\n".join(
        f"- {c.name}: {str(c.request.get('method', 'GET')).upper()} {c.request.get('path', '')}"
        for c in analysis.cases
    ) or "（无）"
    prompt = (
        f"测试需求：{analysis.requirement}\n"
        f"项目现有用例（请勿重复覆盖）：\n{existing}\n"
        "请基于需求补测用例：路径必须来自接口契约，每条用例至少包含一条响应体/业务断言，"
        "未确认的业务规则写入 modeling_notes。"
    )
    if not prior_summary and not prior_failures:
        return prompt
    failures = ", ".join(prior_failures) or "（无）"
    return f"{prompt}\n上一轮执行：{prior_summary or '（无）'}\n失败用例：{failures}"


def _offline_proposal() -> dict[str, Any]:
    """LLMOFF 离线确定性兜底：不生成新用例，显式标注待人工补测。"""
    return {
        "case_name": "llm-off-placeholder",
        "method": "GET",
        "path": "/",
        "request": {"method": "GET", "path": "/"},
        "assert_": {"status_code": 200, "jsonpath": {"$.code": 0}},
        "tags": [],
        "modeling_notes": ["LLMOFF 离线确定性兜底，未生成新用例，需人工补测"],
    }


def _run_project_suite(analysis: Analysis) -> ExecutionResult:
    """默认执行器：以项目 pytest 入口离线跑套件，并保留 JUnit 证据。"""
    junit = analysis.project_dir / "report" / _REPORT_SUBDIR / "junit.xml"
    junit.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"--junitxml={junit}",
            str(analysis.project_dir),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_SUITE_TIMEOUT_SECONDS,
    )
    if not junit.is_file():
        return ExecutionResult(summary=_last_line(proc.stdout) or f"pytest exit {proc.returncode}")
    return _parse_junit(junit)


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _parse_junit(path: Path) -> ExecutionResult:
    raw = path.read_text(encoding="utf-8", errors="replace")
    # ElementTree 未对实体膨胀加固：pytest 不会输出 DTD/实体声明，出现即拒绝解析。
    if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
        raise ValueError(f"refusing to parse JUnit XML with DTD/entity declarations: {path}")
    root = ET.fromstring(raw)
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    passed = failed = skipped = 0
    failures: list[str] = []
    for suite in suites:
        for case in suite.iter("testcase"):
            if case.find("failure") is not None or case.find("error") is not None:
                failed += 1
                failures.append(f"{case.get('classname', '')}::{case.get('name', '')}")
            elif case.find("skipped") is not None:
                skipped += 1
            else:
                passed += 1
    return ExecutionResult(
        passed=passed,
        failed=failed,
        skipped=skipped,
        failures=tuple(failures),
        summary=f"{passed} passed, {failed} failed, {skipped} skipped",
    )


def _write_report(result: FlowResult) -> FlowResult:
    """落盘 flow.json，返回带回执路径的结果（报告内自述路径与实际落盘一致）。"""
    report_dir = result.analysis.project_dir / "report" / _REPORT_SUBDIR
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / "flow.json"
    written = replace(result, report_path=path)
    path.write_text(
        json.dumps(written.to_dict(), ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )
    return written


# ───────────────────────── CLI：ah agent loop ─────────────────────────


def _emit(result: FlowResult, *, as_json: bool) -> int:
    data = result.to_dict()
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        execution = result.executions[-1] if result.executions else None
        print(
            f"[ah agent loop] phase={data['phase']} retries={data['retries']} "
            f"errors={len(data['errors'])} project={data['project']} "
            f"proposal={(data['proposal'] or {}).get('case_name', '-')}"
            + (
                f" execution={execution.passed} passed/{execution.failed} failed/"
                f"{execution.skipped} skipped"
                if execution
                else ""
            )
        )
        if result.reason:
            print(f"reason: {result.reason}")
        if data["report_path"]:
            print(f"report: {data['report_path']}")
    if data["phase"] == Phase.DONE.value:
        return 0
    return 3 if data["errors"] else 2


def _cmd_loop(args: argparse.Namespace) -> int:
    try:
        result = run_flow(args.project, args.requirement, auto_yes=args.yes)
    except (FileNotFoundError, ValueError) as exc:
        print(f"ah agent loop: {exc}", file=sys.stderr)
        return 2
    return _emit(result, as_json=args.json)


def register_flow(agent_sub: Any) -> None:
    """把 ``loop`` 挂到 ``ah agent`` 子命令树（即 ``cli.register`` 内的 ``sub``）。"""
    p_loop = agent_sub.add_parser(
        "loop", help="需求驱动的受控测试闭环：分析→确认→生成→执行→验证→报告。"
    )
    p_loop.add_argument("project", help="项目名或路径（如 demo）。")
    p_loop.add_argument("--requirement", required=True, help="自然语言测试需求。")
    p_loop.add_argument(
        "--yes", action="store_true", help="跳过 ANALYZE 后的人工确认，自动继续。"
    )
    p_loop.add_argument("--json", action="store_true", help="以 JSON 格式输出 FlowResult。")
    p_loop.set_defaults(func=_cmd_loop)


__all__ = [
    "Analysis",
    "ErrorClass",
    "ExecutionResult",
    "FlowBudget",
    "FlowEvent",
    "FlowResult",
    "FlowState",
    "InvalidTransitionError",
    "Phase",
    "analyze",
    "register_flow",
    "run_flow",
    "transition",
]
