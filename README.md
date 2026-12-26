<p align="center">
  <a href="https://img.shields.io/badge/version-2.0.0-blue"><img src="https://img.shields.io/badge/version-2.0.0-blue" alt="version"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
  <a href="https://img.shields.io/badge/Python-3.10%2B-green"><img src="https://img.shields.io/badge/Python-3.10%2B-green" alt="Python 3.10+"></a>
  <a href="https://img.shields.io/badge/status-stable-brightgreen"><img src="https://img.shields.io/badge/status-stable-brightgreen" alt="status"></a>
</p>

<h1 align="center">Auto API Test Harness</h1>

<p align="center"><strong>An Agent-oriented API testing and testcase-evolution framework.</strong></p>

<p align="center"><a href="./README.zh-CN.md">中文</a></p>

<p align="center">Turns API contracts and changes into executable testcases with Python, pytest and YAML,<br/>then turns regression failures into diagnostic evidence, repro drafts and verify-ready follow-up candidates.</p>

<hr>

## Table of Contents

- [快速演示](#快速演示)
- [What is it](#what-is-it)
- [Why](#why)
- [Core Concepts](#core-concepts)
- [Repository Structure](#repository-structure)
- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Features & Usage](#features--usage)
- [Configuration](#configuration)
- [Integrations & Extensions](#integrations--extensions)
- [Safety](#safety)
- [FAQ](#faq)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License](#license)
- [Maintainer](#maintainer)

## 快速演示

下面命令以 `LLMOFF=1` 离线跑通分析、候选生成和桩执行；它会在 VERIFY 标记 `TEST_ONLY` 并以 `EVIDENCE_MISSING` 中止，**不是业务验证通过**：

```bash
LLMOFF=1 AH_LOCAL_OBS=0 uv run --locked ah agent loop demo --requirement "给商品分页补边界用例" --yes --stub
```

```text
[ah agent loop] phase=ABORTED retries=0 errors=1 project=demo proposal=llm-off-placeholder execution=1 passed/0 failed/0 skipped
reason: mode=stub ...
report: projects\demo\report\agent_flow\flow.json
```

该离线命令返回退出码 3；产物落在 `projects/demo/report/agent_flow/`，候选只写入 `candidates/attempt-1/`，不会自动覆盖正式 `data/`。只有显式给出受控目标与契约才会进行实连，例如 `ah agent loop demo --requirement "..." --live-target https://qa.example.test --openapi projects/demo/examples/store.openapi.yaml`。实连目标由 `--live-target` 精确限定；候选方法和路径必须命中 `--openapi`，且关闭重定向。`--stub`、默认模式和 `LLMOFF=1` 都只用于 TEST_ONLY 管线验收。

### 1. 状态机走完了七段

`flow.json` 里的 `history`：

```json
"history": [
  "ANALYZE",
  "AWAIT_CONFIRM",
  "AUTHOR",
  "EXECUTE",
  "VERIFY",
  "REPORT",
  "DONE"
],
```

![flow.json 的 history 七段](docs/demo/01-flow-history.png)

### 2. 交接产物是固定格式的文件

`_analysis.md` 的 Steps 表——现有用例逐条 `REUSE`，需求记一条 `NEW`：

| step | target | action | existing | note |
|---|---|---|---|---|
| 1 | GET /health | REUSE | health-check | - |
| 2 | POST /login | REUSE | login | - |
| 3 | POST /orders | REUSE | create-order | - |
| 4 | GET /users/${user_id} | REUSE | get-user-by-id | - |
| 5 | 给商品分页补边界用例 | NEW | - | 需求驱动的补测用例 |

![_analysis.md 的 Steps 表](docs/demo/02-analysis-steps.png)

### 3. 基线没破

```text
$ uv run --locked pytest -q tests projects/demo
FAILED tests/test_framework.py::test_config_path_anchored_at_project_root - A...
FAILED tests/test_observe_server.py::test_root_index - assert '<div id="root"...
FAILED tests/test_receipt.py::test_cmd_run_json_emits_receipt_with_evidence
3 failed, 756 passed, 1 warning in 74.34s (0:01:14)
```

3 个失败是 Windows 已知项（路径分隔符断言、缺 `web/dist` 前端产物），与状态机无关。

![测试结果 756 passed / 3 failed](docs/demo/03-test-summary.png)

### 三句话

- **为什么加状态机**：从"模型自己决定下一步"变成"固定迁移表 + 上限 2 次重试"，走到哪一步、为什么停都能被断言和复现。
- **为什么用文件交接**：ANALYZE / VERIFY 各落一份固定格式文件（`_analysis.md` / `_verification.md`），下一个角色只读文件、不靠对话上下文，失败证据也留得住。
- **下一步接模型**：现在 author 是 `LLMOFF` 确定性兜底（`llm-off-placeholder`），接上真实模型后状态机和交接契约一行都不用改。

## What is it

`auto-api-test-harness` is an **Agent-oriented API testing and testcase-evolution framework**. It turns "API contracts and changes" into executable YAML/pytest testcases, and turns "regression failures" into diagnostic evidence, repro drafts and verify-ready follow-up candidates.

HTTP requests, variable passing and business assertions are executed by the Harness. Models can participate in **planning, candidate generation, semantic diagnosis or report analysis**. Plain regressions run offline with `LLMOFF=1`, with no model at all.

## Why

Manually maintaining API testcases becomes costly when interfaces change often, step chains are long and assertions are complex — and when a test fails it is hard to find the root cause. Common pain points:

| Pain point | This solution |
|---|---|
| Hand-written testcases go stale as interfaces change | Import case skeletons from OpenAPI contracts + scan coverage gaps and auto-suggest candidates |
| "Assertion failed" alone doesn't tell you why | Failure governance collects assertion/status/exception signals and routes them through rules and failure fingerprints |
| Backfilling cases relies on memory and gets missed | Agent Loop collects failures → generates candidates → scores/dedupes → writes back into evolution |
| Multi-step dependency chains are hard to maintain | Cross-interface dependency discovery + strict scenarios block downstream on prior failure and isolate context |
| Regression runs are unobservable | SQLite tracing + LLM usage stats + local dashboard + per-capability reports |

## Core Concepts

- **Case**: a single-interface or single-assertion unit described in one YAML, with variables, datasets, soft assertions and retry policies.
- **Flow**: a multi-step scenario supporting cross-step variable passing, prior dependencies and strict failure blocking.
- **Assertion**: business assertions on status code, JSON path (jmespath), etc.; results flow into a receipt.
- **Receipt**: records "planned vs actual" execution, distinguishing failed / blocked / skipped / unverified, and keeps request, response and assertion evidence.
- **Evolution**: the Agent Loop generates candidates from failures, scores and dedupes, then writes accepted ones back to `data/evolution.yaml` — a continuously evolving loop.
- **Governance**: routes failures to "keep as product defect / re-run original step / try a repair candidate", with failure clustering and reviewed-knowledge reuse.
- **Skill**: a reusable API capability unit supporting conditions, polling and agreed resource cleanup.

## Repository Structure

```text
auto-api-test-harness-v5/
├── README.md               # English README
├── README.zh-CN.md         # Chinese README
├── pyproject.toml          # Package definition & dependencies (uv)
├── uv.lock                 # Locked dependency versions
├── LICENSE                 # MIT license
├── .gitignore              # Excludes artifacts and secrets
├── .gitattributes          # Normalizes line endings
│
├── src/
│   └── ah/                 # Core package (package name `ah`, CLI prefix `ah`)
│       ├── cli.py          # Unified CLI: mounts & dispatches each module's subcommands
│       ├── core/           # config / dispatch / orchestrator / receipt / variables / trace
│       ├── harness/        # Execution harness: loader / http / registry / flow orchestration
│       ├── evolution.py    # Agent Loop & testcase evolution (evolve / run)
│       ├── failure/        # Failure governance: governor / triage / cluster / knowledge
│       ├── llm/            # LLM adapters: agents / openai / mock (LLMOFF)
│       ├── predict/        # Prediction & candidate generation: generator / risk / assist
│       ├── scenario/       # Cross-interface scenarios: dependencies / compile
│       ├── coverage/       # Contract coverage: gap / openapi import
│       ├── quality/        # Quality: audit / health / redundancy / lowvalue
│       ├── observe/        # Local observability: server / ingest / store / llmdetail
│       ├── skill/          # API Skill: executor / flow / validate
│       ├── reporting/      # Reports: writer (html / md / json)
│       ├── scheduler.py    # Change-driven / scheduled / parallel scheduling
│       ├── scaffold.py     # Scaffolding: generate standalone test projects
│       └── property.py     # Property-based exploration (Hypothesis)
│
├── config/
│   └── config.yaml         # Framework config: base URL / LLM / token / report dir
├── projects/
│   └── demo/               # Offline example project (data / flows / skills / pytest)
├── tests/                  # Framework tests (pytest, offline by default via LLMOFF)
├── skills/
│   └── auto-api-test-harness/   # Agent-facing skill (SKILL.md / references / workflows)
├── docs/                   # Operation guide & design docs
└── web/                    # Local dashboard frontend (React)
```

## Architecture

The framework is organized into four layers — Entry → Processing → Data → Output — with arrows indicating the main data/control flow.

```mermaid
flowchart LR
    subgraph ENTRY["Entry"]
        CLI["ah CLI<br/>(src/ah/cli.py + module register)"]
        PYTEST["pytest entry<br/>test_demo.py / tests/"]
        SKILL["Agent Skill<br/>SKILL.md + workflows/"]
        ROUTER["IntentRouter<br/>multi-agent dispatch"]
    end

    subgraph CORE["Processing · Core services"]
        HARN["Harness execution<br/>loader / http / run_flow"]
        EVOL["AutoEvolutionLoop<br/>score·dedupe·accept"]
        GOV["FailureGovernor<br/>triage·retry·heal"]
        GEN["Predictor / AgentCoverage<br/>candidate generation"]
        SCEN["Scenario<br/>dependency discovery·compile"]
        QUAL["Quality<br/>health·redundancy·risk·trend"]
    end

    subgraph LLMEX["LLM / Evidence"]
        LLM["LLM adapters<br/>openai / mock (LLMOFF)"]
        LAYA["LayaGate<br/>optional gate (default off)"]
        EVID["evidence<br/>receipt / trace / telemetry"]
    end

    subgraph DATA["Data"]
        YAML["data/*.yaml cases<br/>flows / skills"]
        OPENAPI["OpenAPI / HAR contracts"]
        DB["SQLite trace / dashboard"]
        CFG["config/config.yaml"]
    end

    subgraph OUT["Output"]
        REPORTS["report.html / .md / .json<br/>(src/ah/reporting)"]
        WEB["local dashboard<br/>(web/ src/ah/observe)"]
        MODELOUT["model receipts / analysis reports"]
    end

    CLI --> ROUTER --> HARN
    CLI --> EVOL
    CLI --> SCEN
    CLI --> QUAL
    CLI --> GEN
    PYTEST --> HARN
    SKILL --> HARN
    HARN --> LLM --> EVOL
    GEN --> LLM
    EVOL --> LAYA
    HARN --> EVID
    EVID --> WEB
    EVID --> DB
    HARN --> YAML
    HARN --> CFG
    SCEN --> OPENAPI
    HARN --> REPORTS
    EVOL --> REPORTS
    WEB --> OUT
    REPORTS --> OUT
```

> Note: commands like `ah evolve` (offline evolution), `ah add-case` (candidate generation), `ah scenario` (scenario discovery) and `ah observe` (dashboard) are mounted onto the unified CLI by each module's `register(subparsers)`. With `LLMOFF=1` the LLM layer uses `mock` and runs fully offline.

## Quick Start

### Requirements

- Python 3.10+
- [uv](https://docs.astral.sh/uv/)

### Install

From the repository root:

```bash
uv sync --locked --extra all
```

### Run the offline example

```bash
LLMOFF=1 AH_LOCAL_OBS=0 AH_TRACE_ENABLED=0 uv run --locked pytest -q -p no:cacheprovider projects/demo
```

Expect **4 passed**. Open `projects/demo/report/report.html`; the same directory also holds `report.md`, `report.json` and `run.log`.

Print one stubbed health-check result:

```bash
LLMOFF=1 AH_LOCAL_OBS=0 uv run --locked ah debug demo health-check --stub
```

### Run the framework test suite

```bash
LLMOFF=1 AH_LOCAL_OBS=0 AH_TRACE_ENABLED=0 uv run --locked pytest -q -p no:cacheprovider tests projects/demo
```

Expect **723 passed** (current version: 719 in `tests/` + 4 in `projects/demo`).

### Build release artifacts

```bash
uv build
# Produces dist/auto_api_test_harness-<version>.tar.gz (sdist) and -py3-none-any.whl (wheel)
```

## Features & Usage

### Agent Loop & testcase evolution

Run cases, collect failures, plan regression, generate candidates, and score/dedupe them. Accepted candidates are appended to `data/evolution.yaml`, with acceptance/rejection reasons and stop conditions recorded each round; failures can be written as local repro drafts. Later runs select cases by filter criteria.

```bash
ah evolve
```

### Failure triage & governance

Collect failing assertions, status codes and exceptions, and route through rules, known issues and failure fingerprints. Product defects can be kept, recoverable issues re-run on the original step, and high-confidence script issues get repair-candidate attempts. Failure clustering and reviewed-knowledge reuse are supported.

```bash
ah run
```

### Generate & extend testcases

Generate YAML drafts from natural language. Fill blind spots with boundary-value and abnormal-input candidates based on failures, existing cases and coverage gaps. Prediction and coverage helpers can validate candidates through an injected HTTP client.

```bash
ah add-case example_api 'Generate a GET /health health check expecting status 200'
```

### Execution harness

Manages single interfaces, multi-step scenarios, multiple services, authentication, datasets, type preservation and cross-step dependencies. Strict scenarios block downstream steps when a prior dependency fails, isolating context. Reuse API Skills for conditions, polling and agreed resource cleanup.

Entry points: YAML, pytest, `run_single`, `run_flow`, `ah skill validate`.

### Verifiable execution results

Records planned vs actual execution, distinguishing failed / blocked / skipped / unverified. The Python receipt API yields "not executed" and "unverified" results for no-op runs and zero valid assertions respectively. Reports keep request, response and assertion evidence.

Entry points: `build_verification_receipt`, with Markdown / JSON / HTML reports.

### Contract & dependency discovery

Import case skeletons from OpenAPI and compare interface coverage gaps. Extract cross-interface dependency candidates from local OpenAPI/HAR, review field provenance and business assertions, then compile them into executable scenarios.

```bash
ah openapi
ah coverage-gap
ah scenario
```

### Change-driven & long-running regression

Pick affected interfaces from Git changes, filter by environment, priority and tags; independent cases can run in parallel. Flaky isolation, risk ranking, trend analysis, case health and redundancy checks are supported.

```bash
ah ci-trigger
ah scheduled-run
ah trend-gate
ah quality
```

### Process observability

Records per-run, per-step and per-model-call details. Optional SQLite tracing, LLM usage summaries and a local dashboard.

```bash
ah observe
ah telemetry
```

### Property-based exploration

Scan request parameters or JSON bodies with Hypothesis, reuse case assertions, and reproduce samples with a seed.

```bash
ah property
```

### Scaffolding & entry generation

Generate a standalone test project from scratch, or refresh pytest entries from existing YAML. Projects can run, be maintained and produce reports independently.

```bash
ah scaffold example-api --api http://127.0.0.1:8000/health
ah scaffold --gen-entry
```

### Multi-agent intent routing

Rule-first with optional model fallback, dispatching natural language to data generation, diagnosis, self-healing, reporting, prediction, coverage, single-interface or scenario execution. Missing dependencies yield an inspectable skip result.

### OpenAI Agents SDK AgentLoop & Mechanical Gates

Built on `openai-agents` (`CoordinatorAgent` / `RCAAgent` / `HealAgent` / `AuthorAgent`) with `react` (multi-turn tool loop) and `pipeline` (zero-tool single-shot) dual modes, tiered `@function_tool` permissions, Input/Output Guardrails (secret blocking, assertion-preservation, anti-hallucination), snapshot-locked failure bundles, pytest `--strict-review` mechanical quality gates, HAR tri-state correlation gating, 2×2 API version compatibility matrix, single-variable fault injection, and a fault-injected agent eval harness (see [architecture design](docs/designs/openai-agents-harness-loop.md)).

```bash
LLMOFF=1 AH_LOCAL_OBS=0 uv run --locked ah agent rca demo --snapshot snap-1 --json
LLMOFF=1 AH_LOCAL_OBS=0 uv run --locked ah agent heal demo users_single --json
```

`ah agent loop <project> --requirement ... [--yes] [--stub]` runs the explicit state machine. AUTHOR output is isolated under `report/agent_flow/candidates/attempt-N/`, then checked by the normal YAML loader and mechanical assertion gate. The default is now hermetic stub execution; stub results are labeled `TEST_ONLY` and stop at `EVIDENCE_MISSING`, never reported as a business pass. For live candidate checks, explicitly pass both `--live-target https://<authorized-test-host>` and `--openapi <local-spec.json-or-yaml>`; only that exact base URL is used, redirects are disabled, and candidate method/path must exist in the contract. `LLMOFF=1` cannot be combined with live execution. Candidates are not promoted to `data/` automatically; rejected outputs leave a credential-redacted manifest. After a live-verified candidate is reviewed, promotion is a separate explicit action:

```bash
uv run --locked ah agent promote demo \
  --candidate projects/demo/report/agent_flow/candidates/attempt-1/case.yaml \
  --approve --reviewer alice --json
uv run --locked ah agent revoke demo --promotion-id prom-<16-hex> --approve --reviewer alice
```

Promotion only creates a new managed file under `data/agent_promoted/`; it refuses duplicate names or operations, never overwrites existing files, writes an atomic receipt under `report/agent_flow/promotions/`, and revocation moves the managed file into `report/agent_flow/promotions/revoked/` rather than deleting it. A `TEST_ONLY` or unverified candidate cannot be promoted. After promotion, run a deliberately targeted regression through the project's existing pytest entry; the target is required and is never auto-expanded:

```bash
uv run --locked ah agent regression <project> \
  --promotion-id prom-<16-hex> \
  --target test_<project>.py \
  --json
# Add --live only when the project's existing pytest entry is authorized for real traffic.
```

The regression report under `report/agent_flow/promotions/regression/` keeps candidate verification evidence separate from formal pytest evidence. Hermetic results are `TEST_ONLY`; only an explicit `--live` run with executed passing tests is `VERIFIED`. The promotion receipt and audit log receive a regression event, while JUnit/stdout/stderr artifacts are retained with credential redaction. Exit codes: `0` verified flow DONE, `2` confirmation declined or invalid settings, `3` aborted (including TEST_ONLY/evidence missing, non-retryable violations, and retry-budget exhaustion).

### Optional Laya decision gate

Provides routing signals for intent, data, assertion, failure classification, quality gating and stop decisions. Off by default; requires a separately configured Laya backend.

### HTML report capability matrix

Self-contained **Paper & Anchor warm-paper API test report** (`src/ah/reporting/html_v2.py`, zero external CDN, PDF/CSV/MD/JSON export): features 4 headline summary stats, an HTTP-method-badged API cases table with expandable Request/Response/Assertions drawers, a compact horizontal latency SVG chart, Test Design, AgentLoop Run Status, vertical-timeline Agent Monitor & Trace Logs, and a collapsed 28-capability appendix.

## Configuration

Config file `config/config.yaml` holds base URL, token, report directory and LLM model settings.

Common environment variables:

| Variable | Description |
|---|---|
| `LLMOFF=1` | Disable all model calls; use canned/mock; zero network |
| `AH_BASE_URL` | Service base URL (used by relative-path entries) |
| `AH_TRACE_ENABLED` | Enable tracing |
| `AH_LOCAL_OBS` | Enable local observability |
| `OPENROUTER_API_KEY` | LLM service API key (via env, not committed) |
| `AH_LLM_MODEL_CHEAP` / `AH_LLM_MODEL_STRONG` | Cheap / strong model IDs |
| `OPENROUTER_BASE_URL` | OpenAI-compatible service URL |

> Sensitive config is always injected via environment variables, never committed.

## Integrations & Extensions

- **Coding Agent integration**: provides case schema, execution & diagnosis workflows, config guidance and YAML templates for coding assistants (see `skills/auto-api-test-harness/`).
- **OpenAPI / HAR**: import contracts to build case skeletons and cross-interface scenarios.
- **Langfuse / usage ledger**: optionally export Langfuse traces; combine with local SQLite tracing or a usage ledger to review model calls, cost and success rate.
- **pytest plugin**: provides pytest capabilities via `ah.core.plugin`.

## Safety

- All sensitive config (API keys, etc.) is injected via environment variables, never committed; `.env` is excluded by `.gitignore`.
- With `LLMOFF=1` the framework makes no model calls and runs safely offline; `--llm-off` is equivalent.
- Reports and receipts only record request/response/assertion evidence, not secrets.

## FAQ

**Do I have to use a model?**
No. Plain regressions run with `LLMOFF=1`; models only participate in enhanced steps such as planning, candidate generation, semantic diagnosis or report analysis.

**What language do you write cases in?**
YAML. Single interfaces, multi-step scenarios, datasets, assertions and retries are described in YAML.

**How do I connect my own test API?**
```bash
LLMOFF=1 uv run --locked ah scaffold example-api --api http://127.0.0.1:8000/health
LLMOFF=1 uv run --locked pytest -q projects/example_api
```

**Are failing cases auto-written back?**
`ah evolve` appends high-scoring candidates to `data/evolution.yaml`, which application-layer review then executes; use `ah evolve --undo` to revert the most recent write.

## Roadmap

- [x] Execution harness (single interface / multi-step flow / multi-service)
- [x] Verifiable receipts & multi-format reports
- [x] Agent Loop & testcase evolution (`ah evolve`)
- [x] Reviewed AgentFlow promotion, revocation and targeted regression evidence
- [x] Failure governance & self-healing
- [x] OpenAPI / HAR contract & scenario discovery
- [x] Change-driven & long-running regression
- [x] Process observability (SQLite / dashboard / telemetry)
- [x] Property exploration, scaffolding, multi-agent routing
- [x] OpenAI Agents SDK AgentLoop, mechanical quality gates, 2×2 compat matrix, fault injection & eval harness
- [ ] Laya decision gate activated end-to-end by default
- [ ] More third-party report / trace backends

## Contributing

1. Fork and clone the repository.
2. Create a feature branch: `git checkout -b feat/your-feature`.
3. Follow TDD: write a failing test first, then a minimal implementation, then refactor.
4. Before submitting, run: `LLMOFF=1 AH_LOCAL_OBS=0 AH_TRACE_ENABLED=0 uv run --locked pytest -q -p no:cacheprovider tests projects/demo`.
5. Open a pull request describing the change and your verification evidence.

## License

[MIT](LICENSE)

## Maintainer

- [Alan_Hsu](https://github.com/xsoway)
