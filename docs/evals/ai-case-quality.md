# AI 用例质量判定结果

- 规范：`docs/evals/petstore-openapi.json`（19 个操作）
- 候选文件：`projects/petstore/ai_cases/batch1.yaml`, `projects/petstore/ai_cases/batch2.yaml`
- 总条数：40

## 汇总

| 标签 | 条数 | 占比 |
|---|---|---|
| valid（YAML 可加载） | 40 | 100.0% |
| hallucinated（路径/字段不在规范） | 0 | 0.0% |
| hallucinated = unknown（判不了） | 5 | 12.5% |
| weak_assertion（只有状态码或空断言） | 9 | 22.5% |
| needs_edit（缺必填字段） | 0 | 0.0% |
| not_judged（文件加载失败，未判定） | 0 | 0.0% |

## 逐条明细

| 文件 | # | 用例名 | valid | hallucinated | weak | needs_edit | 路径 | 断言字段 |
|---|---|---|---|---|---|---|---|---|
| projects\petstore\ai_cases\batch1.yaml | 0 | add-pet-basic | True | False | False | False | ok | $.name=ok |
| projects\petstore\ai_cases\batch1.yaml | 1 | add-pet-with-category | True | False | False | False | ok | $.status=ok |
| projects\petstore\ai_cases\batch1.yaml | 2 | add-pet-with-tags | True | False | False | False | ok | $.tags[0].name=ok |
| projects\petstore\ai_cases\batch1.yaml | 3 | update-pet-basic | True | False | False | False | ok | $.id=ok |
| projects\petstore\ai_cases\batch1.yaml | 4 | update-pet-status-sold | True | False | False | False | ok | $.status=ok |
| projects\petstore\ai_cases\batch1.yaml | 5 | get-pet-by-id | True | False | False | False | ok | $.name=ok |
| projects\petstore\ai_cases\batch1.yaml | 6 | get-pet-by-id-not-found | True | unknown | False | False | ok | $.type=unknown |
| projects\petstore\ai_cases\batch1.yaml | 7 | find-pets-by-status-available | True | False | False | False | ok | $[0].status=ok |
| projects\petstore\ai_cases\batch1.yaml | 8 | find-pets-by-status-sold | True | False | False | False | ok | $[0].status=ok |
| projects\petstore\ai_cases\batch1.yaml | 9 | find-pets-by-tags | True | False | False | False | ok | $[0].name=ok |
| projects\petstore\ai_cases\batch1.yaml | 10 | update-pet-with-form | True | False | False | False | ok | $.status=ok |
| projects\petstore\ai_cases\batch1.yaml | 11 | delete-pet | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch1.yaml | 12 | upload-pet-image | True | False | False | False | ok | $.code=ok |
| projects\petstore\ai_cases\batch1.yaml | 13 | get-store-inventory | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch1.yaml | 14 | place-order | True | False | False | False | ok | $.status=ok |
| projects\petstore\ai_cases\batch1.yaml | 15 | get-order-by-id | True | False | False | False | ok | $.id=ok |
| projects\petstore\ai_cases\batch1.yaml | 16 | delete-order | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch1.yaml | 17 | create-user | True | False | False | False | ok | $.username=ok |
| projects\petstore\ai_cases\batch1.yaml | 18 | login-user | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch1.yaml | 19 | get-user-by-name | True | False | False | False | ok | $.username=ok |
| projects\petstore\ai_cases\batch2.yaml | 0 | add-pet-minimal | True | False | False | False | ok | $.name=ok |
| projects\petstore\ai_cases\batch2.yaml | 1 | add-pet-status-pending | True | False | False | False | ok | $.status=ok |
| projects\petstore\ai_cases\batch2.yaml | 2 | update-pet-category | True | False | False | False | ok | $.category.name=ok |
| projects\petstore\ai_cases\batch2.yaml | 3 | update-pet-photo-urls | True | False | False | False | ok | $.photoUrls[0]=ok |
| projects\petstore\ai_cases\batch2.yaml | 4 | get-pet-by-id-boundary-zero | True | unknown | False | False | ok | $.type=unknown |
| projects\petstore\ai_cases\batch2.yaml | 5 | find-pets-by-status-multiple | True | False | False | False | ok | $[0].status=ok |
| projects\petstore\ai_cases\batch2.yaml | 6 | find-pets-by-tags-unknown | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch2.yaml | 7 | update-pet-with-form-name | True | False | False | False | ok | $.name=ok |
| projects\petstore\ai_cases\batch2.yaml | 8 | upload-pet-image-with-metadata | True | False | False | False | ok | $.message=ok |
| projects\petstore\ai_cases\batch2.yaml | 9 | get-inventory-shape | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch2.yaml | 10 | place-order-minimal | True | False | False | False | ok | $.complete=ok |
| projects\petstore\ai_cases\batch2.yaml | 11 | place-order-with-ship-date | True | False | False | False | ok | $.shipDate=ok |
| projects\petstore\ai_cases\batch2.yaml | 12 | get-order-by-id-not-found | True | unknown | False | False | ok | $.type=unknown |
| projects\petstore\ai_cases\batch2.yaml | 13 | create-user-with-list | True | False | False | False | ok | $.username=ok |
| projects\petstore\ai_cases\batch2.yaml | 14 | create-user-minimal | True | False | False | False | ok | $.username=ok |
| projects\petstore\ai_cases\batch2.yaml | 15 | logout-user | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch2.yaml | 16 | update-user | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch2.yaml | 17 | delete-user | True | False | True | False | ok | - |
| projects\petstore\ai_cases\batch2.yaml | 18 | get-user-by-name-not-found | True | unknown | False | False | ok | $.message=unknown |
| projects\petstore\ai_cases\batch2.yaml | 19 | login-user-wrong-password | True | unknown | False | False | ok | $.type=unknown |
