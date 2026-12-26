"""``ah agent`` CLI 子命令：通过 OpenAI Agents SDK AgentLoop 执行 RCA / 自愈 / 协调任务。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ah.evolution import load_project_cases, resolve_project_dir
from ah.harness.tools import HarnessToolContext

from .loop import AgentLoopRunner
from .promotion import PromotionError, promote_candidate, revoke_promotion
from .regression import RegressionError, run_promoted_regression


def _build_context(project: str, *, snapshot_id: str = "") -> HarnessToolContext:
    proj_dir = resolve_project_dir(project)
    data_dir = proj_dir / "data"
    cases_list = load_project_cases(data_dir) if data_dir.exists() else []
    cases_map = {c.name: c for c in cases_list}
    snap = snapshot_id or f"cli-{proj_dir.name}"
    return HarnessToolContext(
        snapshot_id=snap,
        project_dir=proj_dir,
        cases=cases_map,
        drafts_dir=proj_dir / "drafts",
        report_dir=proj_dir / "report",
    )


def _emit(result: Any, *, as_json: bool) -> int:
    data = result.model_dump() if hasattr(result, "model_dump") else dict(result)
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(
            f"[ah agent] status={data['status']} mode={data['mode']} "
            f"agent={data['agent_name']} turns={data['turns']} "
            f"tools={len(data.get('tool_trace') or [])}"
        )
        if data.get("degraded_reason"):
            print(f"reason: {data['degraded_reason']}")
        if data.get("output") is not None:
            print(json.dumps(data["output"], ensure_ascii=False, indent=2))
    return 3 if data.get("status") == "blocked" else 0


def _cmd_rca(args: argparse.Namespace) -> int:
    ctx = _build_context(args.project, snapshot_id=args.snapshot or "")
    runner = AgentLoopRunner(default_max_turns=args.max_turns)
    res = runner.run_rca(
        ctx,
        prompt=args.prompt or "请基于当前快照查证失败根因并输出 RCAReport。",
        mode=args.mode,
        max_turns=args.max_turns,
    )
    return _emit(res, as_json=args.json)


def _cmd_heal(args: argparse.Namespace) -> int:
    ctx = _build_context(args.project, snapshot_id=args.snapshot or "")
    runner = AgentLoopRunner(default_max_turns=args.max_turns)
    res = runner.run_heal(
        ctx,
        case_name=args.case,
        mode=args.mode,
        max_turns=args.max_turns,
    )
    return _emit(res, as_json=args.json)


def _cmd_run(args: argparse.Namespace) -> int:
    ctx = _build_context(args.project, snapshot_id=args.snapshot or "")
    runner = AgentLoopRunner(default_max_turns=args.max_turns)
    res = runner.run_coordinator(
        ctx,
        prompt=args.prompt,
        mode=args.mode,
        max_turns=args.max_turns,
    )
    return _emit(res, as_json=args.json)


def _emit_promotion(result: Any, *, as_json: bool) -> int:
    data = result.to_dict()
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(
            f"[ah agent] promotion={data['status']} id={data['promotion_id']} "
            f"case={data['case_name']}"
        )
        if data.get("output_path"):
            print(f"path: {data['output_path']}")
        if data.get("reason"):
            print(f"reason: {data['reason']}")
    return 0


def _cmd_promote(args: argparse.Namespace) -> int:
    try:
        result = promote_candidate(
            args.project,
            args.candidate,
            approve=args.approve,
            reviewer=args.reviewer,
        )
    except (FileNotFoundError, PromotionError) as exc:
        print(f"ah agent promote: {exc}", file=sys.stderr)
        return 2
    return _emit_promotion(result, as_json=args.json)


def _cmd_revoke(args: argparse.Namespace) -> int:
    try:
        result = revoke_promotion(
            args.project,
            args.promotion_id,
            approve=args.approve,
            reviewer=args.reviewer,
        )
    except (FileNotFoundError, PromotionError) as exc:
        print(f"ah agent revoke: {exc}", file=sys.stderr)
        return 2
    return _emit_promotion(result, as_json=args.json)


def _emit_regression(result: Any, *, as_json: bool) -> int:
    data = result.to_dict()
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        counts = data["counts"]
        print(
            f"[ah agent regression] status={data['status']} "
            f"verification={data['verification_status']} "
            f"case={data['case_name']} "
            f"tests={counts['tests']} passed={counts['passed']} "
            f"failed={counts['failed']} skipped={counts['skipped']}"
        )
        if data.get("reason"):
            print(f"reason: {data['reason']}")
        if data.get("report_path"):
            print(f"report: {data['report_path']}")
    return 0 if data["status"] == "PASSED" else 3


def _cmd_regression(args: argparse.Namespace) -> int:
    try:
        result = run_promoted_regression(
            args.project,
            args.promotion_id,
            target=args.target,
            live=args.live,
            selector=args.selector,
            timeout=args.timeout,
        )
    except (FileNotFoundError, RegressionError) as exc:
        print(f"ah agent regression: {exc}", file=sys.stderr)
        return 2
    return _emit_regression(result, as_json=args.json)


def _add_common_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("--snapshot", default="", help="锁定快照 ID（缺省按项目生成）。")
    p.add_argument(
        "--mode",
        choices=["react", "pipeline"],
        default="react",
        help="执行模式：react（多轮工具循环）或 pipeline（零工具单次推理）。",
    )
    p.add_argument("--max-turns", type=int, default=6, help="最大 AgentLoop 轮数预算。")
    p.add_argument("--json", action="store_true", help="以 JSON 格式输出 AgentLoopResult。")


def register(subparsers: Any) -> None:
    """将 ``ah agent`` 子命令树挂载到统一 CLI。"""
    agent_p = subparsers.add_parser(
        "agent",
        help="OpenAI Agents SDK AgentLoop 入口（rca / heal / run）。",
    )
    sub = agent_p.add_subparsers(dest="agent_action", metavar="<action>")

    p_rca = sub.add_parser("rca", help="对项目快照运行证据索引式根因分析。")
    p_rca.add_argument("project", help="项目名或路径（如 demo）。")
    p_rca.add_argument("--prompt", default="", help="可选自定义分析指令。")
    _add_common_flags(p_rca)
    p_rca.set_defaults(func=_cmd_rca)

    p_heal = sub.add_parser("heal", help="针对指定用例运行带禁删断言护栏的自愈提案。")
    p_heal.add_argument("project", help="项目名或路径（如 demo）。")
    p_heal.add_argument("case", help="目标用例名。")
    _add_common_flags(p_heal)
    p_heal.set_defaults(func=_cmd_heal)

    p_run = sub.add_parser("run", help="由 CoordinatorAgent 通过 Handoffs 自主分派任务。")
    p_run.add_argument("project", help="项目名或路径（如 demo）。")
    p_run.add_argument("prompt", help="自然语言测试指令。")
    _add_common_flags(p_run)
    p_run.set_defaults(func=_cmd_run)

    p_promote = sub.add_parser(
        "promote", help="人工批准一个已 live 验证的 AgentFlow 候选并原子写入正式用例目录。"
    )
    p_promote.add_argument("project", help="项目名或路径。")
    p_promote.add_argument("--candidate", required=True, help="候选 case.yaml 路径。")
    p_promote.add_argument("--approve", action="store_true", help="明确确认本次人工晋级。")
    p_promote.add_argument("--reviewer", default="", help="审核人标识（缺省使用当前账户）。")
    p_promote.add_argument("--json", action="store_true", help="以 JSON 输出晋级回执。")
    p_promote.set_defaults(func=_cmd_promote)

    p_revoke = sub.add_parser(
        "revoke", help="人工批准安全撤销一个 AgentFlow 晋级记录（移动，不直接删除）。"
    )
    p_revoke.add_argument("project", help="项目名或路径。")
    p_revoke.add_argument("--promotion-id", required=True, help="晋级回执中的 promotion_id。")
    p_revoke.add_argument("--approve", action="store_true", help="明确确认本次撤销。")
    p_revoke.add_argument("--reviewer", default="", help="审核人标识（缺省使用当前账户）。")
    p_revoke.add_argument("--json", action="store_true", help="以 JSON 输出撤销回执。")
    p_revoke.set_defaults(func=_cmd_revoke)

    p_regression = sub.add_parser(
        "regression",
        aliases=["regress"],
        help="复用项目现有 pytest 入口，对一个已晋级用例做显式定向回归。",
    )
    p_regression.add_argument("project", help="项目名或路径。")
    p_regression.add_argument("--promotion-id", required=True, help="晋级回执中的 promotion_id。")
    p_regression.add_argument(
        "--target",
        required=True,
        help="项目内已有的 pytest 文件或目录；必须显式指定，不自动扩大范围。",
    )
    p_regression.add_argument(
        "--selector",
        default="",
        help="pytest -k 选择器；缺省使用晋级用例名。",
    )
    p_regression.add_argument(
        "--live",
        action="store_true",
        help="显式启用项目 pytest 入口的真实巡检开关（默认 hermetic）。",
    )
    p_regression.add_argument("--timeout", type=int, default=600, help="pytest 超时秒数。")
    p_regression.add_argument("--json", action="store_true", help="以 JSON 输出回归回执。")
    p_regression.set_defaults(func=_cmd_regression)

    from .flow import register_flow
    register_flow(sub)
    agent_p.set_defaults(func=lambda _a: (agent_p.print_help(), 2)[1])


__all__ = ["Path", "register"]
