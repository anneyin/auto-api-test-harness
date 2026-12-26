"""Human-approved promotion and safe revocation for AgentFlow candidates.

Promotion is deliberately separate from candidate generation/execution:
- only a validated, live-verified candidate can be promoted;
- ``--approve`` is an explicit human action;
- each promoted case is a new managed YAML file, never an overwrite;
- the source candidate is copied atomically and every action gets an audit receipt;
- revocation moves the managed file into the report evidence area instead of deleting it.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from ah.evolution import load_project_cases, resolve_project_dir
from ah.harness.loader import Case, load_cases
from ah.quality.health import check_case_mechanical_gate

_PROMOTION_DIR = "promotions"
_MANAGED_DIR = "agent_promoted"
_AUDIT_FILE = "audit.jsonl"
_SECRET_PATTERNS = (
    re.compile(r"(?i)authorization\\s*[:=]\\s*bearer\\s+[^\\s,}]+"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password)\\s*[:=]\\s*[^\\s,}]+"),
)


class PromotionError(ValueError):
    """Candidate promotion was refused without changing active formal cases."""


@dataclass(frozen=True)
class PromotionResult:
    status: str
    promotion_id: str
    case_name: str
    output_path: str = ""
    receipt_path: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, str]:
        return {
            "status": self.status,
            "promotion_id": self.promotion_id,
            "case_name": self.case_name,
            "output_path": self.output_path,
            "receipt_path": self.receipt_path,
            "reason": self.reason,
        }


def promote_candidate(
    project: str,
    candidate: str | Path,
    *,
    approve: bool = False,
    reviewer: str = "",
) -> PromotionResult:
    """Promote one live-verified candidate after an explicit human approval."""
    project_dir = resolve_project_dir(project).resolve()
    if not approve:
        raise PromotionError("promotion requires explicit --approve human confirmation")
    candidate_path = _resolve_candidate_path(project_dir, candidate)
    payload, case, source_hash = _load_candidate(candidate_path)
    promotion_id = _promotion_id(source_hash)
    receipt_path = _receipt_path(project_dir, promotion_id)
    existing_receipt = _read_json_if_present(receipt_path)
    if existing_receipt is not None:
        return _idempotent_result(project_dir, existing_receipt, source_hash)

    _require_live_verified_execution(project_dir, candidate_path)
    _reject_plaintext_secret(payload)
    _reject_formal_duplicate(project_dir / "data", case)

    managed_dir = project_dir / "data" / _MANAGED_DIR
    managed_dir.mkdir(parents=True, exist_ok=True)
    output_path = managed_dir / f"{promotion_id}_{_safe_name(case.name)}.yaml"
    if output_path.exists():
        raise PromotionError(
            f"managed output exists without a matching receipt; refusing overwrite: {output_path}"
        )
    _atomic_copy(candidate_path, output_path)

    now = _now()
    receipt = {
        "version": 1,
        "status": "PROMOTED",
        "promotion_id": promotion_id,
        "case_name": case.name,
        "method": str(case.request.get("method", "GET")).upper(),
        "path": str(case.request.get("path", "")),
        "candidate_path": str(candidate_path),
        "candidate_hash": source_hash,
        "output_path": str(output_path),
        "reviewer": reviewer.strip() or getpass.getuser(),
        "promoted_at": now,
        "events": [{"action": "promote", "at": now}],
    }
    _atomic_write_json(receipt_path, receipt)
    _append_audit(project_dir, {**receipt, "action": "promote"})
    return PromotionResult(
        status="PROMOTED",
        promotion_id=promotion_id,
        case_name=case.name,
        output_path=str(output_path),
        receipt_path=str(receipt_path),
    )


def revoke_promotion(
    project: str,
    promotion_id: str,
    *,
    approve: bool = False,
    reviewer: str = "",
) -> PromotionResult:
    """Safely revoke a promoted candidate by moving it out of active data."""
    project_dir = resolve_project_dir(project).resolve()
    if not approve:
        raise PromotionError("revocation requires explicit --approve human confirmation")
    if not re.fullmatch(r"prom-[0-9a-f]{16}", promotion_id):
        raise PromotionError("promotion id must have the form prom-<16 hex digits>")
    receipt_path = _receipt_path(project_dir, promotion_id)
    receipt = _read_json_if_present(receipt_path)
    if receipt is None:
        raise PromotionError(f"promotion receipt not found: {promotion_id}")
    case_name = str(receipt.get("case_name", ""))
    if receipt.get("status") == "REVOKED":
        return PromotionResult(
            status="IDEMPOTENT",
            promotion_id=promotion_id,
            case_name=case_name,
            output_path=str(receipt.get("revoked_path", "")),
            receipt_path=str(receipt_path),
            reason="promotion is already revoked",
        )
    if receipt.get("status") != "PROMOTED":
        raise PromotionError(f"promotion is not active: {promotion_id}")

    output_path = _resolve_managed_path(project_dir, str(receipt.get("output_path", "")))
    if not output_path.is_file():
        raise PromotionError(f"active promoted file is missing: {output_path}")
    revoked_dir = project_dir / "report" / "agent_flow" / _PROMOTION_DIR / "revoked"
    revoked_dir.mkdir(parents=True, exist_ok=True)
    revoked_path = revoked_dir / output_path.name
    if revoked_path.exists():
        raise PromotionError(
            "revocation target already exists; refusing overwrite: "
            f"{revoked_path}"
        )
    os.replace(output_path, revoked_path)

    now = _now()
    updated = dict(receipt)
    updated["status"] = "REVOKED"
    updated["revoked_at"] = now
    updated["revoked_path"] = str(revoked_path)
    events = list(updated.get("events") or [])
    events.append(
        {"action": "revoke", "at": now, "reviewer": reviewer.strip() or getpass.getuser()}
    )
    updated["events"] = events
    _atomic_write_json(receipt_path, updated)
    _append_audit(project_dir, {**updated, "action": "revoke"})
    return PromotionResult(
        status="REVOKED",
        promotion_id=promotion_id,
        case_name=case_name,
        output_path=str(revoked_path),
        receipt_path=str(receipt_path),
    )


def _resolve_candidate_path(project_dir: Path, candidate: str | Path) -> Path:
    raw = Path(candidate)
    path = (raw if raw.is_absolute() else project_dir / raw).resolve()
    root = (project_dir / "report" / "agent_flow" / "candidates").resolve()
    _require_within(path, root, "candidate")
    if path.name != "case.yaml" or not path.is_file():
        raise PromotionError(
            "candidate must be an existing report/agent_flow/candidates/**/case.yaml"
        )
    return path


def _resolve_managed_path(project_dir: Path, value: str) -> Path:
    path = Path(value).resolve()
    root = (project_dir / "data" / _MANAGED_DIR).resolve()
    _require_within(path, root, "managed output")
    return path


def _load_candidate(path: Path) -> tuple[str, Case, str]:
    manifest_path = path.parent / "manifest.json"
    manifest = _read_json_if_present(manifest_path)
    if (
        not manifest
        or manifest.get("validated") is not True
        or manifest.get("status") == "rejected"
    ):
        raise PromotionError(f"candidate manifest is not validated: {manifest_path}")
    try:
        cases = load_cases(path)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise PromotionError(f"candidate could not be loaded: {exc}") from exc
    if len(cases) != 1:
        raise PromotionError("promotion requires exactly one candidate case")
    case = cases[0]
    gate = check_case_mechanical_gate(case, required_tags=("assert-valid",))
    if not gate.passed:
        raise PromotionError("candidate mechanical gate failed: " + "; ".join(gate.reasons))
    raw = path.read_bytes()
    return raw.decode("utf-8"), case, hashlib.sha256(raw).hexdigest()


def _require_live_verified_execution(project_dir: Path, candidate_path: Path) -> None:
    flow_path = project_dir / "report" / "agent_flow" / "flow.json"
    data = _read_json_if_present(flow_path)
    if not data:
        raise PromotionError("flow.json is missing; promotion requires live verification evidence")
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
        if (
            execution.get("verification_status") == "VERIFIED"
            and int(execution.get("failed", 1)) == 0
            and int(execution.get("passed", 0)) > 0
            and execution.get("candidate_execution_verified") is True
        ):
            return
    raise PromotionError(
        "candidate has no matching VERIFIED live execution evidence; TEST_ONLY cannot be promoted"
    )


def _reject_formal_duplicate(data_dir: Path, candidate: Case) -> None:
    existing = load_project_cases(data_dir)
    method = str(candidate.request.get("method", "GET")).upper()
    path = str(candidate.request.get("path", ""))
    for case in existing:
        existing_method = str(case.request.get("method", "GET")).upper()
        existing_path = str(case.request.get("path", ""))
        if case.name == candidate.name:
            raise PromotionError(f"candidate case_name already exists: {candidate.name!r}")
        if existing_method == method and existing_path == path:
            raise PromotionError(f"candidate operation already exists: {method} {path}")


def _idempotent_result(
    project_dir: Path, receipt: dict[str, Any], source_hash: str
) -> PromotionResult:
    if receipt.get("candidate_hash") != source_hash:
        raise PromotionError("promotion receipt hash does not match candidate; refusing reuse")
    status = str(receipt.get("status", ""))
    output = str(receipt.get("revoked_path" if status == "REVOKED" else "output_path", ""))
    if status == "PROMOTED":
        path = _resolve_managed_path(project_dir, output)
        if not path.is_file():
            raise PromotionError("promotion receipt exists but active output is missing")
    return PromotionResult(
        status="IDEMPOTENT",
        promotion_id=str(receipt.get("promotion_id", "")),
        case_name=str(receipt.get("case_name", "")),
        output_path=output,
        receipt_path=str(_receipt_path(project_dir, str(receipt.get("promotion_id", "")))),
        reason=f"promotion is already {status.lower()}",
    )


def _promotion_id(source_hash: str) -> str:
    return "prom-" + source_hash[:16]


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    return (cleaned or "candidate")[:80]


def _promotion_root(project_dir: Path) -> Path:
    return project_dir / "report" / "agent_flow" / _PROMOTION_DIR


def _receipt_path(project_dir: Path, promotion_id: str) -> Path:
    return _promotion_root(project_dir) / f"{promotion_id}.json"


def _append_audit(project_dir: Path, record: dict[str, Any]) -> None:
    root = _promotion_root(project_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / _AUDIT_FILE
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _atomic_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temp = Path(raw_tmp)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(source.read_bytes())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()


def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(raw_tmp)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(value, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def _read_json_if_present(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PromotionError(f"invalid JSON artifact: {path}: {exc}") from exc
    return value if isinstance(value, dict) else None


def _reject_plaintext_secret(payload: str) -> None:
    if any(pattern.search(payload) for pattern in _SECRET_PATTERNS):
        raise PromotionError("candidate contains a plaintext credential")


def _require_within(path: Path, root: Path, label: str) -> None:
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PromotionError(f"{label} path escapes the allowed directory") from exc


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


__all__ = ["PromotionError", "PromotionResult", "promote_candidate", "revoke_promotion"]

