# 运行与恢复

## 本地运行

用 JDK 17。从项目根目录构建或测试，Windows 用 `.\mvnw.cmd`，其他平台用 `./mvnw`。默认回归覆盖服务端 H2、CLI 和普通 Java 客户端。报告在各模块的 `target/surefire-reports/` 和 `target/site/jacoco/`。

```powershell
.\mvnw.cmd -q -B clean verify
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=local
```

服务端默认监听 `127.0.0.1:8080`。先访问 `/actuator/health`，历史页路径为 `/config-history/index.html`。端口被占用时可用 `--server.port=8081` 启动新的本机实例并相应调整客户端。只想看实际保存、回滚和导出时，直接运行 [演示](DEMO.md)。

## MySQL 和 Compose

- [README](../../README.md#persistent-start-mysql--docker-compose) 给出持久化栈启动方式和私有 `.env` 的位置。主栈 MySQL 端口留在 Compose 网络，主机默认仅开放 loopback 的 HTTP 端口。普通 `docker compose down` 保留原数据库卷。
- 若直接运行 MySQL profile，准备专用非 root 账户，在进程环境中设置 `CONFIG_CENTER_DB_URL`、`CONFIG_CENTER_DB_USERNAME`、`CONFIG_CENTER_DB_PASSWORD`、`CONFIG_CENTER_API_KEY`，启动时加 `--spring.profiles.active=mysql`。首次空库启动应用 V1–V5，已有数据先按 [V4 预检](IDENTITY_MIGRATION.md) 操作。
- 停服务前确认目标实例、备份点和影响范围。恢复备份时把业务及回执作为一个整体处理，先在新的隔离库验备份。 [回执恢复合同](WRITE_RECEIPTS.md) · [保卷重建演练](../../config-center-server/src/test/fixtures/compose_receipt_rebuild.py)

### 隔离 MySQL 验收

`mysql-it` 会重建部分测试表。只用本机 loopback、隔离的 `config_center_it` 和专用账号。CI 会准备独立实例。Windows 本机若有 `mysqld` 和 `mysql`，可用已有夹具临时建库并在结束后关闭实例。

```powershell
@'
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path.cwd()
sys.path.insert(0, str(root / "config-center-server/src/test/fixtures"))
from identity_upgrade import private_mysql

target = root / "target"
target.mkdir(exist_ok=True)
run = Path(tempfile.mkdtemp(prefix="mysql-verify-", dir=target))
with private_mysql(run / "mysql") as (_, env, _):
    result = subprocess.run([str(root / "mvnw.cmd"), "-q", "-B", "-Pmysql-it", "verify"], cwd=root, env=env)
raise SystemExit(result.returncode)
'@ | python -B -
```

若使用容器测试库，选择唯一 Compose 项目和隔离测试卷，用 `compose.mysql-it.yml` 叠加配置，单独启动 `mysql`。在当前终端把测试账号与 loopback JDBC 地址设为该实例，再跑 `-Pmysql-it verify`。MySQL 验收读 `config-center-server/target/failsafe-reports/`。 [测试 Compose 配置](../../compose.mysql-it.yml) · [实测环境与 CI 分工](EVIDENCE.md)

## CLI 与文件交付

- `--demo.watch.enabled=false` 只做一次配置读取与开关评估。启用 Watch 后，`--demo.watch.rounds` 设置轮数，`--demo.watch.timeoutSeconds` 是单次长轮询时间。遇到无报错的切库需要定期核对时，用 `--demo.watch.recheckOnIdle=true`。
- 启动、轮询或补读最终失败时，CLI 日志提供失败阶段。遇到 429 先看 `X-Trace-Id`、请求路径和服务端指标 `config_center_rate_limit_blocked`、`config_center_watch_rejected`，区分频率和 Watch 容量。保留现有缓存，确认服务恢复后可用原命令重启受影响的进程。 [限流恢复演示](INTERVIEW.md#面试演示索引)
- CLI 缓存在 JVM 用户目录的 `.config-center-client-cache-exact-v1.json`。有效 304 复用缓存。瞬时故障时允许显示旧数据，导出开始前仍需确认新读结果。移交环境时核对基础地址和 JVM 用户目录。
- `--demo.export.key=export.limit` 读取每批上限。`--demo.export.deduplicateFlag=export.deduplicate` 启用按用户查询开关。用下方工具包装可执行 JAR，分开指定输入、结果与日志。

```powershell
python -B config-center-client/scripts/export_jsonl.py --input batches.jsonl --output results.jsonl --log export.log -- java "-Dfile.encoding=UTF-8" -jar config-center-client/target/config-center-client-1.0.0.jar --demo.export.key=export.limit
```

确认退出码为 0 再交付结果。失败保留旧完整文件。输出目录需要可写，Windows 替换失败时检查是否有应用持有目标文件，再用同一输入重试。并行交付各用不同文件路径。 [实包证据](EVIDENCE.md#面试合集)

## 写入、回执和恢复

- 丢回复时先保存原 scope、请求编号、请求内容和已有 trace。原编号及原意图在当前授权下可以取回原结果。当前状态通过正常 GET 与历史核对。 [操作边界](WRITE_RECEIPTS.md)
- 恢复较早备份后核对当前值、目标历史和回执是否存在。备份点之后的编号可能缺失。服务端 JAR 的运维核对可以一次读一笔或批量在一个数据库快照中检查。 [只读核对命令与例子](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/RUNBOOK.md#恢复后如何核对待重试的回滚)
- 诊断 409 时先核对期望版本或原请求编号。普通限流和回执冲突可从响应及指标分辨。真实数据恢复与请求是否该重发由所有者根据已读到的状态决定。

## 现场排障入口

| 现象 | 先查什么 |
| --- | --- |
| Java 命令或 JAR 找不到 | 同一终端的 `java -version` 与 Maven 输出。按 [构建步骤](../../README.md#prerequisites-and-build) 生成 JAR。 |
| 夹具报告未接到端口或服务提前退出 | 打开错误指向的 JVM 日志。夹具使用独立工作目录和随机 loopback 端口，失败后回收进程。 |
| 容器服务不健康 | 查 `docker compose ps`、`docker compose logs config-center-server`，区分数据库未就绪、连接参数错误和迁移拒绝。 |
| CI 报告与本机不一致 | 先确认 Actions 运行的完整 SHA 和使用的 JAR，再看该作业的日志或产物。 [证据索引](EVIDENCE.md) |

逐轮实验、旧命令和环境排障记录可按 SHA 回看。 [原运行手册](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/RUNBOOK.md)
