# config-center｜项目快照

维护目标为 `MyKr-YSteinsK/config-center` 的 `master`，日常快进同步 `origin/master`。本快照随 `Config-Plan149` 阶段收口更新。 [当前状态](../project/CURRENT_STATE.md)

## 产品和价值

- Spring Boot 服务管理精确应用与环境下的配置和开关。服务保留历史，回滚生成新版本，编号写入可在丢回复后取回原结果。
- 独立 Java CLI 展示有界 Watch、配置确认、磁盘缓存和实际导出。另有普通 Java 依赖供其他应用条件读取配置、获取旗标决定并制定自己的失败策略。
- Java 17、Maven、Spring MVC、JPA、H2、MySQL + Flyway、Docker Compose、Micrometer 和 GitHub Actions 串起启动、故障验证和交付。面试从一段真实导出演示切入。 [三分钟演示](../project/INTERVIEW.md) · [架构](../project-map.md)

## 使用与限制

服务默认本机 loopback、单实例。H2 用于快测，MySQL 只在独立数据上演练持久化和恢复。版号、生产网络与发布身份由用户决定。未来选择 RunProof 或 ACGN 的一个实际使用场景，再完成真实跨项目验收。 [对接入口](../project/INTEGRATION.md) · [证据索引](../project/EVIDENCE.md) · [升级路线](UPGRADE_ROADMAP.md)
