# 当前状态

阶段收口 `Config-Plan149`，审查基线 `f5c76377f483780fabe26338e4cdaee91024668d`。项目入口是 Java 17 + Spring Boot 的配置与灰度服务，现有独立 CLI 演示订阅、恢复和导出。新增普通 Java 只读依赖，为一次真实业务对接准备了可直接使用的代码与验证。 [阶段报告](STAGE_REVIEW.md)

## 当前可用

| 路径 | 入口 |
| --- | --- |
| 从干净检出运行服务 | [README](../../README.md) 及 [本地运行手册](RUNBOOK.md) |
| 给面试官讲数据库、事务和可恢复交付 | [三分钟现场演示](INTERVIEW.md#现场顺序) 及 [四项离线证据](EVIDENCE.md#面试合集) |
| Java 应用消费配置和灰度结果 | [普通依赖、调用方式及隔离实包](INTEGRATION.md) |
| 本地与远端验收 | [证据索引](EVIDENCE.md#当前验收入口) |
| 兼容和数据恢复 | [回执合同](WRITE_RECEIPTS.md) 及 [V4 迁移合同](IDENTITY_MIGRATION.md) |

## 本机已核验

- JDK 17.0.12 默认回归通过 273 项。隔离 MySQL 8.0.46 跑过 6 组 46 项，涵盖升级、身份、持久化、并发及回执。
- 实际 Docker 构建成功。独立 Compose 空卷启动 MySQL 8.4.10，保卷重建后重放原编号得到同一 v1，回执、历史及数据库身份一致。
- 写入两个只差尾部空格的测试环境。普通 Java 进程用 consumer JAR 和 Jackson 读到各自的 10/v1 与 99/v1，未改变时命中 304。第一个环境写为 20/v2 后，第二个环境仍能确认自己的原快照。名单、关闭、缺失旗标和 trace 行为也通过。
- 本地旧产物移到 Git 忽略的 `docs/delete/Config-Plan149/`，逐轮公开证据保留在固定 Git 提交。精简后的验收入口和原历史可从 [证据索引](EVIDENCE.md) 来回查。

## 阶段边界

当前实测限单实例与合成数据。跨项目接入只完成了可运行的客户端基础和对接约定。首次实际接入请选择一个可撤回的需求，确认具体应用、失败处理、操作方与网络边界。 [升级路线](../项目源文件/UPGRADE_ROADMAP.md)

查某个历史 Plan 时按原提交读取当时的报告和运行手册。 [逐轮旧状态](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/CURRENT_STATE.md)
