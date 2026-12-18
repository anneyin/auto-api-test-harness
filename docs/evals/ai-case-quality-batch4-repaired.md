# AI 用例质量判定结果

- 规范：`docs/evals/petstore-openapi.json`（19 个操作）
- 候选文件：`projects/petstore/ai_cases/batch4-repaired.yaml`
- 总条数：20

## 汇总

| 标签 | 条数 | 占比 |
|---|---|---|
| valid（YAML 可加载） | 20 | 100.0% |
| hallucinated（路径/字段不在规范） | 1 | 5.0% |
| hallucinated = unknown（判不了） | 5 | 25.0% |
| weak_assertion（只有状态码或空断言） | 0 | 0.0% |
| needs_edit（缺必填字段） | 0 | 0.0% |
| not_judged（文件加载失败，未判定） | 0 | 0.0% |

## 逐条明细

| 文件 | # | 用例名 | valid | hallucinated | weak | needs_edit | 路径 | 断言字段 |
|---|---|---|---|---|---|---|---|---|
| projects\petstore\ai_cases\batch4-repaired.yaml | 0 | add_pet_with_full_body | True | False | False | False | ok | $.id=ok; $.name=ok; $.status=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 1 | add_pet_with_minimum_required_fields | True | False | False | False | ok | $.name=ok; $.photoUrls[0]=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 2 | update_pet_full_object | True | False | False | False | ok | $.id=ok; $.name=ok; $.status=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 3 | find_pets_by_status_available | True | False | False | False | ok | $[0].status=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 4 | find_pets_by_status_sold | True | False | False | False | ok | $[0].status=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 5 | find_pets_by_tags | True | False | False | False | ok | $[0].tags[0].name=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 6 | get_pet_by_id | True | False | False | False | ok | $.id=ok; $.name=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 7 | update_pet_with_form | True | True | False | False | ok | $.code=hallucinated; $.type=hallucinated |
| projects\petstore\ai_cases\batch4-repaired.yaml | 8 | delete_pet_by_id | True | unknown | False | False | ok | $.code=unknown; $.type=unknown |
| projects\petstore\ai_cases\batch4-repaired.yaml | 9 | upload_pet_image | True | False | False | False | ok | $.code=ok; $.type=ok; $.message=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 10 | get_store_inventory | True | unknown | False | False | ok | $.available=unknown; $.sold=unknown |
| projects\petstore\ai_cases\batch4-repaired.yaml | 11 | place_order_for_pet | True | False | False | False | ok | $.id=ok; $.petId=ok; $.status=ok; $.quantity=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 12 | get_order_by_id | True | False | False | False | ok | $.id=ok; $.status=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 13 | delete_order_by_id | True | unknown | False | False | ok | $.code=unknown; $.type=unknown |
| projects\petstore\ai_cases\batch4-repaired.yaml | 14 | create_user | True | False | False | False | ok | $.username=ok; $.email=ok; $.userStatus=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 15 | create_users_with_list_input | True | False | False | False | ok | $.username=ok; $.firstName=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 16 | login_user | True | False | False | False | ok | $=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 17 | get_user_by_name | True | False | False | False | ok | $.username=ok; $.email=ok |
| projects\petstore\ai_cases\batch4-repaired.yaml | 18 | update_user_by_name | True | unknown | False | False | ok | $.code=unknown; $.type=unknown |
| projects\petstore\ai_cases\batch4-repaired.yaml | 19 | delete_user_by_name | True | unknown | False | False | ok | $.code=unknown; $.type=unknown |
