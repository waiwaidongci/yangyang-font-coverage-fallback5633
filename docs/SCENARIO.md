# 字体授权与回退组合召回操作过程

`make demo` 使用独立临时库。空库中的首次正常决定采用第 1 代数据。排除 `north-sans-global` 后立即
进入退化状态。第 2 代撤销该项，回滚到第 1 代的内容产生第 3 代，期间排除持续生效。完成复核
解除排除后，业务决定恢复到初始结果。`stage-rows` 返回接收失败的行位置，`inspect-draft` 可另查隔离摘要。

| 步骤 | 命令 | 核验字段或结果 |
| --- | --- | --- |
| 1 | `stage-rows` | `base_generation` |
| 2 | `inspect-draft` | 已提交 |
| 3 | `publish` | `generation`, `item_count` |
| 4 | `compose-font-fallback` | `generation`, `gate_epoch`, `decision` |
| 5 | `exclude` | `epoch`, `excluded` |
| 6 | `compose-font-fallback` | `generation`, `gate_epoch`, `decision` |
| 7 | `compose-font-fallback` | HTTP 409 |
| 8 | `stage-rows` | `base_generation` |
| 9 | `publish` | `generation`, `item_count` |
| 10 | `rollback` | `generation`, `source_generation` |
| 11 | `compose-font-fallback` | `generation`, `gate_epoch`, `decision` |
| 12 | `restore` | `epoch`, `excluded` |
| 13 | `compose-font-fallback` | `generation`, `gate_epoch`, `decision` |
| 14 | `coverage` | `current_generation`, `current_gate_epoch` |

在新库导入 `fixtures/seed.json` 后，可用下列 JSON 对象调用 `compose-font-fallback`。

```json
{
  "query": {
    "text": "AÉ石",
    "use": "web",
    "market": "cn",
    "as_of": "2026-08-20",
    "weight": 400,
    "max_faces": 2,
    "budget_cents": 8000,
    "preferred_families": [
      "north-sans"
    ]
  }
}
```

同一业务输入可以通过 `--input` 读入，或 POST 到 `/v1/actions/compose-font-fallback`。[HTTP 示例](../examples/actions.http)
按完整操作顺序给出请求。需要验证环境中已返回的回执时，调用 `review-receipt` 并传入回执编号及原始查询。
