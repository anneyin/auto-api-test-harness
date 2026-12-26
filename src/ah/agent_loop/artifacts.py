"""AgentFlow 交接产物契约（Pydantic v2）。

ANALYZE 与 VERIFY 两个阶段各产出一份固定格式的文件，下一个角色（人或 Agent）只读文件
交接，不依赖对话上下文：

- :class:`AnalysisArtifact` → ``report/agent_flow/_analysis.md``
- :class:`VerificationArtifact` → ``report/agent_flow/_verification.md``

:func:`validate_analysis` 是进入 AUTHOR 之前的机械门禁：返回违规描述列表，空列表表示放行。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class CaseAction(str, Enum):
    """步骤计划对目标用例/接口采取的动作。"""

    REUSE = "REUSE"
    EXTEND = "EXTEND"
    NEW = "NEW"
    MODIFY = "MODIFY"


class StepPlan(BaseModel):
    """单条步骤计划：改什么、怎么改、依据哪条现有用例。"""

    step: int = Field(description="步骤序号")
    target: str = Field(description="目标接口或用例标识")
    action: CaseAction = Field(description="对该目标采取的动作")
    existing: Optional[str] = Field(default=None, description="复用的现有用例名（无则 None）")
    note: str = Field(default="", description="补充说明")


class AnalysisArtifact(BaseModel):
    """ANALYZE 阶段交接产物：需求拆解、复用计划与授权边界。"""

    requirement: str = Field(description="原始测试需求")
    steps: list[StepPlan] = Field(description="步骤计划（不得为空）")
    reuse_plan: dict[str, Any] = Field(
        default_factory=dict, description="按动作分组的复用/新增计划"
    )
    code_context: str = Field(default="", description="现有用例的方法+路径摘要")
    risk_flags: list[str] = Field(default_factory=list, description="风险标记")
    approved_modifications: list[str] = Field(
        default_factory=list, description="已授权可 MODIFY 的 target 清单"
    )
    rejected_modifications: list[str] = Field(
        default_factory=list, description="明确拒绝 MODIFY 的 target 清单"
    )


class VerificationArtifact(BaseModel):
    """VERIFY 阶段交接产物：结论、计数、失败清单与证据地址。"""

    verdict: Literal["PASS", "FAIL", "BLOCKED", "UNVERIFIED"] = Field(
        description="验证结论"
    )
    arch_review: bool = Field(description="架构审查是否通过")
    passed: int = Field(description="通过数")
    failed: int = Field(description="失败数")
    skipped: int = Field(description="跳过数")
    failures: list[str] = Field(default_factory=list, description="失败用例标识清单")
    error_class: Optional[str] = Field(default=None, description="本次中止的错误分类")
    evidence: dict[str, Any] = Field(default_factory=dict, description="证据地址索引")


def _fmt(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return ", ".join(str(item) for item in value) or "（无）"
    text = str(value)
    return text or "（无）"


def render_analysis_md(artifact: AnalysisArtifact) -> str:
    """渲染固定章节的 ``_analysis.md``。"""
    lines = [
        "# Analysis",
        "",
        "## Requirement",
        "",
        artifact.requirement or "（无）",
        "",
        "## Steps",
        "",
        "| step | target | action | existing | note |",
        "|---|---|---|---|---|",
    ]
    for plan in artifact.steps:
        lines.append(
            f"| {plan.step} | {plan.target} | {plan.action.value} "
            f"| {plan.existing or '-'} | {plan.note or '-'} |"
        )
    lines += ["", "## Reuse Plan", ""]
    lines += [f"- {key}: {_fmt(value)}" for key, value in artifact.reuse_plan.items()]
    if not artifact.reuse_plan:
        lines.append("（无）")
    lines += ["", "## Code Context", "", artifact.code_context or "（无）"]
    lines += ["", "## Risk Flags", ""]
    lines += [f"- {flag}" for flag in artifact.risk_flags] or ["（无）"]
    lines += ["", "## Approved Modifications", ""]
    lines += [f"- {target}" for target in artifact.approved_modifications] or ["（无）"]
    lines += ["", "## Rejected Modifications", ""]
    lines += [f"- {target}" for target in artifact.rejected_modifications] or ["（无）"]
    return "\n".join(lines) + "\n"


def render_verification_md(artifact: VerificationArtifact) -> str:
    """渲染固定章节的 ``_verification.md``。"""
    lines = [
        "# Verification",
        "",
        "## Verdict",
        "",
        artifact.verdict,
        "",
        "## Arch Review",
        "",
        "passed" if artifact.arch_review else "failed",
        "",
        "## Counts",
        "",
        f"- passed: {artifact.passed}",
        f"- failed: {artifact.failed}",
        f"- skipped: {artifact.skipped}",
        "",
        "## Failures",
        "",
    ]
    lines += [f"- {item}" for item in artifact.failures] or ["（无）"]
    lines += ["", "## Error Class", "", artifact.error_class or "（无）"]
    lines += ["", "## Evidence", ""]
    lines += [f"- {key}: {_fmt(value)}" for key, value in artifact.evidence.items()]
    if not artifact.evidence:
        lines.append("（无）")
    return "\n".join(lines) + "\n"


def validate_analysis(
    artifact: AnalysisArtifact,
    *,
    known_cases: Optional[Mapping[str, str]] = None,
    approved_modifications: Optional[Iterable[str]] = None,
) -> list[str]:
    """返回违规描述列表；空列表表示可以进入 AUTHOR。

    ``approved_modifications`` 必须来自流程外部（CLI/人工审批），不能信任
    ``AnalysisArtifact.approved_modifications`` 这个模型输出字段。``known_cases``
    是 ``{case_name: METHOD /path}`` 的项目快照，用来阻止 Analyzer 凭空引用
    不存在的现有用例。
    """
    violations: list[str] = []
    if not artifact.steps:
        violations.append("steps 为空：分析至少要给出一个步骤计划")
    approved = {
        str(target).strip()
        for target in (approved_modifications or ())
        if str(target).strip()
    }
    known = dict(known_cases or {})
    methods = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
    for plan in artifact.steps:
        target = plan.target.strip()
        if plan.action is not CaseAction.NEW:
            parts = target.split(maxsplit=1)
            if (
                len(parts) != 2
                or parts[0].upper() not in methods
                or not parts[1].startswith("/")
            ):
                violations.append(
                    f"step {plan.step} 的 target 无效：应为 METHOD /path，实际为 {plan.target!r}"
                )
        if plan.action in {CaseAction.REUSE, CaseAction.EXTEND, CaseAction.MODIFY}:
            if not plan.existing:
                violations.append(
                    f"step {plan.step} 的 {plan.action.value} 缺少 existing 用例引用"
                )
            elif known and plan.existing not in known:
                violations.append(
                    f"step {plan.step} 引用了不存在的现有用例 {plan.existing!r}"
                )
        if plan.action is CaseAction.MODIFY and plan.target not in approved:
            violations.append(
                f"step {plan.step} 对 {plan.target} 的 MODIFY 未获得外部授权"
                "（approved_modifications）"
            )
        if plan.action is CaseAction.MODIFY and plan.target in set(artifact.rejected_modifications):
            violations.append(
                f"step {plan.step} 对 {plan.target} 同时出现在 rejected_modifications"
            )
    return violations


__all__ = [
    "AnalysisArtifact",
    "CaseAction",
    "StepPlan",
    "VerificationArtifact",
    "render_analysis_md",
    "render_verification_md",
    "validate_analysis",
]
