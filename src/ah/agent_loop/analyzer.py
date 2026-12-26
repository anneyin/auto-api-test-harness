"""AnalyzerAgent：ANALYZE 阶段的交接产物生成器。

输入是「项目现有用例清单（方法 + 路径 + 名字）+ 需求文本」，输出是
:class:`~ah.agent_loop.artifacts.AnalysisArtifact`；只挂 L0 只读工具，不写任何文件、
不改用例库。产物仍由 ``validate_analysis`` 把关，未授权 MODIFY 不会进入 AUTHOR。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Optional

from agents import Agent, AgentOutputSchema, Model

from ah.harness.tools import READ_ONLY_TOOLS, HarnessToolContext, narrow_tools

from .artifacts import AnalysisArtifact
from .guardrails import secret_input_guardrail

_ANALYZER_INSTRUCTIONS = (
    "You are an API Test Analysis Agent. "
    "Given the existing testcase inventory and a testing requirement, output an AnalysisArtifact. "
    "Emit one StepPlan per target with action REUSE / EXTEND / NEW / MODIFY, group the targets in "
    "reuse_plan by action, summarise the inventory in code_context and list open questions in "
    "risk_flags. Mark a target MODIFY only when it appears in approved_modifications; "
    "never invent paths outside the inventory or the requirement."
)


def build_analyzer_agent(
    model: Model,
    *,
    mode: str = "react",
    allowed_tools: Optional[Iterable[str]] = None,
) -> Agent[HarnessToolContext]:
    """构造 ANALYZE 阶段 Agent（只挂 L0 只读工具，输出 AnalysisArtifact）。"""
    tools = [] if mode == "pipeline" else narrow_tools(READ_ONLY_TOOLS, allowed_tools)
    return Agent[HarnessToolContext](
        name="AnalyzerAgent",
        handoff_description="负责把测试需求拆成步骤计划，并标注 REUSE / EXTEND / NEW / MODIFY。",
        instructions=_ANALYZER_INSTRUCTIONS,
        model=model,
        tools=tools,
        output_type=AgentOutputSchema(AnalysisArtifact, strict_json_schema=False),
        input_guardrails=[secret_input_guardrail],
    )


def build_analysis_prompt(
    case_inventory: str,
    requirement: str,
    *,
    approved_modifications: Iterable[str] = (),
) -> str:
    """AnalyzerAgent 的输入：现有用例清单（方法 + 路径 + 名字）+ 需求文本。"""
    approved = [str(target).strip() for target in approved_modifications if str(target).strip()]
    return (
        f"测试需求：{requirement}\n"
        f"项目现有用例（方法 + 路径 + 名字）：\n{case_inventory or '（无）'}\n"
        f"外部已批准的 MODIFY target：{', '.join(approved) or '（无）'}\n"
        "请输出 AnalysisArtifact：每个目标一条 StepPlan"
        "（action 取 REUSE / EXTEND / NEW / MODIFY），"
        "reuse_plan 按动作分组，code_context 写现有用例摘要，risk_flags 列出存疑前提；"
        "只有出现在外部已批准清单里的 target 才允许标 MODIFY；"
        "不要自行扩大授权清单，也不要把模型自己填写的 approved_modifications 当成授权。"
    )


__all__ = ["build_analysis_prompt", "build_analyzer_agent"]
