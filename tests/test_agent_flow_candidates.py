import json
from pathlib import Path
from types import SimpleNamespace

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

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.EVIDENCE_MISSING,)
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
    assert execution["execution_mode"] == "stub"
    assert execution["verification_status"] == "TEST_ONLY"
    assert report["candidate_paths"] == [str(candidate_dir)]

    verification = (project / "report" / "agent_flow" / "_verification.md").read_text(
        encoding="utf-8"
    )
    assert "candidate_execution_verified: True" in verification
    assert "verification_status: TEST_ONLY" in verification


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
    attempts = iter(
        [
            ExecutionResult(failed=1, failures=("first proposal failed",)),
            ExecutionResult(passed=1),
        ]
    )
    result = run_flow(
        str(project),
        "add a case",
        model=DeterministicMockModel(
            turns=[{"json": first}, {"json": second}],
            default_text=json.dumps(second, ensure_ascii=False),
        ),
        confirm=lambda _analysis: True,
        execute=lambda _analysis: next(attempts),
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
    assert execution.execution_mode == "injected"
    assert json.loads((second_dir / "manifest.json").read_text(encoding="utf-8"))["case_names"] == [
        "second-attempt"
    ]


def test_default_runner_does_not_accept_a_false_green_without_candidate_evidence(
    tmp_path, monkeypatch
):
    project = _project(tmp_path)
    proposal = _proposal(case_name="false-green-check")
    monkeypatch.setattr(
        flow,
        "_run_candidate_suite",
        lambda _bundle, *, stub, live_target=None, contract=None: ExecutionResult(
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
    assert result.state.errors == (ErrorClass.EVIDENCE_MISSING,)
    assert len(result.executions) == 1
    assert result.executions[0].passed == 1
    assert result.executions[0].candidate_count == 0



def _write_openapi(path: Path, api_path: str) -> Path:
    path.write_text(
        "openapi: 3.0.3\ninfo: {title: test, version: '1'}\npaths:\n"
        f"  {api_path}:\n    get:\n      responses:\n"
        "        '200': {description: ok}\n",
        encoding="utf-8",
    )
    return path


def test_candidate_outside_openapi_contract_is_rejected_before_execution(tmp_path):
    project = _project(tmp_path)
    contract = _write_openapi(tmp_path / "openapi.yaml", "/contracted")
    result = run_flow(
        str(project),
        "add a health case",
        model=DeterministicMockModel(turns=[{"json": _proposal()}]),
        confirm=lambda _analysis: True,
        stub=True,
        openapi_path=contract,
    )

    assert result.state.phase is Phase.ABORTED
    assert result.state.errors == (ErrorClass.ARCH_VIOLATION,)
    assert result.executions == ()
    assert "OpenAPI contract" in result.reason



def test_candidate_literal_path_matches_openapi_template(tmp_path, monkeypatch):
    monkeypatch.delenv("LLMOFF", raising=False)
    project = _project(tmp_path)
    contract = _write_openapi(tmp_path / "openapi.yaml", "/users/{id}")
    proposal = _proposal(
        case_name="user-health",
        path="/users/42",
        request={"method": "GET", "path": "/users/42"},
    )

    def fake_run_cases(cases, *, client):
        return [
            SimpleNamespace(
                result="PASS",
                status="executed",
                attempts=1,
                failure_msg=None,
                name=cases[0].name,
            )
        ]

    monkeypatch.setattr(flow, "run_cases", fake_run_cases)
    result = run_flow(
        str(project),
        "add a user case",
        model=DeterministicMockModel(turns=[{"json": proposal}]),
        confirm=lambda _analysis: True,
        live_target="https://qa.example.test",
        openapi_path=contract,
    )

    assert result.state.phase is Phase.DONE
    assert result.executions[0].verification_status == "VERIFIED"

def test_live_execution_requires_openapi_and_rejects_llm_off(tmp_path):
    project = _project(tmp_path)
    with pytest.raises(ValueError, match="LLMOFF"):
        run_flow(
            str(project),
            "add a case",
            live_target="https://qa.example.test",
            openapi_path=_write_openapi(tmp_path / "openapi.yaml", "/health"),
        )


def test_live_execution_is_scoped_to_explicit_target_and_contract(tmp_path, monkeypatch):
    project = _project(tmp_path)
    monkeypatch.delenv("LLMOFF", raising=False)
    contract = _write_openapi(tmp_path / "openapi.yaml", "/health")
    observed = {}

    def fake_run_cases(cases, *, client):
        observed["case_names"] = [case.name for case in cases]
        observed["base_url"] = client.base_url
        return [
            SimpleNamespace(
                result="PASS",
                status="executed",
                attempts=1,
                failure_msg=None,
                name=cases[0].name,
            )
        ]

    monkeypatch.setattr(flow, "run_cases", fake_run_cases)
    result = run_flow(
        str(project),
        "add a health case",
        model=DeterministicMockModel(turns=[{"json": _proposal()}]),
        confirm=lambda _analysis: True,
        live_target="https://qa.example.test/api",
        openapi_path=contract,
    )

    assert result.state.phase is Phase.DONE
    assert observed == {
        "case_names": ["new-health"],
        "base_url": "https://qa.example.test/api",
    }
    execution = result.executions[0]
    assert execution.execution_mode == "live"
    assert execution.verification_status == "VERIFIED"
    assert execution.target == "https://qa.example.test/api"
    assert execution.contract_path == str(contract.resolve())
