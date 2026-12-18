# AI 用例质量判定结果

- 规范：`docs/evals/petstore-openapi.json`（19 个操作）
- 候选文件：`projects/petstore/ai_cases/batch4.yaml`
- 总条数：1

## 汇总

| 标签 | 条数 | 占比 |
|---|---|---|
| valid（YAML 可加载） | 0 | 0.0% |
| hallucinated（路径/字段不在规范） | 0 | 0.0% |
| hallucinated = unknown（判不了） | 0 | 0.0% |
| weak_assertion（只有状态码或空断言） | 0 | 0.0% |
| needs_edit（缺必填字段） | 0 | 0.0% |
| not_judged（文件加载失败，未判定） | 1 | 100.0% |

## 逐条明细

| 文件 | # | 用例名 | valid | hallucinated | weak | needs_edit | 路径 | 断言字段 |
|---|---|---|---|---|---|---|---|---|
| projects\petstore\ai_cases\batch4.yaml | 0 | - | False | None | None | None | unknown | - |
