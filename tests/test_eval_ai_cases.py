"""``scripts/eval_ai_cases.py`` 静态判定单测（零网络）。

覆盖四类标签各一条，外加 YAML 加载失败的 ``valid=False``。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = _ROOT / "scripts" / "eval_ai_cases.py"
_MODULE_SPEC = importlib.util.spec_from_file_location("eval_ai_cases", _SCRIPT)
assert _MODULE_SPEC is not None and _MODULE_SPEC.loader is not None
eval_ai_cases = importlib.util.module_from_spec(_MODULE_SPEC)
_MODULE_SPEC.loader.exec_module(eval_ai_cases)

SPEC = eval_ai_cases.load_spec(_ROOT / "docs" / "evals" / "petstore-openapi.json")
OPS = eval_ai_cases.spec_operations(SPEC)


def test_clean_case_has_no_findings():
    result = eval_ai_cases.judge_case(
        SPEC,
        OPS,
        {
            "name": "get-pet-by-id",
            "request": {"method": "GET", "path": "/pet/10"},
            "assert": {"status_code": 200, "jsonpath": {"$.name": "doggie"}},
        },
    )

    assert result["valid"] is True
    assert result["hallucinated"] is False
    assert result["weak_assertion"] is False
    assert result["needs_edit"] is False
    assert result["path_check"] == "ok"
    assert result["assertion_fields"] == [{"jsonpath": "$.name", "result": "ok"}]


def test_hallucinated_path_is_flagged():
    result = eval_ai_cases.judge_case(
        SPEC,
        OPS,
        {
            "name": "invented-endpoint",
            "request": {"method": "GET", "path": "/pet/10/photo"},
            "assert": {"status_code": 200, "jsonpath": {"$.url": "x"}},
        },
    )

    assert result["hallucinated"] is True
    assert result["path_check"] == "hallucinated"


def test_hallucinated_field_and_unknown_are_distinguished():
    hallucinated = eval_ai_cases.judge_case(
        SPEC,
        OPS,
        {
            "name": "wrong-field",
            "request": {"method": "GET", "path": "/pet/10"},
            "assert": {"status_code": 200, "jsonpath": {"$.petId": 1}},
        },
    )
    assert hallucinated["hallucinated"] is True
    assert hallucinated["assertion_fields"] == [
        {"jsonpath": "$.petId", "result": "hallucinated"}
    ]

    unknown = eval_ai_cases.judge_case(
        SPEC,
        OPS,
        {
            "name": "error-body-not-in-spec",
            "request": {"method": "GET", "path": "/pet/999999"},
            "assert": {"status_code": 404, "jsonpath": {"$.type": "error"}},
        },
    )
    assert unknown["hallucinated"] == "unknown"
    assert unknown["assertion_fields"] == [{"jsonpath": "$.type", "result": "unknown"}]


def test_weak_assertion_and_needs_edit_are_flagged():
    weak = eval_ai_cases.judge_case(
        SPEC,
        OPS,
        {
            "name": "delete-pet",
            "request": {"method": "DELETE", "path": "/pet/10"},
            "assert": {"status_code": 200},
        },
    )
    assert weak["weak_assertion"] is True
    assert weak["hallucinated"] is False

    needs_edit = eval_ai_cases.judge_case(
        SPEC,
        OPS,
        {
            "name": "missing-path",
            "request": {"method": "GET"},
            "assert": {"status_code": 200, "jsonpath": {"$.name": "doggie"}},
        },
    )
    assert needs_edit["needs_edit"] is True
    assert needs_edit["hallucinated"] == "unknown"


def test_invalid_yaml_is_not_valid(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("cases:\n  - name: [unclosed\n", encoding="utf-8")

    results = eval_ai_cases.judge_file(SPEC, OPS, bad)

    assert len(results) == 1
    assert results[0]["valid"] is False
    assert results[0]["hallucinated"] is None
    assert results[0]["error"]
