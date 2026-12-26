import json
from pathlib import Path

import pytest

import ah.agent_loop.flow as flow
from ah.agent_loop import DeterministicMockModel
from ah.agent_loop.flow import ErrorClass, ExecutionResult, Phase, run_flow


@pytest.fixture(autouse=True)
def _offline(monkeypatch):
    monkeypatch.setenv("LLMOFF", "1")
    monkeypatch.setenv("AH_LOCAL_OBS", "0")


def _project(tmp_path: Path) -> Path:
    data = tmp_path / "proj" / "data"
    data.mkdir(parents=True)
    (data / "existing.yaml").write_text(
        "name: existing\n"
        "request: {method: GET, path: /existing}\n"
        "assert: {status_code: 200}\n",
        encoding="utf-8",
    )
    return data.parent


def _proposal(**overrides):
    value = {
        "case_name": "new-health",
        "method": "GET",
        "path": "/health",
        "request": {"method": "GET", "path": "/health"},
        "assert_": {"status_code": 200, "jsonpath": {"code": 0}},
        "tags": [],
        "modeling_notes": [],
    }
    value.update(overrides)
    return value


def test_author_candidate_is_materialized_and_is_the_executed_unit(tmp_path):
    project = _project(tmp_path)
    formal_before = (project / "data" / "existing.yaml").read_text(encoding="utf-8")
    result = run_flow(
        str(project),
        "add a health candidate",
        model=DeterministicMockModel(turns=[{"json": _proposal()}]),
        confirm=lambda _analysis: True,
        stub=True,
    )

    assert result.state.phase is Phase.DONE
    assert result.executions[0].candidate_count == 1
    assert result.executions[0].collected_count == 1
    assert result.executions[0].executed_count == 1
    assert result.executions[0].candidate_names == ("new-health",)
    candidate_dir = result.candidate_paths[0]
    assert candidate_dir == project / "report" / "agent_flow" / "candidates" / "attempt-1"
    assert (candidate_dir / "case.yaml").is_file()
    assert (candidate_dir / "manifest.json").is_file()
    assert (project / "data" / "existing.yaml").read_text(encoding="utf-8") == formal_before

    report = json.loads(result.report_path.read_text(encoding="utf-8"))
    execution = report["executions"][0]
    assert execution["candidate_names"] == ["new-health"]
    assert execution["candidate_path"] == str(candidate_dir / "case.yaml")
    assert report["candidate_paths"] == [str(candidate_dir)]

    verification = (project / "report" / "agent_flow" / "_verification.md").read_text(
        encoding="utf-8"
    )
    assert "candidate_execution_verified: True" in verification


def test_candidate_duplicate_formal_name_is_rejected_before_execute(tmp_path):
    project = _project(tmp_path)
    result = run_flow(
        str(project),
        "add another case",
        model=DeterministicMockModel(turns=[{"json": _proposal(case_name="existing")}]),
        confirm=lambda _analysis: True,
        stub=True,
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.ARCH_VIOLATION,)
    assert result.executions == ()
    assert "duplicates formal case" in result.reason
    assert result.proposal is None


def test_candidate_plaintext_secret_is_not_written_to_flow_report(tmp_path):
    project = _project(tmp_path)
    secret = "Bearer " + "a" * 20
    result = run_flow(
        str(project),
        "add a case",
        model=DeterministicMockModel(
            turns=[
                {
                    "json": _proposal(
                        request={
                            "method": "GET",
                            "path": "/health",
                            "headers": {"Authorization": secret},
                        }
                    )
                }
            ]
        ),
        confirm=lambda _analysis: True,
        stub=True,
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.ARCH_VIOLATION,)
    text = result.report_path.read_text(encoding="utf-8")
    assert secret not in text
    assert "plaintext credential" in result.reason


def test_rejected_candidate_leaves_safe_manifest(tmp_path):
    project = _project(tmp_path)
    result = run_flow(
        str(project),
        "add a case",
        model=DeterministicMockModel(
            turns=[{"json": _proposal(path="https://example.test/health")}]
        ),
        confirm=lambda _analysis: True,
        stub=True,
    )

    assert result.state.phase is Phase.ABORTED
    assert result.candidate_paths == (
        project / "report" / "agent_flow" / "candidates" / "attempt-1",
    )
    manifest = json.loads((result.candidate_paths[0] / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "rejected"
    assert manifest["validated"] is False
    assert "API path" in manifest["reason"]
    assert not (result.candidate_paths[0] / "case.yaml").exists()


def test_retry_replaces_stale_attempt_artifacts_with_the_latest_candidate(tmp_path):
    project = _project(tmp_path)
    first = _proposal(case_name="first-attempt", assert_={"jsonpath": {"code": 1}})
    second = _proposal(case_name="second-attempt")
    result = run_flow(
        str(project),
        "add a case",
        model=DeterministicMockModel(
            turns=[{"json": first}, {"json": second}],
            default_text=json.dumps(second, ensure_ascii=False),
        ),
        confirm=lambda _analysis: True,
        stub=True,
    )

    assert result.state.phase is Phase.DONE
    first_dir, second_dir = result.candidate_paths
    assert first_dir.name == "attempt-1"
    assert second_dir.name == "attempt-2"
    first_manifest = json.loads((first_dir / "manifest.json").read_text(encoding="utf-8"))
    second_manifest = json.loads((second_dir / "manifest.json").read_text(encoding="utf-8"))
    assert first_manifest["case_names"] == ["first-attempt"]
    assert second_manifest["case_names"] == ["second-attempt"]
    execution = result.executions[-1]
    assert execution.candidate_names == ("second-attempt",)
    assert execution.candidate_path == str(second_dir / "case.yaml")


def test_default_runner_does_not_accept_a_false_green_without_candidate_evidence(
    tmp_path, monkeypatch
):
    project = _project(tmp_path)
    proposal = _proposal(case_name="false-green-check")
    monkeypatch.setattr(
        flow,
        "_run_candidate_suite",
        lambda _bundle, *, stub: ExecutionResult(
            passed=1,
            summary="fake green without candidate execution evidence",
        ),
    )

    result = run_flow(
        str(project),
        "add a case",
        model=DeterministicMockModel(
            turns=[{"json": proposal}] * 3,
            default_text=json.dumps(proposal, ensure_ascii=False),
        ),
        confirm=lambda _analysis: True,
        stub=True,
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.TEST_FAILURE,) * 3
    assert len(result.executions) == 3
    assert all(execution.passed == 1 for execution in result.executions)
    assert all(execution.candidate_count == 0 for execution in result.executions)
