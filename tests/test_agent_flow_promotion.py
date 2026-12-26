import json
from pathlib import Path

import pytest

from ah.agent_loop.promotion import PromotionError, promote_candidate, revoke_promotion
from ah.harness.loader import load_cases


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    data = project / "data"
    data.mkdir(parents=True)
    (data / "existing.yaml").write_text(
        "name: existing\n"
        "request: {method: GET, path: /existing}\n"
        "assert: {status_code: 200, jsonpath: {code: 0}}\n",
        encoding="utf-8",
    )
    return project


def _candidate(project: Path, *, name: str = "new-health") -> Path:
    directory = project / "report" / "agent_flow" / "candidates" / "attempt-1"
    directory.mkdir(parents=True)
    candidate = directory / "case.yaml"
    candidate.write_text(
        f"name: {name}\n"
        "request: {method: GET, path: /health}\n"
        "assert: {status_code: 200, jsonpath: {code: 0}}\n"
        "tags: []\n",
        encoding="utf-8",
    )
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "candidate_count": 1,
                "case_file": str(candidate),
                "case_names": [name],
                "source": "AuthorAgent",
                "validated": True,
            }
        ),
        encoding="utf-8",
    )
    (project / "report" / "agent_flow" / "flow.json").write_text(
        json.dumps(
            {
                "executions": [
                    {
                        "candidate_path": str(candidate),
                        "passed": 1,
                        "failed": 0,
                        "candidate_execution_verified": True,
                        "verification_status": "VERIFIED",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return candidate


def test_promotion_requires_explicit_approval_without_writing(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project)

    with pytest.raises(PromotionError, match="--approve"):
        promote_candidate(str(project), candidate)

    assert not (project / "data" / "agent_promoted").exists()


def test_promote_is_atomic_audited_and_idempotent(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project)

    first = promote_candidate(str(project), candidate, approve=True, reviewer="alice")
    assert first.status == "PROMOTED"
    output = Path(first.output_path)
    assert output.is_file()
    assert [case.name for case in load_cases(output)] == ["new-health"]

    receipt = json.loads(Path(first.receipt_path).read_text(encoding="utf-8"))
    assert receipt["status"] == "PROMOTED"
    assert receipt["reviewer"] == "alice"
    audit = (project / "report" / "agent_flow" / "promotions" / "audit.jsonl").read_text(
        encoding="utf-8"
    )
    assert '"action": "promote"' in audit

    second = promote_candidate(str(project), candidate, approve=True, reviewer="alice")
    assert second.status == "IDEMPOTENT"
    assert len(list((project / "data" / "agent_promoted").glob("*.yaml"))) == 1


def test_test_only_candidate_cannot_be_promoted(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project)
    flow = json.loads((project / "report" / "agent_flow" / "flow.json").read_text(encoding="utf-8"))
    flow["executions"][0]["verification_status"] = "TEST_ONLY"
    (project / "report" / "agent_flow" / "flow.json").write_text(
        json.dumps(flow), encoding="utf-8"
    )

    with pytest.raises(PromotionError, match="TEST_ONLY"):
        promote_candidate(str(project), candidate, approve=True)

    assert not (project / "data" / "agent_promoted").exists()


def test_duplicate_name_is_rejected_before_active_write(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project, name="existing")

    with pytest.raises(PromotionError, match="already exists"):
        promote_candidate(str(project), candidate, approve=True)

    assert not (project / "data" / "agent_promoted").exists()


def test_revoke_moves_managed_file_and_is_idempotent(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project)
    promoted = promote_candidate(str(project), candidate, approve=True)

    revoked = revoke_promotion(
        str(project), promoted.promotion_id, approve=True, reviewer="bob"
    )
    assert revoked.status == "REVOKED"
    assert not Path(promoted.output_path).exists()
    assert Path(revoked.output_path).is_file()
    receipt = json.loads(Path(promoted.receipt_path).read_text(encoding="utf-8"))
    assert receipt["status"] == "REVOKED"
    assert [event["action"] for event in receipt["events"]] == ["promote", "revoke"]

    again = revoke_promotion(str(project), promoted.promotion_id, approve=True)
    assert again.status == "IDEMPOTENT"


def test_revoke_requires_explicit_approval(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project)
    promoted = promote_candidate(str(project), candidate, approve=True)

    with pytest.raises(PromotionError, match="--approve"):
        revoke_promotion(str(project), promoted.promotion_id)

    assert Path(promoted.output_path).is_file()


def test_plaintext_credentials_are_rejected(tmp_path):
    project = _project(tmp_path)
    candidate = _candidate(project)
    candidate.write_text(
        "name: new-health\n"
        "request: {method: GET, path: /health}\n"
        "assert: {status_code: 200, jsonpath: {code: 0}}\n"
        "tags: []\n"
        "notes: 'token: hard-coded'\n",
        encoding="utf-8",
    )

    with pytest.raises(PromotionError, match="plaintext credential"):
        promote_candidate(str(project), candidate, approve=True)

    assert not (project / "data" / "agent_promoted").exists()
