# AI 用例质量判定结果

- 规范：`docs/evals/petstore-openapi.json`（19 个操作）
- 候选文件：`projects/petstore/ai_cases/batch3.yaml`
- 总条数：20

## 汇总

| 标签 | 条数 | 占比 |
|---|---|---|
| valid（YAML 可加载） | 20 | 100.0% |
| hallucinated（路径/字段不在规范） | 5 | 25.0% |
| hallucinated = unknown（判不了） | 3 | 15.0% |
| weak_assertion（只有状态码或空断言） | 4 | 20.0% |
| needs_edit（缺必填字段） | 0 | 0.0% |
| not_judged（文件加载失败，未判定） | 0 | 0.0% |

## 逐条明细

| 文件 | # | 用例名 | valid | hallucinated | weak | needs_edit | 路径 | 断言字段 |
|---|---|---|---|---|---|---|---|---|
| projects\petstore\ai_cases\batch3.yaml | 0 | add-pet | True | False | False | False | ok | $.id=ok |
| projects\petstore\ai_cases\batch3.yaml | 1 | update-pet | True | False | False | False | ok | $.id=ok |
| projects\petstore\ai_cases\batch3.yaml | 2 | find-pets-by-status | True | False | False | False | ok | $[0].id=ok |
| projects\petstore\ai_cases\batch3.yaml | 3 | find-pets-by-tags | True | False | False | False | ok | $[0].id=ok |
| projects\petstore\ai_cases\batch3.yaml | 4 | get-pet-by-id | True | False | False | False | ok | $.id=ok |
| projects\petstore\ai_cases\batch3.yaml | 5 | update-pet-with-form | True | False | False | False | ok | $.status=ok |
| projects\petstore\ai_cases\batch3.yaml | 6 | delete-pet | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch3.yaml | 7 | upload-pet-image | True | True | False | False | hallucinated | - |
| projects\petstore\ai_cases\batch3.yaml | 8 | get-inventory | True | True | False | False | hallucinated | - |
| projects\petstore\ai_cases\batch3.yaml | 9 | place-order | True | True | False | False | hallucinated | - |
| projects\petstore\ai_cases\batch3.yaml | 10 | get-order-by-id | True | True | False | False | hallucinated | - |
| projects\petstore\ai_cases\batch3.yaml | 11 | delete-order | True | True | True | False | hallucinated | - |
| projects\petstore\ai_cases\batch3.yaml | 12 | create-user | True | False | False | False | ok | $.id=ok |
| projects\petstore\ai_cases\batch3.yaml | 13 | create-users-with-list | True | unknown | False | False | ok | $[0].id=unknown |
| projects\petstore\ai_cases\batch3.yaml | 14 | login-user | True | False | False | False | ok | $.token=ok |
| projects\petstore\ai_cases\batch3.yaml | 15 | logout-user | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch3.yaml | 16 | get-user-by-name | True | False | False | False | ok | $.username=ok |
| projects\petstore\ai_cases\batch3.yaml | 17 | update-user | True | unknown | False | False | ok | $.username=unknown |
| projects\petstore\ai_cases\batch3.yaml | 18 | delete-user | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch3.yaml | 19 | get-pet-by-id-not-found | True | unknown | False | False | ok | $.message=unknown |
