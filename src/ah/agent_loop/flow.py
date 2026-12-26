"""AgentFlow：需求驱动的受控测试闭环状态机。

ANALYZE → AWAIT_CONFIRM → AUTHOR → EXECUTE → VERIFY → REPORT → DONE

- :func:`transition` 是纯函数：仅由 ``(FlowState, event)`` 计算下一状态，无任何 I/O。
- :func:`run_flow` 承担副作用（确认交互、Agent 调用、候选落盘与执行、落盘报告），每个阶段
  结束后只通过 :func:`transition` 推进状态。
- 全流程唯一的确认点在 ANALYZE 之后；拒绝即中止，不会触达 AUTHOR。
- ``ARCH_VIOLATION`` / ``ASSERTION_WEAKENED`` / ``EVIDENCE_MISSING`` / ``AGENT_DEGRADED``
  不计重试直接中止；``TEST_FAILURE`` 计入重试并回到 AUTHOR（上一轮失败用例塞进 prompt），
  超过 ``FlowBudget.max_retries`` 即中止。
- 默认用本地桩执行并标为 ``TEST_ONLY``；只有显式 ``live_target`` + OpenAPI 契约才实连，
  且只向该目标发送请求、禁止重定向。桩结果以 ``EVIDENCE_MISSING`` 中止，不能假报业务通过。
- CLI 退出码：``0`` = 可信 DONE；``2`` = 确认被拒或参数无效；``3`` = 带 errors 中止，
  包括 ``TEST_ONLY`` / ``EVIDENCE_MISSING``、不可重试错误或 ``TEST_FAILURE`` 超预算。
- 任何出口都会落盘 ``report/agent_flow/flow.json``（含 ABORTED），保留 errors / retries /
  reason / candidate_paths / executions 作为失败证据。
- ANALYZE / VERIFY 各产出一份交接产物（``_analysis.md`` / ``_verification.md``）；
  ``validate_analysis`` 返回违规时停在 AWAIT_CONFIRM，不进入 AUTHOR。
- ANALYZE 产物由 AnalyzerAgent 生成（LLMOFF 走 ``default_mock_text`` 确定性产物）；
  分析器失败即 ``AGENT_DEGRADED`` 中止并落盘，不静默回落。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, Union
from urllib.parse import urlsplit

import httpx
import yaml
from agents import Model, ModelBehaviorError
from pydantic import ValidationError

from ah.evolution import load_project_cases, resolve_project_dir
from ah.harness.http import HTTPClient
from ah.harness.loader import Case, load_cases
from ah.harness.tools import HarnessToolContext, openapi_operation_matches
from ah.quality.health import check_case_mechanical_gate
from ah.scenario.catalog import load_catalog
from ah.scheduler import run_cases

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
    # The default runner fills these fields; injected test runners may leave them empty.
    candidate_count: int = 0
    collected_count: int = 0
    executed_count: int = 0
    candidate_names: tuple[str, ...] = ()
    candidate_path: str = ""
    execution_mode: str = "injected"
    verification_status: str = "UNVERIFIED"
    target: str = ""
    contract_path: str = ""
    contract_hash: str = ""


@dataclass(frozen=True)
class _OpenAPIContract:
    path: Path
    spec_hash: str
    operations: frozenset[tuple[str, str]]


@dataclass(frozen=True)
class _CandidateBundle:
    """AUTHOR output materialized and validated through the normal loader."""

    directory: Path
    case_file: Path
    cases: tuple[Case, ...]


@dataclass(frozen=True)
class FlowResult:
    state: FlowState
    analysis: Analysis
    history: tuple[Phase, ...]
    analysis_artifact: Optional[AnalysisArtifact] = None
    proposal: Optional[dict[str, Any]] = None
    executions: tuple[ExecutionResult, ...] = ()
    candidate_paths: tuple[Path, ...] = ()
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
            "analysis_artifact": (
                self.analysis_artifact.model_dump(mode="json")
                if self.analysis_artifact is not None
                else None
            ),
            "proposal": self.proposal,
            "executions": [asdict(e) for e in self.executions],
            "candidate_paths": [str(path) for path in self.candidate_paths],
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
    approved_modifications: Optional[Iterable[str]] = None,
    confirm: Optional[Callable[[Analysis], bool]] = None,
    execute: Optional[Callable[[Analysis], ExecutionResult]] = None,
    build_analysis: Optional[Callable[[Analysis], AnalysisArtifact]] = None,
    stub: bool = False,
    live_target: Optional[str] = None,
    openapi_path: Optional[Union[str, Path]] = None,
) -> FlowResult:
    """Run the controlled loop; live HTTP requires an exact target and OpenAPI file.

    Without ``live_target`` the default runner is hermetic and test-only. ``stub`` is
    retained as an explicit spelling for that mode; it is mutually exclusive with live.
    """
    if stub and live_target:
        raise ValueError("--stub and --live-target are mutually exclusive")
    normalized_target = _normalize_live_target(live_target) if live_target else None
    if normalized_target and _env_flag("LLMOFF"):
        raise ValueError("live execution is disabled while LLMOFF=1")
    if normalized_target and openapi_path is None:
        raise ValueError("live execution requires --openapi with an OpenAPI contract file")
    contract = _load_openapi_contract(openapi_path) if openapi_path is not None else None
    if normalized_target and contract is None:
        raise ValueError("live execution requires a usable OpenAPI contract")
    analysis = analyze(project, requirement)
    approved = tuple(
        dict.fromkeys(
            str(target).strip()
            for target in (approved_modifications or ())
            if str(target).strip()
        )
    )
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
            analysis,
            model=analyzer_model,
            max_turns=state.budget.max_turns,
            approved_modifications=approved,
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
    # The model is not an authorization source; keep only the external list.
    artifact = artifact.model_copy(update={"approved_modifications": list(approved)})
    _write_analysis_artifact(analysis, artifact)
    violations = validate_analysis(
        artifact,
        known_cases={case.name: _case_target(case) for case in analysis.cases},
        approved_modifications=approved,
    )
    if violations:
        return _write_report(
            FlowResult(
                state=state,
                analysis=analysis,
                history=tuple(history),
                analysis_artifact=artifact,
                reason="analysis contract violations: " + "; ".join(violations),
            )
        )
    decide = confirm or _confirm_from_terminal
    if not (auto_yes or decide(analysis)):
        state = step(state, FlowEvent.REJECT)
        return _write_report(
            FlowResult(
                state=state,
                analysis=analysis,
                history=tuple(history),
                analysis_artifact=artifact,
            )
        )
    state = step(state, FlowEvent.CONFIRM)

    ctx = _build_context(analysis, contract)
    author_model = model or build_model(
        "strong",
        default_mock_text=json.dumps(_offline_proposal(), ensure_ascii=False),
    )
    use_stub = normalized_target is None
    executions: list[ExecutionResult] = []
    proposal: Optional[dict[str, Any]] = None
    candidate_paths: list[Path] = []
    current_candidate: Optional[_CandidateBundle] = None
    prior_failures: tuple[str, ...] = ()
    prior_summary = ""
    reason = ""

    def default_runner(_analysis: Analysis) -> ExecutionResult:
        if current_candidate is None:
            raise RuntimeError("candidate is not materialized before EXECUTE")
        return _run_candidate_suite(
            current_candidate,
            stub=use_stub,
            live_target=normalized_target,
            contract=contract,
        )

    runner = execute or default_runner

    while state.phase in (Phase.AUTHOR, Phase.EXECUTE):
        if state.phase is Phase.AUTHOR:
            try:
                res = AgentLoopRunner(default_max_turns=state.budget.max_turns).run_author(
                    ctx,
                    _author_prompt(
                        analysis,
                        prior_failures,
                        prior_summary,
                        artifact,
                    ),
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
                        analysis_artifact=artifact,
                        proposal=proposal,
                        executions=tuple(executions),
                        candidate_paths=tuple(candidate_paths),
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
                        analysis_artifact=artifact,
                        proposal=proposal,
                        executions=tuple(executions),
                        candidate_paths=tuple(candidate_paths),
                        reason=res.degraded_reason or res.status,
                    )
                )
            try:
                candidate_proposal = _proposal_dict(res.output)
                attempt = len(executions) + 1
                current_candidate = _materialize_candidate(
                    analysis,
                    candidate_proposal,
                    attempt=attempt,
                    contract=contract,
                )
                proposal = candidate_proposal
            except (OSError, ValueError, yaml.YAMLError) as exc:
                rejected_path: Optional[Path] = None
                try:
                    rejected_path = _write_candidate_rejection(
                        analysis,
                        attempt=len(executions) + 1,
                        error=exc,
                    )
                except OSError:
                    # Preserve the original contract failure if the evidence directory
                    # itself cannot be written.
                    pass
                rejected_paths = list(candidate_paths)
                if rejected_path is not None:
                    rejected_paths.append(rejected_path)
                state = step(state, ErrorClass.ARCH_VIOLATION)
                return _write_report(
                    FlowResult(
                        state=state,
                        analysis=analysis,
                        history=tuple(history),
                        analysis_artifact=artifact,
                        proposal=proposal,
                        executions=tuple(executions),
                        candidate_paths=tuple(rejected_paths),
                        reason=f"candidate contract violation: {_redact_candidate_error(exc)}",
                    )
                )
            candidate_paths.append(current_candidate.directory)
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
        if execute is None and execution.verification_status != "VERIFIED":
            verify_event: Union[FlowEvent, ErrorClass] = ErrorClass.EVIDENCE_MISSING
        else:
            verified = _execution_verified(execution, require_candidate=execute is None)
            verify_event = FlowEvent.VERIFY_PASSED if verified else ErrorClass.TEST_FAILURE
        state = step(state, verify_event)
        _write_verification_artifact(
            analysis,
            _build_verification_artifact(
                analysis, state, execution, attempt=len(executions)
            ),
        )
        if state.phase is Phase.ABORTED:
            if state.errors and state.errors[-1] is ErrorClass.EVIDENCE_MISSING:
                reason = (
                    "candidate execution is TEST_ONLY; business verification evidence "
                    f"is missing: {execution.summary or 'no test executed'}"
                )
            else:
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
                analysis_artifact=artifact,
                proposal=proposal,
                executions=tuple(executions),
                candidate_paths=tuple(candidate_paths),
            )
        )
    return _write_report(
        FlowResult(
            state=state,
            analysis=analysis,
            history=tuple(history),
            analysis_artifact=artifact,
            proposal=proposal,
            executions=tuple(executions),
            candidate_paths=tuple(candidate_paths),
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


def _build_context(
    analysis: Analysis, contract: Optional[_OpenAPIContract] = None
) -> HarnessToolContext:
    operations = set(contract.operations) if contract is not None else None
    paths = {path for _method, path in operations} if operations is not None else set()
    return HarnessToolContext(
        snapshot_id=analysis.snapshot_id,
        project_dir=analysis.project_dir,
        cases={c.name: c for c in analysis.cases},
        openapi_paths=paths,
        openapi_operations=operations,
        drafts_dir=analysis.project_dir / "drafts",
        report_dir=analysis.project_dir / "report",
    )


def _normalize_live_target(value: str) -> str:
    """Validate the explicitly authorized live base URL and reject embedded credentials."""
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError("live target must be an absolute http(s) URL without whitespace")
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "live target must be an http(s) base URL without credentials, query, or fragment"
        )
    return f"{parsed.scheme.lower()}://{parsed.netloc}{parsed.path.rstrip('/')}"


def _load_openapi_contract(value: Union[str, Path]) -> _OpenAPIContract:
    """Load a local OpenAPI contract through the harness catalog normalizer."""
    path = Path(value).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"OpenAPI contract file does not exist: {path}")
    try:
        catalog = load_catalog(path)
    except (OSError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"OpenAPI contract could not be loaded: {exc}") from exc
    operations = frozenset(
        (str(operation["method"]).upper(), str(operation["path"]))
        for operation in catalog.get("operations", [])
    )
    if not operations:
        raise ValueError("OpenAPI contract contains no usable operations")
    return _OpenAPIContract(path=path, spec_hash=str(catalog["spec_hash"]), operations=operations)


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
    approved_modifications: Iterable[str] = (),
) -> tuple[Optional[AnalysisArtifact], str]:
    """用 AnalyzerAgent 生成 ANALYZE 产物；失败返回 ``(None, 原因)``，绝不静默回落。

    LLMOFF 下的确定性产物来自 ``default_mock_text``，走不到失败分支。
    """
    offline = _build_analysis_artifact(analysis)
    agent_model = model or build_model(
        "strong", default_mock_text=offline.model_dump_json()
    )
    agent = build_analyzer_agent(agent_model)
    prompt = build_analysis_prompt(
        _code_context(analysis),
        analysis.requirement,
        approved_modifications=approved_modifications,
    )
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
    if ErrorClass.EVIDENCE_MISSING in state.errors:
        verdict = "UNVERIFIED"
    elif execution.failed:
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
            "candidate_count": execution.candidate_count,
            "collected_count": execution.collected_count,
            "executed_count": execution.executed_count,
            "candidate_names": list(execution.candidate_names),
            "candidate_path": execution.candidate_path,
            "execution_mode": execution.execution_mode,
            "verification_status": execution.verification_status,
            "target": execution.target,
            "contract_path": execution.contract_path,
            "contract_hash": execution.contract_hash,
            "candidate_execution_verified": _candidate_execution_complete(execution),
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
    analysis_artifact: Optional[AnalysisArtifact] = None,
) -> str:
    existing = "\n".join(
        f"- {c.name}: {str(c.request.get('method', 'GET')).upper()} {c.request.get('path', '')}"
        for c in analysis.cases
    ) or "（无）"
    prompt = (
        f"测试需求：{analysis.requirement}\n"
        f"项目现有用例（请勿重复覆盖）：\n{existing}\n"
        + (
            "AnalyzerAgent 交接分析（必须遵守）：\n"
            + json.dumps(
                analysis_artifact.model_dump(mode="json"),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
            if analysis_artifact is not None
            else ""
        )
        + (
            "请基于需求补测用例：路径必须来自接口契约，每条用例至少包含一条响应体/业务断言，"
            "未确认的业务规则写入 modeling_notes；不得修改项目正式 data/ 下的已有用例。"
        )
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
        "assert_": {"status_code": 200, "jsonpath": {"code": 0}},
        "tags": [],
        "modeling_notes": ["LLMOFF 离线确定性兜底，未生成新用例，需人工补测"],
    }



_SECRET_PATTERNS = (
    re.compile(r"Bearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE),
    re.compile(r"\bsk-[A-Za-z0-9]{16,}\b"),
    re.compile(
        r"\b(?:api[_-]?key|secret[_-]?key|password|token)\s*[:=]\s*['\"]?"
        r"[A-Za-z0-9._~+/=-]{10,}",
        re.IGNORECASE,
    ),
)
_HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _proposal_dict(output: Any) -> dict[str, Any]:
    """Convert structured AuthorAgent output to a plain mapping without trusting it."""
    if hasattr(output, "model_dump"):
        output = output.model_dump(mode="json")
    if not isinstance(output, Mapping):
        raise ValueError("AuthorAgent output must be an object")
    return dict(output)


def _candidate_directory(analysis: Analysis, attempt: int) -> Path:
    """Return the isolated directory for one AUTHOR attempt."""
    candidate_root = _artifact_path(analysis, "candidates")
    candidate_dir = candidate_root / f"attempt-{attempt}"
    _assert_within(candidate_dir, candidate_root)
    return candidate_dir


def _prepare_candidate_directory(analysis: Analysis, attempt: int) -> Path:
    """Create an attempt directory and remove only its known stale artifacts."""
    candidate_dir = _candidate_directory(analysis, attempt)
    candidate_dir.mkdir(parents=True, exist_ok=True)
    for name in ("case.yaml", "manifest.json"):
        artifact = candidate_dir / name
        _assert_within(artifact, candidate_dir)
        if artifact.is_file() or artifact.is_symlink():
            artifact.unlink()
    return candidate_dir


def _redact_candidate_error(value: Any) -> str:
    """Keep candidate failure evidence useful without echoing credential material."""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return text[:1000]


def _write_candidate_rejection(
    analysis: Analysis,
    *,
    attempt: int,
    error: BaseException,
) -> Path:
    """Leave a safe rejection manifest for an AUTHOR output that failed validation."""
    candidate_dir = _prepare_candidate_directory(analysis, attempt)
    manifest = {
        "candidate_count": 0,
        "case_file": str(candidate_dir / "case.yaml"),
        "case_names": [],
        "source": "AuthorAgent",
        "status": "rejected",
        "validated": False,
        "reason": _redact_candidate_error(error),
    }
    (candidate_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return candidate_dir


def _safe_api_path(value: str) -> str:
    """Validate an API path and reject absolute URLs and traversal-like segments."""
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or not parsed.path.startswith("/"):
        raise ValueError(f"candidate path must be an API path starting with '/': {value!r}")
    if any(part == ".." for part in parsed.path.split("/")):
        raise ValueError("candidate path contains a traversal segment")
    return value


def _assert_within(path: Path, root: Path) -> None:
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("candidate output path escapes the report candidates directory") from exc


def _candidate_payload(proposal: Mapping[str, Any], existing_names: set[str]) -> dict[str, Any]:
    name = str(proposal.get("case_name", "")).strip()
    if not name:
        raise ValueError("candidate is missing case_name")
    if name in existing_names:
        raise ValueError(f"candidate case_name duplicates formal case: {name!r}")

    method = str(proposal.get("method", "")).strip().upper()
    if method not in _HTTP_METHODS:
        raise ValueError(f"candidate method is invalid: {method!r}")
    path = _safe_api_path(str(proposal.get("path", "")).strip())

    request = proposal.get("request", {})
    if not isinstance(request, Mapping):
        raise ValueError("candidate request must be an object")
    assertions = proposal.get("assert_", {})
    if not isinstance(assertions, Mapping) or not assertions:
        raise ValueError("candidate must contain assert_ with a body/business assertion")

    payload: dict[str, Any] = {
        "name": name,
        "request": {**dict(request), "method": method, "path": path},
        "assert": dict(assertions),
        "tags": [str(tag).strip() for tag in (proposal.get("tags") or []) if str(tag).strip()],
    }
    notes = proposal.get("modeling_notes")
    if notes:
        payload["modeling_notes"] = [str(note) for note in notes]
    return payload


def _materialize_candidate(
    analysis: Analysis,
    proposal: Mapping[str, Any],
    *,
    attempt: int,
    contract: Optional[_OpenAPIContract] = None,
) -> _CandidateBundle:
    """Write one isolated candidate and validate it with the normal YAML loader."""
    candidate_dir = _prepare_candidate_directory(analysis, attempt)

    serialized = json.dumps(dict(proposal), ensure_ascii=False, sort_keys=True, default=str)
    if any(pattern.search(serialized) for pattern in _SECRET_PATTERNS):
        raise ValueError("candidate contains a plaintext credential")

    payload = _candidate_payload(proposal, {case.name for case in analysis.cases})
    operation = (
        str(payload["request"]["method"]).upper(),
        str(payload["request"]["path"]),
    )
    if contract is not None and not openapi_operation_matches(
        contract.operations, operation[0], operation[1]
    ):
        raise ValueError(
            f"candidate operation {operation[0]} {operation[1]} is not present "
            "in the OpenAPI contract"
        )
    case_file = candidate_dir / "case.yaml"
    _assert_within(case_file, candidate_dir)
    case_file.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    try:
        cases = tuple(load_cases(case_file))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ValueError(f"candidate YAML/schema validation failed: {exc}") from exc
    if len(cases) != 1:
        raise ValueError(f"candidate loader collected {len(cases)} cases, expected 1")
    loaded = cases[0]
    if loaded.name != payload["name"]:
        raise ValueError("candidate loader changed the case name")

    gate = check_case_mechanical_gate(loaded, required_tags=("assert-valid",))
    if not gate.passed:
        raise ValueError("candidate mechanical gate failed: " + "; ".join(gate.reasons))

    manifest = {
        "candidate_count": 1,
        "case_file": str(case_file),
        "case_names": [loaded.name],
        "source": "AuthorAgent",
        "validated": True,
        "contract_path": str(contract.path) if contract is not None else "",
        "contract_hash": contract.spec_hash if contract is not None else "",
    }
    (candidate_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return _CandidateBundle(directory=candidate_dir, case_file=case_file, cases=cases)


def _run_candidate_suite(
    bundle: _CandidateBundle,
    *,
    stub: bool,
    live_target: Optional[str] = None,
    contract: Optional[_OpenAPIContract] = None,
) -> ExecutionResult:
    """Execute only the candidate, using either hermetic TEST_ONLY or scoped live HTTP."""
    raw: Optional[httpx.Client] = None
    client: Optional[HTTPClient] = None
    target = "http://agent-loop.stub" if stub else str(live_target or "")
    if not stub and (not target or contract is None):
        raise ValueError("live candidate execution requires a target and OpenAPI contract")
    try:
        if stub:
            transport = httpx.MockTransport(
                lambda _request: httpx.Response(200, json={"code": 0})
            )
            raw = httpx.Client(
                transport=transport,
                base_url=target,
                follow_redirects=False,
            )
        else:
            # Keep redirects disabled so a configured server cannot move this request
            # outside the exact target explicitly authorized by the caller.
            raw = httpx.Client(follow_redirects=False)
        client = HTTPClient(target, client=raw)
        records = run_cases(list(bundle.cases), client=client)
    finally:
        if raw is not None:
            raw.close()

    passed = sum(record.result == "PASS" for record in records)
    skipped = sum(record.result == "SKIP" for record in records)
    failed_records = [record for record in records if record.result not in {"PASS", "SKIP"}]
    failures = tuple(
        f"{record.name}: {record.failure_msg}" if record.failure_msg else record.name
        for record in failed_records
    )
    executed = sum(
        1 for record in records if record.status == "executed" and record.attempts > 0
    )
    mode = "stub" if stub else "live"
    verification_status = "TEST_ONLY" if stub else "VERIFIED"
    summary = (
        f"mode={mode}, candidates={len(bundle.cases)}, collected={len(records)}, "
        f"executed={executed}, {passed} passed, {len(failed_records)} failed, "
        f"{skipped} skipped"
    )
    return ExecutionResult(
        passed=passed,
        failed=len(failed_records),
        skipped=skipped,
        failures=failures,
        summary=summary,
        candidate_count=len(bundle.cases),
        collected_count=len(records),
        executed_count=executed,
        candidate_names=tuple(case.name for case in bundle.cases),
        candidate_path=str(bundle.case_file),
        execution_mode=mode,
        verification_status=verification_status,
        target=target,
        contract_path=str(contract.path) if contract is not None else "",
        contract_hash=contract.spec_hash if contract is not None else "",
    )


def _candidate_execution_complete(execution: ExecutionResult) -> bool:
    return (
        execution.candidate_count > 0
        and execution.collected_count == execution.candidate_count
        and execution.executed_count > 0
    )


def _execution_verified(execution: ExecutionResult, *, require_candidate: bool) -> bool:
    if execution.failed != 0 or execution.passed <= 0:
        return False
    if not require_candidate:
        return True
    return (
        execution.verification_status == "VERIFIED"
        and _candidate_execution_complete(execution)
    )


def _run_project_suite(analysis: Analysis) -> ExecutionResult:
    """Legacy helper for callers that still need the project pytest/JUnit runner."""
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
        result = run_flow(
            args.project,
            args.requirement,
            auto_yes=args.yes,
            approved_modifications=args.approve_modify,
            stub=args.stub,
            live_target=args.live_target,
            openapi_path=args.openapi,
        )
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
    p_loop.add_argument(
        "--approve-modify",
        action="append",
        default=[],
        metavar="METHOD /path",
        help="外部批准可 MODIFY 的 target；可重复传入，默认不允许模型修改。",
    )
    mode = p_loop.add_mutually_exclusive_group()
    mode.add_argument(
        "--stub",
        action="store_true",
        help="使用本地 HTTP 桩；结果只标记 TEST_ONLY，不会作为业务验证通过。",
    )
    mode.add_argument(
        "--live-target",
        default=None,
        metavar="BASE_URL",
        help="显式授权候选请求的唯一 http(s) 目标；必须同时提供 --openapi。",
    )
    p_loop.add_argument(
        "--openapi",
        default=None,
        metavar="FILE",
        help="本地 OpenAPI JSON/YAML 契约；候选 METHOD/path 必须在契约中。",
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
