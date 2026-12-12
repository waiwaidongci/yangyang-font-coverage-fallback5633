# 运行与恢复

CLI 和 HTTP 使用同一个 SQLite 数据文件。通过 `SEARCH_DB` 指定本地数据库路径，通过
`SEARCH_HOST` 和 `SEARCH_PORT` 配置监听地址与端口。默认绑定 `127.0.0.1:8080`，Compose 在容器
内监听全地址并将宿主端口映射到回环地址。接口用于可信操作方，跨信任域使用时在上游网关
校验身份并填入业务权限字段。查询结果和回执受当前发布代际及排除代际约束。

更新动作和回执在同一 `BEGIN IMMEDIATE` 事务提交，失败完全回滚。WAL 允许运维读取提交前的
稳定快照。draft 接受部分有效数据，报错行存储摘要和拒绝原因。排除覆盖层可即时屏蔽指定记录，
可跨发布和回滚继续生效。所有新发布和回滚都取得新的代际，旧回执永久失效。

```sh
python3 -m service --db state/service.sqlite3 snapshot state/backup.sqlite3
python3 -m service inspect-snapshot state/backup.sqlite3
```

备份使用 SQLite 在线备份接口，输出可核对 SHA-256 的独立文件。恢复时先停止写入服务，保留
故障现场的完整数据库及 WAL，再将核对通过的备份恢复到新路径并重新配置 `SEARCH_DB`。
重启后检查 `health` 与 `status`，执行一次针对恢复代际的业务调用。Compose 命名卷在
`docker compose down` 后保留。发布历史与在线观测保留在数据库中，按存储预算归档独立备份。
