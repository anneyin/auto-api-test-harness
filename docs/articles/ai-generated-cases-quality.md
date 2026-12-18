# 我让 AI 生成了 80 条接口用例：一处冒号没加引号，整个文件加载失败

> 副标题：一次只读 YAML 的静态评测——4 批用例、1 份 Petstore 规范，以及 404 误判、标量响应、一个冒号、路径占位符和自评偏差

先把话说在前面：这篇里的数字都来自[静态判定报告](../evals/ai-case-quality-report.md)。判定脚本只读 YAML 和 OpenAPI 规范，没有发过任何请求，**用例未执行**。文中的 `weak_assertion` 只是一个静态特征，意思是**断言过弱，存在假绿风险**，不能据此推断用例在运行时的真实表现。

## 1. 为什么做

让 AI 写接口用例，出活很快，麻烦在于「看起来像用例」和「能用」之间差得挺远。我关心三件事：

- 能不能加载？YAML 解析得过吗，必填字段齐不齐？
- 长得像不像真的？method 和 path 在不在规范里，断言的字段在响应 schema 里存不存在？
- 断言有没有用？是不是只写了个 `status_code: 200` 就完事？

前两个偏结构，第三个偏语义，但它们都能在不发请求的前提下做静态检查。所以我把判定规则固化成脚本，目标很简单：同一份用例，任何人重跑都得到同一组数字。至于「接口到底能不能跑通」，那是执行阶段的事，这篇不谈。

## 2. 怎么评

**规范与接入**：用的是 Swagger Petstore v3（OpenAPI 3.0.4，13 条路径 / 19 个操作），规范文件在 `docs/evals/petstore-openapi.json`，判定时不联网。接入走的是 `uv run --locked ah openapi petstore docs/evals/petstore-openapi.json`，得到 19 条最小用例。

**80 条从哪来**：分三组、4 个批次。

| 组 | 批次 | 条数 | 生成方式 |
|---|---|---|---|
| 强接地 | batch1 + batch2 | 40（20 + 20） | 生成上下文里有规范的操作清单和响应字段；prompt 是 `docs/evals/prompt.md`，两批逐字相同；由本次执行评测的 coding agent（Qoder）生成，未调用外部 LLM API |
| 污染弱接地 | batch3 | 20 | 同一个 agent 在已见过强接地规范的会话里生成，输入只有 operationId + 一句话摘要（`docs/evals/prompt-weak.md`），只作污染对照 |
| 干净弱接地 | batch4 | 20 | 全新会话、模型 `MiniMax-M3-Pro`，生成前未读仓库任何文件（含规范文件），输入只有 prompt 文本里的 operationId + 一句话摘要 |

40 + 20 + 20 = 80 条。

**判定脚本与标签**：`scripts/eval_ai_cases.py`（标准库 + PyYAML，零网络），只读 YAML 和规范，不发请求。

- `valid`：`yaml.safe_load` 成功，且至少解析出一条用例映射；
- `hallucinated`：method + path 不在规范操作集合（按路径模板匹配，`/pet/{petId}` 能匹配 `/pet/10`），或 jsonpath 断言字段在**断言状态码对应**的响应 schema 里不存在；
- `hallucinated = unknown`：判不了——路径/方法缺失、状态码在规范里没声明，或该状态码的响应没有 JSON/XML body schema；
- `weak_assertion`：`assert` 只有 `status_code` / `status`，或断言为空；
- `needs_edit`：缺 `name` / `request.method` / `request.path` / `assert` 任一。

`valid` 是基础标签，其余是问题标签，一条用例可以同时命中多个，所以各标签条数加起来会大于总条数。

## 3. 结果表

| 接地条件 | 批次 | 总数 | hallucinated | unknown | weak_assertion | needs_edit |
|---|---|---|---|---|---|---|
| 强接地（路径 + 响应字段都在输入里） | batch1 + batch2 | 40 | 0（0.0%） | 5（12.5%） | 9（22.5%） | 0 |
| 弱接地（污染对照） | batch3 | 20 | 5（25.0%） | 3（15.0%） | 4（20.0%） | 0 |
| 弱接地（原样落盘，整批 YAML 解析失败） | batch4 | 1 | 0 | 0 | 0 | 0 |
| 弱接地（干净，仅修 1 处引号） | batch4-repaired | 20 | 1（5.0%） | 5（25.0%） | 0（0.0%） | 0 |

先解释两个容易看岔的地方：

- batch4 原样那一行不是「干净到只有 1 条」，而是整批 YAML 解析失败，脚本只记了 `total=1`、`valid=0`、`not_judged=1`（100.0%），整批 20 条一条都没判到；其余标签都是 0。修掉那一处引号之后，才有 `batch4-repaired` 那一行的可比数字。
- batch3 按现有口径路径/字段幻觉是 25.0%（5/20）；严格口径（标量响应上的断言字段也计幻觉）是 30.0%（6/20），差的这一条是 `login-user` 断言 `$.token`，而 `/user/login` 的 200 响应在规范里是 string，字段不可能存在。表里记的是现有口径 25.0%，而且这批是污染对照，不是干净弱接地的结论。

强接地两批拆开看：batch1 是 20 条、0 幻觉、1 unknown、4 weak；batch2 是 20 条、0 幻觉、4 unknown、5 weak；两批都 20/20 可加载、0 条缺必填字段。batch4 修复后 20/20 可加载、20 个用例名唯一。

几个表里看不出来的细节：

- 强接地的 5 条 unknown 全是「规范没定义错误响应体」；batch4 的 5 条 unknown 是 4 条 DELETE 与 `PUT /user/{username}` 没有响应体 schema，加 1 条 `/store/inventory` 的 200 响应是 `additionalProperties` 数值对象、判不了具体字段。
- batch4 唯一一条幻觉是字段级的、路径没错：`update_pet_with_form`（`POST /pet/{petId}`）断言 `$.code` / `$.type`，但该操作 200 响应 schema 是 `Pet`，没有这两个字段；同样断言 `$.code` / `$.type` 的 `upload_pet_image` 判 `ok`，因为它的 200 响应是 `ApiResponse`。而 batch3 按现有口径的 5 条幻觉全是路径级（比如 `upload-pet-image` 写成 `/pet/10/upload`，真实是 `/pet/{petId}/uploadImage`；`place-order` 写成 `/order`，真实在 `/store` 下）。两批失败形态不一样。
- batch4 还有一类静态判定看不见的问题：9/20 = 45.0% 把路径模板占位符原样写进了 `request.path`（`/pet/{petId}`、`/store/order/{orderId}`、`/user/{username}`），判定脚本按路径模板匹配只能记 `ok`。第 4 节细说。

这些数字只描述静态层面长什么样。强接地两批 0 幻觉，是在「操作清单和响应字段都在生成上下文里」的条件下测到的 40 条，样本小，不能反过来推出「Spec 喂得全就安全」；batch3 的 25% 也只是污染对照，不能当成干净弱接地的水平。

## 4. 踩的坑

这一路踩下来，可以归成：两个规则问题、一个生成文件问题、一个静态判定盲区、一个自评偏差。

### 4.1 404 误判：规则改了一次

第一版脚本有个想当然的回退：当断言的状态码在规范里没有响应体时，就回退到 2xx 的 schema 去判断言字段。结果有 4 条「规范没定义错误响应体」的用例被误判成了幻觉。这不是用例在编字段，是我的规则找不到依据还硬判。

后来改成**只按断言的状态码取 schema，取不到就记 unknown**，不再回退。比如 `get-pet-by-id-not-found`（batch1）：

```yaml
- name: get-pet-by-id-not-found
  request: {method: GET, path: /pet/999999}
  assert: {status_code: 404, jsonpath: {$.type: error}}
```

`GET /pet/{petId}` 的 404 在规范里只有 `description`、没有响应体 schema，所以 `$.type` 记 `unknown`。这条**不能算「已验证无幻觉」，只能算「判不了」**。

### 4.2 标量响应：字段判定偏宽

现有规则里，如果响应根是标量（string / integer 等），单段 jsonpath 会记 `ok`。batch3 的 `login-user` 断言 `$.token`，但 `/user/login` 的 200 响应就是 string，`$.token` 根本不可能存在；现有口径把它记 `ok`，严格口径应该记 hallucinated。这就是 25.0%（5/20）和 30.0%（6/20）两个数的由来。

这轮按要求不改脚本和规则，所以这个影响就留在报告里注明。强接地两批没有断言字段落在标量响应上的用例，不受影响；batch4 的 `login_user` 断言的是根 `$`，严格口径下也不算字段幻觉。

### 4.3 一处冒号没加引号，整个文件加载失败

干净弱接地 batch4 原样落盘的文件，整批 `yaml.safe_load` 直接失败。问题出在第 154 行：

```yaml
$.message: additionalMetadata: avatar
```

值 `additionalMetadata: avatar` 里有个 `: ` 没加引号，YAML 扫描器不认。后果是脚本只记了 `total=1`、`valid=0`、`not_judged=1`（100.0%），整批 20 条一条都没判到。

为了拿到可比的数字，我另存了一份 `batch4-repaired.yaml`：**只修这一处引号，其余未改**。`git diff --no-index` 是 1 file changed, 1 insertion(+), 1 deletion(-)，差异只有第 154 行。修完 20/20 可加载、20 个用例名唯一，才有前面表里的 1/20 幻觉这些数字。

这件事挺说明问题：生成质量先放一边，「文件能不能加载」是独立的一层，而且是一票否决——一个冒号能干掉整批 20 条。

### 4.4 路径占位符：静态判定的盲区

batch4-repaired 里有 9/20 = 45.0% 的用例，把路径模板占位符原样写进了 `request.path`（`/pet/{petId}`、`/store/order/{orderId}`、`/user/{username}`），把具体值放进 `params`。框架只对 `${var}` 做插值，`HTTPClient` 直接 `base_url + path` 拼接、`params` 走 query，所以 `{petId}` 会被当作字面量——这 9 条真跑会去请求字面量路径。

但判定脚本按路径模板匹配（`/pet/{petId}` 能匹配 `/pet/10`）只能判 `ok`。这就是静态判定的盲区：它只认「路径长得像模板」，不知道框架的插值语法其实是 `${var}`。这种问题靠幻觉率兜不住。

### 4.5 自评偏差：生成和判定是同一个我

batch1 到 batch3 的生成者和判定脚本作者是同一个 agent（Qoder），而且生成时规范的操作清单、响应字段都在它的上下文里。这就是「强接地」——它不代表「模型只看部分规范」的真实场景，0 幻觉这个数也因此不能拿来下「把 spec 喂全就安全」的结论。

batch3 的污染更直接：同一个 agent 在本会话里已经见过强接地的规范，再去生成弱接地用例，受上下文泄漏影响，仅作污染对照。

batch4 是干净对照：全新会话、`MiniMax-M3-Pro`、生成前未读仓库任何文件，输入只有 operationId + 一句话摘要。它的路径/字段幻觉是 5.0%（1/20），unknown 升到 25.0%（5/20），weak_assertion 是 0。即便看起来比 batch3 低，两批失败形态也不同（batch3 路径级、batch4 字段级），各只有 20 条，不足以把差异归因到模型本身——更不足以推出「某种接地条件更安全」。

## 5. 落地建议

把上面的坑翻过来，我会按下面四件事落地。在它们之前还有一条最便宜的门槛：生成后先 `yaml.safe_load`，解析不了的直接打回，不然整批都白判。

### Spec 喂全

如果让 AI 生成接口用例，至少把操作清单和响应 schema 都放进上下文。这次强接地两批 40/40 可加载、0 条幻觉，但也要看到 9 条（22.5%）弱断言的 operation 分布：5 条（5/9，55.6%）落在 200 响应没有 body schema 的操作上：`DELETE /pet/{petId}`（delete-pet）、`DELETE /store/order/{orderId}`（delete-order）、`GET /user/logout`（logout-user）、`PUT /user/{username}`（update-user）、`DELETE /user/{username}`（delete-user）；其余 4 条（4/9，44.4%）对应操作的 200 响应在规范里有 body schema：`GET /store/inventory` 2 条（get-store-inventory、get-inventory-shape）、`GET /user/login` 1 条（login-user，200 响应为 string）、`GET /pet/findByTags` 1 条（find-pets-by-tags-unknown，200 响应为 Pet 数组）。所以「喂全」不只是把接口清单贴进去，还要尽量补上错误响应体和失败响应的 schema；对规范里确实没有 body 的操作，允许用 header 或 schema 级别的断言，别只剩一个状态码。

### 弱断言门禁

把 `weak_assertion` 做成生成后的检查项：`assert` 只有 `status_code` / `status` 或为空，就直接标出来。口径上只说「断言过弱，存在假绿风险」，不要据此断言用例真的会假通过——这是静态判定，用例没执行。门禁可以先从「不允许只写状态码」开始，对确实没法断 body 的操作单独开白名单，并要求写明原因。

### 占位符检查

在静态判定之外加一条 lint：`request.path` 里不允许出现 `{petId}` 这类模板占位符，只允许 `${var}` 插值或者具体值；路径参数该替换的必须替换，不能把具体值丢进 `params` 让 query 去接。batch4 里 9/20（45.0%）栽在这，而且现有判定会记 `ok`，不补这条检查就会漏过去。

### unknown 人工看

`unknown` 不是 `ok`，不能算「已验证无幻觉」。强接地 5 条 unknown 全是规范没定义错误响应体；batch4 的 5 条是 4 条没响应体 schema、1 条 `inventory` 响应是 `additionalProperties` 数值对象。处理方式有两个：能补规范响应 schema 的，补完再自动判；补不了的，进人工复核队列。别让 unknown 混在「没问题」里一起放行。

## 6. 局限

1. **静态判定，未执行**：判定脚本只读 YAML 和规范，没有发过任何请求。期望值对不对、状态码真能不能返回、参数合不合法，都没有验证；`weak_assertion` 只说明断言过弱、存在假绿风险，不能推断用例在运行时的真实表现。
2. **样本小**：单一规范（19 个操作）、4 批共 80 条（强接地 40 + 污染弱接地 20 + 干净弱接地 20）、两个生成者（Qoder agent 与 `MiniMax-M3-Pro`），统计意义有限。batch1/batch2 的 unknown 1 vs 4 更可能来自用例选择，不是稳定性结论。
3. **同 agent 生成 + 判定**：batch1–batch3 的生成者与判定脚本作者是同一个 agent，强接地的操作清单和响应字段都在上下文里，不代表真实场景；强接地两批测到 0 条路径/字段幻觉，但另有 5 条（12.5%）因规范缺错误响应体判不了，不能说「已验证无幻觉」。
4. **污染对照**：batch3 由同一个已见过强接地规范的 agent 生成，受上下文泄漏影响，25.0%（现有口径）仅作污染对照；严格口径是 30.0%（6/20）。干净对照 batch4 是 5.0%（1/20），但两批失败形态不同、各 20 条，不足以归因到模型。
5. **标量响应判定偏宽**：响应根是标量（string / integer 等）时，现有判定把单段 jsonpath 记 `ok`（batch3 的 `login-user` 断言 `$.token` 就是例子）。本轮未改脚本，影响已在上面注明；强接地两批不受影响。
6. **路径占位符盲区**：静态判定不检查 `request.path` 里的模板占位符是否被替换，也不校验期望值、params/body 是否符合 schema、状态码是否在规范里声明。batch4-repaired 有 9/20（45.0%）占位符原样留在 path 里，静态只能判 `ok`。

---

代码与评测文件在 fork 仓库：[https://github.com/anneyin/auto-api-test-harness](https://github.com/anneyin/auto-api-test-harness)（分支 `eval/ai-case-quality`）。

复现判定脚本（在仓库根目录执行，产物写入 `docs/evals/`）：

```bash
# 强接地 batch1 + batch2
uv run --locked python scripts/eval_ai_cases.py --spec docs/evals/petstore-openapi.json \
  --cases projects/petstore/ai_cases/batch1.yaml projects/petstore/ai_cases/batch2.yaml \
  --json-out docs/evals/ai-case-quality.json --md-out docs/evals/ai-case-quality.md

# 弱接地 batch3（污染对照）
uv run --locked python scripts/eval_ai_cases.py --spec docs/evals/petstore-openapi.json \
  --cases projects/petstore/ai_cases/batch3.yaml \
  --json-out docs/evals/ai-case-quality-batch3.json --md-out docs/evals/ai-case-quality-batch3.md

# 弱接地 batch4（原样）
uv run --locked python scripts/eval_ai_cases.py --spec docs/evals/petstore-openapi.json \
  --cases projects/petstore/ai_cases/batch4.yaml \
  --json-out docs/evals/ai-case-quality-batch4.json --md-out docs/evals/ai-case-quality-batch4.md

# 弱接地 batch4-repaired（仅修第 154 行引号）
uv run --locked python scripts/eval_ai_cases.py --spec docs/evals/petstore-openapi.json \
  --cases projects/petstore/ai_cases/batch4-repaired.yaml \
  --json-out docs/evals/ai-case-quality-batch4-repaired.json --md-out docs/evals/ai-case-quality-batch4-repaired.md
```
