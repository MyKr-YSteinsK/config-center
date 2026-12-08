# 长期决定

下列标识沿用 2026 年接管前的决定记录。实现细节以当前代码、测试和可运行配置为依据。

| 标识 | 决定与理由 |
| --- | --- |
| A | 基线采用本地、单实例架构。进程内 Watch、限流和首行协调便于演示和验证。出现真实多实例需求时单独评估。 |
| B | 先保证事务与数据完整、协议一致及可复现验证，再扩展功能。关键实现应能在面试中解释取舍。 |
| C | MySQL schema 由 Flyway 管理。保留 V1 至 V5，后续从 V6 追加迁移，以便兼顾已有数据库和空库安装。 |
| D | H2 保持低成本本地与测试入口。MySQL 特有的 schema、锁、排序和重启行为使用独立 MySQL 证据。 |
| E | 配置和 Feature Flag 历史追加写入。回滚从旧快照生成新版本，保留操作轨迹。 |
| F | 配置 Watch 使用持久的 `app + env` 修订号。多 key 可以独立增长业务版本，因此 revision 与写入同事务推进，并在提交后通知。 |
| G | 当前采用长轮询。以全局/命名空间容量、超时和完成清理控制等待资源。 |
| H | 将磁盘缓存视为外部输入。校验响应结构以后才允许 ETag、304 和瞬时失败回退。 |
| I | 历史用版本游标做有界倒序分页，限制数据库读取和响应成本。 |
| J | 正式交接正文优先用获授权的 Issue 或私有渠道。长期成果进入代码、文档和 Git，临时 Plan 与 patch log 保持在执行入口。 |
| K / D-009 | 历史上的远端人工发布规则已由 D-011 接续。原始说明保存于 [接管前决定记录](https://github.com/MyKr-YSteinsK/config-center/blob/0258b9cef02ea74a40989d035c79256c776409c0/docs/project/DECISIONS.md)。 |
| L | 以实际仓库和运行证据确定实施状态。旧快照用来追溯来源，发生冲突时在当前状态记录差异。 |
| D-011 | `Config-Plan02` 中的用户决定。正常任务在必要验收和边界检查后，快进推送已配置上游并实际比对远端 SHA。分支创建、强推、改历史、标签、版本、部署和破坏性操作各自需要相应授权。 |

## Config-Plan03 · 2026-11-24

用户选定先推进单仓 Java 后端维护。首轮纠正 CLI 传输、回滚原因存储和条件读取。后续顺序定为 CLI 与 Watch 故障恢复、写入竞争与一致性、按调用链重构与诊断、可复演展示。各轮实施范围单独确定。跨仓库、前端、SDK 及发行仍是候选。[Issue #2](https://github.com/MyKr-YSteinsK/config-center/issues/2)

两类回滚的请求上限维持 500 个 UTF-16 代码单元，历史保留原有 `rollback-to=<目标版本>` 前缀。19 位正版本、分隔符和满长原因合计最长 533。V3 只将两列扩为 `VARCHAR(600) NULL`，给既有历史和旧调用方保留原表示，也允许继续使用当前 Flyway 历史与唯一约束。

## Config-Plan04

CLI 从游标 0 订阅。首个有效 Watch 观察、变化通知和较小 revision 均须再读列表才确认。确认表达列表读取覆盖的观察下界，最多推进到该读取之前观察的 revision。有效 200 与本次具体 ETag 对应的有效 304 都是读取证据。瞬时失败回退的旧缓存可展示，恢复期间保留原确认进度。观察到较小 revision 并成功读取后，采用该较小值重新订阅。

恢复以一轮所需的 Watch 观察和配置确认为单位。默认 30 秒内按至少 1 秒的间隔调度恢复尝试。配置读取待确认时直接补取，只有观察缺失时再 Watch。两种传输仍有独立断路器，已开始的内部尝试按原超时收尾。失败预算耗尽、终止错误或线程取消结束会话。对所有者先讲具体体验和证据，详细约定在 [开发入口](../../AGENTS.md)。[Issue #3](https://github.com/MyKr-YSteinsK/config-center/issues/3)

## Config-Plan05 · 2026-11-25

MySQL 同版本和首次创建继续使用当前事务与唯一约束。复现的两种等值拼写在首条 revision 上竞争时，InnoDB 选择回滚一笔，应用将 `CannotAcquireLockException` 映射为现有 409/4091。成功方的当前行、历史与 revision 同一事务提交，通知在提交后发送。读回后是否提交新的操作由调用方决定。[Issue #4](https://github.com/MyKr-YSteinsK/config-center/issues/4)

保存断连后用独立读回核对效果。历史可显示曾经保存的值，现有 trace、operator 和 reason 各有用途，历史缺少唯一的持久请求身份。是否引入回执、幂等键及新的写入前置条件，按实际使用需求另行决定。

## Config-Plan06 · 2026-11-25

用户选定精确名称。H2 和 MySQL 的配置、旗标、revision、写授权与 Watch 统一按原字符串匹配，包括前后空格、大小写和 Unicode 表示。MySQL V4 使用 `utf8mb4_0900_bin`。保留现有灰度算法与存量当前旗标名，原精确名称的分桶保持。[Issue #5](https://github.com/MyKr-YSteinsK/config-center/issues/5)

两类旧历史保留原始拼写和完整内容，使用当前行主键确定查询和回滚归属。当前与 revision 的 scope 有歧义时，由所有者按最新预检指纹选择一个已观察且有对应授权的目标。配置的写授权保持精确范围。升级停旧写入并用可恢复的 V3 备份保护数据，新 CLI 从独立缓存代际获取有效 200。细节与恢复步骤见 [精确名称与 V4 迁移](IDENTITY_MIGRATION.md)。

## Config-Plan07 · 2026-11-25

用户选定四类写入可选编号。每次请求按当前精确 scope 授权。同 scope 的编号跨四类操作共享，SQL 唯一约束决定并发归属，意图 v1 用精确代码单元和带类型字段做 SHA-256。应用先占位，然后跟业务效果一同提交成功回执。重放只读原结果，当前值继续用原 GET。失败释放占位，竞争后用新事务读回，Watch 以提交为界。[Issue #6](https://github.com/MyKr-YSteinsK/config-center/issues/6)

V5 只添回执表，延续现有权限、CLI 和无编号写入。回执持续保留并进入业务的一致性备份。旧版本会忽略编号，切换先停旧写入者。保留带版本的摘要和结果格式，回执损坏时停止重放。[写入回执合同](WRITE_RECEIPTS.md)

## Config-Plan53 · 2026-12-03

CLI 报告可恢复的轮询失败后，下一次有效 Watch 观察用原有条件 GET 复核配置列表，即使整组 revision 相同。恢复后的当前值由实际列表响应确认。一次成功的 200 或已验证的 304 结束该轮恢复。补读仍在原轮次的恢复窗口内，临时失败沿用补读重试。正常轮询超时且无变化时继续等待。该判断依赖 CLI 会话观察到故障，适用范围见 [实测验收](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/CURRENT_STATE.md#config-plan53--2026-12-03)。

## Config-Plan54 · 2026-12-03

Watch 的 HTTP 请求成功后，把本次是否经历应用层重试一并交给订阅会话。这项状态在客户端内部传递。发生过重试时，即便有效 Watch 结果仍为相同 revision，也用条件 GET 复核一次列表。配置读取失败时沿用原有恢复流程。首次尝试成功且 revision 相同的空等继续只轮询。对应用表现为首次成功的透明切换仍按现有 Watch 结果处理。 [实测验收](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/CURRENT_STATE.md#config-plan54--2026-12-03)

## Config-Plan55 · 2026-12-03

HTTP 200 的文本正文读到传输 I/O 错误时，交给已有的有限网络重试。正的 `Content-Length` 按读取到的字节数核对。分块传输使用 HTTP 客户端的读取判断。完整收到的正文继续按配置和 Watch 各自的 JSON 合同验证，4xx 保留终止语义。 [Spring 正文提取](https://github.com/spring-projects/spring-framework/blob/v6.2.15/spring-web/src/main/java/org/springframework/web/client/HttpMessageConverterExtractor.java#L118-L123) · [实测验收](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/CURRENT_STATE.md#config-plan55--2026-12-03)

## Config-Plan57 · 2026-12-03

定期核对采用 CLI 可选项 `demo.watch.recheckOnIdle`，默认关闭。启用后，连续两次正常无变更轮询触发一次条件读取。正常变更和恢复所需的读取也会在确认后清零计数。定期核对沿用现有补读的缓存、错误和有界恢复规则，确认仍只覆盖先前看到的 revision。该选项从常规订阅和导出入口共用。日后是否默认启用，按实际读压力和恢复时间评审。 [实测验收](https://github.com/MyKr-YSteinsK/config-center/blob/f5c76377f483780fabe26338e4cdaee91024668d/docs/project/CURRENT_STATE.md#config-plan57--2026-12-03)

## 交接与恢复

Config-Plan10 采用工程孵化器 `f50e2b1682af21842a730f20c8533cbc3372a72f` 的交接规则。J、L 和 D-011 沿用。项目孵化器提供最初的恢复结构。现行评审、开发和交付由当前 Codex 对话与实际本地仓库衔接。 [Issue #9](https://github.com/MyKr-YSteinsK/config-center/issues/9) · [接手入口](../项目源文件/00-START_HERE.md)

- 正式交接正文留在获授权的目标 Issue 或私有渠道。公共 Issue 只放可公开的内容。Issue 不可读时，以用户提供的完整正文或获授权的可读私有文件核对适用版本、边界与验收。仍缺必要依据时，仅暂停依赖它的动作。仓库外副本按既有约定或用户指定保存。
- 共享核验执行一次。回执把相同提交、构建与环境上的结果分别关联到各任务的验收，记录各自仍缺的证据。依赖、写入或资源有冲突时处理受影响的部分，独立且已获授权的工作可继续。
- 方向未定、证据冲突或选择代价高时，先核对目标与硬约束，比较不同候选，并选能区分它们的最小验证。提前说明继续、换路或停止的条件。重大范围、数据或发布决定由所有者作出，明确边界内的工作直接推进。提交、推送、合并、部署与发布各自按实际授权判断。

## Config-Plan149 阶段收口

将每轮记录和完成的孤立实验归到固定提交。当前文档集中维护运行、证据、兼容和实际路线。维护优先完成一个真实需求或有证据的问题。 [阶段报告](STAGE_REVIEW.md)

加入普通 Java 只读依赖，复用配置列表和旗标评估 API。调用方负责刷新频率、保留快照和故障策略。真实跨仓库接入和网络边界单独审查。 [对接约定](INTEGRATION.md)

## 待决定

- 根据真实调用量评估回执保留期。create-only、回滚前置版本与更细粒度授权按兼容验收单独决定。
- POM 和镜像构建路径仍使用 `1.0.0`，历史 `v1.0.0` 指向早于当前基线的提交。版本和发布身份等待用户决定。
- 第一个真实消费者与接入条件由所有者选择。 [升级路线](../项目源文件/UPGRADE_ROADMAP.md)
