# 字体授权与回退组合召回

设计印务采购的字族覆盖及使用许可进入在线服务，由 `compose-font-fallback` 生成按码点和授权约束得出的字体回退链。业务逻辑、权限和退化条件详见 [领域说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
make demo
python3 -m service actions
python3 -m service --db state/service.sqlite3 seed --input fixtures/seed.json
python3 -m service --db state/service.sqlite3 serve
```

运行环境为 Python 3.11.2。已有 pytest 的环境可运行 `pytest -q`。`make demo` 在临时库逐步执行
入库、隔离、发布、业务查询、排除、撤销、回滚和恢复，并逐步校验 JSON 结果。需要保留演示记录时，
对新的数据库路径执行 `python3 -m service --db state/demo.sqlite3 demo`。导入 `seed` 可以安全重试，
它按种子名和内容摘要定位首次导入。运行中的状态更新使用 `stage-rows`、`publish` 等命令。

业务子命令使用 `--json` 接收短 JSON，或用 `--input` 接收文件和标准输入。查询参数见
[业务演示与请求样例](docs/SCENARIO.md)，状态和回执由 CLI 与 HTTP 共同读取。

## 容器运行

```sh
docker compose up -d --build --wait
docker compose exec -T api python3 -m service demo --ephemeral
docker compose exec -T api python3 -m service seed --input fixtures/seed.json
curl -fsS http://127.0.0.1:20406/health
docker compose down
```

默认映射端口 20406，用 `API_PORT` 覆盖。Compose 命名卷保存 WAL 数据库，可由同一容器内的 CLI 访问。
[运维说明](docs/OPERATIONS.md)提供连接配置、备份方式及故障恢复步骤。

## 目录结构

```text
service/                    Python 服务包与运行入口
  cli.py                    结构化 CLI、JSON 参数和退出码
  http_api.py               ThreadingHTTPServer 接口、JSON 与错误响应
  application.py            SQLite 事务编排、回执去重与动作审计
  storage.py                SQLite WAL、建表事务与连接管理
  policy.py                 字体授权与回退组合召回的领域校验和决策算法
  packing.py                整批展签的字形分包与展柜取舍
  domain/                   持久化业务模块
    intake.py               记录入库、草稿及拒绝隔离
    releases.py             内容发布、撤销和单调回滚
    gates.py                即时排除、解除及事件游标
    decisions.py            查询决定与代际约束回执
    corrections.py          逐字面逐码位的供应商更正
    batches.py              整批试排、配包单、领包与换单
    observations.py         可用性统计、查询跟踪和跨代际核对
    workflow.py             业务动作编排与接口注册
  maintenance.py            运维子命令与在线快照
  scenario.py               演示动作编排和结果核对
fixtures/                   原始业务输入、可重试种子和完整操作剧本
examples/                   可直接照用的 HTTP 请求样例
docs/                       接口说明、操作流程和恢复步骤
tests/                      领域规则、发布状态、接口与持久化用例
DOMAIN.md                   领域规则、数据结构与失败和退化场景
Dockerfile                  官方 Python 3.11.2 slim 运行镜像
compose.yaml                单 HTTP 服务、健康检查、持久卷
pyproject.toml              Python 补丁版本及测试发现配置
requirements.txt            标准库运行环境的零依赖清单
Makefile                    本地运行、演示与测试快捷命令
```
