"""Targeted pytest regression for a reviewed AgentFlow promotion.

This stage deliberately reuses a project's existing pytest entry point.  It does
not discover or append extra targets: callers must provide the entry explicitly,
and the default ``-k`` selector is the promoted case name.  Candidate verification
and formal regression are recorded as separate evidence sections.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ah.evolution import resolve_project_dir

_PROMOTION_DIR = "promotions"
_MANAGED_DIR = "agent_promoted"
_CANDIDATE_DIR = "candidates"
_SECRET_PATTERNS = (
    re.compile(r"(?i)authorization\s*[:=]\s*bearer\s+[^\s,}]+"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]\s*[^\s,}]+"),
)


class RegressionError(ValueError):
    """A promoted-case regression could not be started safely."""


@dataclass(frozen=True)
class RegressionResult:
    status: str
    regression_id: str
    promotion_id: str
    case_name: str
    execution_mode: str
    verification_status: str
    pytest_exit_code: int
    tests: int
    passed: int
    failed: int
    errors: int
    skipped: int
    report_path: str
    junit_path: str
    stdout_path: str
    stderr_path: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "regression_id": self.regression_id,
            "promotion_id": self.promotion_id,
            "case_name": self.case_name,
            "execution_mode": self.execution_mode,
            "verification_status": self.verification_status,
            "pytest_exit_code": self.pytest_exit_code,
            "counts": {
                "tests": self.tests,
                "passed": self.passed,
                "failed": self.failed,
                "errors": self.errors,
                "skipped": self.skipped,
            },
            "report_path": self.report_path,
            "junit_path": self.junit_path,
            "stdout_path": self.stdout_path,
            "stderr_path": self.stderr_path,
            "reason": self.reason,
        }


def run_promoted_regression(
    project: str,
    promotion_id: str,
    *,
    target: str | Path,
    live: bool = False,
    selector: str = "",
    timeout: int = 600,
) -> RegressionResult:
    """Run only the explicitly selected project's pytest entry for one promotion."""
    project_dir = resolve_project_dir(project).resolve()
    receipt_path = _receipt_path(project_dir, promotion_id)
    receipt = _read_json(receipt_path)
    if receipt.get("status") != "PROMOTED":
        raise RegressionError(f"promotion is not active: {promotion_id}")

    managed_output = _resolve_managed_path(project_dir, str(receipt.get("output_path", "")))
    if not managed_output.is_file():
        raise RegressionError(f"active promoted file is missing: {managed_output}")
    case_name = str(receipt.get("case_name", "")).strip()
    if not case_name:
        raise RegressionError("promotion receipt is missing case_name")

    candidate_path = _resolve_candidate_path(project_dir, str(receipt.get("candidate_path", "")))
    candidate_evidence = _candidate_evidence(project_dir, candidate_path)
    if candidate_evidence is None:
        raise RegressionError(
            "candidate verification evidence is missing; refusing to report formal regression"
        )
    target_path = _resolve_target(project_dir, target)
    selected = selector.strip() or case_name
    if not selected:
        raise RegressionError("pytest selector cannot be empty")
    if timeout <= 0:
        raise RegressionError("timeout must be greater than zero")

    regression_id = _regression_id(promotion_id, target_path, selected, live)
    report_dir = project_dir / "report" / "agent_flow" / _PROMOTION_DIR / "regression"
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"{regression_id}.json"
    markdown_path = report_dir / f"{regression_id}.md"
    junit_path = report_dir / f"{regression_id}.junit.xml"
    stdout_path = report_dir / f"{regression_id}.stdout.txt"
    stderr_path = report_dir / f"{regression_id}.stderr.txt"

    relative_target = _display_relative(target_path, project_dir)
    command = [
        sys.executable,
        "-m",
        "pytest",
        relative_target,
        "-q",
        "--disable-warnings",
        "--maxfail=1",
        f"--junitxml={junit_path}",
        "-k",
        selected,
    ]
    if live:
        command.append("--run-live")

    env = os.environ.copy()
    # A hermetic regression must not inherit an ambient live switch.
    if live:
        env["AH_RUN_LIVE"] = "1"
    else:
        env.pop("AH_RUN_LIVE", None)

    started_at = _now()
    timed_out = False
    try:
        completed = subprocess.run(
            command,
            cwd=project_dir,
            env=env,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        exit_code = int(completed.returncode)
        stdout = _decode(completed.stdout)
        stderr = _decode(completed.stderr)
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = 124
        stdout = _decode(exc.stdout)
        stderr = _decode(exc.stderr) + f"\npytest timed out after {timeout}s"

    _write_text(stdout_path, _redact(stdout))
    _write_text(stderr_path, _redact(stderr))
    counts = _read_junit_counts(junit_path)
    if junit_path.is_file():
        _write_text(junit_path, _redact(junit_path.read_text(encoding="utf-8", errors="replace")))

    status, verification_status, reason = _classify_result(
        exit_code=exit_code,
        counts=counts,
        timed_out=timed_out,
        live=live,
    )
    finished_at = _now()
    report = {
        "version": 1,
        "status": status,
        "regression_id": regression_id,
        "promotion_id": promotion_id,
        "case_name": case_name,
        "started_at": started_at,
        "finished_at": finished_at,
        "candidate_verification": {
            "flow_path": str(project_dir / "report" / "agent_flow" / "flow.json"),
            "candidate_path": str(candidate_path),
            "candidate_hash": str(receipt.get("candidate_hash", "")),
            "evidence": candidate_evidence,
        },
        "formal_regression": {
            "execution_mode": "live" if live else "hermetic",
            "verification_status": verification_status,
            "target": str(target_path),
            "selector": selected,
            "command": command,
            "command_display": shlex.join(command),
            "timeout_seconds": timeout,
            "pytest_exit_code": exit_code,
            "counts": counts,
            "junit_path": str(junit_path),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
        },
        "reason": reason,
    }
    _atomic_write_json(report_path, report)
    _atomic_write_text(markdown_path, _render_markdown(report))
    _append_regression_event(
        project_dir,
        promotion_id,
        {
            "action": "regression",
            "regression_id": regression_id,
            "status": status,
            "verification_status": verification_status,
            "execution_mode": "live" if live else "hermetic",
            "report_path": str(report_path),
            "at": finished_at,
        },
    )

    return RegressionResult(
        status=status,
        regression_id=regression_id,
        promotion_id=promotion_id,
        case_name=case_name,
        execution_mode="live" if live else "hermetic",
        verification_status=verification_status,
        pytest_exit_code=exit_code,
        tests=counts["tests"],
        passed=counts["passed"],
        failed=counts["failed"],
        errors=counts["errors"],
        skipped=counts["skipped"],
        report_path=str(report_path),
        junit_path=str(junit_path),
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
        reason=reason,
    )


def _classify_result(
    *, exit_code: int, counts: dict[str, int], timed_out: bool, live: bool
) -> tuple[str, str, str]:
    if timed_out:
        return "FAILED", "FAILED", "pytest timed out before formal regression completed"
    if counts["tests"] == 0:
        return "NO_TESTS", "EVIDENCE_MISSING", "pytest collected no tests for the explicit selector"
    if counts["passed"] == 0 and counts["skipped"] > 0 and counts["failed"] == 0:
        return (
            "SKIPPED",
            "EVIDENCE_MISSING",
            "selected regression was skipped; no formal execution evidence",
        )
    if exit_code == 0 and counts["failed"] == 0 and counts["errors"] == 0:
        return "PASSED", "VERIFIED" if live else "TEST_ONLY", ""
    return (
        "FAILED",
        "FAILED",
        f"pytest failed: {counts['failed']} failed, {counts['errors']} errors",
    )


def _candidate_evidence(project_dir: Path, candidate_path: Path) -> dict[str, Any] | None:
    flow_path = project_dir / "report" / "agent_flow" / "flow.json"
    data = _read_json(flow_path, required=False)
    if not data:
        return None
    wanted = candidate_path.resolve()
    for execution in data.get("executions", []) or []:
        if not isinstance(execution, dict):
            continue
        try:
            observed = Path(str(execution.get("candidate_path", ""))).resolve()
        except (OSError, RuntimeError):
            continue
        if observed != wanted:
            continue
        safe_keys = (
            "candidate_path",
            "execution_mode",
            "verification_status",
            "candidate_execution_verified",
            "passed",
            "failed",
            "skipped",
            "target",
            "contract_path",
            "contract_hash",
        )
        evidence = {key: execution[key] for key in safe_keys if key in execution}
        if (
            evidence.get("verification_status") == "VERIFIED"
            and evidence.get("candidate_execution_verified") is True
        ):
            return evidence
    return None


def _resolve_target(project_dir: Path, target: str | Path) -> Path:
    raw = Path(target)
    candidates = [raw] if raw.is_absolute() else [project_dir / raw, Path.cwd() / raw]
    for candidate in candidates:
        path = candidate.resolve()
        if path.exists():
            _require_within(path, project_dir, "pytest target")
            if not path.is_file() and not path.is_dir():
                raise RegressionError("pytest target must be a file or directory")
            if path == project_dir:
                raise RegressionError("pytest target must be explicit; project root is not allowed")
            return path
    raise RegressionError(f"pytest target does not exist: {target}")


def _resolve_candidate_path(project_dir: Path, value: str) -> Path:
    if not value:
        raise RegressionError("promotion receipt is missing candidate_path")
    path = Path(value).resolve()
    root = (project_dir / "report" / "agent_flow" / _CANDIDATE_DIR).resolve()
    _require_within(path, root, "candidate")
    if not path.is_file():
        raise RegressionError(f"candidate evidence file is missing: {path}")
    return path


def _resolve_managed_path(project_dir: Path, value: str) -> Path:
    if not value:
        raise RegressionError("promotion receipt is missing output_path")
    path = Path(value).resolve()
    root = (project_dir / "data" / _MANAGED_DIR).resolve()
    _require_within(path, root, "managed output")
    return path


def _receipt_path(project_dir: Path, promotion_id: str) -> Path:
    if not re.fullmatch(r"prom-[0-9a-f]{16}", promotion_id):
        raise RegressionError("promotion id must have the form prom-<16 hex digits>")
    return project_dir / "report" / "agent_flow" / _PROMOTION_DIR / f"{promotion_id}.json"


def _read_json(path: Path, *, required: bool = True) -> dict[str, Any]:
    if not path.is_file():
        if required:
            raise RegressionError(f"JSON artifact not found: {path}")
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegressionError(f"invalid JSON artifact: {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise RegressionError(f"JSON artifact must be an object: {path}")
    return value


def _read_junit_counts(path: Path) -> dict[str, int]:
    if not path.is_file():
        return {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return {"tests": 0, "passed": 0, "failed": 1, "errors": 1, "skipped": 0}

    suites = list(root.iter("testsuite")) if root.tag == "testsuites" else [root]
    totals = {key: 0 for key in ("tests", "failures", "errors", "skipped")}
    for suite in suites:
        for key in totals:
            try:
                totals[key] += int(suite.attrib.get(key, "0"))
            except ValueError:
                pass
    failed = totals["failures"]
    errors = totals["errors"]
    skipped = totals["skipped"]
    passed = max(totals["tests"] - failed - errors - skipped, 0)
    return {
        "tests": totals["tests"],
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
    }


def _append_regression_event(project_dir: Path, promotion_id: str, event: dict[str, Any]) -> None:
    path = _receipt_path(project_dir, promotion_id)
    receipt = _read_json(path)
    receipt.setdefault("events", []).append(event)
    receipt["last_regression_id"] = event["regression_id"]
    _atomic_write_json(path, receipt)
    audit_path = project_dir / "report" / "agent_flow" / _PROMOTION_DIR / "audit.jsonl"
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({**receipt, **event}, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _regression_id(promotion_id: str, target: Path, selector: str, live: bool) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    seed = f"{promotion_id}|{target}|{selector}|{live}|{uuid.uuid4().hex}"
    return f"reg-{stamp}-{hashlib.sha256(seed.encode()).hexdigest()[:10]}"


def _display_relative(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _redact(value: str) -> str:
    result = value
    for pattern in _SECRET_PATTERNS:
        result = pattern.sub("[REDACTED]", result)
    return result


def _decode(value: bytes | str | None) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else value.decode("utf-8", errors="replace")


def _write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(raw)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(value)
            if not value.endswith("\n"):
                handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def _atomic_write_text(path: Path, value: str) -> None:
    _write_text(path, value)


def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _render_markdown(report: dict[str, Any]) -> str:
    formal = report["formal_regression"]
    counts = formal["counts"]
    evidence_status = str(
        report["candidate_verification"]["evidence"].get("verification_status", "-")
    )
    return "\n".join(
        [
            f"# Promoted-case regression: {report['case_name']}",
            "",
            f"- Status: `{report['status']}`",
            f"- Promotion: `{report['promotion_id']}`",
            f"- Regression: `{report['regression_id']}`",
            "",
            "## Candidate verification evidence",
            "",
            f"- Flow: `{report['candidate_verification']['flow_path']}`",
            f"- Candidate: `{report['candidate_verification']['candidate_path']}`",
            f"- Candidate hash: `{report['candidate_verification']['candidate_hash']}`",
            f"- Evidence: `{evidence_status}`",
            "",
            "## Formal regression evidence",
            "",
            f"- Mode: `{formal['execution_mode']}`",
            f"- Verification status: `{formal['verification_status']}`",
            f"- Target: `{formal['target']}`",
            f"- Selector: `{formal['selector']}`",
            f"- Counts: {counts['passed']} passed, {counts['failed']} failed, "
            f"{counts['errors']} errors, {counts['skipped']} skipped",
            f"- JUnit: `{formal['junit_path']}`",
            f"- stdout: `{formal['stdout_path']}`",
            f"- stderr: `{formal['stderr_path']}`",
            "",
            f"Reason: {report.get('reason') or 'none'}",
            "",
        ]
    )


def _require_within(path: Path, root: Path, label: str) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise RegressionError(f"{label} path escapes the allowed directory") from exc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


__all__ = ["RegressionError", "RegressionResult", "run_promoted_regression"]

