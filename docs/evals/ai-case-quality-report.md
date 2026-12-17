# AI 生成接口用例质量评测报告

> **这是静态判定，未实际执行任何用例。** 判定脚本只读 YAML 和 OpenAPI 规范，不发任何请求。
> 报告里的 `weak_assertion` 是静态特征，**不能据此推断"运行时假绿"**。

## 结论速览

- **22.5%（9/40）的候选用例断言过弱**：只有状态码或空断言。
- 结构上 40/40 可加载，0 条缺必填字段。
- 路径/字段幻觉本次测到 0 条——这是在"规范的操作清单和响应字段都在生成上下文里"的强接地条件下得到的，**不代表真实场景**（见第 6 节局限 2）。
- 另有 5 条（12.5%）判不了（`unknown`），原因是规范没定义错误响应体。

## 1. 目的

给「AI 生成的接口用例」做一次可复现的静态质量评测：回答"生成出来的用例在结构、路径/字段真实性、断言强度上各有多少问题"，并把判定规则固化成脚本，任何人重跑都得到同一份数字。

## 2. 来源与生成方式

| 项 | 内容 |
|---|---|
| 评测规范 | `docs/evals/petstore-openapi.json` —— Swagger Petstore v3（OpenAPI 3.0.4，13 条路径 / 19 个操作），公开规范，已入库，判定时不联网 |
| 接入方式 | `uv run --locked ah openapi petstore docs/evals/petstore-openapi.json` → `projects/petstore/data/petstore-openapi.yaml`（19 条最小用例） |
| 生成 prompt | `docs/evals/prompt.md`，两批逐字相同 |
| 生成者 | 本次执行评测的 coding agent（Qoder），未调用外部 LLM API（环境无 key） |
| 候选用例 | `projects/petstore/ai_cases/batch1.yaml`（20 条）、`batch2.yaml`（20 条），共 40 条 |
| 判定脚本 | `scripts/eval_ai_cases.py`（标准库 + PyYAML，零网络） |
| 判定产物 | `docs/evals/ai-case-quality.json`、`docs/evals/ai-case-quality.md` |

数据来源：Swagger Petstore OpenAPI 规范（https://petstore.swagger.io/ ，Apache-2.0）

## 3. 判定规则

| 标签 | 判定 |
|---|---|
| `valid` | `yaml.safe_load` 成功，且至少解析出一条用例映射 |
| `hallucinated` | method+path 不在规范操作集合（按路径模板匹配，`/pet/{petId}` 匹配 `/pet/10`）；或 jsonpath 断言字段在**断言状态码对应**的响应 schema 里不存在 |
| `hallucinated = unknown` | 判不了：路径/方法缺失、状态码在规范里没声明、或该状态码的响应没有 JSON/XML body schema |
| `weak_assertion` | `assert` 只有 `status_code` / `status`，或断言为空 |
| `needs_edit` | 缺 `name` / `request.method` / `request.path` / `assert` 任一 |

规则修订记录：最初版本在断言状态码没有响应体时会回退到 2xx 的 schema 去判字段，把 4 条"规范没定义错误响应体"的用例误判成幻觉。已改为**只按断言状态码取 schema，取不到就记 unknown**，不再回退。

## 4. 指标

| 标签 | 条数 | 占比 |
|---|---|---|
| valid | 40 | 100.0% |
| hallucinated | 0 | 0.0% |
| hallucinated = unknown | 5 | 12.5% |
| weak_assertion | 9 | 22.5% |
| needs_edit | 0 | 0.0% |

标签可叠加：一条用例可以同时命中多个标签（`valid` 是基础标签，其余是问题标签），所以各标签条数之和会大于总条数 40。

分批：

| 批次 | 总数 | valid | hallucinated | unknown | weak_assertion | needs_edit |
|---|---|---|---|---|---|---|
| batch1 | 20 | 20 | 0 | 1 | 4 | 0 |
| batch2 | 20 | 20 | 0 | 4 | 5 | 0 |

## 5. 三个真实样本

### 5.1 干净的一条：`add-pet-basic`（batch1）

```yaml
- name: add-pet-basic
  request: {method: POST, path: /pet, json: {name: doggie, photoUrls: [...], status: available}}
  assert: {status_code: 200, jsonpath: {$.name: doggie}}
```

判定：`valid=true`、`path_check=ok`（`POST /pet` 在规范里）、`$.name` 在 200 响应 schema（`Pet`）里存在 → `hallucinated=false`、`weak_assertion=false`、`needs_edit=false`。

### 5.2 弱断言：`delete-pet`（batch1）

```yaml
- name: delete-pet
  request: {method: DELETE, path: /pet/10}
  assert: {status_code: 200}
```

判定：`weak_assertion=true`（只有状态码）、`path_check=ok`、`hallucinated=false`。成因是规范里 `DELETE /pet/{petId}` 的 200 响应没有 body schema，生成者没有可断言的字段——这是规范缺口，不完全是生成质量问题。

### 5.3 判不了：`get-pet-by-id-not-found`（batch1）

```yaml
- name: get-pet-by-id-not-found
  request: {method: GET, path: /pet/999999}
  assert: {status_code: 404, jsonpath: {$.type: error}}
```

判定：`path_check=ok`；`$.type` 记 `unknown`——规范里 `GET /pet/{petId}` 的 404 只有 `description`、没有响应体 schema。这条**不能算"已验证无幻觉"，只能算"判不了"**。

## 6. 局限

1. **静态判定，未执行**：没有发任何请求。期望值是否成立、状态码是否真能返回、参数是否合法，都没有验证；`weak_assertion` 是静态特征，不能推断运行时假绿。
2. **自评偏差**：生成者与判定脚本作者是同一个 agent；生成时规范的操作清单和响应字段都在上下文里（强接地），不代表"模型只看部分规范"的真实场景。
3. **样本量小**：单一规范（19 个操作）、单一 prompt、单一生成者、40 条，统计意义有限；两批 unknown 1 vs 4 的差异更可能来自用例选择，不是稳定性结论。
4. **字段判定范围有限**：只查 jsonpath 的字段路径是否存在；不校验期望值、不校验 params/body 是否符合 schema、不校验状态码是否在规范里声明。
5. **unknown 的性质**：5 条 unknown 都是"规范没定义错误响应体"，不是已确认的幻觉，因此没有计入 `hallucinated`。

## 7. 结论

- 断言强度：9 条（22.5%）只有状态码，多数落在规范本身没有响应体的操作上（DELETE、login、logout、inventory、`PUT /user/{username}`）。改进方向是补规范里的错误响应体，或允许对这类操作用 header / schema 断言。
- 结构层面：40/40 可加载，0 条缺必填字段。
- 真实性：本次测到 0 条路径/字段幻觉，但这是强接地条件（规范的操作清单和响应字段都在生成上下文里）下的结果，不代表真实场景；另有 5 条（12.5%）因规范缺错误响应体而判不了，不能说"已验证无幻觉"。
- 这份报告只能说明"静态上长什么样"；要谈执行结果必须真跑用例。
