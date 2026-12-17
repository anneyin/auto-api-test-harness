# AI 用例生成 prompt（评测固定输入）

> 两批候选用例用的是同一份 prompt，逐字不改。生成者：本次执行评测的 coding agent（Qoder）。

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

规范文件：`docs/evals/petstore-openapi.json`（OpenAPI 3.0.4，13 条路径、19 个操作）。
