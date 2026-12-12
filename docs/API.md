# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | `/health` | 就绪状态和 WAL 模式 |
| GET | `/v1/actions` | 当前服务可用的命令 |
| POST | `/v1/actions/compose-font-fallback` | 执行业务查询，返回决定与代际 |
| POST | `/v1/actions/{action}` | 发布、实时排除、回执复核或统计 |
| GET | `/v1/audit?limit=25` | 最近已提交动作，返回摘要和序号 |

POST 使用 `application/json` 和固定 `Content-Length`，最大 256 KiB。成功响应为
`{"result":{…},"replayed":false}`。错误响应包含 `error.code` 与 `error.message`。
版本竞争返回 409，非法业务参数返回 422，数据库繁忙返回 503。应在重试 409 前读取
`status`，核对代际和排除序号。修改命令支持 `Idempotency-Key`，原请求内容和回执绑定。
同一键不同内容返回 409。业务查询总是重新读取在线状态。

业务查询体含 `query` 对象。可选 `expected_generation`、`expected_epoch` 用于拒绝过期前提，
`save_receipt` 为真时签发短格式回执标识。`review-receipt` 可带原始 `query` 重新核验结果摘要。
查询响应的 `decision.used` 是实际引用或选择的源记录，用于定位证据。业务字段见 [领域说明](../DOMAIN.md)。

| 命令 | 请求重点 |
| --- | --- |
| `stage-rows` | `draft`、`rows`、可选 `base_generation` 与 `replace`。用 `{"id":"…","op":"withdraw"}` 撤销已有记录 |
| `inspect-draft` | `draft`，返回已接纳记录和隔离摘要 |
| `publish` | `draft`、`expected_generation` |
| `rollback` | `expected_generation`、`target_generation` |
| `exclude` / `restore` | `id`、`reason`、`expected_epoch` |
| `reconcile-exclusions` | `expected_epoch` 与不重复的 `items`，每项含 `id`、`excluded` 与 `reason` |
| `exclusion-history` | `after_epoch` 和 `limit` |
| `release-history` | `before_generation` 和 `limit` |
| `coverage` | `window`、可选 `generation`、`before_sequence` |
| `compare-coverage` | `baseline`、`candidate` 和 `window`，同查询、同排除代际配对 |
| `trace-lookups` | 原始 `query` 与可选 `limit` |

[HTTP 请求样例](../examples/actions.http)包含完整顺序。
