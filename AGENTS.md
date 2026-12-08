# config-center｜开发入口

项目以可运行的 Java 17 / Spring Boot 配置中心与 Feature Flag 服务展示后端工程能力。现行基线包含单实例服务端、独立 CLI、普通 Java 只读客户端、H2 本地快测与 MySQL + Flyway 持久化。

## 接手

- 核对工作区、分支、已配置上游与已有改动。当前交付身份为 `MyKr-YSteinsK/config-center` 的 `master` 和 `origin/master`。日志或引用出现其他仓库时先指出错位。由用户明确切换任务。
- 先读 [项目目标和兼容约束](docs/project/PROJECT_BRIEF.md) 和 [当前状态](docs/project/CURRENT_STATE.md)。按需读 [运行手册](docs/project/RUNBOOK.md)、[架构](docs/project-map.md)、[验收证据](docs/project/EVIDENCE.md) 与 [长期决定](docs/project/DECISIONS.md)。
- 日常维护在当前 Codex 对话完成。普通任务可直接执行。正式交接从获授权的目标仓库 Issue 正文核对编号、基线、范围和必要验收。Issue 不可读时使用用户给出的完整正文或获授权的私有文件。只有依赖缺失依据的动作需要暂停。 [接手资料](docs/项目源文件/00-START_HERE.md)
- 高价值任务按 [路线图](docs/项目源文件/UPGRADE_ROADMAP.md) 选择。完成后把关键证据、状态、适用限制和长期决定写回现有文档。待清理文件放在本机 Git 忽略的 `docs/delete/`，保留清单，由用户手动清除。

## 兼容与数据边界

- 保留 Java / Maven 入口、现行 API、JSON 与错误语义。配置当前行、历史和命名空间 revision 同事务写入。Watch 在提交后唤醒。两类历史追加写入，回滚创建新版本。
- 名称及写授权按精确字符串匹配。历史通过当前对象主键归属，并保留原拼写。旧 MySQL 先做 [V4 预检](docs/project/IDENTITY_MIGRATION.md)。四类写入的成功回执与业务变化同事务，重放前重新授权。备份与恢复保持回执和业务一致。 [写入回执](docs/project/WRITE_RECEIPTS.md)
- 修改 Watch、客户端重试或缓存、JPA / Flyway、Compose 时沿调用链回归。保持 V1 至 V5，后续 schema 迁移从 V6 追加。迁移、失败和恢复只在隔离的 `config_center_it` 或 H2 合成数据上演练。保护真实凭证、数据库和主 Compose 卷，测试数据库使用专用非 root 账户。
- 运行时保持主机 loopback。只读客户端复用现有读取契约。真实跨项目接入、扩大网络暴露、新接口或权限、改变兼容契约、破坏性数据操作、版本标签和发布由所有者单独决定。 [对接入口](docs/project/INTEGRATION.md)

## 验证与同步

- 用 JDK 17 和 Maven Wrapper 运行 `./mvnw -q -B clean verify`，Windows 使用 `.\mvnw.cmd`。按影响补真实 HTTP、独立程序、隔离 MySQL `-Pmysql-it verify` 或相应远端 CI。 [验收入口](docs/project/EVIDENCE.md)
- 日常任务按 D-011 核对 diff、凭证、迁移、版本和远端身份。验收通过后提交并快进推送已配置上游，实查远端 SHA 和同提交 CI。无上游、非快进、认证或网络阻塞时报告具体缺口。分支或远端变更、强推、改写历史、合并、部署与发布各自需要授权。

## 沟通与回执

- 规划和开始时先用通俗话解释遇到的问题、准备改什么和实际影响。交付先说明实际改善和验证场景，再给关键验收、提交与同步状态。复现步骤优先存入现有文档。
- 下一轮方向明确时，按上游规则或同源快照在对话末尾推荐一次模型档位，由用户选择。 [模型建议规则](https://github.com/MyKr-YSteinsK/ai-workflow-assets/blob/f50e2b1682af21842a730f20c8533cbc3372a72f/skills/frugal-dev-runner/references/model-recommendation.md)
