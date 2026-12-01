# config-center｜接手快照

快照日期为 2026-12-01，覆盖 `MyKr-YSteinsK/config-center` 的 Config-Plan18 审查基线 `master@725ed7d8d6335e90a59472c031b03c7236a24630`。这是快照内容的核验截止点。资料 SHA 取自实际下载项目指令和两份附件的同一提交，在线接手时另查远端 `master`。从该远端提交进入根 `AGENTS.md` 和 `CURRENT_STATE.md`，定位最近有运行结果的验收与对应构建。远端或当前状态不可读时，只报告快照内有依据的事实，最新状态标为未核验。 [基线提交](https://github.com/MyKr-YSteinsK/config-center/commit/725ed7d8d6335e90a59472c031b03c7236a24630) · [当前验收入口](https://github.com/MyKr-YSteinsK/config-center/blob/master/docs/project/CURRENT_STATE.md)

## 项目目标与边界

项目用可运行的 Java 后端和可复现的故障场景展示事务、并发、迁移和客户端恢复。已选近期主线为单仓 Java 后端。接口和运行边界请从实际检出的根入口恢复。 [目标与兼容约束](../project/PROJECT_BRIEF.md) · [Codex 入口](../../AGENTS.md)

- Java 17、Spring Boot 3、Maven 双模块，包含单实例服务端和 Java CLI。H2 用于本地与快测，MySQL 由 Flyway V1–V5 持久化，后续迁移从 V6 追加。运行默认绑定主机 loopback。
- 配置、Feature Flag 和写授权使用精确身份。两类历史按当前对象主键归属并保留原拼写，回滚产生新版本。配置、历史与命名空间 revision 同事务写入，Watch 在提交后通知。 [V4 预检与恢复](../project/IDENTITY_MIGRATION.md)
- 四类写入兼容无编号调用。带编号时业务和成功回执同事务，重放重新授权并返回原业务结果。业务与回执采用一致性备份。迁移、失败和恢复演练只用隔离数据，真实凭证和归属映射在私有位置。 [回执合同](../project/WRITE_RECEIPTS.md)
- CLI 只用通过结构校验的缓存和具体 ETag。有效 200 或有匹配验证器的 304 可以确认已观察的 revision，瞬时失败的旧缓存回退仍保留待同步。CLI 从 0 开始订阅，首个或较低观察值要补读。若重建库的 revision 已追平或超过旧游标，现有协议无法辨认。 [Watch 进度与恢复](../project/RUNBOOK.md#如何读懂进度和时间)

## 固定证据索引

| 验收 | 环境、结果与限制 |
| --- | --- |
| Plan11｜并发写入基线 | 隔离原生 MySQL 8.0.46，8 个 worker，集中与分散各四轮。12,800 次计时写入成功，SQL 核对当前、历史和 revision。分散组成功吞吐约为集中组的 3.4–4.1 倍，计量覆盖 HTTP 至事务的总耗时，尚无分段锁等待证据。 [逐轮报告](https://github.com/MyKr-YSteinsK/config-center/blob/d7788ff70d5de728673ff9ac3dbf0b200bdcecf8/docs/project/MYSQL_WRITE_BASELINE.md) |
| Plan12｜异步回包 | 开启限流的 loopback H2 实包中，同一 Watch 的异步回包被普通 429 拒绝。修复后回包成功，普通限流和 Watch 等待位满仍各自返回 429。实测依据是 dispatch、HTTP 和拒绝计数。 [H2 实包](https://github.com/MyKr-YSteinsK/config-center/blob/25bd55924bb44adfab28c7dec31f926c65e693cd/docs/project/CURRENT_STATE.md#config-plan12--2026-12-01) |
| Plan13｜V5 跨库恢复 | 两套独立的原生 MySQL 8.0.46。备份恢复后原编号返回原 v2，普通 GET 仍为 v3，前后 SQL 快照一致。覆盖合成数据的一次成功配置保存。 [备份与读回](https://github.com/MyKr-YSteinsK/config-center/blob/5615eec14bd1dba32f06cc5e9b7ea2605a772667/docs/project/CURRENT_STATE.md#config-plan13--2026-12-01) |
| Plan14｜Compose 保卷重建 | 从 LF 源码归档构建，独立空卷应用 V1–V5。两个容器重建后仍读取 v1，原编号重放返回原数据且无新增写入。覆盖本地单实例和合成数据。 [Compose 实测](https://github.com/MyKr-YSteinsK/config-center/blob/bb44da15ede3a83805d2879f40901038b54a9028/docs/project/CURRENT_STATE.md#config-plan14--2026-12-01) |
| Plan15｜Windows 直接构建 | 干净 Windows 检出启用 `core.autocrlf=true`，根 `mvnw` 保持 LF。从工作树直接无缓存构建，独立空卷启动后 HTTP 200、MySQL 为 UP。 [检出、构建与健康检查](https://github.com/MyKr-YSteinsK/config-center/blob/db6766d21e41a89e7a83e196d340e41e02e65112/docs/project/CURRENT_STATE.md#config-plan15--2026-12-01) |
| Plan16｜缓存临时文件 | 两个 CLI 缓存实例的确定性交错测试验证独立暂存、原子替换回退及失败清理。最后一次成功替换决定磁盘快照，并行写仍可能覆盖另一实例的条目。 [基线与候选测试](https://github.com/MyKr-YSteinsK/config-center/blob/e0342b0839841c9df845f77a3cb8e9c77917e21b/docs/project/CURRENT_STATE.md#config-plan16--2026-12-01) |
| Plan17｜Watch 终止摘要 | CLI 夹具注入相同 429，分别验证 `initial-fetch`、`watch-poll`、`watch-refresh`，并核对协议坏包、旧缓存和游标。字段表示客户端失败阶段。单个 429 的服务端成因未由该用例确定。 [CLI 专项与回归](https://github.com/MyKr-YSteinsK/config-center/blob/725ed7d8d6335e90a59472c031b03c7236a24630/docs/project/CURRENT_STATE.md#config-plan17--2026-12-01) |

审查基线的 `build-test` 和 `mysql-integration` 均通过。每项 CI 与它的提交绑定，表中的实包、SQL 和 Compose 结果各有自己的构建及环境。运行步骤和更早的验收从仓库入口索引。 [Plan17 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46590424389) · [运行手册](../project/RUNBOOK.md) · [历史索引](../project/HISTORY.md)

## 后续接手

按当前任务读完整 Issue 或获授权的可读副本，核对允许的范围和必要验收。授权明确的常规维护可直接推进。新接口、数据与授权边界、跨项目联动、SDK、前端和发布身份由所有者另行决定。 [接手与手动同步](00-START_HERE.md) · [决定与 D-011](../project/DECISIONS.md) · [主要待审问题](UPGRADE_ROADMAP.md#待审优先级)
