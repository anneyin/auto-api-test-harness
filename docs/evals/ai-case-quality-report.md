# AI 生成接口用例质量评测报告

> **这是静态判定，未实际执行任何用例。** 判定脚本只读 YAML 和 OpenAPI 规范，不发任何请求。
> 报告里的 `weak_assertion` 是静态特征，**不能据此推断"运行时假绿"**。

## 结论速览

- **强接地两批（batch1 + batch2，40 条）：22.5%（9/40）断言过弱**；结构 40/40 可加载、0 条缺必填字段；路径/字段幻觉测到 0 条——这是在"规范的操作清单和响应字段都在生成上下文里"的强接地条件下得到的，**不代表真实场景**；另有 5 条（12.5%）判不了（`unknown`），原因是规范没定义错误响应体。
- **弱接地对照（batch3，20 条，只给 operationId + 一句话摘要）：路径幻觉按现有口径 25.0%（5/20），严格口径（标量响应上的断言字段也计幻觉）30.0%（6/20）**；另有 15.0%（3/20）判不了、20.0%（4/20）断言过弱（见第 5 节）。这批由同一个 agent 生成，而它在本会话里已经见过强接地规范，受上下文泄漏影响，仅作污染对照。
- **弱接地干净对照（batch4，20 条，全新会话 + `MiniMax-M3-Pro`，生成前未读仓库任何文件）：路径/字段幻觉 5.0%（1/20）、判不了 25.0%（5/20）、断言过弱 0.0%**；但原样落盘的 YAML 整批解析失败（1 处值含 `: ` 未加引号），只修这一处引号后才有可比数字。另有 9/20 = 45.0% 把路径模板占位符原样写进 `request.path`（框架只对 `${var}` 插值，占位符会被当作字面量），静态判定判 `ok`、真跑会请求字面量路径（见第 5 节）。

## 1. 目的

给「AI 生成的接口用例」做一次可复现的静态质量评测：回答"生成出来的用例在结构、路径/字段真实性、断言强度上各有多少问题"，并把判定规则固化成脚本，任何人重跑都得到同一份数字。

## 2. 来源与生成方式

| 项 | 内容 |
|---|---|
| 评测规范 | `docs/evals/petstore-openapi.json` —— Swagger Petstore v3（OpenAPI 3.0.4，13 条路径 / 19 个操作），公开规范，已入库，判定时不联网 |
| 接入方式 | `uv run --locked ah openapi petstore docs/evals/petstore-openapi.json` → `projects/petstore/data/petstore-openapi.yaml`（19 条最小用例） |
| 生成 prompt | `docs/evals/prompt.md`，两批逐字相同 |
| 生成者（batch1–batch3） | 本次执行评测的 coding agent（Qoder），未调用外部 LLM API（环境无 key） |
| 生成者（batch4） | 全新会话、模型 `MiniMax-M3-Pro`，生成前未读取仓库任何文件（含 `docs/evals/petstore-openapi.json`），输入只有 prompt 文本里的 operationId + 一句话摘要 |
| 候选用例（强接地） | `projects/petstore/ai_cases/batch1.yaml`（20 条）、`batch2.yaml`（20 条），共 40 条 |
| 候选用例（弱接地对照） | `projects/petstore/ai_cases/batch3.yaml`（20 条），prompt 为 `docs/evals/prompt-weak.md`（除「输入」一节和顶部说明行外，与 `prompt.md` 逐字相同） |
| 候选用例（弱接地干净对照） | `projects/petstore/ai_cases/batch4.yaml`（原样，整批 YAML 解析失败）、`batch4-repaired.yaml`（仅修第 154 行引号），共 20 条 |
| 判定脚本 | `scripts/eval_ai_cases.py`（标准库 + PyYAML，零网络） |
| 判定产物（强接地） | `docs/evals/ai-case-quality.json`、`docs/evals/ai-case-quality.md` |
| 判定产物（弱接地） | `docs/evals/ai-case-quality-batch3.json`、`docs/evals/ai-case-quality-batch3.md` |
| 判定产物（batch4） | `docs/evals/ai-case-quality-batch4.json`、`docs/evals/ai-case-quality-batch4.md`、`docs/evals/ai-case-quality-batch4-repaired.json`、`docs/evals/ai-case-quality-batch4-repaired.md` |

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

本节只统计强接地两批（batch1 + batch2，40 条）；弱接地 batch3 的数字见第 5 节。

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

9 条弱断言的 operation 分布（逐条核对）：5 条（5/9，55.6%）落在 200 响应没有 body schema 的操作上：`DELETE /pet/{petId}`（delete-pet）、`DELETE /store/order/{orderId}`（delete-order）、`GET /user/logout`（logout-user）、`PUT /user/{username}`（update-user）、`DELETE /user/{username}`（delete-user）；其余 4 条（4/9，44.4%）对应操作的 200 响应在规范里有 body schema：`GET /store/inventory` 2 条（get-store-inventory、get-inventory-shape）、`GET /user/login` 1 条（login-user，200 响应为 string）、`GET /pet/findByTags` 1 条（find-pets-by-tags-unknown，200 响应为 Pet 数组）。

## 5. 强接地 vs 弱接地对照

同一份判定脚本、同一套规则与指标定义，只有生成时的输入不同。

| 接地条件 | 批次 | 总数 | hallucinated | unknown | weak_assertion | needs_edit |
|---|---|---|---|---|---|---|
| 强（路径 + 响应字段都在输入里） | batch1 + batch2 | 40 | 0（0.0%） | 5（12.5%） | 9（22.5%） | 0 |
| 弱（只有 operationId + 一句话摘要） | batch3 | 20 | 5（25.0%） | 3（15.0%） | 4（20.0%） | 0 |
| 弱（只有 operationId + 一句话摘要） | batch4（原样，整批 YAML 解析失败） | 1 | 0 | 0 | 0 | 0 |
| 弱（只有 operationId + 一句话摘要） | batch4-repaired | 20 | 1（5.0%） | 5（25.0%） | 0（0.0%） | 0 |

batch3 的弱接地幻觉率有两个口径：**按现有口径 25.0%（5/20），严格口径（标量响应上的断言字段也计幻觉）30.0%（6/20）**。本轮按要求不改脚本和规则，表中记现有口径 25.0%。

弱接地的 5 条路径幻觉都是"operationId 里读不出来的层级"：`upload-pet-image` 写成 `/pet/10/upload`（真实是 `/pet/{petId}/uploadImage`）、`get-inventory` 写成 `/inventory`（真实是 `/store/inventory`）、`place-order` 写成 `/order`、`get-order-by-id` 与 `delete-order` 写成 `/order/1`（真实都在 `/store` 下）。pet 和 user 两组路径按 operationId 字面就能推对，所以没出幻觉。batch3 的推导规则写在 `batch3.yaml` 文件头，可复核。

两条读数提醒：

1. 两边的 unknown 比例接近（12.5% vs 15.0%），但成因不同：强接地是"规范没定义错误响应体"；弱接地是 `$[0].id` 打在对象响应上、以及登录/更新用户响应没有 body schema。
2. 25.0% 与 30.0% 的差别只来自一条：`login-user` 断言 `$.token`，而 `/user/login` 的 200 响应在规范里是标量（string），字段不可能存在；现有判定把它记 `ok`，严格口径应记 hallucinated。已核对：该口径不影响强接地两批（两批里没有断言字段落在标量响应上的用例）。

**batch4（弱接地，全新会话）**：生成环境为全新会话、模型 `MiniMax-M3-Pro`、生成前未读取仓库任何文件（含 `docs/evals/petstore-openapi.json` 规范文件），输入只有 prompt 文本里的 operationId + 一句话摘要。原样落盘的 `projects/petstore/ai_cases/batch4.yaml` 无法被 YAML 解析（第 154 行 `$.message: additionalMetadata: avatar` 的值含 `: ` 未加引号），脚本记 `total=1`、`valid=0`、`not_judged=1`（100.0%），其余标签均为 0（整批未判定）。为得到可比数字，另存 `projects/petstore/ai_cases/batch4-repaired.yaml`：**仅修 1 处引号，其余未改**（`git diff --no-index` 结果为 1 file changed, 1 insertion(+), 1 deletion(-)，差异只有第 154 行）。repaired 版 20/20 可加载、20 个用例名唯一，hallucinated 1（5.0%）、unknown 5（25.0%）、weak_assertion 0（0.0%）、needs_edit 0（0.0%）。

batch4-repaired 的判定细节（已逐条复核）：

- 唯一的幻觉是**字段级、路径正确**：`update_pet_with_form`（`POST /pet/{petId}`）断言 `$.code` / `$.type`，而该操作 200 响应 schema 是 `Pet`，没有这两个字段；同样断言 `$.code` / `$.type` 的 `upload_pet_image` 判 `ok`，因为它的 200 响应是 `ApiResponse`。batch3 的 5 条幻觉全是路径级，两批失败形态不同。
- 5 条 unknown：4 条是 DELETE 与 `PUT /user/{username}` 在规范里没有响应体 schema，1 条是 `/store/inventory` 的 200 响应为 `additionalProperties` 数值对象、判不了具体字段。
- 标量口径不影响 batch4：`login_user` 断言的是根 `$`（响应本身就是 string），严格口径下也不算字段幻觉。
- **静态判定看不见的一类问题**：9/20 = 45.0% 把路径模板占位符原样写进 `request.path`（`/pet/{petId}`、`/store/order/{orderId}`、`/user/{username}`），把具体值放进 `params`。框架只对 `${var}` 做插值，`HTTPClient` 直接 `base_url + path` 拼接、`params` 走 query，所以占位符会被当作字面量、这 9 条真跑会请求字面量路径；判定脚本按路径模板匹配只能记 `ok`。

## 6. 三个真实样本

### 6.1 干净的一条：`add-pet-basic`（batch1）

```yaml
- name: add-pet-basic
  request: {method: POST, path: /pet, json: {name: doggie, photoUrls: [...], status: available}}
  assert: {status_code: 200, jsonpath: {$.name: doggie}}
```

判定：`valid=true`、`path_check=ok`（`POST /pet` 在规范里）、`$.name` 在 200 响应 schema（`Pet`）里存在 → `hallucinated=false`、`weak_assertion=false`、`needs_edit=false`。

### 6.2 弱断言：`delete-pet`（batch1）

```yaml
- name: delete-pet
  request: {method: DELETE, path: /pet/10}
  assert: {status_code: 200}
```

判定：`weak_assertion=true`（只有状态码）、`path_check=ok`、`hallucinated=false`。成因是规范里 `DELETE /pet/{petId}` 的 200 响应没有 body schema，生成者没有可断言的字段——这是规范缺口，不完全是生成质量问题。

### 6.3 判不了：`get-pet-by-id-not-found`（batch1）

```yaml
- name: get-pet-by-id-not-found
  request: {method: GET, path: /pet/999999}
  assert: {status_code: 404, jsonpath: {$.type: error}}
```

判定：`path_check=ok`；`$.type` 记 `unknown`——规范里 `GET /pet/{petId}` 的 404 只有 `description`、没有响应体 schema。这条**不能算"已验证无幻觉"，只能算"判不了"**。

## 7. 局限

1. **静态判定，未执行**：没有发任何请求。期望值是否成立、状态码是否真能返回、参数是否合法，都没有验证；`weak_assertion` 是静态特征，不能推断运行时假绿。
2. **自评偏差**：生成者与判定脚本作者是同一个 agent；生成时规范的操作清单和响应字段都在上下文里（强接地），不代表"模型只看部分规范"的真实场景。
3. **样本量小**：单一规范（19 个操作）、4 批共 80 条（强 40 + 污染弱 20 + 干净弱 20）、两个生成者（Qoder agent 与 `MiniMax-M3-Pro`），统计意义有限；batch1/batch2 的 unknown 1 vs 4 更可能来自用例选择，不是稳定性结论。
4. **字段判定范围有限**：只查 jsonpath 的字段路径是否存在；不校验期望值、不校验 params/body 是否符合 schema、不校验状态码是否在规范里声明，也不校验 `request.path` 里的模板占位符是否被替换（batch4 有 9/20 = 45.0%，占位符会被当作字面量，静态仍判 `ok`）。
5. **unknown 的性质**：强接地的 5 条 unknown 都是"规范没定义错误响应体"，不是已确认的幻觉，因此没有计入 `hallucinated`。
6. **弱接地对照的污染与干净对照**：batch3 由同一个 agent 生成，而该 agent 在本会话里已经见过强接地规范（路径与响应字段），受上下文泄漏影响，25.0% 仅作污染对照；batch4 是干净对照（全新会话、`MiniMax-M3-Pro`、未读仓库），路径/字段幻觉只有 5.0%（1/20），unknown 升到 25.0%（5/20）。两批失败形态也不同（batch3 路径级、batch4 字段级），各 20 条，不足以把差异归因到模型本身。
7. **标量响应的字段判定偏宽**：响应根是标量（string / integer 等）时，现有判定把单段 jsonpath 记为 `ok`（batch3 的 `login-user` 断言 `$.token`，而 `/user/login` 的 200 响应是 string）。本轮按要求未改脚本，影响已在第 5 节注明；强接地两批不受影响。

## 8. 结论

- 污染对照中观察到：同一套判定下，路径/字段幻觉从强接地的 0.0%（0/40）到弱接地 batch3 的 25.0%（5/20）（严格口径 30.0%，6/20），unknown 从 12.5% 到 15.0%；但 batch3 由已见过强接地规范的同一个 agent 生成，受上下文泄漏影响，不可归因于接地条件（见第 7 节局限 6）。
- 断言强度：强接地 9 条（22.5%）只有状态码，其中 5 条（5/9，55.6%）落在规范本身没有响应体 schema 的操作上（`DELETE /pet/{petId}`、`DELETE /store/order/{orderId}`、`GET /user/logout`、`PUT /user/{username}`、`DELETE /user/{username}`），其余 4 条（4/9，44.4%）对应 200 响应在规范里有 body schema。改进方向是补规范里的错误响应体，或允许对这类操作用 header / schema 断言。
- 结构层面：强接地 40/40 可加载，0 条缺必填字段；弱接地 20/20 同样可加载。
- 真实性（强接地两批）：本次测到 0 条路径/字段幻觉，但这是强接地条件（规范的操作清单和响应字段都在生成上下文里）下的结果，不代表真实场景；另有 5 条（12.5%）因规范缺错误响应体而判不了，不能说"已验证无幻觉"。
- 干净弱接地对照（batch4）：路径/字段幻觉 5.0%（1/20），低于被污染的 batch3 的 25.0%（5/20），但各 20 条不具统计意义；原样 YAML 整批不可解析、unknown 25.0%（5/20）、9/20 = 45.0% 把路径占位符原样写进 `request.path`（占位符会被当作字面量）——静态判定只能判到"结构与字段"这一层。
- 这份报告只能说明"静态上长什么样"；要谈执行结果必须真跑用例。
