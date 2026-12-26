# AgentFlow 候选用例受控闭环

> 文档用途：说明当前 AgentFlow 中，`AnalyzerAgent` 如何把需求交接给 `AuthorAgent`，以及候选用例如何经过结构校验、隔离执行、VERIFY 和人工晋级。
>
> 当前实现：`src/ah/agent_loop/`；状态机入口：`src/ah/agent_loop/flow.py`。
>
> 核心原则：**AI 可以分析和提出候选，但不能直接修改正式用例库；只有经过证据验证并由用户明确批准的候选，才允许晋级。**

## 1. 整体流程

```mermaid
flowchart TD
    A[AnalyzerAgent\n分析需求与现有用例] --> B[AnalysisArtifact\n结构化交接产物]
    B --> C{Analysis 门禁\n授权/引用/target 校验}
    C -- 不通过 --> X[ABORTED\n落盘失败证据]
    C -- 通过 --> D[用户确认继续]
    D -- 拒绝 --> X2[ABORTED\n不进入 AUTHOR]
    D -- 同意 --> E[AuthorAgent\n生成 AuthorProposal]
    E --> F[结构校验 / 质量门禁\nmethod/path/request/assert]
    F -- 不通过 --> X3[拒绝候选\nmanifest.json]
    F -- 通过 --> G[写入临时候选目录\nreport/agent_flow/candidates/attempt-N]
    G --> H[只执行本轮候选用例\n不跑正式全套]
    H --> I[VERIFY\n检查执行完整性与证据等级]
    I -- 失败且可重试 --> E2[回到 AuthorAgent\n带入上一轮失败信息]
    E2 --> F
    I -- TEST_ONLY / 无证据 --> X4[UNVERIFIED / ABORTED\n不可晋级]
    I -- VERIFIED 且通过 --> J[REPORT\nflow.json + _verification.md]
    J --> K{用户人工审核}
    K -- 不批准 --> L[候选保留在报告目录\n不进入正式用例]
    K -- --approve --> M[原子复制到 data/agent_promoted]
    M --> N[晋级回执 / 审计日志\n可定向回归]
```

状态机的主路径为：

```text
ANALYZE → AWAIT_CONFIRM → AUTHOR → EXECUTE → VERIFY → REPORT → DONE
```

任意阶段遇到架构违规、证据缺失、Agent 降级或超过重试预算，会进入 `ABORTED`，同时保留已经产生的报告和失败证据。

## 2. 每个阶段做什么

### 2.1 AnalyzerAgent：只负责分析，不负责写用例

`AnalyzerAgent` 接收两类输入：

1. 当前项目已加载的正式用例清单，包括用例名、HTTP 方法和路径；
2. 用户给出的自然语言测试需求。

它输出一个结构化的 `AnalysisArtifact`，而不是直接输出 YAML 文件。分析产物中的每个 `StepPlan` 都要标注动作：

| 动作 | 含义 |
|---|---|
| `REUSE` | 复用已有正式用例 |
| `EXTEND` | 基于已有用例扩展验证范围 |
| `NEW` | 针对需求新增候选用例 |
| `MODIFY` | 修改已有用例；必须有外部批准的 target |

AnalyzerAgent 只挂载只读工具，不允许改写 `data/`，也不能凭模型输出自行扩大 `MODIFY` 授权。模型填写的 `approved_modifications` 不被当作授权来源，授权必须由 CLI 或调用方显式提供。

如果启用 `LLMOFF=1`，ANALYZE 使用确定性的离线产物构造逻辑，不访问模型网络；这保证了离线测试和 CI 的可重复性。

### 2.2 AnalysisArtifact：跨阶段的固定交接边界

`AnalysisArtifact` 是 AnalyzerAgent 和 AuthorAgent 之间的正式接口，避免下一个 Agent 依赖聊天上下文。核心字段包括：

- `requirement`：原始需求；
- `steps`：每个目标的动作计划；
- `reuse_plan`：按 `REUSE / EXTEND / NEW / MODIFY` 分组的计划；
- `code_context`：现有用例的方法与路径摘要；
- `risk_flags`：存疑前提和需要人工确认的风险；
- `approved_modifications`：外部明确批准的修改目标；
- `rejected_modifications`：明确拒绝修改的目标。

该产物会写入：

```text
<project>/report/agent_flow/_analysis.md
```

进入 AUTHOR 之前，`validate_analysis` 会检查：

- `REUSE / EXTEND / MODIFY` 是否引用了存在的正式用例；
- 非 `NEW` target 是否为合法的 `METHOD /path`；
- `MODIFY` 是否出现在外部批准清单；
- target 是否同时出现在拒绝修改清单。

门禁不通过时不会进入 AUTHOR。

### 2.3 AuthorAgent：只生成候选，不直接改正式用例

用户确认继续后，`AuthorAgent` 接收原始需求、现有用例摘要和 `AnalysisArtifact`，输出 `AuthorProposal`。候选用例必须遵循以下边界：

- `case_name` 不能与正式用例重名；
- HTTP method 必须是允许的方法；
- path 必须是以 `/` 开头的 API 相对路径，禁止绝对 URL 和路径穿越；
- request 必须是对象；
- 必须至少有一条响应体或业务断言，不能只写 `status_code=200`；
- 未确认的业务前提必须写入 `modeling_notes`，不能静默猜测；
- 不能在候选内容中写入明文 token、password、secret 或 Bearer 凭证。

如果指定了 OpenAPI 契约，候选的 `METHOD + path` 还必须匹配契约中的 operation。不存在于契约中的路径会在写入前被拒绝。

### 2.4 结构校验与质量门禁

AuthorAgent 输出不会直接被执行。框架会先把模型输出转换成标准候选 payload，再使用项目正常的 YAML loader 重新加载，确保候选经过与正式用例一致的 schema 解析。

当前门禁包含：

1. 候选输出必须是对象，字段可转换为标准候选结构；
2. method、path、case name、request 和 assert 必须合法；
3. 候选不能覆盖或重名正式用例；
4. 候选不能包含明文凭证；
5. 有 OpenAPI 时，method/path 必须命中 OpenAPI operation；
6. 正常 loader 必须恰好加载出 1 条用例；
7. `check_case_mechanical_gate` 必须通过，并满足当前流程要求的 `assert-valid` 门禁。

门禁失败会写入一个 `status: rejected` 的候选 `manifest.json`，记录经过脱敏的拒绝原因，然后中止本轮，不把不合格内容交给执行器。

## 3. 临时候选目录与隔离执行

通过门禁的候选会写入报告目录下的独立 attempt 目录：

```text
<project>/report/agent_flow/
├── _analysis.md
├── _verification.md
├── flow.json
└── candidates/
    ├── attempt-1/
    │   ├── case.yaml
    │   └── manifest.json
    └── attempt-2/
        ├── case.yaml
        └── manifest.json
```

`manifest.json` 至少记录：

- 候选数量；
- `case_file` 路径；
- 候选用例名；
- 来源为 `AuthorAgent`；
- 是否完成校验；
- OpenAPI 文件路径和契约 hash（如果启用 OpenAPI）。

执行阶段只加载当前 `attempt-N/case.yaml` 中的候选用例，不自动执行项目正式 `data/` 下的全量用例，也不会因为候选生成而覆盖正式文件。这样可以把“候选生成失败”“候选请求失败”和“正式回归失败”明确分开。

## 4. EXECUTE 与 VERIFY 的区别

### EXECUTE：执行动作

EXECUTE 负责把当前候选交给 Harness 执行器，收集：

- 通过数、失败数、跳过数；
- 实际收集数和执行数；
- 失败用例名称和失败原因；
- 候选路径、执行模式、目标地址；
- OpenAPI 路径和契约 hash。

### VERIFY：验证证据是否足够可信

VERIFY 不只看“返回了 200”或“没有抛异常”，还要检查候选是否真的被执行以及证据等级是否足够：

- 候选数量大于 0；
- 收集数量等于候选数量；
- 实际执行数量大于 0；
- 失败数为 0；
- 至少有 1 条通过；
- 真实业务验证必须有 `verification_status=VERIFIED`。

VERIFY 结果写入：

```text
<project>/report/agent_flow/_verification.md
```

同时会汇总到：

```text
<project>/report/agent_flow/flow.json
```

`_verification.md` 会记录 `PASS / FAIL / UNVERIFIED / BLOCKED`、通过/失败/跳过数量、失败清单和证据索引。

## 5. 桩执行与真实 live 执行

### 5.1 默认桩执行

不提供 `--live-target` 时，流程使用本地桩客户端。桩执行的结果标记为：

```text
execution_mode=stub
verification_status=TEST_ONLY
```

桩只能验证候选结构和 Harness 执行链路，不能证明真实业务接口行为，也不能作为正式用例晋级证据。即使桩返回成功，流程也会因 `EVIDENCE_MISSING` 进入 `ABORTED`，避免把离线桩结果误报为业务验证通过。

### 5.2 真实 live 执行

真实执行必须同时提供：

- 明确且已授权的 `--live-target`；
- 本地 OpenAPI JSON/YAML 契约 `--openapi`。

安全约束包括：

- target 必须是绝对 `http(s)` URL；
- 不允许用户名、密码、query 或 fragment；
- 候选 method/path 必须存在于 OpenAPI；
- HTTP 重定向关闭，防止请求被转移到授权目标之外；
- 不应把真实凭证写入候选、日志或报告。

示例：

```powershell
uv run --locked ah agent loop 'E:\your-project' `
  --requirement '验证 GET /api/health 返回 200 且响应 status 为 ok' `
  --live-target 'http://localhost:8000' `
  --openapi 'E:\your-project\openapi.json' `
  --yes --json
```

只有 live 执行真实完成、候选完整收集、请求实际执行且所有断言通过时，才会得到可供后续审核的 `VERIFIED` 证据。

## 6. 失败、重试与中止

如果真实候选执行失败，流程会把本轮的失败摘要和失败用例名称加入下一轮 AuthorAgent prompt，再回到 AUTHOR 重新生成候选。默认最多重试 2 次。

以下情况不应通过重试掩盖：

- `ARCH_VIOLATION`：架构或候选契约违规；
- `ASSERTION_WEAKENED`：断言被削弱；
- `EVIDENCE_MISSING`：没有可信执行证据，例如只跑了桩；
- `AGENT_DEGRADED`：Agent 输出无效、被阻断或降级。

这些情况会直接中止并保留证据。测试失败在重试预算内回到 AUTHOR；超过预算后进入 `ABORTED`。

## 7. 人工审核与正式晋级

AgentFlow 的 `DONE` 只表示本轮候选流程完成，不表示候选已经进入正式用例库。正式晋级是一个独立的、必须由用户明确触发的操作。

晋级前的硬性条件：

1. 候选 `case.yaml` 位于当前项目的 `report/agent_flow/candidates/**`；
2. 候选 manifest 已通过校验；
3. `flow.json` 中存在与该候选路径匹配的 `VERIFIED` live 执行记录；
4. 候选执行完整且通过；
5. 候选不含明文凭证；
6. 正式 `data/` 中不存在同名用例；
7. 用户显式传入 `--approve`。

晋级命令：

```powershell
uv run --locked ah agent promote 'E:\your-project' `
  --candidate 'E:\your-project\report\agent_flow\candidates\attempt-1\case.yaml' `
  --approve `
  --reviewer '你的名字' `
  --json
```

晋级行为：

- 不覆盖已有正式用例；
- 原子复制到 `data/agent_promoted/`；
- 生成 `promotion_id`；
- 在 `report/agent_flow/promotions/` 写入晋级回执；
- 在 `audit.jsonl` 追加审计事件；
- 重复执行同一晋级时返回幂等结果，不重复写入。

因此，用户可以在审核阶段选择：

- **批准**：将候选加入受管控的正式用例目录；
- **不批准**：保留候选和报告作为证据，但不改变正式用例；
- **撤销**：使用 `ah agent revoke --approve` 将已晋级文件移到报告证据目录，不直接删除审计记录。

## 8. 推荐操作顺序

### 第一步：先跑离线结构链路

```powershell
$env:LLMOFF = '1'
uv run --locked ah agent loop 'E:\your-project' `
  --requirement '验证目标接口行为' `
  --stub --yes --json
```

此步骤用于检查分析产物、候选目录、schema 和门禁链路；结果属于 `TEST_ONLY`，不能晋级。

### 第二步：确认 OpenAPI 与 live 目标

确认以下三项：

- base URL 是已授权的测试环境；
- OpenAPI 文件对应当前服务版本；
- 需求描述包含具体接口和可验证的业务预期。

### 第三步：执行 live 候选验证

```powershell
Remove-Item Env:LLMOFF -ErrorAction SilentlyContinue
uv run --locked ah agent loop 'E:\your-project' `
  --requirement '验证 GET /api/health 返回 200 且响应 status 为 ok' `
  --live-target 'http://localhost:8000' `
  --openapi 'E:\your-project\openapi.json' `
  --yes --json
```

### 第四步：人工查看证据

重点查看：

```text
report/agent_flow/_analysis.md
report/agent_flow/_verification.md
report/agent_flow/flow.json
report/agent_flow/candidates/attempt-N/case.yaml
```

### 第五步：明确决定是否晋级

只有确认需求、断言、执行目标和验证证据都符合预期后，才执行 `ah agent promote --approve`。不批准不会影响已有正式用例。

## 9. 与正式回归的关系

候选晋级后，不建议立即扩大到全项目回归。应使用晋级回执中的 `promotion_id`，显式指定项目已有的 pytest 文件或目录做定向回归：

```powershell
uv run --locked ah agent regression 'E:\your-project' `
  --promotion-id 'prom-<16位十六进制>' `
  --target 'backend/tests/test_api.py' `
  --json
```

回归默认仍是 hermetic；只有明确传入 `--live` 才启用项目 pytest 入口的真实巡检开关。`--target` 必须由用户显式指定，工具不会自动扩大回归范围。

## 10. 交付物清单

| 产物 | 作用 |
|---|---|
| `report/agent_flow/_analysis.md` | AnalyzerAgent 的需求分析和授权边界 |
| `report/agent_flow/candidates/attempt-N/case.yaml` | 一轮隔离候选用例 |
| `report/agent_flow/candidates/attempt-N/manifest.json` | 候选校验状态和契约信息 |
| `report/agent_flow/_verification.md` | VERIFY 的结构化结论与证据索引 |
| `report/agent_flow/flow.json` | 完整状态机、重试、执行记录和最终原因 |
| `report/agent_flow/promotions/*.json` | 人工晋级或撤销回执 |
| `report/agent_flow/promotions/audit.jsonl` | 审计事件流水 |
| `data/agent_promoted/*.yaml` | 经过人工批准后受管控的正式用例 |

## 11. 一句话总结

```text
AnalyzerAgent 负责想清楚要测什么，
AnalysisArtifact 负责把计划交接清楚，
AuthorAgent 负责提出候选，
质量门禁负责阻止错误候选进入执行，
隔离目录负责保护正式用例，
EXECUTE 只跑本轮候选，
VERIFY 负责判断证据是否可信，
用户的 --approve 才是正式晋级的最后授权。
```
