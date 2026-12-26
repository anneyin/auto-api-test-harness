from __future__ import annotations

import json
from pathlib import Path

import pytest

from ah.agent_loop.promotion import promote_candidate, revoke_promotion
from ah.agent_loop.regression import RegressionError, run_promoted_regression


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    (project / "data").mkdir(parents=True)
    (project / "data" / "existing.yaml").write_text(
        "name: existing\n"
        "request: {method: GET, path: /existing}\n"
        "assert: {status_code: 200}\n",
        encoding="utf-8",
    )
    return project


def _promoted(project: Path) -> tuple[Path, str]:
    project = _project(project)
    candidate_dir = project / "report" / "agent_flow" / "candidates" / "attempt-1"
    candidate_dir.mkdir(parents=True)
    candidate = candidate_dir / "case.yaml"
    candidate.write_text(
        "name: new-health\n"
        "request: {method: GET, path: /health}\n"
        "assert: {status_code: 200, jsonpath: {code: 0}}\n"
        "tags: []\n",
        encoding="utf-8",
    )
    (candidate_dir / "manifest.json").write_text(
        json.dumps({"validated": True, "candidate_count": 1}), encoding="utf-8"
    )
    flow_dir = project / "report" / "agent_flow"
    flow_dir.mkdir(parents=True, exist_ok=True)
    (flow_dir / "flow.json").write_text(
        json.dumps(
            {
                "executions": [
                    {
                        "candidate_path": str(candidate),
                        "execution_mode": "live",
                        "verification_status": "VERIFIED",
                        "candidate_execution_verified": True,
                        "passed": 1,
                        "failed": 0,
                        "skipped": 0,
                        "target": "https://authorized.test",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    result = promote_candidate(str(project), candidate, approve=True, reviewer="alice")
    return project, result.promotion_id


def _entry(project: Path, body: str) -> Path:
    entry = project / "test_entry.py"
    entry.write_text(body, encoding="utf-8")
    (project / "conftest.py").write_text(
        "def pytest_addoption(parser):\n"
        "    parser.addoption('--run-live', action='store_true')\n",
        encoding="utf-8",
    )
    return entry


def test_targeted_regression_separates_candidate_and_formal_evidence(tmp_path):
    project, promotion_id = _promoted(tmp_path)
    entry = _entry(
        project,
        "import pytest\n\n"
        "@pytest.mark.parametrize('case', ['new-health'], ids=['new-health'])\n"
        "def test_live(case):\n"
        "    assert case == 'new-health'\n\n"
        "def test_unrelated_failure():\n"
        "    raise AssertionError('must not be collected by the default selector')\n",
    )

    result = run_promoted_regression(str(project), promotion_id, target=entry)

    assert result.status == "PASSED"
    assert result.verification_status == "TEST_ONLY"
    assert result.tests == 1
    assert result.passed == 1
    report = json.loads(Path(result.report_path).read_text(encoding="utf-8"))
    assert report["candidate_verification"]["evidence"]["verification_status"] == "VERIFIED"
    assert report["formal_regression"]["verification_status"] == "TEST_ONLY"
    assert report["formal_regression"]["counts"]["tests"] == 1
    receipt = json.loads(
        (project / "report" / "agent_flow" / "promotions" / f"{promotion_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert receipt["events"][-1]["action"] == "regression"


def test_live_regression_is_explicitly_verified(tmp_path):
    project, promotion_id = _promoted(tmp_path)
    entry = _entry(
        project,
        "import pytest\n\n"
        "@pytest.mark.parametrize('case', ['new-health'], ids=['new-health'])\n"
        "def test_live(case, request):\n"
        "    assert request.config.getoption('--run-live')\n",
    )

    result = run_promoted_regression(str(project), promotion_id, target=entry, live=True)

    assert result.status == "PASSED"
    assert result.execution_mode == "live"
    assert result.verification_status == "VERIFIED"


def test_skipped_regression_is_evidence_missing(tmp_path):
    project, promotion_id = _promoted(tmp_path)
    entry = _entry(
        project,
        "import pytest\n\n"
        "@pytest.mark.parametrize('case', ['new-health'], ids=['new-health'])\n"
        "def test_live(case):\n"
        "    pytest.skip('not enabled')\n",
    )

    result = run_promoted_regression(str(project), promotion_id, target=entry)

    assert result.status == "SKIPPED"
    assert result.verification_status == "EVIDENCE_MISSING"
    assert result.skipped == 1


def test_revoked_promotion_cannot_run_regression(tmp_path):
    project, promotion_id = _promoted(tmp_path)
    revoke_promotion(str(project), promotion_id, approve=True, reviewer="alice")
    entry = _entry(project, "def test_new_health():\n    assert True\n")

    with pytest.raises(RegressionError, match="not active"):
        run_promoted_regression(str(project), promotion_id, target=entry)


def test_target_outside_project_is_rejected(tmp_path):
    project, promotion_id = _promoted(tmp_path)
    outside = tmp_path / "outside.py"
    outside.write_text("def test_new_health():\n    assert True\n", encoding="utf-8")

    with pytest.raises(RegressionError, match="escapes"):
        run_promoted_regression(str(project), promotion_id, target=outside)


def test_regression_artifacts_redact_credentials(tmp_path):
    project, promotion_id = _promoted(tmp_path)
    entry = _entry(
        project,
        "import pytest\n\n"
        "@pytest.mark.parametrize('case', ['new-health'], ids=['new-health'])\n"
        "def test_live(case):\n"
        "    print('Authorization: Bearer leak-me')\n"
        "    print('token: another-secret')\n",
    )

    result = run_promoted_regression(str(project), promotion_id, target=entry)

    assert result.status == "PASSED"
    for artifact in (result.stdout_path, result.stderr_path, result.junit_path):
        assert "leak-me" not in Path(artifact).read_text(encoding="utf-8")
        assert "another-secret" not in Path(artifact).read_text(encoding="utf-8")
