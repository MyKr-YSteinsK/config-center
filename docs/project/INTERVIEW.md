# 三分钟 Java 后端面试演示

同一批记录会随着配置和开关改变导出结果。讲清楚一次保存失败表象如何确认，一次配置切换何时生效，再用历史说明怎样撤回。

## 现场顺序

按 [演示步骤](DEMO.md) 启动隔离环境，让脚本跑完，再沿输出讲解。

| 时间 | 现场展示 | 讲解 |
| --- | --- | --- |
| 0:00–0:45 | 保存上限后第一次导出 10 条 | 服务负责保存和版本，独立程序订阅后按当前版本工作。 |
| 0:45–1:30 | 更新成功但调用方断开。用原编号取回 v2，共两条保存历史 | 同一事务保存业务变化和回执。重试会重新授权并比对请求。 |
| 1:30–2:10 | 回滚成 v3 再拿 v2 的原回执，实际导出 10 条 | 历史追加保留轨迹。回执说明当时做了什么，当前读说明现在用哪个版本。 |
| 2:10–3:00 | 给名单和半数分桶开放去重，再撤回 | 从名单和阈值解释不同用户的结果，展示撤回后的导出和旗标历史。 |

## 面试演示索引

登录 GitHub，打开 `master` 的成功 CI。在运行摘要底部的 **Artifacts** 下载 `config-center-interview-demos`。解压后打开包内 `README.md`。 [查看 CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

在 `verify.py` 与 `manifest.json` 所在目录运行 `python -B verify.py`。本地需 Python 3.11 或更新版本。校验会先核对提交、JAR 和文件指纹，再给每个场景一个结果。可用 `--commit` 与运行页的完整提交号核对指定构建。

| 演示 | 先看包内文件 | 接着核对 |
| --- | --- | --- |
| 保存回信丢失 | `write-reply-demo/http.json` | 原编号取回 v4。`mysql.json` 中当前已为 v5，重放前后的历史、进度和回执一致。 |
| 导出途中失败 | `export-recovery-demo/delivery.json` | 两次中断保留旧文件。重试交付三批完整输出，单批从 2 条变为 3 条。 |
| 灰度开关和撤回 | `flag-rollout-demo/rollout-results.jsonl` | 名单用户和桶 49、50 的结果不同。对照 `flag-history.json` 看撤回。 |
| 多客户端限流恢复 | `watch-restart-demo/recovery.log` | 找到两次 429，只重启受影响的两个客户端。对照 `result.json` 与 `exports/` 的五份结果。 |

## 可以写进简历的内容

- 用 Spring Boot 和 JPA 构建多环境的配置与灰度服务。MySQL Flyway 管理兼容迁移，配置版本历史及请求回执支持按原编号恢复写入结果。 [事务和原回执](WRITE_RECEIPTS.md)
- 实现基于 namespace revision、ETag 和客户端确认的配置订阅。隔离复演服务中断、限流、重启和文件交付失败，并发布可离线核对的 CI 证据。 [架构与验收](../project-map.md) · [证据索引](EVIDENCE.md)
- 将已有读取协议封装成普通 Java 依赖。独立 JVM 验证精确环境隔离、条件刷新和灰度决定。 [Java 对接演练](INTEGRATION.md)

若被问到多活、线上可用性或跨项目使用，说明实测范围为本机单实例、隔离 MySQL 和 CI。可以展示分环境证据，并解释生产环境仍需要网络、读取权限和容量设计。 [阶段复盘和取舍](STAGE_REVIEW.md)
