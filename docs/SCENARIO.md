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

## 整批展签

停用 `north-sans-global` 后，八张展签按中国区网页、`2026-08-20`、字重 400、每张最多两款字体、每张 3000 分试排。

```json
{
  "batch": "hall-a",
  "query": {
    "use": "web", "market": "cn", "as_of": "2026-08-20", "weight": 400,
    "max_faces": 2, "budget_cents": 3000, "preferred_families": ["north-sans"]
  },
  "labels": [
    {"id": "ABC", "title": "ABC"}, {"id": "ADE", "title": "ADE"},
    {"id": "BDF", "title": "BDF"}, {"id": "CEF", "title": "CEF"},
    {"id": "ABE", "title": "ABE"}, {"id": "CDF", "title": "CDF"},
    {"id": "A石", "title": "A石"}, {"id": "B石", "title": "B石"}
  ]
}
```

六张拉丁标题由 `north-sans-latin` 排全，两张带石字的标题缺 `U+77F3`。`coverage` 带 `{"batch":"hall-a"}`
报 75%。把 `budget_cents` 降到 2100 再试排在另一批号下，八张全部排不全，报 0%。

排得全的签出配包单，柜里能存八份、访客一次最多取五份：

```json
{"batch": "hall-a", "cabinet": {"capacity": 8, "visitor": 5}}
```

单上占用六份、单张最多取五份、用三个包位，例如 `{A}`、`{B,C,D,E}`、`{F}`；前三张签领前两包，
后三张签领后两包。布展员随后用 `pick-up-packs` 按 `order` 与签号领包，重试回读同一条记录。

换单示例：先领走 `ABC`（带走五份）再收回 `north-sans-latin` 的 `U+0045`。换单试排把 `ABC` 算排全，
其余只剩 `BDF`、`CDF` 两张能排全，报三张；但柜里已占五份，再装 `B`、`C`、`D`、`F` 会超过八份，
于是维持原单，仅此两批仍能照原单领取。
