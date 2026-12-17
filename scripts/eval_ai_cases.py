#!/usr/bin/env python
"""AI 生成接口用例的静态质量判定。

四类标签：
- ``valid``：YAML 能加载，且至少解析出一条用例映射；
- ``hallucinated``：method+path 不在规范里，或断言字段在响应 schema 里不存在；
  规范判不了（路径不在、状态码没声明、该状态码没有响应体 schema）时记 ``"unknown"``；
- ``weak_assertion``：断言只有 status_code（或 status），或断言为空；
- ``needs_edit``：能加载但缺必填字段（name / request.method / request.path / assert）。

只做静态判定：读 YAML、对照 OpenAPI 规范，不发任何请求、不联网。
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, Optional

import yaml

_HTTP_METHODS = {"get", "post", "put", "delete", "patch", "head", "options"}
_WEAK_KEYS = {"status_code", "status"}
_SCALAR_TYPES = {"string", "integer", "number", "boolean"}
_TOKEN = re.compile(r"([A-Za-z_][\w-]*)|\[(\d+)\]")


def load_spec(path: Path) -> dict[str, Any]:
    """加载 OpenAPI 规范（JSON 也能被 yaml.safe_load 解析）。"""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"spec 不是映射：{path}")
    return data


def spec_operations(spec: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """返回 ``(METHOD, path_template, operation)`` 列表。"""
    ops: list[tuple[str, str, dict[str, Any]]] = []
    for path, item in (spec.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, op in item.items():
            if str(method).lower() in _HTTP_METHODS and isinstance(op, dict):
                ops.append((str(method).upper(), str(path), op))
    return ops


def _template_regex(template: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[^}]+\})", template)
    pattern = "".join(r"[^/]+" if part.startswith("{") else re.escape(part) for part in parts)
    return re.compile(f"^{pattern}$")


def match_operation(
    ops: list[tuple[str, str, dict[str, Any]]], method: Any, path: Any
) -> Optional[dict[str, Any]]:
    """按 method + 路径模板匹配（``/pet/{petId}`` 匹配 ``/pet/10``）。"""
    wanted = str(method or "").upper()
    for op_method, template, op in ops:
        if op_method == wanted and _template_regex(template).match(str(path or "")):
            return op
    return None


def _resolve(spec: dict[str, Any], node: Any) -> dict[str, Any]:
    seen: set[int] = set()
    while isinstance(node, dict) and isinstance(node.get("$ref"), str):
        ref = node["$ref"]
        if not ref.startswith("#/"):
            return {}
        current: Any = spec
        for part in ref[2:].split("/"):
            if not isinstance(current, dict) or part not in current:
                return {}
            current = current[part]
        if id(current) in seen:
            return {}
        seen.add(id(current))
        node = current
    return node if isinstance(node, dict) else {}


def _is_leaf(node: dict[str, Any]) -> bool:
    return node.get("type") in _SCALAR_TYPES or "enum" in node


def field_exists(spec: dict[str, Any], schema: Any, segments: list[str]) -> Optional[bool]:
    """沿 jsonpath 段判定字段是否存在；``None`` 表示规范里判不了。"""
    node = _resolve(spec, schema)
    if not node:
        return None
    for idx, segment in enumerate(segments):
        node = _resolve(spec, node)
        if not node:
            return None
        if node.get("allOf"):
            merged: dict[str, Any] = {}
            for part in node["allOf"]:
                resolved = _resolve(spec, part)
                props = resolved.get("properties")
                if isinstance(props, dict):
                    merged.update(props)
            if merged:
                node = {**node, "properties": merged}
        if segment.startswith("["):
            items = node.get("items")
            if not isinstance(items, dict):
                return None
            node = items
            continue
        props = node.get("properties")
        if not isinstance(props, dict) or not props:
            if _is_leaf(node):
                return idx == len(segments) - 1
            return None
        if segment not in props:
            return False
        node = props[segment]
    return True


def response_schema(op: dict[str, Any], status_code: Any) -> Optional[dict[str, Any]]:
    """取断言状态码对应的响应 schema。

    该状态码没声明、或声明了但没有 JSON/XML 体时返回 ``None``（判不了），不回退到 2xx：
    拿 200 的 schema 去判 404 的断言字段会把"规范没定义错误体"误判成幻觉。
    """
    responses = op.get("responses")
    if not isinstance(responses, dict) or status_code is None:
        return None
    response = responses.get(str(status_code))
    if not isinstance(response, dict):
        return None
    content = response.get("content")
    if not isinstance(content, dict):
        return None
    for media in ("application/json", "application/xml", "*/*"):
        entry = content.get(media)
        if isinstance(entry, dict) and isinstance(entry.get("schema"), dict):
            return entry["schema"]
    return None


def jsonpath_segments(expr: Any) -> Optional[list[str]]:
    """把 ``$.tags[0].name`` 拆成 ``["tags", "[0]", "name"]``；解析不了返回 None。"""
    if not isinstance(expr, str) or not expr.startswith("$"):
        return None
    segments: list[str] = []
    pos = 1
    while pos < len(expr):
        if expr[pos] == ".":
            pos += 1
            continue
        token = _TOKEN.match(expr, pos)
        if token is None:
            return None
        segments.append(token.group(1) if token.group(1) else f"[{token.group(2)}]")
        pos = token.end()
    return segments


def extract_cases(doc: Any) -> list[dict[str, Any]]:
    """从文档里取出用例映射列表（cases / scenario / 列表 / 单条）。"""
    if isinstance(doc, dict):
        for key in ("cases", "scenario"):
            value = doc.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        return [doc]
    if isinstance(doc, list):
        return [item for item in doc if isinstance(item, dict)]
    return []


def judge_case(
    spec: dict[str, Any],
    ops: list[tuple[str, str, dict[str, Any]]],
    case: dict[str, Any],
) -> dict[str, Any]:
    """对单条用例输出四类标签与判定明细。"""
    name = case.get("name")
    request = case.get("request")
    request = request if isinstance(request, dict) else {}
    assertion = case.get("assert")
    if not isinstance(assertion, dict) and isinstance(case.get("assert_"), dict):
        assertion = case["assert_"]

    method = request.get("method")
    path = request.get("path")
    needs_edit = (
        not isinstance(name, str)
        or not name
        or not isinstance(method, str)
        or not method
        or not isinstance(path, str)
        or not path
        or assertion is None
    )

    if assertion is None:
        weak_assertion = True
    else:
        keys = {str(key) for key in assertion}
        weak_assertion = not keys or keys <= _WEAK_KEYS

    path_check = "unknown"
    field_checks: list[dict[str, str]] = []
    if isinstance(method, str) and method and isinstance(path, str) and path:
        op = match_operation(ops, method, path)
        if op is None:
            path_check = "hallucinated"
        else:
            path_check = "ok"
            jsonpath = (assertion or {}).get("jsonpath")
            expressions = list(jsonpath) if isinstance(jsonpath, dict) else []
            if expressions:
                schema = response_schema(op, (assertion or {}).get("status_code"))
                for expr in expressions:
                    segments = jsonpath_segments(expr)
                    if schema is None or segments is None:
                        field_checks.append({"jsonpath": str(expr), "result": "unknown"})
                        continue
                    exists = field_exists(spec, schema, segments)
                    result = "ok" if exists else ("hallucinated" if exists is False else "unknown")
                    field_checks.append({"jsonpath": str(expr), "result": result})

    results = [item["result"] for item in field_checks]
    if path_check == "hallucinated" or "hallucinated" in results:
        hallucinated: Any = True
    elif path_check == "unknown" or "unknown" in results:
        hallucinated = "unknown"
    else:
        hallucinated = False

    return {
        "name": name if isinstance(name, str) else "",
        "valid": True,
        "hallucinated": hallucinated,
        "weak_assertion": weak_assertion,
        "needs_edit": needs_edit,
        "path_check": path_check,
        "assertion_fields": field_checks,
    }


def judge_file(
    spec: dict[str, Any],
    ops: list[tuple[str, str, dict[str, Any]]],
    path: Path,
) -> list[dict[str, Any]]:
    """判定一个候选文件；YAML 加载不了或取不到用例时返回一条 ``valid=False`` 记录。"""
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return [_invalid(path, f"{type(exc).__name__}: {exc}")]
    cases = extract_cases(doc)
    if not cases:
        return [_invalid(path, "no case mapping found")]
    results = []
    for index, case in enumerate(cases):
        record = judge_case(spec, ops, case)
        record["file"] = str(path)
        record["index"] = index
        results.append(record)
    return results


def _invalid(path: Path, error: str) -> dict[str, Any]:
    return {
        "file": str(path),
        "index": 0,
        "name": "",
        "valid": False,
        "error": error,
        "hallucinated": None,
        "weak_assertion": None,
        "needs_edit": None,
        "path_check": "unknown",
        "assertion_fields": [],
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总总数、各标签数与百分比。"""
    total = len(results)

    def ratio(count: int) -> dict[str, Any]:
        pct = round(count / total * 100, 1) if total else 0.0
        return {"count": count, "pct": pct}

    return {
        "total": total,
        "valid": ratio(sum(1 for item in results if item["valid"])),
        "hallucinated": ratio(sum(1 for item in results if item["hallucinated"] is True)),
        "hallucinated_unknown": ratio(
            sum(1 for item in results if item["hallucinated"] == "unknown")
        ),
        "weak_assertion": ratio(sum(1 for item in results if item["weak_assertion"] is True)),
        "needs_edit": ratio(sum(1 for item in results if item["needs_edit"] is True)),
        "not_judged": ratio(sum(1 for item in results if item["hallucinated"] is None)),
    }


def render_markdown(payload: dict[str, Any]) -> str:
    """输出汇总表 + 逐条明细表。"""
    summary = payload["summary"]
    lines = [
        "# AI 用例质量判定结果",
        "",
        f"- 规范：`{payload['spec']}`（{payload['operations']} 个操作）",
        f"- 候选文件：{', '.join(f'`{item}`' for item in payload['files'])}",
        f"- 总条数：{summary['total']}",
        "",
        "## 汇总",
        "",
        "| 标签 | 条数 | 占比 |",
        "|---|---|---|",
    ]
    labels = {
        "valid": "valid（YAML 可加载）",
        "hallucinated": "hallucinated（路径/字段不在规范）",
        "hallucinated_unknown": "hallucinated = unknown（判不了）",
        "weak_assertion": "weak_assertion（只有状态码或空断言）",
        "needs_edit": "needs_edit（缺必填字段）",
        "not_judged": "not_judged（文件加载失败，未判定）",
    }
    for key, label in labels.items():
        entry = summary[key]
        lines.append(f"| {label} | {entry['count']} | {entry['pct']}% |")
    lines += [
        "",
        "## 逐条明细",
        "",
        "| 文件 | # | 用例名 | valid | hallucinated | weak | needs_edit | 路径 | 断言字段 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for item in payload["cases"]:
        fields = "; ".join(f"{f['jsonpath']}={f['result']}" for f in item["assertion_fields"])
        lines.append(
            f"| {item['file']} | {item['index']} | {item['name'] or '-'} | {item['valid']} "
            f"| {item['hallucinated']} | {item['weak_assertion']} | {item['needs_edit']} "
            f"| {item['path_check']} | {fields or '-'} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="AI 生成接口用例的静态质量判定（不联网）")
    parser.add_argument("--spec", required=True, help="OpenAPI 规范文件路径")
    parser.add_argument("--cases", nargs="+", required=True, help="候选用例 YAML 文件")
    parser.add_argument("--json-out", default="docs/evals/ai-case-quality.json")
    parser.add_argument("--md-out", default="docs/evals/ai-case-quality.md")
    args = parser.parse_args(argv)

    spec = load_spec(Path(args.spec))
    ops = spec_operations(spec)
    results: list[dict[str, Any]] = []
    for case_file in args.cases:
        results.extend(judge_file(spec, ops, Path(case_file)))

    payload = {
        "spec": args.spec,
        "files": list(args.cases),
        "operations": len(ops),
        "summary": summarize(results),
        "cases": results,
    }
    Path(args.json_out).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    Path(args.md_out).write_text(render_markdown(payload), encoding="utf-8")

    summary = payload["summary"]
    print(
        f"[eval] total={summary['total']} valid={summary['valid']['count']} "
        f"hallucinated={summary['hallucinated']['count']} "
        f"unknown={summary['hallucinated_unknown']['count']} "
        f"weak={summary['weak_assertion']['count']} "
        f"needs_edit={summary['needs_edit']['count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
