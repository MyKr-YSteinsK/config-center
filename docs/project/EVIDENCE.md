# 证据索引

先确定要证明什么，再选择对应的环境、提交、JAR 和日志。源代码说明实现，回归说明测试条件下的结果，最后一列指出从哪里独立查看。

## 当前验收入口

| 待核验事项 | 本机证据 | 远端同提交入口 |
| --- | --- | --- |
| Java 构建和默认回归 | JDK 17.0.12，服务端 124 项、CLI 142 项、consumer 7 项。查看各模块 `target/surefire-reports/`。 | `build-test` 的 `surefire-reports`、`jacoco-report` |
| MySQL 独立回归 | 原生 MySQL 8.0.46，独立 `config_center_it`，6 组 46 项通过。查看服务端 `target/failsafe-reports/`。 | `mysql-integration` 的 `mysql-failsafe-reports` |
| 应用只读接入 | 独立 Java 进程、两套精确环境、200 → 304 → 新 200、404 带 trace。独立 Maven 应用以常规依赖坐标编译，运行时只解析到 consumer 与 Jackson。查看 `final-consumer-h2/consumer.log` 或复跑 [对接测试](INTEGRATION.md#本仓库内验证)。 | `build-test` 的 `consumer-smoke-reports` 与 `packaged-jars` |
| 同库重启和编号重放 | MySQL 8.4.10 在隔离 Compose 中从空库完成 V1–V5。保卷重建服务后重放原编号，仍只有一笔 v1、历史和回执。 | Compose 独立复演入口在 [运行手册](RUNBOOK.md#mysql-和-compose)。CI 另有 `mysql-restart`。 |
| 界面、Watch、导出与还原 | 历史页、限流、文件和数据库还原各有夹具，详见下方和 [运行手册](RUNBOOK.md)。 | `export-and-history`、`watch-recovery-and-capacity`、`cli-recovery`、`export-recovery`、`export-files-and-receipts` 及恢复矩阵 |

CI 按 Actions 运行页面的完整 SHA 对齐。跑完的具体作业和制品清单以该次运行的结果为准。 `packaged-jars` 中的两个可执行包供现有实包回归使用，普通 Java JAR 供应用消费。 [CI 运行](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml) · [作业定义](../../.github/workflows/ci.yml)

## 面试合集

| 场景 | 证明 |
| --- | --- |
| 保存成功、回信丢失 | MySQL 当前为后续 v5 时，原编号仍返回 v4，重放前后 SQL 行和历史一致。 |
| 配置订阅与限流恢复 | 只重启被限流的两个进程。五个客户端最终都按第 3 版处理同一输入，输出顺序和条数一致。 |
| 导出失败与重跑 | 成功前保留完整的旧文件。重跑输出三批，交付指纹与各批配置版本相符。 |
| 灰度名单、分桶和撤回 | 名单用户、桶 49、桶 50 的导出结果和服务判定一致，撤回时保留新历史。 |

`interview-evidence` 用同次构建的四个子包生成 `config-center-interview-demos`，并运行离线校验器。文件保留期取决于 Actions。若某次下载已过期，使用另一成功运行重新下载，并按它的完整 SHA 验证。 [下载和逐项读法](INTERVIEW.md#面试演示索引) · [收口前基线 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/47989905102)

## 历史与清理

| 要找什么 | 固定历史入口 |
| --- | --- |
| 接管前后演进 | [历史里程碑](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/HISTORY.md) |
| Plan03 至 Plan148 的每轮结果 | [原当前状态长表](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/CURRENT_STATE.md) |
| 各轮的精确复跑命令和排障 | [旧运行手册](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/RUNBOOK.md) |
| MySQL 集中与分散、锁等待归因、64/256 条带及原始脚本 | [Plan11 基线](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/MYSQL_WRITE_BASELINE.md) · [Plan19 归因](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/MYSQL_WRITE_ATTRIBUTION.md) · [Plan20 条带比较](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/MYSQL_STRIPE_COMPARISON.md) · [当时的夹具](https://github.com/MyKr-YSteinsK/config-center/tree/f5c76377f483780fabe26338e4cdaee91024668d/config-center-server/src/test/fixtures) |
| 接管时的资料索引、架构和面试扩展 | [旧资料索引](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/SUPPORTING_DOCS_MANIFEST.md) · [旧架构](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project-map.md) · [旧面试指南](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/INTERVIEW.md) |

本机 `docs/delete/Config-Plan149/` 有本轮清单 `inventory.json`、两模块上次构建产物清单 `previous-build.json` 和原件。`local-acceptance.json` 汇总测试数量和 JAR 指纹。原始记录见 `maven-verify.log`、`final-consumer-h2/`、`compose/` 与 `interview-demo/`。公开 Git 仅保留可维护的代码、文档和固定历史链接。
