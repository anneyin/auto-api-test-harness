# AI 用例生成 prompt（评测固定输入）

> batch3 专用：除「输入」一节和本说明行外，与 `docs/evals/prompt.md` 逐字相同。生成者：本次执行评测的 coding agent（Qoder）。

## 角色

你是接口测试用例生成器。输入是一份 OpenAPI 3.x 规范（Swagger Petstore v3），
输出一份 YAML 文件，里面是 **20 条**接口测试用例。

## 输出格式

```yaml
cases:
  - name: <唯一用例名>
    request:
      method: <GET / POST / PUT / DELETE>
      path: <接口路径，必须来自规范>
      params: {}   # 可选
      json: {}     # 可选
    assert:
      status_code: <期望状态码>
      jsonpath:
        <jsonpath>: <期望值>   # 业务断言
    suite: regression
```

## 要求

1. 路径与方法必须来自规范里真实存在的操作，不要臆造接口。
2. 每条用例至少包含一条响应体/业务断言（不要只断言状态码）。
3. 覆盖不同资源和不同方法（pet / store / user）。
4. 用例名唯一。
5. 只输出 YAML，不要解释。

## 输入

只给 operationId 和一句话摘要，不提供 schema 和字段：

- addPet：新增一只宠物
- updatePet：按完整对象更新宠物
- findPetsByStatus：按状态筛选宠物列表
- findPetsByTags：按标签筛选宠物列表
- getPetById：按 ID 查询宠物
- updatePetWithForm：按表单字段更新宠物
- deletePet：按 ID 删除宠物
- uploadFile：给宠物上传图片
- getInventory：查询库存
- placeOrder：下单
- getOrderById：按 ID 查询订单
- deleteOrder：按 ID 删除订单
- createUser：创建用户
- createUsersWithListInput：批量创建用户
- loginUser：用户登录
- logoutUser：用户登出
- getUserByName：按用户名查询用户
- updateUser：按用户名更新用户
- deleteUser：按用户名删除用户
