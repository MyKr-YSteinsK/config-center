# config-center 三分钟面试演示

这是一个给 Java 应用提供实时配置的服务。用同一个导出程序处理同一批 15 条记录，可以看到上限怎样生效、保存回信丢了怎样找回，以及怎样先给少数人开放去重。

## 面试演示索引

1. 登录有仓库读取权限的 GitHub 账号，打开 `master` 最近的成功 CI 运行。滚到运行摘要底部，在 **Artifacts** 点击 `config-center-interview-demos`。 [查看 CI 运行](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml) · [GitHub 下载说明](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/download-workflow-artifacts)
2. 解压整个 ZIP，用文本编辑器打开解压出的 `README.md`。从下表选一个场景，从列出的第一份文件读起。
3. 在和 `verify.py`、`manifest.json` 同一层的目录打开终端。安装 Python 3.11 或更新版本后运行 `python -B verify.py`。如果你的 Python 命令是 `python3`，用它替换 `python`。

| 场景 | 包内先打开 | 接着核对 |
| --- | --- | --- |
| 导出中断与重跑 | `export-recovery-demo/delivery.json` | 两次中断指向同一份旧文件。比较同目录下的 `previous-results.jsonl` 和 `recovered-results.jsonl`，每批从 2 条变为 3 条。 [讲解顺序](#下载演示材料) |
| 保存回信丢失 | `write-reply-demo/http.json` | 重试取回第 4 版。在同目录的 `mysql.json` 查看第 5 版当前值和重放前后的历史。 [讲解顺序](#下载保存断线与原回执演示) |
| 分批开放与撤回 | `flag-rollout-demo/rollout-results.jsonl` | 查看名单用户、桶 49 和桶 50 的输出，再用 `flag-history.json` 找到撤回记录。 [讲解顺序](#下载灰度去重与撤回演示) |
| 部分进程被限流 | `watch-restart-demo/recovery.log` | 找到两次 429，用 `result.json` 看哪两个进程重启，再打开 `exports/` 下的五份结果。 [讲解顺序](#演示限流恢复后的五份导出) |

文件指纹和构建来源通过后，工具会逐项显示四个场景的 `PASS` 或 `FAIL`，并汇总通过和失败的数量。每个失败场景会点名首个错配。出现任何失败时，命令返回退出码 1。核对指定运行时，可给命令加 `--commit` 和 GitHub 运行页上的完整提交 SHA，包内提交见 `manifest.json`。

| 遇到的情况 | 去哪里查 |
| --- | --- |
| 下载入口找不到或产物已过期 | 检查登录和仓库权限，在某次 CI 的运行摘要底部找 **Artifacts**。可选另一次含该合集的成功运行，并记录它的提交。 |
| 终端提示找不到 `verify.py` | 打开刚解压、同时含有 `README.md` 和 `manifest.json` 的目录，再在该目录运行。 |
| `Missing file` 或 `Checksum mismatch` | 看提示中的文件路径，从同一份 ZIP 解压到新目录后重试。 |
| `Wrong source commit` | 比较指定运行的完整 SHA 与 `manifest.json` 的 `sourceCommit`。 |
| 结果内容核对失败 | 打开报错点名的文件，按提示看对应的行、用户、版本或交付阶段。 |

## 简历亮点与面试追问

### 写入回执与事务

**简历表述**　实现配置写入的请求编号与持久化回执，将配置变更和成功回执放在同一个 MySQL 事务内。隔离 MySQL 实测重试取回第 4 版原结果，当前第 5 版、五条历史和两条回执均保持。

**同一编号为什么能安全重试？** 服务先检查调用方是否有该应用和环境的写权限。MySQL 对应用、环境和请求编号设置联合唯一键。首次处理时在同一事务里占用编号、执行业务写入并存下回执。再次收到原编号时校验请求摘要，匹配才取回保存的业务结果。两次请求各有自己的追踪号。 [鉴权与编号](../../config-center-server/src/main/java/com/example/configcenter/web/WriteHttpAdapter.java) · [事务与重放](../../config-center-server/src/main/java/com/example/configcenter/receipt/IdempotentWrites.java) · [唯一键](../../config-center-server/src/main/resources/db/migration/V5__add_write_receipt.sql)

**怎样证明重试没有再保存？** 打开 `write-reply-demo/http.json`，对比代理收到的第 4 版原结果和重试返回的数据。再比较 `mysql.json` 的两份 SQL 快照，当前值均为第 5 版的 30，历史版本和订阅进度也相同。这个证据来自保有原回执的隔离 MySQL。 [证据位置](#下载保存断线与原回执演示)

### 配置订阅与文件交付

**简历表述**　实现 Java 配置订阅的断线恢复，并用 Python 辅助脚本在核对结果数后替换 JSONL 文件。实测导出中断保留旧文件，恢复后用原命令完整交付三批。

**收到变更通知后，什么时候确认已同步？** Watch 回包先记下观察到的进度。客户端补读成功后才推进已确认游标，下一轮订阅从该游标继续。若这次读取只能用旧缓存，仍等待后续确认。 [补读和游标](../../config-center-client/src/main/java/com/example/democlient/WatchSession.java)

**生成首批后断线，为什么旧文件还能用？** 辅助脚本先收集 Java 输出，检查退出状态和输入输出行数，再用同目录临时文件替换目标。演练对照了启动拒绝连接、首批后持续收到 503，以及恢复后重跑。重跑前后的文件分别使用第 1、2 版上限，每批 2、3 条。每行是否含业务错误可以从结果文件单独核对。 [文件替换代码](../../config-center-client/scripts/export_jsonl.py) · [证据位置](#从空库演示导出中断和恢复)

### 灰度开关与版本化撤回

**简历表述**　实现名单优先、稳定分桶和保留历史的灰度撤回。实包核对同一输入的 12 批导出，覆盖仅试点、50% 分桶边界和撤回，四轮使用同一导出上限。

**开放 50% 时，为什么两个普通用户行为不同？** 评估先看总开关，开启后名单用户直接通过。其余用户按用户 ID 和开关名的 SHA-256 哈希结果分入 100 个桶。50% 覆盖编号 0 到 49。演练里桶 49 的用户去重成 8 条，桶 50 的用户保留重复项并按上限导出 10 条。 [开关评估器](../../config-center-server/src/main/java/com/example/configcenter/service/FeatureEvaluator.java) · [客户端去重与上限](../../config-center-client/src/main/java/com/example/democlient/RecordExporter.java)

**撤回后怎样追查原因？** 回滚用第 1 版快照创建第 4 版，历史保留操作和回滚原因。`flag-history.json` 可以看到四版开关。三名用户都重新导出 10 条，`config-history.json` 仍显示导出上限来自配置第 3 版。 [开关回滚](../../config-center-server/src/main/java/com/example/configcenter/service/FeatureFlagService.java) · [证据位置](#下载灰度去重与撤回演示)

## 开始前

先按 README 检查 JDK 17、构建两个 JAR，再确认终端能运行 Python 3.11 或更新版本。现场在仓库根目录执行下面的命令。脚本启动一个本机 H2 空库和一个导出进程，自动验证各步输出，结束后关闭进程。 [从构建到首次演示](../../README.md#prerequisites-and-build)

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
| 2:10–3:00 | `Flag v1` 到 `Flag v4`。三个用户的结果依次为 `10/10/10 → 8/10/10 → 8/8/10 → 10/10/10` | “先给名单里的用户去重，再开放一半的分组。两个普通用户刚好落在阈值两边。撤回后，三个人都恢复到 10 条。” |

收尾指出 `Final histories` 一行。配置的三条历史对应创建、带编号保存、回滚。开关有四个版本，可以追溯每一步开放范围。脚本逐批比较导出的 ID 和顺序，并独立读取当前值与历史。完整记录在 `Logs` 所示目录的 `client-export.log`。

如果面试官想看浏览器里的版本差异，可接手动演示。想了解服务重启后怎样保留配置，可接隔离 MySQL 的重启实测。 [历史页上手](DEMO.md) · [MySQL 重启](DEMO.md#重启服务后继续导出)

## 从空库演示导出中断和恢复

这条演示用一份输入完成首次导出、上调配置、遇到中断和恢复后重跑。准备 JDK 17 和 Python 3.11 或更新版本。构建两个 JAR 后，在仓库根目录运行。 [构建与环境检查](../../README.md#prerequisites-and-build)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/export_file_recovery.py
```

脚本会在本机临时端口启动 Java 服务，使用新建的 H2 内存库，并准备三批样例数据。运行中出现的缺配置、坏输入和断线都是这组演练安排的。等终端出现 `PASS`，复制开头 `Logs:` 后的路径到文件管理器。测试服务和代理已关闭，下面的文件可直接打开。

| 顺序 | 打开什么 | 可以怎么讲 |
| --- | --- | --- |
| 1. 首次交付 | `previous-results.jsonl` | “我先把每批上限设为 2。文件有三行，每行是一批，版本都是 1，每批有 2 条。” |
| 2. 保存新上限后中断 | `startup-console.log`、`partial-console.log`，以及 `export.log` 中的 `lastRequestFailure` | “上限已经加到 3。一次连接被拒绝，另一次生成首批后订阅持续收到 HTTP 503。两次都退出 1，原来交付的文件按字节核对完全相同。” |
| 3. 恢复后重跑 | `retry-console.log` 和 `output/results.jsonl` | “恢复原地址后，我按原命令重新执行。摘要显示选中的配置和三批成功，文件一次更新完成，每批都是版本 2、3 条记录。” |
| 4. 对照配置历史 | `config-history.json` | “服务读回的当前值是 3，历史只有两次保存，上限从 2 变成 3。我可以指出每次保存的原因。导出失败和重跑期间，配置版本没有再增加。” |

看终端摘要时，`Selected scope` 是本次选中的应用、环境和配置键。结果文件每行的 `version` 是实际用来处理这批记录的配置版本。若想现场手动保存、导出和查看网页历史，可接着使用本机操作演示。 [读懂导出汇总](RUNBOOK.md#读懂导出结束汇总) · [手动操作](DEMO.md)

## 演示限流恢复后的五份导出

下载合集后，可直接打开 `watch-restart-demo/README.md`，按顺序查看恢复日志、请求和五份实际结果。 [下载入口](#面试演示索引)

构建两个 JAR 后，在仓库根目录运行下面的命令。脚本启动临时 H2 服务和五个 Java 导出进程。两个进程在补读时遇到 429，脚本重启它们，并在它们读取配置时把导出上限保存为第 3 版。 [构建与环境检查](../../README.md#prerequisites-and-build)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/watch_group_restart.py
```

出现 `PASS` 后，在文件管理器打开开头 `Evidence:` 所指的目录。

| 打开什么 | 可以怎么讲 |
| --- | --- |
| `result.json` | “只有遇到 429 的两个进程换了编号。其他三个继续订阅，在新配置保存后读到了新版。” |
| 重启进程目录里的 `client.log` 和 `restart.log` | “第一次退出时只确认到旧配置。重启时输入已经在等，读到新版后才产出结果。” |
| `input.jsonl` 和 `exports/` | “三个批次分别输入 36、34、7 条。五份输出每行都记录第 3 版，前两批各截到 30 条，最后一批保留原有的 7 条，ID 顺序与输入一致。” |

如果要对照数据库，在有本机 MySQL 工具时加 `--mysql`。该模式使用新建的隔离数据库，并把当前值、历史和订阅进度放入 `result.json`。 [运行手册](RUNBOOK.md#只重启被限流的客户端) · [实测记录](CURRENT_STATE.md#config-plan141--2026-12-08)

## 下载演示材料

打开 `export-recovery-demo` 里的 `README.md`，按其中的顺序比较原输入、两份结果和实际配置历史。用 `build.json` 对照此次 CI 的提交和两个 JAR 的指纹。 [合集下载入口](#面试演示索引)

在本机运行上面的文件恢复演示时，`Demo evidence:` 会给出同一套材料的目录。

## 下载保存断线与原回执演示

打开 `write-reply-demo` 里的 `README.md`。材料来自一轮从空库开始的隔离 MySQL 实验。 [合集下载入口](#面试演示索引)

| 打开什么 | 可以怎么讲 |
| --- | --- |
| `requests.json` 和 `http.json` | “调用方两次都没收到回复。第一笔请求没送达，重发才保存第 3 版。第二笔请求已经保存第 4 版，故障代理丢掉了回信。” |
| `http.json` 里的 `replay` | “后来另一次保存把当前值升为第 5 版。我用第二笔的原编号和原内容重试，拿回的是第 4 版原结果。两次 HTTP 请求的追踪号各自独立。” |
| `mysql.json` 的 `before-replay` 与 `after-replay` | “重试前后，数据库的当前值都为第 5 版的 30，五条历史、订阅进度和两条成功回执都相同。” |

在本机运行隔离 MySQL 演练时，`Demo evidence:` 会打印材料目录。`build.json` 记录服务端 JAR 指纹、MySQL 版本和迁移，CI 生成的材料还记录源码提交。 [本机运行方式](RUNBOOK.md#config-plan120-写入故障排查)

## 下载灰度去重与撤回演示

打开 `flag-rollout-demo` 里的 `README.md`。`input.jsonl` 保存三个用户都提交的同一批 15 条合成记录。打开 `rollout-results.jsonl`，每行是一位用户在某个开关版本的 HTTP 评估与真实 Java 导出。 [合集下载入口](#面试演示索引)

| 开关版本 | 名单里的试点用户 | 桶 49 的普通用户 | 桶 50 的普通用户 |
| --- | ---: | ---: | ---: |
| v1 关闭 | 10 | 10 | 10 |
| v2 仅名单 | 8 | 10 | 10 |
| v3 开放一半 | 8 | 8 | 10 |
| v4 撤回 | 10 | 10 | 10 |

v3 开放编号 0 到 49 的桶。从 `flag-history.json` 可以核对名单、比例和回滚原因。再看 `config-history.json`，四轮始终使用第 3 版的上限 10，配置历史和订阅进度保持一致。本机运行上方三分钟演示后，`Demo evidence:` 给出这些文件的目录。

## 演示没启动时怎么查

三分钟演示和文件恢复演示都在终端显示失败原因和下一步。

| 看到的提示 | 下一步 |
| --- | --- |
| `Missing build files` | 看缺失的是哪份 JAR。回到仓库根目录，执行提示里的 Maven Wrapper 命令，构建完成后重跑。 |
| `Found Java` 或 Java 找不到 | 在同一个终端把 JDK 17 放在 PATH 前面，再用 `java -version` 确认。 |
| `The demo service could not start` | 打开提示中的 `server.log`，看第一条 Java 错误。例如日志显示 JAR 损坏时，重新构建后再运行。 |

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

## 演示恢复备份后的两种重试结果

源库在第 2 版为所有用户开启去重时做备份，随后保存第 3 版关闭去重。两次演示都从这类备份恢复，重发同一个关闭请求。这个请求要求当前开关仍是第 2 版。

沿用上方构建的两个 JAR，确认 PATH 中能找到 `mysqld`、`mysql`、`mysqldump` 和 `mysqladmin`。从仓库根目录执行。每条命令各启动一对空的本机 MySQL 测试库，用合成数据创建备份并恢复，结束后关闭测试进程。现场可以提前跑完，在各自的 `Logs:` 目录里打开结果。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/export_flag_receipt_restore.py
python -X utf8 -B config-center-server/src/test/fixtures/export_flag_receipt_restore.py --version-conflict
```

表中的两个数字分别是试点用户和普通用户的导出条数。展示第 2 版恢复点和两条路径的结果时，选对应运行目录中的文件。

| 现场步骤 | 回执与保存历史 | 打开开发环境的导出文件 |
| --- | --- | --- |
| 两次恢复后，先重试备份里的编号 | `target-backup-replay` 为 HTTP 200、`replayed=true`。取回第 2 版回执，历史仍为 2、1。 | `dev-target-replay.jsonl` 各 4 条。 |
| 恢复库仍在第 2 版，重试备份后提交的关闭请求 | `target-later-first-write` 为 HTTP 200、`replayed=false`。补写第 3 版，历史为 3、2、1。第二次重试取回恢复库保存的回执。 | 第一轮的 `dev-target-final.jsonl` 各 5 条。 |
| 恢复库先保存自己的第 3 版，再重试同一个关闭请求 | `target-stale-write` 为 HTTP 409，当前为 3，请求要求 2。历史仍为 3、2、1，旧请求没有产生回执。 | 对照 `dev-target-local.jsonl` 和 `dev-target-conflict.jsonl`，两份都为 4 条和 5 条。 |
| 按恢复库的第 3 版重新确认关闭，用新编号提交 | `target-confirmed-write` 为 HTTP 200、`replayed=false`。保存为第 4 版，历史为 4、3、2、1。旧编号仍能取回备份里的第 2 版回执。 | 第二轮的 `dev-target-final.jsonl` 各 5 条。 |

展示拒绝原因时，打开第二轮的 `target-stale-write-reply.json`，再并排打开 `target-local-sql.json` 和 `target-conflict-sql.json`，核对当前值、历史和回执。导出文件行里的 `version` 是导出上限的版本。开关版本看对应状态文件的 `dev.flag.version`。 [本机实测](CURRENT_STATE.md#config-plan96--2026-12-05)

## 演示恢复后重试原开关回滚

恢复时先看到关闭去重的第 3 版。接着保存只对试点用户去重的第 4 版，再重发原来那笔回滚。打开 `source-rollback-reply.json` 和 `target-rollback-replay-reply.json`。两份结果里的业务数据都是第 3 版，后一次响应标记为重放。

打开 `target-after-retry-state.json`，此时当前开关仍是第 4 版，历史只有第 4、3、2、1 版。并排展示 `dev-target-before-retry.jsonl` 和 `dev-target-after-retry.jsonl`。两份文件里，试点用户都去重成 4 条，普通用户都保留 5 条。修改原回滚的目标时，`target-different-rollback-reply.json` 记录了编号冲突。 [本机演示入口](RUNBOOK.md#恢复备份后重试原开关回滚)

再用回滚前的第 2 版备份做对照。打开这一轮的 `target-rollback-first-write-reply.json`，同一个原回滚请求现在产生第 4 版。并排展示 `dev-target-before-retry.jsonl` 和 `dev-target-rollback-applied.jsonl`，两批从 4 条和 5 条变为各 5 条。紧接着第二次重试，才取回这笔第 4 版的结果。讲解时用两份 `backup-point-sql.json` 指出哪份备份保存了原回滚回执。 [较早备份演示](RUNBOOK.md#恢复回滚前的备份)

重发请求之前，先并排展示两轮的 `target-check-before.json`。读出旧结果版本、当前版本和目标历史，再解释为什么缺少回执的一轮需要先确认。 [只读核对命令](RUNBOOK.md#只读核对命令)

配置回滚可补看客户端的订阅进度。有回执的一轮，报告同时显示回执第 3 版、当前第 4 版和命名空间进度 5。缺少回执的一轮，回滚真正落库后，`client.log` 记录客户端从进度 4 确认到 5。并排展示 `target-replay.json` 和当前读回，说明调用方取旧结果与客户端接收变更各有自己的证据。 [配置恢复演示](RUNBOOK.md#恢复后核对配置回滚与订阅)

现场有多条待核对的回滚时，打开同一恢复库的 `target-batch-mixed.json`。配置和开关结果按清单顺序排列。用同编号但修改理由的记录、换环境的记录，说明为什么报告会把它们留给人工确认。 [批量报告入口](RUNBOOK.md#批量只读核对)

## 演示从旧备份恢复时怎样核对回滚

准备服务端 JAR，沿用上面的 Python 与 MySQL 工具。在现场前提前跑完，终端的 `Evidence:` 会给出结果目录。一次演示从两个独立空库开始，源库先保存备份，再多做一笔带编号回滚。后续核对和写入都在恢复库演示。 [运行说明](RUNBOOK.md#从空库演示备份恢复与并发核对)

| 顺序 | 打开什么 | 可以怎么讲 |
| --- | --- | --- |
| 1. 备份之后又写入 | `backup.json`、`source-after-backup.json` | “备份里有两份回执。备份做完以后，源库又回滚了一次，把上限从 20 恢复为 10，保存成第 3 版。” |
| 2. 恢复旧备份 | `backup-replay.json`、`before.json` | “备份里已有的编号仍能取回第 2 版回执。备份以后发生的那笔回滚，在恢复库还查不到。报告同时告诉我当前是第 2 版，准备回滚到第 1 版。” |
| 3. 核对途中完成一次回滚 | `commit-while-waiting.json`、`overlap.json` | “演示中已确认需要补做回滚。我让另一份批量核对停在中间，再提交回滚。独立查库已看到第 3 版，刚才开始的报告仍看到第 2 版和空回执。前后几条都来自同一个读取时点。” |
| 4. 重查并重试同一编号 | `fresh.json`、`pending-replay.json` | “重新核对就能看到第 3 版、目标历史和新回执。再发同一请求只取回已保存的结果，整轮只增加一笔历史和一份回执。” |

可以用一句话收尾。“回执回答某次请求当时写成了什么，当前版本回答现在在用什么。备份点决定恢复库记得哪些请求，批量核对给出同一个时点的证据。” 如果追问同编号能否改目标，`fresh.json` 的第四条用同号查目标第 3 版，明确报告 `DIFFERENT_REQUEST`。 [实际验收](CURRENT_STATE.md#config-plan106--2026-12-06)
