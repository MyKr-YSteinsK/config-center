# config-center 审查与升级提案

2026-12-02，Plan27 至 Plan29 已完成单仓 Java 消费者的配置变更、故障恢复和 Feature Flag 灰度演练。Plan30 至 Plan33 已验收本地只读配置历史、分页、逐行差异和两个历史版本的对照。Plan34 把浏览器验收接入 CI，Plan35 验收查询期间遇到写入时的一次补读。后续扩展由所有者按使用需求选择。Plan18 快照保留其原审查基线。 [当前验收入口](../project/CURRENT_STATE.md) · [待审优先级](#待审优先级) · [固定证据索引](PROJECT_CONTEXT.md#固定证据索引)

## 单仓已验收范围

表内结论以相应构建、环境和场景为限。 [当前状态](../project/CURRENT_STATE.md) · [决定](../project/DECISIONS.md) · [运行手册](../project/RUNBOOK.md)

| 验收主题 | 已验证范围 |
| --- | --- |
| 首轮已完成 | 三条 CLI 请求链经真实 HTTP 验证；两类回滚保留满长原因，V2 旧库真实升级；有数据和空列表均支持条件请求。构建与运行证据见 [当前状态](../project/CURRENT_STATE.md)。 |
| 已完成 · CLI 与 Watch 故障恢复 | 通知后配置读取失败时保留待同步状态，允许在相同轮次内有限等待和直接补取。真实 JAR 与 CLI 验证只写一次仍可恢复，以及 H2 重启后重同步。确认游标与恢复时长见 [当前状态](../project/CURRENT_STATE.md)。 |
| 已完成 · 写入竞争与 MySQL 一致性 | 已在真实 HTTP/MySQL 核对重叠写入、历史与 revision，并把复现的锁冲突映射为 409。实包响应丢失核对区分当前、历史、效果与归因。[并发与身份矩阵](../project/WRITE_CONSISTENCY.md) |
| 已完成 · 精确名称与 V4 | 写授权、当前标识、历史归属、Watch 和灰度统一使用精确名称。真实 V3 库演练无映射拒绝、部分 DDL 失败、独立备份恢复与再升级。旧缓存与新 CLI 独立。 [迁移合同](../project/IDENTITY_MIGRATION.md) |
| 已完成 · V5 写入回执 | 真实 HTTP 的四种写入接受可选编号，成功回执和业务同事务。实包验证断连后用原意图重试、重启同库仍读回原结果。create-only 和回滚版本条件另审。[写入回执](../project/WRITE_RECEIPTS.md) |
| 已完成 · 写入调用链精简 | 每域聚合保存、历史收尾。HTTP 适配集中授权和请求头，回执执行器负责编号事务。旧数据、旧回执及读写协议通过对照。 [前后实测](../project/CURRENT_STATE.md#config-plan08--2026-11-25) |
| 已完成 · 实包夹具维护 | 三处 JVM 夹具共享启动、端口判定和有界清理。用已退出进程复现并修正端口误判，用原入口复跑实包。 [Plan09 实测](../project/CURRENT_STATE.md#config-plan09--2026-11-25) |
| 并发测量 | Plan19 定位了不同命名空间竞争同一 Java 条带锁的等待。Plan20 在原 B 组合成负载下验证 256 条带的吞吐为 64 条带的 2.40–2.57 倍。共享 revision 行的额外成本仍待归因。 [逐对数据和适用范围](../project/MYSQL_STRIPE_COMPARISON.md) |
| Watch 限流与诊断 | Plan12 修复异步回包二次判定，Plan17 区分 CLI 终止的三个阶段，Plan46 实包用 CLI 的追踪号查出普通限流和等待位耗尽各自的服务端原因。 [Plan12](../project/CURRENT_STATE.md#config-plan12--2026-12-01) · [Plan17](../project/CURRENT_STATE.md#config-plan17--2026-12-01) · [Plan46](../project/CURRENT_STATE.md#config-plan46--2026-12-03) |
| Watch 等待位回收 | Plan48 用实包分别触发分组与全服务的容量拒绝。提交、自然超时和提前断开后的名额均经下一条真实请求复用。提前断开的回收时机见实测。 [Plan48](../project/CURRENT_STATE.md#config-plan48--2026-12-03) |
| Watch 断开日志 | Plan67 在实包中识别已确认的异步回包断连，保留一条带原追踪号的调试日志。以断开、重新登记和正常回包核对名额，保留真正的系统错误。 [实测记录](../project/CURRENT_STATE.md#config-plan67--2026-12-03) |
| Watch 异步失败追踪号 | Plan68 用真实 HTTP 并行验证两条回包失败和一条健康请求。两种来源的追踪号都贯穿 500 响应头、错误正文和服务日志。 [实测记录](../project/CURRENT_STATE.md#config-plan68--2026-12-03) |
| 导出应对 Watch 500 | Plan69 用普通客户端 JAR 核对异步 Watch 的 500、终端与服务日志的追踪号、保留缓存及导出顺序。同一进程解除故障后自动确认已提交的 v2，并继续接收 v3。 [实测记录](../project/CURRENT_STATE.md#config-plan69--2026-12-03) |
| 持续报错后的退出和重启 | Plan70 实测长故障用尽恢复窗口。终止摘要补上最后一次 HTTP 失败的追踪号，故障时保住原缓存，服务恢复后重启确认 v2 并导出 15 条。 [实测记录](../project/CURRENT_STATE.md#config-plan70--2026-12-03) |
| 服务仍故障时启动导出 | Plan71 用旧缓存和预先传入的文件实测启动。持续 503 时零导出且原缓存完整；恢复收到 200 后，只按已保存的 v2 输出一次。 [实测记录](../project/CURRENT_STATE.md#config-plan71--2026-12-04) |
| 缓存确认与校验标签错误 | Plan72 在启动暂遇 503 后核对两种 304。标签匹配时从已确认的缓存导出一次。标签不符时给出具体错误、退出并保留原缓存。 [实测记录](../project/CURRENT_STATE.md#config-plan72--2026-12-04) |
| 导出文件夹有坏数据 | Plan73 核对普通导出与按用户去重的 15 行输入。8 条错误各有对应结果，7 条有效批次按原顺序交付。只有有效的去重批次触发旗标评估。 [实测记录](../project/CURRENT_STATE.md#config-plan73--2026-12-04) |
| 导出上限的修复和回滚 | Plan74 在同一进程中核对四次确认。非法初值提示错误，v2 恢复导出，非法 v3 沿用 v2，回滚后按 v4 导出原序 12 条。 [实测记录](../project/CURRENT_STATE.md#config-plan74--2026-12-04) |
| 导出接收端提前关闭 | Plan75 用本机管道接收一批后断开。第二批写入失败，在标准错误给出提示，进程退出 1，服务端回收等待位。 [实测记录](../project/CURRENT_STATE.md#config-plan75--2026-12-04) |
| 批次处理期间更新上限 | Plan76 在上调和回滚时各暂缓一次去重回包。正在处理的批次沿用原上限，已排队的下一批按新上限执行。四批分别输出 3、5、5、3 条。 [实测记录](../project/CURRENT_STATE.md#config-plan76--2026-12-04) |
| 去重重试期间调整设置 | Plan77 暂缓 503 回包，调高上限并关闭去重。重试使用新开关和原批次的上限，排队批次使用新上限。两批分别输出 3、5 条，各交付一次。 [实测记录](../project/CURRENT_STATE.md#config-plan77--2026-12-04) |
| 去重服务持续报错后恢复 | Plan78 实测三次 503 后暂停评估。暂停期间上限正常更新，下一批按新上限导出且未发出评估请求。同一进程恢复后连续两批重新去重。 [实测记录](../project/CURRENT_STATE.md#config-plan78--2026-12-04) |
| 配置补读和去重同时失败 | Plan79 实测两种恢复顺序。先恢复去重时按旧上限去重，先恢复配置时按新上限保留重复 ID。两项都恢复后，同一进程按新上限去重，并确认下一次更新。 [实测记录](../project/CURRENT_STATE.md#config-plan79--2026-12-04) |
| 把导出结果交给下游程序 | Plan80 用辅助脚本将结果保存为 UTF-8 JSONL。混合输入保留批次错误和后续成功结果。进程失败时保留此前发布的文件和本次诊断。 [实测记录](../project/CURRENT_STATE.md#config-plan80--2026-12-04) |
| 从空库演示到文件交付 | Plan81 在两版 PowerShell 从空库各生成两份结果，按原序写出 3 条和 5 条。独立 HTTP 读回核对版本及原因。 [演示入口](../project/DEMO.md#从空库导出两份结果文件) |
| 导出文件缺少批次时的保护 | Plan82 复现程序退出 0 却用空文件或部分结果覆盖原文件。辅助脚本发布前核对批次数，失败时保留此前结果。 [实测记录](../project/CURRENT_STATE.md#config-plan82--2026-12-04) |
| 导出目标文件被占用 | Plan83 在 Windows 由独立进程持有旧文件，确认替换失败时保留原文件，释放后同命令发布完整结果。替换失败的目标路径和原因同步写入诊断日志。 [实测记录](../project/CURRENT_STATE.md#config-plan83--2026-12-04) |
| 多次导出同时发布 | Plan84 用 2 批和 3 批两份输入核对独立目标及同一目标的两种发布顺序。独立目标各保留完整结果，共用目标逐次读到完整快照。 [实测记录](../project/CURRENT_STATE.md#config-plan84--2026-12-04) |
| 从两个环境交付独立结果 | Plan85 用同名配置和同一份输入核对两个环境的文件及实时订阅。只修改开发环境，上限从 2 到 5。测试环境维持 4，订阅进度和历史也各自对应。 [实测记录](../project/CURRENT_STATE.md#config-plan85--2026-12-04) |
| 按环境独立启用导出去重 | Plan86 只打开开发环境的同名开关。该环境的试点用户从 5 条变为 4 条，其他用户继续保留重复项。实包核对文件、判断和独立开关历史。 [实测记录](../project/CURRENT_STATE.md#config-plan86--2026-12-04) |
| 两个环境用同一编号保存开关 | Plan87 在开发和测试环境用同一编号保存不同状态。两次重试各返回原回执，历史和实包导出结果保持一致。 [实测记录](../project/CURRENT_STATE.md#config-plan87--2026-12-04) |
| 回滚一个环境后重试旧开关写入 | Plan88 回滚开发环境后重试旧编号。回执返回开启的 v2，当前仍是关闭的 v3，试点用户导出恢复为 5 条。测试环境继续使用自己的状态。 [实测记录](../project/CURRENT_STATE.md#config-plan88--2026-12-04) |
| 面试演示回执和当前状态 | Plan89 将两个环境、旧回执、当前开关和导出文件串成一段可从空库演示的流程。 [现场讲解](../project/INTERVIEW.md#演示回滚后的旧回执与当前导出) |
| 拒绝用旧编号保存新开关设置 | Plan90 实包核对 409、原回执、开关历史和导出文件。只换新编号即成功保存新版本。 [实测记录](../project/CURRENT_STATE.md#config-plan90--2026-12-04) |
| 同一编号收到两份同时提交的开关设置 | Plan91 对照相同和不同内容的并发请求。隔离 H2 和 MySQL 各验证一轮一笔保存，导出文件符合成功保存的设置。 [实测记录](../project/CURRENT_STATE.md#config-plan91--2026-12-04) |
| 保存去重开关时客户端断开 | Plan92 用同一实包对照请求未送达和成功回信丢失。重试前后的文件、历史和 SQL 说明了当时生效的是哪一份开关设置。 [实测记录](../project/CURRENT_STATE.md#config-plan92--2026-12-05) |
| 开关写入断线后重启服务 | Plan93 保留隔离 MySQL，重启服务后取回原回执。用新编号保存新设置后，旧结果依然可取，导出跟随当前开关。 [实测记录](../project/CURRENT_STATE.md#config-plan93--2026-12-05) |
| 从较早的 MySQL 备份恢复去重设置 | Plan94 用两套隔离 MySQL 验证备份内编号能重放，备份后编号在前置版本匹配时只补写一次。用 SQL 和文件核对两库的当前设置。 [实测记录](../project/CURRENT_STATE.md#config-plan94--2026-12-05) |
| 恢复库已有更新时重试备份后的开关保存 | Plan95 验证恢复库已经保存试点设置时，旧请求遇到版本冲突。读回当前版本并换新编号后，保存与导出正常生效。 [实测记录](../project/CURRENT_STATE.md#config-plan95--2026-12-05) |
| 在面试中对照两种备份恢复结果 | Plan96 将版本匹配时的补写、版本冲突及确认新保存串成同一份讲解，逐步指出可展示的回执、历史和导出文件。 [现场讲解](../project/INTERVIEW.md#演示恢复备份后的两种重试结果) |
| CI 实包检查并行 | Plan97 让两组检查复用同一次构建的 JAR，保留原测试命令和日志路径。 [耗时与覆盖](../project/CURRENT_STATE.md#config-plan97--2026-12-05) |
| CI 核对开关的两种备份恢复结果 | Plan98 用两对独立 MySQL 在同一次构建后并行核对补写与版本冲突，并跟踪工作流耗时。 [验收记录](../project/CURRENT_STATE.md#config-plan98--2026-12-05) |
| 恢复备份后重试原开关回滚 | Plan99 对照原回滚回执、后续保存的开关、两种环境的导出文件和完整 SQL 快照。 [验收记录](../project/CURRENT_STATE.md#config-plan99--2026-12-05) |
| 回滚前备份缺少成功记录 | Plan100 对照旧回滚首次在恢复库执行与随后重放，记录恢复切换时需核对的回执、当前值与目标历史。 [验收记录](../project/CURRENT_STATE.md#config-plan100--2026-12-05) |
| 只读核对开关回滚 | Plan101 用同一份只读 MySQL 快照核对原请求意图、回执、当前开关和目标历史。 [验收记录](../project/CURRENT_STATE.md#config-plan101--2026-12-05) |
| 只读核对配置回滚及订阅 | Plan102 增加配置当前版本、目标历史和订阅进度的核对，用真实 Java 客户端对照了重放和新回滚。 [验收记录](../project/CURRENT_STATE.md#config-plan102--2026-12-05) |
| 批量只读核对回滚 | Plan103 在同一快照逐笔核对配置和开关请求，用同一份报告给出回执匹配数及需人工确认的条目。 [验收记录](../project/CURRENT_STATE.md#config-plan103--2026-12-05) |
| 减少批量核对的重复读取 | Plan104 用两份普通 JAR 对照。1,000 条清单中，重复编号组的查询数从 3,202 降至 22，编号各不相同组降至 1,017。各组报告逐字节一致。 [实测结果](../project/CURRENT_STATE.md#config-plan104--2026-12-05) |
| 核对全不同对象和同期写入 | Plan105 对照同一应用环境的不同配置键和分属不同应用的配置，并在核对暂停期间提交一次回滚。原报告保留写入前的读取时点，重新核对读到写入后的结果。 [实测结果](../project/CURRENT_STATE.md#config-plan105--2026-12-05) |
| 从空库演示恢复和并发核对 | Plan106 把备份时已有的回执、备份后遗漏的回执、恢复库补做回滚和两次核对串成一轮。 [面试讲解](../project/INTERVIEW.md#演示从旧备份恢复时怎样核对回滚) |
| 在 CI 核对恢复期间的一致读取 | Plan107 在现有 MySQL 恢复矩阵复跑 Plan106，并归档每次运行的合成报告与日志。 [报告入口](../project/RUNBOOK.md#从空库演示备份恢复与并发核对) |
| 从 README 首次上手 | Plan108 把构建、本地演示、手动健康检查和 CI 结果放在首页。Plan119 用 Windows PowerShell 5.1 和 PowerShell 7 核对默认及替换端口、浏览器历史和空 H2 检查，再用独立 MySQL 验证重启与 CLI 恢复。 [上手入口](../../README.md#prerequisites-and-build) · [首次运行记录](../project/CURRENT_STATE.md#config-plan119--2026-12-06) |
| 排查写入拒绝和断线 | Plan120 在同一份合成配置上对照无写权限、两个 409 的正文及两种失联结果。独立 MySQL 核对了回执与当前值、历史、订阅进度。 [排查步骤](../project/DEMO.md#排查写入拒绝和断线) · [验收](../project/CURRENT_STATE.md#config-plan120--2026-12-07) |
| 浏览器和 CLI 跨服务重启 | Plan121 在同一标签页和导出进程里对照 H2 空库及 MySQL 同库恢复。同一配置在断线时仍显示已有对照，并标记为上次读取。 [重启演练](../project/DEMO.md#重启服务后继续导出) · [实际验收](../project/CURRENT_STATE.md#config-plan121--2026-12-07) |
| 读懂导出的故障提示 | Plan122 用同一进程对照真实断线、空库、无效上限及恢复。提示给出已采用的版本和上限，并用每批实际输出及 UTF-8 JSONL 核对兼容。 [导出状态演练](../project/DEMO.md#看懂导出客户端的状态) · [实测记录](../project/CURRENT_STATE.md#config-plan122--2026-12-07) |
| 导出中断后保留旧文件并重跑 | Plan123 用真正的 Java 进程对照启动断线、生成首批后失败以及原命令重跑。前两次保留完整旧文件，成功后一次交付有序的三批结果。 [文件恢复演练](../project/DEMO.md#导出失败后重跑) · [实测记录](../project/CURRENT_STATE.md#config-plan123--2026-12-07) |
| 从结束日志找到最近一次请求错误 | Plan124 用真实 CLI 对照拒绝连接、HTTP 503 和读超时。恢复结束时可从一行读到最近一次实际失败，成功确认会清除本轮的原因和追踪号。 [排查说明](../project/RUNBOOK.md#怎样判断最后一次请求为什么失败) · [实测记录](../project/CURRENT_STATE.md#config-plan124--2026-12-07) |
| 合并持续故障的重复警告 | Plan125 保留首次告警、阶段和原因变化及新的追踪号，在成功确认或退出时汇总重复条数。用真实请求及导出文件对照恢复过程。 [实测记录](../project/CURRENT_STATE.md#config-plan125--2026-12-07) |
| 从导出汇总判断批次和文件交付 | Plan126 在终端及日志报告文件交付状态、成功和错误批次，以及前十个错误行号。正常、混合、中断重跑及并行替换分别用实包核对。 [汇总用法](../project/RUNBOOK.md#读懂导出结束汇总) · [实测记录](../project/CURRENT_STATE.md#config-plan126--2026-12-07) |
| 从导出汇总排障并重新交付 | Plan127 用一次隔离 H2 演练补齐上限、修正指定坏行，以及服务恢复后重跑。每条路径核对完整文件。 [排障演练](../project/DEMO.md#导出失败后重跑) · [实测记录](../project/CURRENT_STATE.md#config-plan127--2026-12-07) |
| 成功导出后的环境核对 | Plan128 用同名同版本、不同上限的两套配置，演练先用 `qa` 交付、再改 `dev` 重跑。对照真实请求、缓存与两批文件内容。 [排障演练](../project/DEMO.md#导出已成功但环境选错) · [实测记录](../project/CURRENT_STATE.md#config-plan128--2026-12-07) |
| 在导出摘要核对选定配置 | Plan129 在文件交付摘要显示 Java 客户端选定的应用、环境和键。连接失败时也能核对选中的配置。可从日志查实际读到的上限。 [读懂摘要](../project/RUNBOOK.md#读懂导出结束汇总) · [实测记录](../project/CURRENT_STATE.md#config-plan129--2026-12-07) |
| 面试时演示导出中断与恢复 | Plan130 用同一份输入对照导出前后、启动和中途故障、恢复后重跑。保留真实配置历史，测试服务关闭后仍可打开讲解。 [现场顺序](../project/INTERVIEW.md#从空库演示导出中断和恢复) · [实测记录](../project/CURRENT_STATE.md#config-plan130--2026-12-07) |
| 演示启动失败时定位原因 | Plan131 在两个演示入口说明缺失的 JAR、当前 Java 版本和启动失败的日志位置。 [操作入口](../project/INTERVIEW.md#演示没启动时怎么查) |
| 下载导出恢复演示材料 | Plan132 将合成输入、前后文件、历史和构建信息放进成功 CI 的可下载材料，现场可以直接讲解。 [下载方法](../project/INTERVIEW.md#下载演示材料) |
| 下载保存断线与原回执演示 | Plan133 对照两次断线、重发后首次保存和原编号重放，并用独立 MySQL 查询的快照核对重放前后。 [下载与讲解](../project/INTERVIEW.md#下载保存断线与原回执演示) |
| 灰度撤回与面试演示索引 | Plan134 在关闭、仅名单、开放一半和撤回四个阶段对照三个用户，将 HTTP 评估、导出和两类历史留在可下载材料。 [三份演示索引](../project/INTERVIEW.md#面试演示索引) |
| 一次下载三套面试材料 | Plan135 将同一次 CI 的三份材料打成一个包，附上文件清单和离线核对。实测能发现文件缺失、内容变化及旧提交混入。 [合集下载与核对](../project/INTERVIEW.md#面试演示索引) |
| 多键更新后断线补读 | Plan137 用 H2 和隔离 MySQL 核对真实断线、补读前的交错写入、旧缓存保留及最后一次 304 确认。 [运行手册](../project/RUNBOOK.md#多键更新与断线补读) · [实测记录](../project/CURRENT_STATE.md#config-plan137--2026-12-07) |
| 五个客户端同时重连 | Plan138 对照仅客户端补读和叠加普通读取的两轮，核对每个进程的退出、缓存和服务端等待位。 [运行手册](../project/RUNBOOK.md#多个客户端同时重连) |
| 五个客户端错峰补读 | Plan139 固定同来源的两次普通读取和五次补读，对比一次放行及间隔半秒分两批放行。记录逐客户端确认耗时和两类拒绝指标，复验接入现有 Watch 作业。 [三轮实测](../project/CURRENT_STATE.md#config-plan139--2026-12-07) |
| 并行验收导出恢复 | Plan109 把 11 项实包检查分到独立的作业，继续复用同次构建。首次整轮 5 分 54 秒，全部 12 项通过。 [耗时与覆盖](../project/CURRENT_STATE.md#config-plan109--2026-12-06) |
| 并行验收 MySQL 双库切换 | Plan110 把长短断线、恢复和原编号重试放入隔离的恢复作业。首轮 MySQL 集成用时 3 分 44 秒，整轮 5 分 26 秒，13 项全部通过。 [耗时与恢复证据](../project/CURRENT_STATE.md#config-plan110--2026-12-06) |
| 并行验收真实 Watch 500 | Plan111 单独运行原专项，后续实包检查提前开跑。首轮 14 项全通过，两条专项结果及用量对照可查。 [报告与耗时](../project/CURRENT_STATE.md#config-plan111--2026-12-06) |
| 减少导出恢复的重复启动 | Plan112 让双故障的两种恢复顺序共用一次测试服务启动，分别保留测试数据、客户端、缓存和故障代理。两轮本机对照各省约 13 和 19 秒，五批导出结果逐组一致。 [隔离及耗时对照](../project/CURRENT_STATE.md#config-plan112--2026-12-06) |
| 并行验收开关保存断线 | Plan113 分段实测启动、读回、写入重试及文件导出，把原断线验收放到独立 CI 作业。两轮本机均核对了未送达时的首次保存和已保存时的原回执重放。 [分段耗时与回归](../project/CURRENT_STATE.md#config-plan113--2026-12-06) |
| 平衡导出与 CLI 作业 | Plan114 测量跨环境回执和 JSONL 文件夹具，把两条原命令移到较早结束的作业。十五项作业继续执行原有场景，各自保留隔离 H2、实包与失败证据。 [分段耗时与回归](../project/CURRENT_STATE.md#config-plan114--2026-12-06) |
| 减少导出启动的重复等待 | Plan115 验证启动时的恢复窗口耗尽、200 和两种 304，两组启动检查共用一次服务启动。复用现有 Watch 作业执行启动检查及原容量命令，两者各有自己的测试服务。 [实测耗时与回归](../project/CURRENT_STATE.md#config-plan115--2026-12-06) |
| 拆分 MySQL 专项和实包重启 | Plan116 对照六组 46 项 MySQL 用例，单列同库重启并复用构建产物。两个环境的只读订阅核对改为同时等待，真实 429 的客户端检查移入 Watch 作业。 [整批对照与验收](../project/CURRENT_STATE.md#config-plan116--2026-12-06) |
| 复用恢复库的已启动服务 | Plan117 分段计量双库切换。短断线续用已验证的恢复服务，两次长断线仍分别在原地址完成真实切换。核对切换前后的数据、旧编号回执及故障时的进程退出。 [整批对照与验收](../project/CURRENT_STATE.md#config-plan117--2026-12-06) |
| 合跑导出检查及提前准备第二类 429 | Plan118 让导出的两类环境隔离、CLI 的两类输入和输出检查分别共用一次 H2 启动。两类 429 继续各用自己的限流设置，第二个服务的启动与第一组请求检查重叠。 [整批对照与验收](../project/CURRENT_STATE.md#config-plan118--2026-12-06) |
| 恢复、启动与读回 | Plan13 已验证 V5 跨独立 MySQL 恢复及旧编号重放。Plan14 已验证空卷与保卷重建。Plan15 已验证启用 CRLF 转换的 Windows 检出直接构建和 HTTP 健康。 [Plan13](../project/CURRENT_STATE.md#config-plan13--2026-12-01) · [Plan14](../project/CURRENT_STATE.md#config-plan14--2026-12-01) · [Plan15](../project/CURRENT_STATE.md#config-plan15--2026-12-01) |
| 客户端缓存落盘 | Plan16 验证独占临时文件和替换失败清理。Plan47 的实包在保存失败时联网读到 v2，服务不可读时重启仍用已保存的 v1。重新保存后可在重启时读回 v2，也验证了损坏文件的忽略和在线修复。多实例共用路径时，最后一次成功替换决定磁盘快照。 [Plan16](../project/CURRENT_STATE.md#config-plan16--2026-12-01) · [Plan47](../project/CURRENT_STATE.md#config-plan47--2026-12-03) |
| CLI 观察变更 | Plan25/26 用同一 CLI 进程确认配置值 `10 → 20 → 10`，并独立读回旧编号重放后的当前值、历史和 revision。该场景已进入 CI。 [实包步骤](../../README.md#rehearse-a-configuration-change) · [Plan26 双作业 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46828356542) |
| 同环境的多项配置 | Plan49 将同组两项配置的创建、更新和单键回滚接入浏览器与 CLI 联合验收。整组 Watch 确认到 revision 5，缓存和历史页分别对上两项的 v3 与 v2。 [实测记录](../project/CURRENT_STATE.md#config-plan49--2026-12-03) |
| MySQL 上的订阅恢复 | Plan50 更换服务进程后对照两项当前值、历史、Flyway 记录及整组 revision。同一 CLI 在原地址继续等，下一笔写入确认 revision 6。 [实测记录](../project/CURRENT_STATE.md#config-plan50--2026-12-03) |
| 从较早备份继续订阅 | Plan51 把 revision 2 的备份恢复到独立 MySQL。同一 CLI 从已确认的 4 回到 2，重新保存两项配置到本机缓存，再收到恢复库的 revision 3。 [实测记录](../project/CURRENT_STATE.md#config-plan51--2026-12-03) |
| 恢复旧备份后重发保存 | Plan52 验证保留的回执可返回原结果。备份后才完成的请求按恢复库版本判断，实测一笔冲突和一笔重新保存。再次重发成功编号只返回新回执，源库保持原样。 [实测记录](../project/CURRENT_STATE.md#config-plan52--2026-12-03) |
| 同编号恢复后复核配置 | Plan53 复现两库都为 revision 4 时旧 CLI 保留了源库缓存。新版在报告断连后补读一次，切库拿到 200 并更新，同库重启拿到 304 并保留缓存。后续空等继续只轮询。 [实测记录](../project/CURRENT_STATE.md#config-plan53--2026-12-03) |
| 短故障后的配置复核 | Plan54 用一次受控 503 验证 HTTP 内部重试成功的切换。两库 revision 相同，新版 CLI 仍补读一次并更新缓存，切换前后的正常空等仅发 Watch 请求。 [实测记录](../project/CURRENT_STATE.md#config-plan54--2026-12-03) |
| 正文中断后的恢复 | Plan55 实测分块和定长正文截断均可重试。列表补读连续中断时保留旧缓存，恢复后确认新 revision。完整错误 JSON 和 429 保留终止行为。 [实测记录](../project/CURRENT_STATE.md#config-plan55--2026-12-03) |
| 无报错切库 | Plan56 用两套同编号的 MySQL 复现 CLI 在所有 Watch 均成功时继续使用旧值。按每 1、2、4 次空等测量补读耗时和请求数。 [实测记录](../project/CURRENT_STATE.md#config-plan56--2026-12-03) |
| 可选的定期核对 | Plan57 交付 `demo.watch.recheckOnIdle`。同库用 304 确认，切库后读取新值。恢复沿用已有的补读路径，导出在断线时继续使用已确认配置，恢复后跟随普通更新。 [实测记录](../project/CURRENT_STATE.md#config-plan57--2026-12-03) |
| 多客户端核对开销 | Plan58 对照 4、8 个实包 CLI，开启时连续四次空等多发 8、16 次条件读取。启用组都在第二次空等后发现无报错切换，保存耗时的对照随轮次变化。 [实测记录](../project/CURRENT_STATE.md#config-plan58--2026-12-03) |
| 默认限流下的多客户端核对 | Plan59 使用默认 10 秒等待。五个开启组客户端的核对与同来源的额外列表读取重叠时，一条在补读阶段收到普通 429。随后保存成功，仍在订阅的四个客户端确认新值。真实 MySQL 还区分了 Watch 的频率拒绝和等待位拒绝。 [实测记录](../project/CURRENT_STATE.md#config-plan59--2026-12-03) |
| 同时启动与保存后轮询 | Plan60 用真实 CLI 核对首次读取、首次补读和保存后继续轮询的 429。终止摘要后说明发生在哪一步、有追踪号时怎样查日志。 [实测记录](../project/CURRENT_STATE.md#config-plan60--2026-12-03) |
| 429 后手动恢复 | Plan61 分别实测普通限流恢复后读到新配置的 200，以及等待位释放后确认旧缓存的 304。两组重启后都继续订阅，导出跟随最新一次保存。 [恢复说明](../project/RUNBOOK.md#429-后手动恢复) |
| 单仓演示 | Plan62 用同一配置键串联启动、保存、回滚、Watch、历史对照和导出。原批次按顺序导出 10 → 15 → 10 条，浏览器展示 v3 的回滚原因。已按实际 PowerShell 命令和 Edge 验证。 [演示入口](../project/DEMO.md) |
| 持久化演示 | Plan63 用隔离 MySQL 运行同一演示。服务恢复后 v3 和三条原历史保持一致，原导出进程自动核对 v3，并在下一次保存后导出前 8 条。 [实测记录](../project/CURRENT_STATE.md#config-plan63--2026-12-03) |
| Java 业务消费 | Plan27 在一个消费进程中逐个核对导出的记录 ID。创建、更新、冲突、回滚和旧编号重放分别交付 10、15、15、10、10 条。 [实测记录](../project/CURRENT_STATE.md#config-plan27--2026-12-02) · [复跑命令](../../README.md#export-records-with-a-live-configuration-limit) |
| 回包丢失与导出 | Plan65 在独立 H2 和 MySQL 实测原编号在回滚前后均返回 v2。每次重试后，导出和历史对应当时的当前值，MySQL 保有一条 v2 回执。 [中文演示](../project/DEMO.md#保存成功但没收到回复) · [实测记录](../project/CURRENT_STATE.md#config-plan65--2026-12-03) |
| 导出期间的故障恢复 | Plan28 在补读收到 503 期间用 v1 导出 10 条，恢复后无需再写即用 v2 导出 15 条。随后确认读到了非法 v3，同一进程继续用合法 v2。 [实测记录](../project/CURRENT_STATE.md#config-plan28--2026-12-02) · [复跑命令](../../README.md#export-during-a-configuration-read-outage) |
| 配置与灰度共同影响业务 | Plan29 在同一 Java 进程中逐批评估去重开关。关闭、白名单、50% 分桶边界、回滚和评估 503 都有实际记录 ID 与 HTTP 对照。 [实测记录](../project/CURRENT_STATE.md#config-plan29--2026-12-02) · [复跑命令](../../README.md#roll-out-export-deduplication) |
| 双用户灰度演示 | Plan64 让同一进程按顺序演示关闭、只开放给名单、50% 分桶和撤回。两位用户的实际输出条数依次为 `5/5 → 4/5 → 4/4 → 5/5`，通过 HTTP 读回四个开关版本。 [中文演示](../project/DEMO.md#给部分用户开启导出去重) · [实测记录](../project/CURRENT_STATE.md#config-plan64--2026-12-03) |
| 三分钟面试演示 | Plan66 把保存回滚、断线重试和分批开放串进同一个 H2 服务、同一个导出进程。实跑 14 个批次，核对配置和开关的独立历史。 [现场讲解](../project/INTERVIEW.md) · [实测记录](../project/CURRENT_STATE.md#config-plan66--2026-12-03) |
| 浏览器中的配置历史 | Plan30 用实包演示当前 v3 与 v2 的值不同、v3 与 v1 的值相同。页面显示版本号和回滚原因，使用现有两条 GET。 [实测记录](../project/CURRENT_STATE.md#config-plan30--2026-12-02) · [页面用法](../../README.md#browse-configuration-history) |
| 浏览器历史分页 | Plan31 通过现有游标逐批读出 105 个合成版本。验收分页失败重试、新写入后的对照快照、切换精确键和 19 位游标。 [实测记录](../project/CURRENT_STATE.md#config-plan31--2026-12-02) |
| 浏览器逐行差异 | Plan32 逐项核对多行值的删除、新增、行号及行尾。实包覆盖回滚、同值比较和只改末尾换行。 [实测记录](../project/CURRENT_STATE.md#config-plan32--2026-12-02) |
| 两个历史版本对照 | Plan33 在当前为回滚版本 v3 时，实包对照 v1 → v2 的原值和逐行差异。分页失败后保留两侧选择，加载成功后能选择更早的两个版本。 [实测记录](../project/CURRENT_STATE.md#config-plan33--2026-12-02) |
| 历史页 CI 回归 | Plan34 的 `build-test` 使用当次构建的服务端 JAR 运行 Chromium 验收。已用缺页包核对用例能报告 404 并以非零退出。 [实测记录](../project/CURRENT_STATE.md#config-plan34--2026-12-02) |
| 历史查询遇到写入 | Plan35 在真实读取之间保存 v2，浏览器补读一次后显示一致的 v2。实包也验证了连续不一致、HTTP 503 和换键取消。 [实测记录](../project/CURRENT_STATE.md#config-plan35--2026-12-02) |
| CLI 地址带路径前缀 | Plan36 实包保留服务地址的既有编码，通过代理读配置、确认 Watch 游标、用 ETag 补读并评估旗标。 [实测记录](../project/CURRENT_STATE.md#config-plan36--2026-12-02) |
| CLI 缓存局部损坏 | Plan37 实包跳过类型错误的条目，其他条目在 503 时可用作旧值，恢复后可凭 ETag 得到 304。 [实测记录](../project/CURRENT_STATE.md#config-plan37--2026-12-02) |
| CLI 配置列表校验 | Plan38 实包在 Watch 补读拒绝了异常 HTTP 200，游标停在上次确认的版本，磁盘缓存保留上次有效列表。 [实测记录](../project/CURRENT_STATE.md#config-plan38--2026-12-02) |
| CLI 旗标响应校验 | Plan39 实包统一核对普通模式和导出模式的求值。异常布尔字段在普通模式报错，导出批次保留重复项，恢复后同一进程按合法决定去重。 [实测记录](../project/CURRENT_STATE.md#config-plan39--2026-12-02) |
| CLI 导出文件兼容 | Plan40 实包通过标准输入重定向处理带 UTF-8 BOM 的文件，普通导出和按用户去重均接收首批记录。 [实测记录](../project/CURRENT_STATE.md#config-plan40--2026-12-02) |
| Windows 本地上手 | Plan41 实跑 README 示例，确认两版 PowerShell 都能读到配置、核对 304、显示中文旗标决定和读到变更通知。 [实测记录](../project/CURRENT_STATE.md#config-plan41--2026-12-02) |
| 历史页入门 | Plan42 在 Windows 上实跑 README 的保存、修改和回滚步骤。浏览器可对照 `10 → 20 → 10` 留下的三条版本并查看回滚原因。 [实测记录](../project/CURRENT_STATE.md#config-plan42--2026-12-02) |
| 历史页操作与启动选择 | Plan43 支持点版本号选择起始版本，区分空范围、键名未命中和连接失败。实包对照 H2 重启与 MySQL 保卷重建，记录两种模式的数据保留结果。 [实测记录](../project/CURRENT_STATE.md#config-plan43--2026-12-02) |
| CLI 启动与断线提示 | Plan44 增加地址、服务与端口的检查提示。导出可说明仍在使用的版本。隔离实包在 503 和真实连接提前关闭时保留 v1，恢复后自动切到 v2。 [实测记录](../project/CURRENT_STATE.md#config-plan44--2026-12-02) |
| 保存、重试与历史对照 | Plan45 实包串联同时保存、提交后断连和旧编号重试。两套测试库中，回执显示原 v3，历史页显示当前 v4，SQL 核对实际保存次数。 [实测记录](../project/CURRENT_STATE.md#config-plan45--2026-12-02) |

文末的跨仓方案保留作历史备查。近期提案只使用本仓库、隔离服务和合成数据。

## 仓库审查

覆盖服务端控制器、请求校验、错误映射、两类写入与历史、Watch 通知及指标、JPA 和 V1 至 V5，客户端入口、HTTP/重试/断路器/缓存，以及 Maven、CI、Docker/Compose 和已有文档。下表用于核对兼容要求和试验条件。 [当前状态](../project/CURRENT_STATE.md)

| 优先级与范围 | 发现与影响 | 待审处理 |
| --- | --- | --- |
| 已修 · CLI 编码 | 三类 builder 编码一次，HTTP 用 URI 重载发送。真实 CLI 的 `a+b` 与直接请求 `a%2Bb` 命中同一 allowlist。 | 保留六组值的 loopback 传输回归及精确 URL 缓存键。 |
| 已修 · 回滚原因 | 两类请求继续接受 500 个 UTF-16 代码单元，V3 扩宽历史两列。19 位目标版本和满长原因的 533 长度表示在升级后的 MySQL 上逐字读回。 | 保留原历史表示、版本及 revision 的事务回归。 |
| 已完成 · 编号写入归因 | 带编号请求可从回执核对首次成功的效果。无编号写入继续适用历史读回与原版本保护。 | 审查代码结构时保护回执与业务同事务、重放重新授权、写入失败释放占位等验证。保留期和新前置条件另审。 |
| 已修 · MySQL 名称与 JVM 身份 | V3 等值拼写曾共享 SQL 行。V4 对当前身份使用精确 `utf8mb4_0900_bin`，两类历史按 owner 查找且保留原始拼写。 | 保留跨拼写授权、历史、Watch 与并发回归。后续精确名称变更须按迁移合同保护存量。 |
| 已修 · Watch 客户端新鲜度 | 每次有效确认最多覆盖该列表读取之前观察到的 revision。有效 200 或具体 ETag 的 304 可确认，旧缓存回退保持待同步。 | 保住初次观察、低 revision、有限最后一轮和取消回归。数据库重建后追平或超过旧游标时，若实际需要辨认，需在未来评估数据库生命周期标识。 |
| 已修 · 条件 HTTP | 有效空列表和非空列表的独立 `*` 都返回空 body 的 304。其余标签由 MVC 弱比较。列表和 ETag 继续共用快照。 | 有实际查询压力时再评估快照缓存，并保护重建、时间和值变化的失效行为。 |
| HTTP 失败和客户端缓存 | Watch 支持有界恢复、线程取消及终止阶段。已进入的传输可用完既有内部尝试。缓存按精确 URL 存取，实例内串行，逐次独立暂存。 | 若同路径缓存覆盖、慢速响应或磁盘增长成为实际问题，再分别评估跨进程缓存协调、整个请求的截止时间、容量或保留期。 |
| 中 · Feature Flag 模型 | 已有总开关、allowlist、稳定分桶与解释。`userId + ":" + featureName` 与 SHA-256 截取的固定向量已验证。旗标变化与配置 Watch 有不同语义。 | 改算法需另行决定兼容和版本。需要客户端实时获取旗标时单独设计读取/订阅，先验证实际消费者。 |
| 中 · 数据、Compose 和权限 | 主库与测试库分离，读 API、Actuator 细节与本地 key 使用现行 loopback 范围。测试覆盖空库 V1–V5、存量 V2/V3/V4 升级、V4 部分 DDL 失败与独立恢复。 | 若将服务开放给其他用户，先选读取权限、管理认证、密钥轮换、审计身份和展示数据边界。 |
| 限流、trace 与运维可解释性 | `RateLimitInterceptor` 用来源、方法和路径模式取有界 LRU 桶。两种拒绝可按追踪号与 DEBUG 日志核对，并由独立计数统计。进程重启会清空限流和等待状态。 | 有具体容量问题时，按代表性并发核对等待位、拒绝计数和延迟。跨代理部署先审可信来源和 trace 边界。 |
| 中 · 可交付证据 | CI 分开运行快测和 MySQL。CLI 可用 Java 17 运行独立 JAR，CI 在隔离 H2 上验证读取、旗标和跨进程缓存。POM 仍用 `1.0.0`，历史标签指向更早的源码。 | 展示时记录候选构建身份和复现命令。对外发行形式及版本或标签由用户决定。 [CLI 启动与复验](../project/RUNBOOK.md#config-plan21-cli-独立-jar) |

## 候选阶段与验证

### 待审优先级

导出示例已验证实时上限、补读故障恢复和按用户灰度。配置历史已有本地只读页面。下面的候选按实际使用需求选取。

| 使用需求 | 最小投入与进入条件 |
| --- | --- |
| 两种去重设置恢复的自动回归 | 核对如何复用 CI 的隔离 MySQL，自动执行版本匹配补写和版本冲突保护。对照回执、历史与文件，并测量新增检查对整轮耗时的影响。 |
| 多处 Java 代码开始重复接入 | 出现第二处独立用法时，先比较相同的读值、失败处理和更新逻辑，再决定是否提取内部组件。公开 SDK 的接口、依赖与版本承诺另审。 |
| 人工写入频繁或出现新的容量瓶颈 | 有重复操作成本时评估带版本保存的管理 CLI。浏览器写入前单独决定身份和密钥边界。有可复现负载时再测具体等待，沿用固定数据和独立结果核对。 |

### 1. 可靠性和后端结构

同一个变更在正常、竞争、超时、失败重试或回滚场景下，都应能通过当前状态和历史解释结果。

- 兼容基线锁定当前 API、错误 envelope、精确名称、分桶、历史归属与版本、revision 和缓存行为。列表保证单快照和确定性，跨数据库可有不同顺序。沿用 CLI 传输、回滚、ETag、Watch 恢复、精确身份和真实并发回归。新增授权与写入合同仍由所有者决定。
- 分批向模块化单体演进。可以按 `config`、`flags`、`watch` 和共享 HTTP/诊断能力调整包组织。Controller 处理协议和校验，应用服务拥有用例事务，纯 Java 部分承载可单测决策，JPA 模型及仓储负责表和锁语义。先挑一条调用链穿透验证，再移动可重复的其它组件。
- 如果首个产品目标需要发布动作，可用单命名空间的一次可靠提交作原型。复用现有编号写入证据，明确新操作的版本校验、回滚和结果读回策略。发布组合操作涉及自己的事务和回执边界，先单独确认范围。
- 使用 H2 维持快速回归。使用隔离 MySQL 驱动同一 key 的竞争、同 namespace 不同 key 首次写入、失败事务历史不增长、旧库迁移与重启。并发测试用可控屏障；故障演示保存实际请求结果、读回、历史和相关 trace。
- 验收证据包括命令、源码 SHA、JDK/MySQL 版本和数据集范围。性能可报告相同数据量、并发和预热下的 p50/p95、错误率、查询次数、304 比例及 Watch 等待峰值。采到实测基线后再定目标。

### 2. 一个真实 Java 消费者

同仓导出示例已完成正常变更验收。此前考察过 ACGN History Analyzer 的年度报告功能。它已有 Java 后端、React 界面及 Mock 分析说明，可以用合成数据做端到端回放。原设想是由其服务端在处理分析前评估 `analysis.annual-insights`，用专用 app/env 和稳定的演示用户标识。关闭时界面与后台行为一致，开启时固定一批用户得到 Mock 结果，配置服务不可达时执行已决定的默认策略。前端展示功能状态和可恢复提示，业务端保有最终的执行控制。 [Analyzer 项目说明](https://github.com/MyKr-YSteinsK/ACGN-History-Analyzer/tree/e9c8c2656e934fd1d0ccbe7ce694586483d97f42)

建议先经现有 HTTP API 做薄适配。稳定消费方出现后，再评估是否提取 Java SDK 或提供 OpenFeature Provider。后者适合明确默认值、评估上下文和评估详情，需先验证现有语义映射与失败行为。 [OpenFeature 评估规范](https://openfeature.dev/specification/sections/flag-evaluation/)

验收可以用一个固定账号集合展示同输入分桶稳定、白名单覆盖、版本回滚、依赖断开与恢复。记录实际接口、消费端行为、合成数据和执行提交。若后续使用真实应用，另行核对隐私、登录身份、模型花费和数据流；测试用例无需调用外部模型。

另外两个应用适合验证不同的接入方式。

- **ACGN Works Tracker** 已有 Servlet、JDBC、MySQL 及 jQuery 界面。可用一个统计视图开关展示传统 Java Web 的渐进接入。优点是应用场景明确，投入主要在接口适配和旧栈运行。 [作品管理仓库](https://github.com/MyKr-YSteinsK/ACGN-Works-Tracker/tree/15284985dd8b16f9f848ade945a29eb8134e6350)
- **Bangumi Side B** 已有 SQLite 数据和静态/PWA 发布链路。更适合在构建阶段消费配置快照，验证版本可追溯和离线可用。它的线上页面继续保持静态，候选设计应评估能否让可追溯性超过多一个服务的成本。 [Bangumi Side B 说明](https://github.com/MyKr-YSteinsK/bangumi-side-b/tree/b6c21de22be97e3c731452fa470668ed4be9c56d)

### 3. RunProof 作为独立的验证案例

RunProof 的 RPF-51 已有受控的 loopback HTTP adapter，能读取当前值和历史、比较创建/更新、校验过时版本冲突或未授权请求。其后续配置目标合同固定了 `config-center` 基线 `0258b9c`，live 合同还固定旧 JAR SHA-256。接管后构建属于新候选，必须独立复核，保留历史合同和原有证据。 [旧受控 HTTP 适配器](https://github.com/MyKr-YSteinsK/runproof/blob/b076d2c4206683ba96eb8ffc6ae2cd290074af0c/runtime/runproof_runtime/effectwitness/config_http_adapter.py) · [旧构建合同](https://github.com/MyKr-YSteinsK/runproof/blob/b076d2c4206683ba96eb8ffc6ae2cd290074af0c/runtime/runproof_runtime/effectwitness/config_live_contracts.py)

config-center 已独立实测 **提交后响应丢失**。若需要联动，可用其结果为 RunProof 另行设计经批准的新目标合同。用固定合成 key、限定写入、独立读回当前值和历史检验结果。观察到提交时停止重试并归档新版本，观察与预期冲突时停止写入并记录证据。第一版使用确定性驱动和本机隔离环境，保留双方提交、目标 JAR 标识、请求轨迹、预期效果和实际读回。读回与写入若使用同一个后端，证据仍处于同一数据库/服务信任域。

两个仓库继续各自提供独立运行方式。可共享的是 HTTP 契约、合成场景与证据格式。跨仓库改动、更新既有 pin、外部 Provider 或发行物是独立授权。面试时用这一条真实工程案例同时解释 config-center 的事务边界和 RunProof 的验证职责。

### 4. 最小发布工作台

本地只读页已经覆盖按键查询、版本对照及查看回滚原因。作为可选界面扩展，可评审 **选择 app/env → 比较提议值和当前版本 → 提交 → 查看历史/回滚 → 观察生效**。包含加载、空历史、明确的 409、过期编辑和提交结果未知。 [已交付的本地页面](../../README.md#browse-configuration-history)

评审可写工作台时，先确定管理端会话或 BFF、写授权、配置值遮盖与审计。API key 存在服务端边界，浏览器只用对应的最小会话。验证桌面键盘与窄屏操作、应用/环境切换状态、冲突后的重试和 UI 与 API 状态一致。发布前单独批准数据和网络范围。

## 简历交付与决策点

| 选择 | 优先用在 | 可展示的证据 | 成本与依赖 |
| --- | --- | --- | --- |
| 可靠变更 + 最小 Java SDK/消费适配 | Java 后端与平台工程 | 事务与并发冲突、MySQL 迁移、客户端故障恢复、测试报告 | 中，先明确兼容行为和失败策略；对外 SDK 等场景稳定后决策 |
| 可靠变更 + ACGN 消费者 | 偏业务后端及全栈 | 实际 Spring Boot 调用、React 状态、开启/回滚的用户效果 | 中，需要第二项目独立授权和合成数据 |
| 可靠变更 + RunProof | 工程可靠性或 AI 基础设施 | 同一业务效果的受控故障与独立执行读回、可追溯 SHA | 中到高，复用现有适配但需要新候选证据 |
| 一页发布工作台 | 全栈岗位或人工维护流程 | 冲突、回滚、审计与生效的任务路径 | 中，公开发布前另审数据和鉴权 |

单仓 Java 后端的现有简历表述可选写入回执、配置订阅与文件交付、灰度撤回三项。每项都附实现入口和可复核的实测，并给出两道面试追问。 [可直接使用的表述](../project/INTERVIEW.md#简历亮点与面试追问)

待用户确定的争议点包括客户端故障的业务策略、回执保留期和操作员授权、以及只做本地展示还是另外设计公开演示。单仓后续范围按上表的实测维护成本、诊断价值与性能基线决定。
