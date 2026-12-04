# config-center 三分钟面试演示

这是一个给 Java 应用提供实时配置的服务。用同一个导出程序处理同一批 15 条记录，可以看到上限怎样生效、保存回信丢了怎样找回，以及怎样先给少数人开放去重。

## 开始前

用 JDK 17 提前打包服务端和客户端。现场在仓库根目录用 Python 3.11 或更新版本运行下面的命令。脚本启动一个本机 H2 空库和一个导出进程，自动验证各步输出，结束后关闭进程。 [构建说明](../../README.md#prerequisites-and-build)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/interview_demo.py
```

## 现场顺序

脚本会连续跑完。可以在终端里按下面的顺序回看输出，三分钟留给现场讲解。

| 大致时间 | 屏幕上看什么 | 可以怎么讲 |
| --- | --- | --- |
| 0:00–0:45 | 服务启动，`create` 导出 10 条 | “这批有 15 条记录。我先把上限设为 10。导出程序订阅配置变化，接到新上限就能接着处理。” |
| 0:45–1:30 | `Caller` 断开，`update` 导出 15 条。`Recover the original reply` 显示 `replayed=true` | “这次把上限改成 20。服务保存成功时回信被丢弃。我用原编号和原内容重试，拿回第 2 版的结果。历史仍是两条。” |
| 1:30–2:10 | `rollback` 导出 10 条。`Replay original v2` 同时显示返回 v2、当前 v3 | “回滚会保存一个新版本。旧编号还能取回当时的结果，导出程序继续用当前第 3 版。” |
| 2:10–3:00 | `Flag v1` 到 `Flag v4`。名单用户和普通用户的结果依次为 `10/10 → 8/10 → 8/8 → 10/10` | “先给名单里的用户去重，再开放一半的分组，最后撤回。批次里有 8 个不同的 ID，所以去重后看到 8 条。这一段上限一直是 10。” |

收尾指出 `Final histories` 一行。配置的三条历史对应创建、带编号保存、回滚。开关有四个版本，可以追溯每一步开放范围。脚本逐批比较导出的 ID 和顺序，并独立读取当前值与历史。完整记录在 `Logs` 所示目录的 `client-export.log`。

如果面试官想看浏览器里的版本差异，可接手动演示。想了解服务重启后怎样保留配置，可接隔离 MySQL 的重启实测。 [历史页上手](DEMO.md) · [MySQL 重启](DEMO.md#重启服务后继续导出)

想展示导出文件怎样交给下游程序时，可从空库用同一输入导出两份文件，现场对照 3 条和 5 条结果，再用配置历史说明两个版本的来源。 [文件交付演示](DEMO.md#从空库导出两份结果文件)

## 演示回滚后的旧回执与当前导出

这段可单独演示。按上方准备好两个 JAR，在仓库根目录运行。夹具会启动新的本机 H2 空库，演示完成后关闭服务和导出进程。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/export_environment_flags.py --numbered
```

先等终端出现两条 `PASS`，再按下表讲解。结果目录打印在开头的 `Logs` 一行。

| 屏幕上看什么 | 可以怎么讲 |
| --- | --- |
| `dev first save` 和 `qa first save` 都是 HTTP 200 且 `replayed=false` | 两个环境可以各用同一个编号保存一次。第 2 版在开发环境开启试点去重，在测试环境保持关闭。 |
| `dev rollback` 后的 `dev retry` 显示取回原 v2 回执 | 回滚恢复第 1 版的关闭设置，并记为第 3 版。原编号的重试返回当时的开启回执，当前开关继续按第 3 版运行。 |
| 并排打开 `dev-first-save.jsonl` 和 `dev-after-rollback-retry.jsonl` | 第一行都是试点用户的同一批数据。开关开启时去重后导出 4 条，回滚后保留重复项并导出 5 条。测试环境的对应文件始终为 5 条。 |

需要指出原始证据时，打开 `numbered-state.json`。其中 `retryAfterRollback.data` 是开启的 v2 回执，`afterRollbackRetry.dev.flag` 是当前关闭的 v3，旁边的 `history` 只有三条。文件行里的 `version` 对应导出上限，这次两边的上限都是第 1 版。 [实测记录](CURRENT_STATE.md#config-plan89--2026-12-04)

继续演示时，可以对照 `dev-conflict.jsonl` 和 `dev-fresh-number.jsonl`。复用旧编号提交全量去重被拒绝，两批各留 5 条。只换新编号后保存 v4，两批各去重为 4 条。 `changedIntent` 保留了拒绝响应、原回执和新版本。 [实测记录](CURRENT_STATE.md#config-plan90--2026-12-04)
