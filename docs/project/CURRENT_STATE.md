# 当前状态

## Config-Plan61 · 2026-12-03

按基线 `2770541530d6f5bf1207d2d70507935cd33ec3f1` 的 Plan60 实包演练 429 后手动重启。使用 Windows、JDK 17.0.12 和独立 MySQL 8.0.46。请求频率采用默认值，测试命名空间的等待位设为 1，以分别复现两种 429。每组都在原进程退出后，用同一服务地址、作用域和用户目录另起一个进程。 [手动恢复](RUNBOOK.md#429-后手动恢复)

| 场景 | 实测 |
| --- | --- |
| 请求频率拒绝，停机期间有更新 | HTTP 429 在 `watch-poll` 结束原进程，v1 缓存逐字节保留。停机期间保存 v2。额度恢复后，重启带 v1 的标签请求列表，收到 200 并读到 v2；首次 Watch 从 0 确认到 2。随后保存 v3，导出依次为 10 → 7 → 12 条。 |
| 等待位拒绝，停机期间无更新 | 原进程收到 429 时，已有等待占用唯一位置。占位请求超时并释放后，重启带 v3 的标签请求列表，收到 304，复用原有缓存；首次 Watch 从 0 确认到 3。随后保存 v4，导出依次为 12 → 12 → 8 条。 |

两组的拒绝追踪号均与服务端原因和对应计数吻合，退出后保留原缓存。两次重启用不同进程，确认后各跟上一次正常保存；导出逐条核对记录 ID 和顺序。独立 SQL 确认重启与拒绝均未新增历史。结束时只有一项配置、四条历史和 revision 4，回执为空，MySQL 已关闭。原始 HTTP、进程日志、请求指标和 SQL 证据存于 Git 忽略目录 `docs/delete/Config-Plan61/`。

## Config-Plan60 · 2026-12-03

为 Watch 的 HTTP 429 增加一行通俗提示。初次读取提示逐个启动，补读提示等额度恢复后重新读取当前配置，继续轮询则提示请求频率和等待位两种可能原因。有追踪号时引导使用原摘要中的编号查服务端。429 仍结束本次订阅，原终止摘要继续记录阶段、确认游标和错误。 [使用说明](RUNBOOK.md#同时启动与保存后的-429)

以 `219b27648643b5c161fbde5ff21afe5b2f2fa0a2` 的实包为对照，在 Windows、JDK 17.0.12、隔离 MySQL 8.0.46 上实测。服务端用默认限流，CLI 请求 10 秒等待。新旧包的 429 数随请求到达时间变化，追踪号均指向普通频率拒绝。

| 场景 | 实测 |
| --- | --- |
| 六个冷启动首次读取同时到达 | 旧包完整试验有一个首次读和一个首次补读被拒。新版有一个首次读被拒，显示启动提示，另五个完成。 |
| 五个首次补读遇到另一个普通读取 | 把补读请求同步放行后，新旧包各有一个在 `watch-refresh` 阶段收到 429。被拒客户端保留第一次读到的配置，确认游标仍未建立。 |
| 一次保存后立即继续轮询 | 保存返回 200，新旧两组各五个客户端先读到配置 v2 并确认 revision 3。下一次 Watch 中，旧包五个被拒，新版四个被拒、一位完成。退出的客户端保留已确认的新缓存。 |

新包一次试跑的补读请求错开到达，额度及时补充。最终样本在代理对齐这些真实请求，再与一个普通读取同批发送。两次完整试验的独立 SQL 都确认冷启动与补读期间数据一致，正常保存后有两个当前项、三条历史和 revision 3。隔离 MySQL 已关闭。本机 Maven 通过 113 项服务端测试和 137 项客户端测试，H2 实包也核对了普通与等待位 429 的提示、追踪号和拒绝原因。日志、JAR 哈希和 SQL 对照存于 Git 忽略目录 `docs/delete/Config-Plan60/`。 [后续提案](../项目源文件/UPGRADE_ROADMAP.md#待审优先级)

## Config-Plan59 · 2026-12-03

用基线 `e2bd4329ba014cea953ea855a72ee491a5e4c48e` 的 Plan57 实包，在 Windows、JDK 17.0.12 和独立 MySQL 8.0.46 上核对默认限流。CLI 请求实际使用 10 秒等待。普通限流按来源、HTTP 方法和接口计数，默认额度 5、每秒补充 5。两组各有五个同来源客户端，代理先分开首次列表和首次 Watch 补读，再同步放行各轮。 [运行手册](RUNBOOK.md#默认限流下的订阅)

| 场景 | 实测 |
| --- | --- |
| 关闭核对 | 两次正常空等只有 Watch。另一对空等结束时加入同来源的额外列表读取，收到 HTTP 200，CLI 没有继续读列表。下次保存返回 200，五个客户端确认新值。 |
| 开启核对 | 两次正常空等后五个列表请求都回 304。另一对空等结束时加入同来源的额外列表读取后，五个 CLI 补读得到四个 304 和一个 429。被拒 CLI 在 `watch-refresh` 阶段退出，磁盘仍是之前的值。等额度补充后，下一次保存返回 200，仍在订阅的四个 CLI 确认新值。 |
| 普通 Watch 频率拒绝 | 同一来源发起六个 10 秒 Watch，五个登记，一个返回 429。本阶段指标记录普通拒绝 1 次、等待位拒绝 0 次。正常保存唤醒五个等待者。 |
| Watch 等待位拒绝 | 以低于普通限流补充速度登记同命名空间的 60 秒 Watch。64 个登记后接到第 65 个时返回 429。本阶段指标记录普通拒绝 0 次、等待位拒绝 1 次。正常保存唤醒全部 64 个等待者。 |

两种拒绝均以响应的追踪号和 DEBUG 日志归因，返回码都是 HTTP 429 / 业务码 4290。四次阶段保存均返回 200。SQL 核对最终两个当前项、六条历史、revision 6、空回执和成功的 V1–V5。等待位归零，MySQL 已关闭。Plan58 的双客户端小跑也通过了回归。原始 HTTP、CLI 日志、两类指标、实包哈希与 SQL 对照存于 Git 忽略目录 `docs/delete/Config-Plan59/`。这次以预先分相的启动和同来源流量测试日常核对，建议继续按需开启。 [待审提案](../项目源文件/UPGRADE_ROADMAP.md#待审优先级)

## Config-Plan58 · 2026-12-03

以基线 `07eef1afbf2d861ba0bada0495d840a173615c5d` 的 Plan57 实包对照多个命令行客户端关闭和开启定期核对。Windows、JDK 17.0.12 和两套独立 MySQL 8.0.46。固定同一组 64 项配置，两库只有切换标记的值不同。每对按表中顺序轮流启动新进程和独立缓存。每轮量四次空等、四次成功保存和一次无报错切换。代理同步各轮放行，Watch 参数为 1 秒，测试服务关闭限流。 [运行手册](RUNBOOK.md#多客户端核对开销)

| 配对 | 客户端数 | 执行顺序 | 四次空等的 304 数（关闭 / 开启） | 保存中位数毫秒（关闭 / 开启） | 最后一位客户端确认中位数毫秒（关闭 / 开启） |
| --- | ---: | --- | ---: | ---: | ---: |
| 1 | 4 | 关闭 → 开启 | 0 / 8 | 29.18 / 68.78 | 84.50 / 228.96 |
| 2 | 8 | 关闭 → 开启 | 0 / 16 | 39.19 / 30.99 | 162.42 / 176.42 |
| 3 | 4 | 开启 → 关闭 | 0 / 8 | 25.07 / 21.76 | 86.93 / 66.73 |
| 4 | 8 | 开启 → 关闭 | 0 / 16 | 27.24 / 26.56 | 127.30 / 135.84 |

保存时间从发起 POST 计到响应读完。确认时间从同一时点计到最后一个 CLI 带新游标发起下一次 Watch。开启组的 16 笔保存都与至少一次定期读取重叠，共 94 次重叠。保存中位数一对上升、三对下降，开启组单次保存最长 224.75 毫秒。这些配对观测到稳定的额外读取量，写入耗时的方向随轮次变化。

四次开启切换的 24 个客户端都在第二次空等后拿到新库的 200，并在切换后 3.27–3.96 秒发出下一次 Watch。四次关闭切换各观察 7.09–7.99 秒，所有 24 个客户端始终保留源库值。切换全程 Watch 均为 200，SQL 快照逐轮核对了当前、历史和 revision。两库各有 32 次测试保存，结束时各有 64 个配置、97 条历史和 revision 97。两个隔离实例均已关闭。

首跑在 8 客户端组出现两次延后的 Watch 及重试后的 304。代理默认监听队列为 5，正式数据来自将队列设为 32 后的完整复跑。日志、JAR 哈希和逐次 HTTP/SQL 证据保存在 Git 忽略目录 `docs/delete/Config-Plan58/`。建议按需开启。评估默认或常用限流配置下的用法时，先在真实等待参数下补足样本。 [待审提案](../项目源文件/UPGRADE_ROADMAP.md#待审优先级)

## Config-Plan57 · 2026-12-03

交付默认关闭的 `--demo.watch.recheckOnIdle=true`。开启后，连续两次正常空等触发一次带内容标签的配置读取。每次成功读取后重新计数，包括正常更新和断线后的补读。基线 `8cc6acff5ab191380c6d3dcd8c2a077bc1c5eab8`。采用 Windows、JDK 17.0.12、两套独立 MySQL 8.0.46 和实际打包的命令行。 [启用和验收](RUNBOOK.md#无报错切库与定期核对)

| 对照 | 实测 |
| --- | --- |
| 默认模式 | 代理切至同为 revision 4 的恢复库后，两次空等都只有 Watch，仍用原缓存。 |
| 同库与无报错切换 | 同库第二次空等后带旧标签拿到 304，缓存逐字节一致。切至同编号新库后的第一次空等只轮询，第二次空等读到 200。切换后约 6.0 秒确认新内容，游标仍为 4。导出上限从 20 改为 12，这批 15 条数据实际导出 15 → 12 条。 |
| 核对时连接被关闭 | 同轮列表读取遇到 6 次连接关闭，CLI 保留缓存和已确认的 4，继续导出 12 条。恢复后仍在原轮带原标签重读，304 完成确认。故障与恢复之间的请求记录只有列表重试。 |
| 正常更新 | 恢复库保存一次，将上限改成 8。下一次 Watch 提示 revision 5，CLI 读一次列表，导出 8 条，随后第一次空等只轮询。 |

独立 SQL 核对源库前后一致、目标库仅预定保存增加一条历史和一个 revision，回执数量和 Flyway 记录相符。两套 MySQL 均在退出后确认关闭。本机 Maven 通过服务端 113 项、客户端 136 项。Plan56 的原三轮对照也用同一批 JAR 复跑通过。证据包含实包 SHA-256、原始请求序列、导出记录和 SQL 快照，位于 Git 忽略目录 `docs/delete/Config-Plan57/`。 [决定记录](DECISIONS.md#config-plan57--2026-12-03)

## Config-Plan56 · 2026-12-03

复现无报错切换数据库后 CLI 继续使用旧值。审查基线 `9d2fc62af8cc2f5b90680fb72fb5c9f19b4dc653`。Windows 上使用 JDK 17.0.12、两套独立 MySQL 8.0.46 和 Plan55 的服务端、CLI 实包。先从 revision 2 备份恢复，再分别写到 revision 4。两库的 `batch.limit` 都为 `20`，`notice.mode` 分别为 `compact` 和 `quiet`。 [运行手册](RUNBOOK.md#无报错切库与定期核对)

每轮由一个 CLI 进程在同一地址持续等待。代理分别在第 1、4、1 次空等开始时切换。每轮八次空等均回 HTTP 200，报告无变更，游标留在 4。CLI 在空等期间发出 0 次列表读取，旧缓存从切换起分别保留了 23.424、14.958、23.423 秒，直到该轮空等结束。第三轮在恢复库完成一笔保存后，CLI 正常补读到 `batch.limit=30` 和 `notice.mode=quiet`，游标推进到 5。

| 独立测试探针核对间隔 | 每轮多发的列表请求 | 三轮发现新值的时间（秒） |
| --- | ---: | --- |
| 每 1 次空等 | 8 | 2.438 / 2.999 / 2.470 |
| 每 2 次空等 | 4 | 5.471 / 3.014 / 5.473 |
| 每 4 次空等 | 2 | 11.479 / 3.043 / 11.499 |

每个探针每轮均在首次读到新库时收到一个 200 和新内容，其他核对为无正文的 304。304 节省响应正文，服务端仍读取列表并计算内容标签。时间从切换到读完新内容，受切换落在核对周期的位置影响。试验以 2 秒作为 Watch 等待参数，使用两个配置项和一个 CLI，结果用于比较这三种频率。

独立 SQL 核对了两库的当前值、历史归属、revision 和回执。前两轮结束时目标库快照均与切换前一致。最后仅目标库因预定保存多一个历史版本和一个 revision，源库保持原快照。原始日志、SQL、请求序列、JAR 哈希及按轮结果保存在 Git 忽略目录 `docs/delete/Config-Plan56/`。候选为每两次空等核对一次，用途和启用方式待评审。 [待审提案](../项目源文件/UPGRADE_ROADMAP.md#待审优先级)

## Config-Plan55 · 2026-12-03

在真实 HTTP 和打包后的 CLI 上区分正文传输中断与完整送达的错误 JSON。审查基线 `6dbaab8161dfb16d0eef39f98bfef59eadadfab5`。本机使用 Windows 和 JDK 17.0.12。旧包遇到分块正文截断时以 `Premature EOF` 结束。若正文比声明的 `Content-Length` 短，旧包会把收到的部分交给 JSON 解析并报告格式错误。 [运行手册](RUNBOOK.md#响应正文中断)

| 对照 | 新包实测 |
| --- | --- |
| 分块截断和定长截断 | 每种均在同一个 `sinceVersion=4` 上重试一次。恢复后的 Watch 仍报 revision 4，CLI 用旧 ETag 补读一次，HTTP 200 后将缓存更新为 `new-新`，随后空等只轮询。 |
| 列表补读连续三次截断 | Watch 已观察到 revision 5，CLI 暂用旧缓存并保留已确认的 4。恢复后继续直接读取列表，更新缓存并确认 5。请求记录只出现一次本轮 Watch。 |
| 完整送达的错误 JSON | 轮询和补读均只请求一次，分别报告 `WATCH_INVALID_JSON` 和 `CONFIG_INVALID_JSON`，带本次 trace 和失败阶段。旧缓存和确认游标保留。 |
| 429 | 截断的 429 只请求一次即以错误退出。独立 H2 实包另外复测了完整的普通限流和等待位已满响应，CLI 均保留 429、trace 和 `watch-poll`。 |

客户端沿用现有网络重试、恢复窗口和内容校验。Maven 通过服务端 113 项和客户端 132 项，六种响应正文实包用例及 H2 的 429 实包检查通过。客户端 JAR SHA-256 为 `f4d740df0a6d5c3a8d57bd33d962c9c21bbccf8af61037a49b78939285e6eb6d`。新旧客户端日志和请求记录位于 Git 忽略目录 `docs/delete/Config-Plan55/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan54 · 2026-12-03

验证短故障被客户端 HTTP 内部重试吸收时，CLI 能否读到恢复库的新值。审查基线 `6fa7a9d286b2291bacdfff79dbfb59223ad70929`。本机使用 Windows、JDK 17.0.12 和两套独立 MySQL 8.0.46。原库和恢复库同为 revision 4，通知模式分别为 `compact` 和 `quiet`。本机代理在第三轮首次 Watch 请求注入一次 503，并在重试前切到已启动的恢复库。 [运行手册](RUNBOOK.md#mysql-较早备份恢复)

| 对照 | 实测 |
| --- | --- |
| 旧版 CLI | 代理记录到同一 Watch 查询的 `503 → 200`，回包为 revision 4。命令行四轮正常结束，配置列表只在切换前请求过两次（200、304），磁盘缓存仍为 `compact`。 |
| 新版 CLI | Watch 请求顺序与旧版相同。短故障这一轮多一次条件列表请求，拿到 200 后把磁盘缓存更新为 `quiet`。切换前后各一轮正常空等均只轮询。 |
| 独立核对 | 短故障切换期间无业务写入。两库的当前值、历史、revision 和回执均与各自切换前的 SQL 快照一致。 |

Maven 通过服务端 113 项、客户端 132 项。新增测试覆盖一次 503 和一次读超时后重试成功，以及下一次正常请求独立记录。同库重启的 304、revision 降低与相同编号的断连恢复、写入编号回归均通过实包复跑。本轮服务端 JAR SHA-256 为 `ac54551178171a18677c454e528927c49378538221539ace4029d4649eee7c56`，客户端为 `a346946f264092be4f8826b2c885069b68e202b7f3a9e639415ebfb8fc1504be`。原始日志、SQL 快照和代理请求顺序位于 Git 忽略目录 `docs/delete/Config-Plan54/`。 [CI 工作流](../../.github/workflows/ci.yml)

首次 MySQL CI 已通过短故障，随后旧服务在关闭时完成了一轮 Watch。夹具按固定轮号选中了这条断连前的结果，提前结束了长断连检查。现从第一条真实断连日志之后开始观察。本机完整复跑通过，重连后补读 HTTP 200，空等一轮后收到了恢复库的 revision 5。 [首次 CI 日志](https://github.com/MyKr-YSteinsK/config-center/actions/runs/47041149407/job/144029518099)

第二轮 CI 在旧服务关闭时捕捉到截断的 HTTP 正文。客户端收到 `Premature EOF` 后终止，短故障验收通过。长断连夹具统一在 Watch 已登记时结束隔离应用进程，再确认监听端口拒绝连接。同库重启与双库演练均用同一批 JAR 在本机通过复跑。截断正文时的客户端错误分类作为单独的后续验收。 [第二轮 CI 日志](https://github.com/MyKr-YSteinsK/config-center/actions/runs/47043092455/job/144036085439)

## Config-Plan53 · 2026-12-03

用两套隔离 MySQL 8.0.46 验证整组 revision 相同、实际值不同时，命令行能否在同一 HTTP 地址切换后读到恢复库。审查基线 `3b66e1c0efb0b53ef2cda2c2681872dab32bde28`。本机使用 Windows、JDK 17.0.12、10 秒 Watch 和 120 秒恢复窗口。原库与恢复库都为 revision 4，通知模式分别为 v2 `compact` 和 v2 `quiet`。 [运行手册](RUNBOOK.md#mysql-较早备份恢复)

| 对照 | 实测 |
| --- | --- |
| 旧版 CLI 切到恢复库 | 发生真实断连。重新连上取得 `changed=false`、revision 4，跳过列表读取。CLI 缓存仍为 `compact`，独立 HTTP 和 SQL 读到 `quiet`。新增两项客户端回归在旧实现上均失败。 |
| 新版 CLI 切到恢复库 | 同一进程在原地址收到同样的 Watch 结果，补读一次列表，HTTP 200 更新缓存为 `quiet`，继续从 4 等待。停旧服务到完成补读为 34.67 秒。 |
| 随后的空等和写入 | 一轮空等没有额外的配置列表请求。随后只向恢复库保存一次，CLI 读到批量上限 v3 `30` 和通知模式 v2 `quiet`，确认 revision 5 并退出 0。原库仍为 revision 4，当前值、历史和回执保持。 |
| 重启应用并保留同一个库 | 同一 CLI 补读一次并收到 HTTP 304，缓存文件保持原字节。停旧进程到完成复核并重新等待为 44.06 秒，之后收到 revision 6。 |

新版在 CLI 会话报告可恢复失败后，沿用现有条件 GET 复核配置，短故障若由传输层内部重试恢复，仍以会话收到的 Watch 结果为准。Maven 通过服务端 113 项和客户端 130 项。较低 revision 的恢复、编号重试与本轮同编号对照均通过实包复跑。同一轮的服务端 JAR SHA-256 为 `5a45512439ed6c97bdccaf0e4ddbeaee6fcd3986037b4f7b4697a827af1ec319`，新版 CLI 为 `b01550e826b12dffa9151cbc1398718960cc77d19538d66ac99057022428897c`。本机原始记录在 Git 忽略目录 `docs/delete/Config-Plan53/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan52 · 2026-12-03

用同一套实包演练对照恢复较早备份后重发保存请求的结果。审查基线 `a77273ce915f7545408252b6935405f357217876`。本机用 Windows、JDK 17.0.12 和两套独立的 MySQL 8.0.46。revision 2 的备份含两条配置历史和一份成功回执。源库随后再保存两笔带编号的请求到 revision 4。恢复库导入后仍只有备份点的一份回执。 [运行手册](RUNBOOK.md#mysql-较早备份恢复)

| 恢复库上的操作 | 实测 HTTP | 独立 SQL 核对 |
| --- | --- | --- |
| 首次保存通知模式 `quiet` | CLI 确认 revision 3、读到 v2 后退出 | 3 条历史、1 份回执 |
| 重发备份里已有回执的通知模式请求 | 200，`Idempotency-Replayed: true`，返回原 v1 `normal` 和原更新时间 | 通知模式仍为 v2 `quiet`，历史、revision 和回执相同 |
| 重发源库备份后完成的通知模式请求 | 409/4091，原请求要求 v1，恢复库已有 v2 | 两项配置、历史、revision 和回执相同，冲突编号无回执 |
| 重发源库备份后完成的批量上限请求 | 200，`Idempotency-Replayed: false`，恢复库的原版本条件 v1 成立，保存 v2 `20` | 只追加 1 条历史和 1 份回执，整组到 revision 4 |
| 再次重发批量上限编号 | 200，`Idempotency-Replayed: true`，返回恢复库刚生成的结果 | 仍是 4 条历史和 2 份回执，整组保持 revision 4 |

源库最后仍为 revision 4、4 条历史、3 份回执。原库通知模式为 `compact`，恢复库为 `quiet`，两边版本号都为 v2。先前的 Watch 验收也通过，同一 CLI 从 4 回到 2 再收到 3，在停旧服务后 33.07 秒从 revision 2 重新登记。两套隔离 MySQL 均在结束后正常关闭。

本机 Maven 验收通过服务端 113 项、客户端 128 项。实包 SHA-256 为服务端 `a111f111a5fbc50a48226af784097cade2c29df87926dfaf0f0813a4532715f4`、客户端 `0a6f3611ae8e1b0cce68097699b66ff995fec704d0b906e5f7eed44d11f09919`。备份、逐次 HTTP 响应和数据库快照位于 Git 忽略目录 `docs/delete/Config-Plan52/`。MySQL CI 的双实例恢复步骤执行同一组对照。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan51 · 2026-12-03

在独立的第二套 MySQL 恢复较早备份，再让同一个 CLI 通过原地址连接恢复库。审查基线 `22bab72aa5988b1216f82abf6909da72b9efb298`。两轮均使用 Windows、JDK 17.0.12 和 MySQL 8.0.46。两库分别核对 loopback 端口、非 root 账户、服务器 UUID 和本机专属数据目录。 [运行手册](RUNBOOK.md#mysql-较早备份恢复)

| 阶段 | 整组 revision | 实测 |
| --- | --- | --- |
| 原库备份点 | 2 | `batch.limit` 为 v1 `10`，`notice.mode` 为 v1 `normal`。独立 SQL 对照两项当前行和两份历史，再生成 `mysqldump` 备份并核对指纹。 |
| 原库继续写入 | 4 | 两项分别为 v2 `20` 和 v2 `compact`。CLI 用 304 确认整组。导入前确认恢复库为空，导入后两项的当前记录、历史归属、Flyway 版本和校验和均对上备份点。 |
| 切换到恢复库 | 2 | CLI 先报告断连并保留原缓存。服务端日志记录从 `sinceVersion=4` 长轮询，请求超时取得 `changed=false` 和 revision 2。CLI 用 HTTP 200 重读两项备份值、更新缓存，再从 `sinceVersion=2` 登记等待。 |
| 恢复后保存一次 | 3 | 恢复库的通知模式变为 v2 `quiet`，批量上限保持 v1 `10`。同一 CLI 收到更新、确认 3 并退出 0。独立 SQL 对照原库仍为 revision 4，两项原库数据和历史保留。 |

从停旧服务到 CLI 从 revision 2 重新登记分别为 38.90 秒和 38.95 秒，包含新服务启动和 10 秒长轮询。夹具验证恢复后编号低于客户端原有进度的场景。Maven 通过服务端 113 项、客户端 128 项，原同库重启实包也通过复跑。重建服务端 JAR SHA-256 为 `ab864cc0c71fe3f2840628c1e83f63de924f7f9718dcf050211c616d3821b86f`，客户端为 `cfdf035ba343eb5b92285283b0a90ed72b9e54918609ddbd45613a234d938be2`。原始日志、SQL 备份和快照保存在 Git 忽略目录 `docs/delete/Config-Plan51/`。MySQL CI 使用第二个测试实例验收同一流程。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan50 · 2026-12-03

用实包验证 MySQL 持续运行时，换一个服务进程接回正在等待的 CLI。审查基线 `34e166e3a23fb0c6c3f96844a550b6fa8cd017b8`。两轮均使用 Windows、JDK 17.0.12 和独立 loopback MySQL 8.0.46。 [运行手册](RUNBOOK.md#mysql-服务重启)

| 阶段 | 实测 |
| --- | --- |
| 停服务前 | `batch.limit` 为 v3 `10`，带回滚记录。`notice.mode` 为 v2 `compact`。独立 SQL 核对两条当前记录、五条历史和 revision 5。CLI 用 304 确认整组并继续等更新。 |
| 停服务期间 | 应用端口拒绝连接。CLI 在三次传输失败后进入重试，保留已确认的 revision 5 和原磁盘缓存。SQL 快照与停服务前一致。 |
| 启动新服务 | 新 JVM 在原端口启动。同一 CLI 又发送 `sinceVersion=5`，两轮从停服务到重新登记分别为 28.33 秒和 28.74 秒。两项当前值、各自历史、历史归属及迁移记录均与重启前相同。 |
| 下一次保存 | `notice.mode` 保存为 v3 `verbose`。整组到 revision 6，`batch.limit` 仍为 v3 `10`。同一 CLI 收到更新、读回并保存两项值，然后退出 0。SQL 核对历史总数为 6，等待位归零。 |

Maven 通过服务端 113 项和客户端 128 项，原单键变更实包也通过复跑。重建服务端 JAR SHA-256 为 `db1e00462ebfbfa01ce10a73b5a7b670c384d97847556460af3b8ede9f57813d`，客户端为 `8032359900bda521f77aba3d4c9bcccf27a4d2f632ee27836d982454350c841a`。夹具用 120 秒恢复窗口，并将服务日志、CLI 输出和四个阶段的快照保存在 `docs/delete/Config-Plan50/`。MySQL CI 使用作业自带的隔离实例运行同一检查。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan49 · 2026-12-03

在同一个隔离 H2 应用环境中，用实包 CLI 持续观察整组配置，并对照独立 HTTP 读取和浏览器历史页。审查基线 `60a59e2b2d3321eacfd1202742d5869f2356199f`。首次保存之后，每次写入前等 CLI 确认上一轮并进入下一轮等待。 [运行手册](RUNBOOK.md#config-plan21-cli-独立-jar)

| 整组 revision | 操作 | `batch.limit` | `notice.mode` |
| --- | --- | --- | --- |
| 1 | 创建批量上限，首次观察时用 304 确认已有配置 | v1 `10` | 尚未创建 |
| 2 | 创建通知模式 | v1 `10` | v1 `normal` |
| 3 | 把批量上限改为 `20` | v2 `20` | v1 `normal` |
| 4 | 把通知模式改为 `compact` | v2 `20` | v2 `compact` |
| 5 | 把批量上限回滚到 v1 的值 | v3 `10` | v2 `compact` |

后四轮均通过 HTTP 200 补读整组。历史页每次查询核对精确组与键名、当前值和历史版本。最后批量上限历史为 v3/v2/v1，选 v1 与当前 v3 可看到值相同和回滚原因。通知模式历史为 v2/v1。CLI 在确认 revision 5 后退出 0，磁盘缓存保有两项最终值，等待位归零。

Windows、JDK 17.0.12 和 Edge 158.0.4370.45 上用基线 JAR 和重建 JAR 分别通过完整浏览器夹具。原单键配置变更场景也通过复跑。Maven 通过服务端 113 项和客户端 128 项。重建的服务端 JAR SHA-256 为 `2a0efbc96901b1b2d0fb19b5dd02b8e18766239a8bef7550861aeeb2e5a8d907`，客户端为 `85eb9b952d411b3841d4486d0a9cead850cc06ca767804a0d659e00989b8fb75`。本机日志保存在 Git 忽略目录 `docs/delete/Config-Plan49/`。联合场景加入 H2 作业的 Chromium 浏览器验收。 [CI 工作流](../../.github/workflows/ci.yml)

补核交付提交 `34e166e3a23fb0c6c3f96844a550b6fa8cd017b8` 曾延迟的远端验收，H2/Chromium 和 MySQL 作业均已通过。 [同一提交的 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46946437468)

## Config-Plan48 · 2026-12-03

将 Watch 的组内名额、全服务名额和提前断开回收加入实包自动验收。审查基线 `3d8ddd1c3ea2a647522b1c9132675f228815ac29`。两轮均使用 Windows、JDK 17.0.12、内置 Tomcat 10.1.50 和独立 loopback H2。测试设置为每组 2 个名额，全服务 3 个。 [运行手册](RUNBOOK.md#config-plan12-watch-异步回包与限流)

| 场景 | 实测 |
| --- | --- |
| 组内与全服务容量 | `dev` 登记两条后，同组第三条返回 429/4290。相同应用的 `qa` 仍能登记，占满全服务第三个名额。另一应用此时也返回 429/4290。两次响应头和正文保留各自追踪号。容量拒绝累计为 2，普通限流为 0。 |
| 提交后回收与即时回复 | 保存 `qa` 后，该组的等待请求收到 200 和 revision 1，`dev` 的两条继续等。释放的名额被另一应用用上。此时全服务再次满员，从旧版本查询 `qa` 仍立即取得已存在的更新，等待数维持在 3，容量拒绝维持在 2。 |
| 自然超时 | 设为 4 秒的请求在重建包复跑中约 4.75 秒收到 200、`changed=false`、revision 0。等待数从 3 变成 2，下一条真实请求成功登记。 |
| 客户端提前断开 | 第三个连接在响应前关闭，首次观察时仍占名额。请求的超时参数为 7 秒，两轮在约 7.95 秒和 8.00 秒后看到名额释放。期间夹具只读取指标，日志显示回收附近进入异步回包。释放后另一组的真实请求成功登记。 |
| 清理 | 随后两组分别收到各自提交的更新，两轮结束时等待请求数和等待组数均为 0。 |

首次使用基线服务端 JAR `0ba755752840c60f98970f45ec05b7f26fa66746762cd6f151dfc6df90a9c023`，复跑使用重建后的 `f31ba1c5706d819798040a0453539f23ba1ca6e0bd62dc13b19a7710e5ae8fa5`。Maven 通过服务端 113 项和客户端 128 项，原普通限流与 CLI 追踪号实包检查也通过。本机日志在 Git 忽略目录 `docs/delete/Config-Plan48/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan47 · 2026-12-03

CLI 读取缓存时检查整份文件。文件损坏时给出路径并尝试向服务读取。保存失败时说明本次可用新下载的值，重启后在服务不可读时可用的是上次写入的有效缓存。审查基线 `95104288ea74d75b6a629850cf3f3041316eb310` 会读取有多余 JSON 值的文件开头，在连续 503 时用该文件显示 v2 并退出 0。 [缓存排查](RUNBOOK.md#config-plan21-cli-独立-jar)

| 场景 | Windows 隔离实包结果 |
| --- | --- |
| 缓存被占用 | 把 v1 存入磁盘，在 H2 保存 v2 后用打开的缓存句柄阻止替换。CLI 发出 v1 的 ETag，收到 200 和 v2，说明保存失败并退出 0。磁盘文件逐字节保持 v1，本次暂存文件已清除。 |
| 保存失败后重启 | 新 JVM 在连续三次 503 后用磁盘 v1 并退出 0。另一套隔离服务上，代理先后在六次配置连接回包前断开，新 JVM 同样用磁盘 v1 并退出 0。 |
| 恢复保存 | 解除文件占用并恢复配置读取后，新 JVM 用 v1 的 ETag 发起请求，收到 v2 的 200，磁盘正文和 ETag 已换成 v2。 |
| 整份文件损坏及修复 | 在临时 v2 文件末尾追加一个 JSON 对象。配置读取连续返回三次 503 时，CLI 报告损坏，三次均为无条件请求，之后退出 1。损坏文件逐字节保留。恢复读取后无条件获取 200，再存入 v2。重启带 v2 的 ETag 获 304 并显示 v2。 |
| 局部条目兼容 | 默认独立 JAR 冒烟继续跳过无关坏条目，并用其余有效条目完成 304。 |

Windows、JDK 17.0.12 下 Maven 通过服务端 113 项和客户端 128 项。候选服务端 JAR SHA-256 为 `0ba755752840c60f98970f45ec05b7f26fa66746762cd6f151dfc6df90a9c023`，客户端为 `c6fad92d807ded7e1b5d98777203c4a13ca3aa97d3021d7ddd9e2a57f6d79045`。旧包、候选包和额外断连复演的日志在 Git 忽略目录 `docs/delete/Config-Plan47/`。以 503 模拟服务不可读的七步实包验收加入 H2 CI。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan46 · 2026-12-03

CLI 在收到带可用追踪号的 HTTP 错误时，把 `traceId` 打到诊断里。服务端可按该号在 DEBUG 日志中区分请求发得太快和 Watch 等待位已满。审查基线 `5899d917895f1c994dbb87e7b9eeff2e2db4903b` 的两组隔离 H2 实包均在 HTTP 响应中带号，旧 CLI 摘要仅有 429 和失败阶段。 [排查方法](RUNBOOK.md#config-plan12-watch-异步回包与限流)

| 场景 | Windows 隔离实包结果 |
| --- | --- |
| 普通限流 | 第一条 Watch 等待到期正常返回 200；后续直接请求和 CLI 各收到 429。CLI 以 1 退出，报告 `watch-poll` 和 `dce516d2107e4078a94bf9d5ad88a896`。服务日志同号记录 `Rate limit rejected request`，普通拒绝由 1 增至 2，容量拒绝为 0。 |
| Watch 等待位已满 | 保留一条正在等待的请求，再用直接请求和 CLI 各触发一次 429。CLI 同样以 1 退出，报告 `watch-poll` 和 `a865d3bdda494c75bb1d7bafb5ae4c86`。服务日志同号记录 `Watch waiting limit rejected request`，容量拒绝由 1 增至 2，普通拒绝为 0。先前登记的请求在保存后返回 200 和 revision 1，等待位归零。 |
| 兼容回归 | 旧夹具默认模式也通过。Java 测试核对 429 的三种失败阶段、重试耗尽后显示最后一次响应号、编号缺失或格式不适用时的表现，以及导出的批次错误字段仍采用原消息。 |

Windows、JDK 17.0.12 上 Maven 通过服务端 113 项和客户端 128 项。候选服务端 JAR SHA-256 为 `25ca46e44e3ce617994b7a8df54f7ee0b8ceeb24ee1bd1d37a39b2ba5747f1a1`，客户端为 `a0b402bb14e109a3bae436416dd654d3b0f420b0decd0a6f5ad1c409d6324dd1`。基线、默认夹具和 CLI 版日志在 Git 忽略目录 `docs/delete/Config-Plan46/`。两组 CLI 检查加入 H2 构建作业。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan45 · 2026-12-02

将并发保存、写入回信丢失、原编号重试和历史页核对串为实包浏览器回归。审查基线 `76741d8de65a57e2577262bb5114a4e3d8fdaec3`。同一服务端 JAR 分别连接独立内存 H2 和 loopback MySQL 8.0.46，使用 Windows、JDK 17.0.12 与 Edge 158.0.4370.45。 [历史页说明](../../README.md#follow-a-save-in-the-history-page)

| 场景 | 实测 |
| --- | --- |
| 两人同时保存 | 两个调用方各自读到 v1/10，再同时提交各自的值。两套库均有一笔 200 和一笔 409，只有胜出方进入 v2 历史。 |
| 回信丢失 | 夹具转发一笔编号写入，收到服务的 HTTP 200 后关闭调用方连接。调用方收到断连，另起连接读到 v3/40 及对应历史。 |
| 保存更新值后重试 | 后来保存 v4/50。用原编号和原请求取回 v3/40，响应标明重放且携带这次重试的追踪号。沿用编号改成另一值返回 409。两次尝试前后的当前值、历史与 Watch revision 一致。 |
| 历史页与 SQL | Edge 显示当前 v4/50、共四次保存，并能对照 v3/40 及 v2 胜出方。独立 MySQL SQL 核对一条当前记录、四条历史、revision 4，以及一张 v3/40 的回执。 |
| 入门示例 | 在另一空 H2 中按 `examples.http` 实跑七条请求。原编号重试返回 v1/first，读取确认 v2/next 为当前，页面仅列出两次保存。 |

服务端 JAR SHA-256 为 `a1bbc87a1823fe53dad9ec4d7bc434ba091bb04f6ea23db994875902f65655ea`。隔离进程已停止。原始日志在 Git 忽略目录 `docs/delete/Config-Plan45/`。H2 演练进入现有 Chromium 浏览器检查。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan44 · 2026-12-02

CLI 启动时会指出无效的 `--demo.baseUrl`。拒绝连接时提示确认服务已启动并核对端口，解析失败时提示核对主机名。导出新增 `Export status`，用于说明正在等服务器确认，或哪一版仍在用。审查基线 `4ed66b0de55b94d44b65ba93e35387b85cd52dfc` 的旧实包把地址错误留在内部异常中，断线时只能从批次结果看到实际采用的版本。 [CLI 用法](../../README.md#run-the-demo-client)

| 验收 | 实包结果 |
| --- | --- |
| 地址有误 | 普通模式缺协议、导出模式地址格式有误，均在发起 HTTP 前显示填写示例并失败退出。 |
| 本机端口无人监听 | 短命令在三次尝试后提示查服务和端口。启用 Watch 时同样提示，试验配置的两秒恢复窗口用完后失败退出。 |
| 读配置返回 503 或连接提前关闭 | 两组独立 H2 测试中，服务均已存 v2。导出进程明确报告仍在使用 v1，并交付 10 条。清除故障后，同一进程获取 v2，把相同输入的 15 条全部导出，无额外写入。 |
| 新值不适用 | 503 恢复演练随后读到不可用的 v3，导出报告仍在使用 v2，批次结果确为 v2。 |
| 新进程只有磁盘缓存 | 连接提前关闭时，另启的导出进程提示等待确认，已送入的批次暂未导出。恢复后服务返回 304 验证已有数据，进程用 v2 导出该批次。 |

Windows、JDK 17.0.12 下 Maven 通过服务端 113 项、客户端 127 项。候选客户端 JAR SHA-256 为 `2fdc64caeb91d62ae3f5dc8ee9277a100e5d8b9a5b911bbb739f5c3fca979379`。默认实包冒烟核对启动提示、正常读取及带编码前缀的地址，`export-recovery` 核对使用版本的提示。连接提前关闭与冷启动的本机日志位于 Git 忽略目录 `docs/delete/Config-Plan44/`。 [导出恢复用法](../../README.md#export-during-a-configuration-read-outage) · [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan43 · 2026-12-02

历史页的版本号可用鼠标或键盘设为起始版本。列表选中态和下拉框同步，对照版本保持原选择。查询分别提示应用和环境下没有配置、当前范围里没有这个键、页面无法连接服务。基线 `3f706d3e6a4f299fd7a1ff6f7eb94441b54187f7` 的 Edge 实包中，版本号点击不改变所选版本，前两种查不到的情况显示同一句话。 [历史页用法](../../README.md#browse-configuration-history)

同一组合成写入为 `v1 = 10`、`v2 = 20`。重启前后都用独立 HTTP 请求查当前值及历史，MySQL 另外做 SQL 对照。 [保存方式](../../README.md#persistent-start-mysql--docker-compose)

| 重启场景 | 实测 |
| --- | --- |
| 临时 H2 | 重新启动同一 JAR，当前列表和历史均为空，Watch revision 回到 0。 |
| MySQL 保卷重建 | Docker 29.7.2、Compose v5.5.1、MySQL 8.4.10 下，服务和数据库都换成新容器。原测试卷、MySQL UUID、当前 v2/20、历史 v2 与 v1、revision 2 均核对一致。Flyway 仍为 V1–V5。 |

Compose 首次联网构建在 Maven 下载阶段因连接重置失败。重启对照改用同一运行环境打包已构建的基线 JAR，SHA-256 为 `391c5852471da488f4b282b59960a83a43d6eb9fd43a22a87687e3b6fb69b16c`。核对 Compose 的服务设置、端口和卷配置后完成对照。隔离容器及网络已清理，保留本轮新建测试卷 `config-center-plan43-6dd5e2e99c_mysql-data`。

本机 JDK 17.0.12 的 Maven 回归通过服务端 113 项和客户端 118 项。候选服务端 JAR 的 SHA-256 为 `6fabc389764d27e0cef772f31c120bd35244136c0774945fe216ff7424948a1a`。Edge 158.0.4370.45 与 Playwright WebKit 26.5 均核对了点击、键盘焦点、19 位版本号、追加页、390×844 窄视口及断线后重新查询。同一入口用于 CI 的 Chromium。原始日志在 Git 忽略目录 `docs/delete/Config-Plan43/`，浏览器截图在 `target/config-history-*/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan42 · 2026-12-02

README 的历史页演示接在原有本地操作之后。原步骤只留下 `v1 = 10`。补上的两次保存依次得到 `v2 = 20`、`v3 = 10`。两次隔离 H2 实跑分别使用 Windows PowerShell 5.1 和 PowerShell 7 执行文档原步骤及新增步骤。独立 HTTP 读取确认当前为 v3，历史按 v3、v2、v1 返回，v3 的回滚原因记录了目标版本 1。 [说明正文](../../README.md#browse-configuration-history)

Edge 158.0.4370.45 在两个实例均验证页面默认对照 v2 与 v3，逐行差异显示移除 `20`、新增 `10`。换到 v1 则显示「值相同，版本不同」。历史栏显示回滚、更新、创建及回滚原因，浏览器请求均为同源 GET。

审查基线为 `0589ef6e15a03164a5859608217fcab565ba82c0`。本轮更新文档，沿用服务端 JAR，SHA-256 为 `391c5852471da488f4b282b59960a83a43d6eb9fd43a22a87687e3b6fb69b16c`。本机日志保存在 Git 忽略目录 `docs/delete/Config-Plan42/`。

## Config-Plan41 · 2026-12-02

修正 README 的 PowerShell 本地演示。旧示例在 Windows PowerShell 5.1 的非交互运行中因网页解析确认而中止。在 PowerShell 7.6.9 中，第一次读取的 ETag 是字符串数组。旧示例直接用该数组作请求头，格式错误被误报为状态 `0`。中间复跑还确认 5.1 默认解码会把旗标决定的中文显示成乱码。 [示例正文](../../README.md#local-walkthrough)

修正后，两种 PowerShell 各用新启动的 loopback H2 服务完成同一组请求。健康检查为 `UP`，配置读到 v1/10，条件读取返回 304，旗标 v1 对白名单用户返回「allowlist 命中」，Watch 返回 `changed=true`、revision 1。第二次读取改用空应用名时，两版 PowerShell 都明确报告 HTTP 400。

审查基线为 `5e6a3642b19198c31fcd369a0f7fe499aae118f0`。前后复跑使用同一份服务端 JAR，SHA-256 为 `391c5852471da488f4b282b59960a83a43d6eb9fd43a22a87687e3b6fb69b16c`。本机日志保存在 Git 忽略目录 `docs/delete/Config-Plan41/`。

## Config-Plan40 · 2026-12-02

普通导出和按用户去重都接受标准输入开头的一个 UTF-8 BOM。在 Windows 和 JDK 17.0.12 上，将同组 UTF-8 合成文件重定向给基线和候选客户端 JAR。配置上限 3 和白名单旗标由隔离 H2 实包提供。 [导出使用方式](../../README.md#export-records-with-a-live-configuration-limit)

| 验收 | 审查基线 `96f468c7c80ecfcbac5f9d3228915912f404981f` | 候选实包 |
| --- | --- | --- |
| 带 BOM 的首行 | 两种模式均返回原有的无效批次错误。 | 普通导出保留重复的中文 ID。按用户去重取得白名单决定，导出三个不同 ID。引号内的 U+FEFF 在两种模式都按原值导出。 |
| 后续行及 EOF | 第二行行首的 U+FEFF 触发无效批次错误，第三行正常导出。 | 第二行报告同一错误。第三行无末尾换行，仍正常导出。两种 CLI 退出码均为 0。 |
| 只含 BOM | 产生一次无效批次错误。 | 按空输入处理，无批次输出，退出码为 0。 |

Maven `clean verify` 通过服务端 113 项、客户端 118 项。新增首行用例先在旧实现复现失败。候选客户端 JAR SHA-256 为 `26b297f0f8e932402f60330ab4d892531ee7bc0c2620b738e21356505ecc799e`。重定向回放脚本及日志位于 Git 忽略目录 `docs/delete/Config-Plan40/`。 [回归入口](RUNBOOK.md#config-plan21-cli-独立-jar)

## Config-Plan39 · 2026-12-02

普通 CLI 和导出模式共用旗标求值校验。求值需返回 HTTP 200、匹配请求的精确旗标名和用户 ID、布尔 `enabled`、范围为 -1 至 99 的整数 `bucket`，决定说明须包含非空白字符。 [CLI 用法](../../README.md#run-the-demo-client) · [导出灰度复跑](../../README.md#roll-out-export-deduplication)

隔离 H2 真实返回白名单命中。代理使用这份决定作为样本，将 `enabled` 改成字符串 `"true"`，再以受控 HTTP 200 返回给两个入口。

| 验收 | 实包结果 |
| --- | --- |
| 普通模式 | 审查基线 `59c853ba575a2163c1009453ff516a9ee168540a` 打印了异常结果。候选打印 `ERROR: evaluate failed: invalid feature evaluation`，成功的配置读取仍在输出中，进程退出 0。恢复正常响应后，重跑打印布尔决定和白名单桶 -1。 |
| 导出模式 | 受控异常批次保留 `[record-a, record-a, record-b]`，报告 `invalid feature evaluation`。恢复响应后，同一进程对相同输入输出 `[record-a, record-b]`。 |
| 正常灰度与故障回退 | `export-rollout` 实包通过关闭、白名单、50% 的桶 49 与 50、回滚和三次求值 503 的逐批结果核对。 |

Windows、JDK 17.0.12 下 Maven `clean verify` 通过服务端 113 项、客户端 116 项。候选客户端 JAR SHA-256 为 `79403415d7493699db0275e2ed3cba897a46c025a9488a91df6551516d0f60f1`。隔离实包日志和故障复跑脚本位于 Git 忽略目录 `docs/delete/Config-Plan39/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan38 · 2026-12-02

CLI 校验配置列表的每一项都是 JSON 对象。这一规则用于在线响应和磁盘缓存，空列表可正常使用。在线响应含非对象元素时报告 `HTTP_200_PROTOCOL_ERROR: CONFIG_ROW_TYPE`。 [CLI 用法](../../README.md#run-the-demo-client) · [Watch 运行手册](RUNBOOK.md#config-plan04-watch-演练)

隔离 H2 真实保存 v1 和 v2。CLI 先确认 v1，代理只将 v2 通知后的列表补读替换成 `data` 为 `[null]` 的 HTTP 200。独立读取确认服务实际保存的是 v2/20。

| 验收 | 实包结果 |
| --- | --- |
| 审查基线 `5a7d031789bb46a8b636a5dcf5438b8cec9a37ee` | 接受异常列表，覆盖有效缓存，确认游标 2 并退出 0。 |
| 拒绝异常补读 | 在 `watch-refresh` 报告错误，已观察 revision 2、已确认游标 1、待同步。CLI 退出 1，缓存文件逐字节一致，隔离服务的 Watch 等待位归零。 |
| 恢复正常响应 | 清除代理故障后重跑，HTTP 200 读到并缓存 v2。 |
| 正常 Watch 和回滚 | 独立执行 `config-change`。实际读取值为 `10 → 20 → 10`，依次确认 revision 1、2、3。过期写入返回 409，旧编号重放取得原 v2，CLI 退出 0。 |

Windows、JDK 17.0.12 下 Maven `clean verify` 通过服务端 113 项和客户端 115 项。Java 回归核对了非对象列表、坏缓存遇到 304 或 503、异常补读的游标和缓存。候选客户端 JAR SHA-256 为 `2bf12c3f4ef5747d0c47b677cb56d2fb6dd6f2a2d5b10e972adc65742b83ead8`。日志与故障复跑脚本位于 Git 忽略目录 `docs/delete/Config-Plan38/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan37 · 2026-12-02

CLI 逐条加载可解析为 JSON 对象的磁盘缓存。反序列化失败的条目和 `null` 条目被跳过，读取时会报告跳过数量。响应内容有效的条目按精确 URL 匹配，可用于瞬时故障回退。带单个有效 ETag 的条目也可用于条件读取。 [CLI 用法](../../README.md#run-the-demo-client) · [默认冒烟复跑](RUNBOOK.md#config-plan21-cli-独立-jar)

夹具先从隔离 H2 的 HTTP 200 保存真实的 v1 缓存，然后在同一份临时文件中加入一个 ETag 类型错误的无关条目。用同样的流程分别运行审查基线 `367178cb6bbd063c2f3c02c2bf269ac9ffe57a06` 和候选客户端 JAR。

| 场景 | 基线 | 修复后 |
| --- | --- | --- |
| 列表请求连续三次 503 | 有效条目未载入，请求未带 ETag，CLI 退出 1。 | 请求带有效条目的原 ETag，CLI 显示 v1 和 `stale-cache`，退出 0。 |
| 代理恢复正常 | 无条件读取，HTTP 200。 | 匹配的 ETag 返回 304，CLI 显示 `etag-304`。 |

带故障的读取和 304 之后，候选测试均逐字节核对缓存文件。默认冒烟也验证加入坏条目后重新启动可取得 304，并复跑了带编码前缀的 CLI。Windows、JDK 17.0.12 下 Maven `clean verify` 通过服务端 113 项和客户端 112 项。候选客户端 JAR 的 SHA-256 为 `3cfa14079cac9b98a50c0f7359ea8462b99a8adf610491fa51cc1f964f603b9f`。实包日志与故障复跑脚本位于 Git 忽略目录 `docs/delete/Config-Plan37/`。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan36 · 2026-12-02

独立 CLI 保留服务地址里已有的百分号编码，并单独编码配置、Watch 和旗标查询参数。夹具先在隔离 H2 中创建 v1。审查基线 `efb07d25a8034fe9c28a0ae3d5ef161ce88f1603` 的客户端 JAR 把 `/config%20demo/%E5%8C%BA/api/configs` 发成 `/config%2520demo/%25E5%258C%25BA/api/configs`。只接收指定前缀的 loopback 代理返回 404，CLI 退出 1。 [CLI 用法](../../README.md#run-the-demo-client) · [实包复跑](RUNBOOK.md#config-plan21-cli-独立-jar)

| 验收 | 实际结果 |
| --- | --- |
| 带编码前缀的地址 | 代理按原样收到四条路径和预期查询，配置 200、Watch 200、补读 304、旗标求值 200。CLI 确认 revision 1、输出白名单命中结果并退出 0。 |
| 根地址和查询编码 | 复制出的 JAR 两次读取根地址，分别为 200 和 304。Java 回归核对三条构建链的编码路径、已有查询参数、原始空格路径以及查询值里的加号和字面量 `%2B`。 |
| 导出补读故障 | 独立复跑 `export-recovery`，同一进程在连续三次 503 期间按 v1 导出 10 条，恢复后按 v2 导出 15 条，读到无效 v3 后继续采用 v2。 |

Windows、JDK 17.0.12 下的 Maven `clean verify` 通过服务端 113 项和客户端 111 项，其中 `EncodedQueryTransportTest` 8 项。候选独立客户端 JAR 的 SHA-256 为 `31a69cea9ede49029b39b4b3ead220de243a4c675bf52ac60a2421f4c7f3f9dd`。原始日志位于 Git 忽略目录 `docs/delete/Config-Plan36/`。同一编码前缀场景由 `build-test` 的独立 CLI 冒烟步骤执行。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan35 · 2026-12-02

历史页在当前配置与最新历史未对齐时，用同一精确查询条件重读一次。第二次对齐后显示结果，仍未对齐时提示重新查询。审查基线 `c591b90d251a746255c384849d8f867cef5af292` 的实包读取到列表 v1 后，夹具经真实 HTTP 保存 v2，再放行历史读取。页面在读到历史 v2 后停止，提示重新查询。 [页面用法与复跑](../../README.md#browse-configuration-history)

| 场景 | 隔离 H2 实包结果 |
| --- | --- |
| 两条读取之间保存一次 | 初轮取得列表 v1/10 和历史 v2/20。自动重读一轮后，显示当前 v2/20 和历史 v2、v1，浏览器共发出两轮相同查询。 |
| 两轮结果均未对齐 | 受控响应的版本号相同但说明不同，浏览器恰好发送两轮 GET，隐藏对照并提示重新查询。 |
| 正常查询与 HTTP 503 | 正常页面查询和受控 503 均发送一轮。503 显示实际状态码和追踪号。 |
| 查询过程中换键 | 等待初次读取或补读时提交新键，浏览器均取消旧历史请求，并显示新键的查询结果。 |

Windows 上的 Chromium 149.0.7827.55 和 Playwright WebKit 26.5 通过整套浏览器用例。JDK 17.0.12 下 Maven `clean verify` 通过服务端 113 项和客户端 109 项。候选服务端 JAR 的 SHA-256 为 `663e4130cbccd93cc02e4e5761df076ae9e62244f3298090c052adf8151913b3`。日志保存在 Git 忽略目录 `docs/delete/Config-Plan35/`。同一浏览器入口由 `build-test` 执行。 [CI 工作流](../../.github/workflows/ci.yml)

## Config-Plan34 · 2026-12-02

GitHub Actions 的 `build-test` 使用当次 `clean verify` 构建的服务端 JAR，启动隔离 H2，运行原有历史页浏览器用例。CI 在 runner 临时目录安装 Playwright 1.61.0 和 Chromium Headless Shell。若浏览器步骤失败，作业失败并归档已有的服务日志和截图。审查基线 `6b8105ec4997251cb4a09b156cf2cffa2a15b6ea` 的 CI 实跑覆盖了构建与 CLI 场景。 [基线 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46848075619/job/143345381087) · [工作流](../../.github/workflows/ci.yml) · [本机复跑](../../README.md#browse-configuration-history)

在 Windows、JDK 17.0.12、Python 3.14.6 上，使用 Plan33 同指纹的服务端 JAR，Chromium 149.0.7827.55 完整通过精确查询、分页、回滚、版本互比和逐行差异。另用仅缺少历史页入口 HTML 的包副本启动隔离 H2，确认配置数据可读，页面返回 404，用例退出 1，服务进程已退出。原始日志位于 Git 忽略目录 `docs/delete/Config-Plan34/`。交付提交的 Linux 端执行结果见 CI 的 `Verify the configuration history page in Chromium` 步骤。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan33 · 2026-12-02

本地配置历史页可以比较任意两个已加载的历史版本。两个选择框指定起始版本和对照版本，逐行差异按这个顺序计算。默认对照本次查询的当前快照，选「当前 v…」可返回该快照。审查基线 `7acc0239afd1c2d47de473dce84d71c637560aa0` 的 Edge 实包只有一个选择框。隔离服务独立读回了 v1、v2、v3，选中 v1 时另一侧始终显示 v3。 [页面用法与复跑](../../README.md#browse-configuration-history)

| 验收 | 观察结果 |
| --- | --- |
| 当前 v3 由 v1 回滚得到 | 页面比较多行历史 v1 → v2，显示两份原值和 3 条删除、3 条新增。独立 HTTP 读到的当前值是 v3 的回滚结果。 |
| 两侧选择与重新查询 | v1 → v1 显示同一版本并清空差异。选「当前 v3」时恢复当前快照。再写入 v4 后重新查询，以 v4 为对照目标。 |
| 分页和精确范围 | 503 后 v80 → v79 的选择和 50 条记录保留。两次成功加载得到 105 条，可比较新加载的 v1 → v6。切换精确键后，选择框只显示新键的版本。 |
| 版本号和历史原名 | 受控响应中的两侧 19 位版本号均逐位显示。历史对照侧按返回的历史记录显示原键名。 |

Windows 的 Edge 158.0.4370.45 和 Playwright WebKit 26.5 都通过真实 H2 服务 JAR 的浏览器夹具，覆盖键盘焦点、1440×900 桌面和 390×844 模拟视口。夹具记录的浏览器请求为同源 GET。JDK 17.0.12 下 Maven `clean verify` 通过 H2 服务端 113 项和 Java 客户端 109 项。实包服务端 SHA-256 为 `4417023b5802817832845a9f89689f9cf668605feb20993393013f18d250d245`。本机日志与截图位于 Git 忽略的 `docs/delete/Config-Plan33/`。

## Config-Plan32 · 2026-12-02

本地配置历史页在值有变化时提供「逐行差异」。差异方向为所选历史版本到本次查询读到的当前版本。差异区列出删除行与新增行，行号取各自原版本。行尾可显示 CRLF、LF、CR 与无换行。两张版本卡提供完整原文。审查基线 `3c96df46b7e9a76118736eff6270a21a7038a5e6` 的浏览器实测可读两份原值和「值不同」提示。 [页面用法与复跑](../../README.md#browse-configuration-history)

| 验收 | 隔离 H2 实包结果 |
| --- | --- |
| 多行更新 | 从 v1 到 v2 精确核对 3 条删除和 3 条新增的文本、行号和行尾。重复的共同记录未被标为变化，含尖括号的值以纯文本显示。 |
| 回滚与同值比较 | 回滚产生 v3，比较 v2 到 v3 时增删方向反转。选择值与 v3 相同的 v1 时，仍能看到两个版本号，差异区收起并清空。 |
| 只改末尾换行 | v3 到 v4 仅标记最后一行两侧，分别为 LF 和无换行。行正文相同。 |
| 键盘和长值 | 用 Enter 展开差异。390×844 桌面浏览器视口内，2000 个字符的单行可以在差异区滚动查看，页面无横向溢出。 |

Windows 下的 Edge 158.0.4370.45 与 Playwright WebKit 26.5 均通过上述验收，以及既有的精确查询、回滚和分页场景。浏览器请求均为同源 GET。Node 直接检查了 1500 组文本差异能否重建目标文本，也核对了每侧 2000 行时的输出边界。JDK 17.0.12 下的 Maven `clean verify` 通过 H2 服务端 113 项和 Java 客户端 109 项。实包服务端 SHA-256 为 `db18ccb3ed90a479129e09aa9ea8de302c5846dcf27aabe6a146e23ccdc4bb56`。本机日志与截图在 Git 忽略的 `docs/delete/Config-Plan32/`。

## Config-Plan31 · 2026-12-02

本地历史对照页可通过「加载更早版本」追加一批最多 50 条的记录。用已显示最早版本的原始十进制数字作 `beforeVersion`。先检查整批版本是否严格递减并小于游标，再加入列表和下拉框。当前值取自该次查询，重新查询读取更新后的当前值。审查基线 `d23ebec130cd3eaefbff86689106eb236f235f32` 的页面停在第 50 条。用 51 个合成版本验证，旧页面最早显示 v2，直接 GET 用 `beforeVersion=2` 可以读到 v1。 [页面与复跑](../../README.md#browse-configuration-history)

| 验收 | 独立读回与浏览器实测 |
| --- | --- |
| 连续分页 | 隔离 H2 创建 105 个版本。页面先显示 v105 到 v56，再按 `beforeVersion=56`、`6` 追加 50 条及 5 条。逐条确认 v105 到 v1 的顺序。到达最早版本时，分页按钮停用，仍可选择 v1。 |
| 查询后的新写入 | 分页之前另写入并独立 HTTP 读到 v106。两次追加都以原边界读取，对照基于该次查询的 v105。重新查询时页面读到 v106。 |
| 分页 HTTP 503 | 页面显示状态码和追踪号，保留原 50 条及所选 v80。重试发送相同游标 56，键盘焦点保留在加载按钮。 |
| 分页过程中换键 | 同一个加载动作只有一个请求。提交另一精确键时取消旧键的分页，页面只展示新键的 v3、v2、v1。 |
| 受控边界 | 精确发送 19 位 `9223372036854775758`。收到等于游标的异常记录时拒绝追加，在同一游标重试。返回整批 50 条且最后一条为 v1 时停止分页。 |

在 Windows、JDK 17.0.12、Python 3.14.6、Playwright 1.61.0 环境，用 Edge 158.0.4370.45 与 Playwright WebKit 26.5 复跑原对照场景和本轮分页。窄屏 390×844 为桌面浏览器视口。长列表可在其区域内滚动，页面无横向溢出。所有浏览器请求均为同源 GET。实包服务端 SHA-256 为 `f111bd3cc560a30b9c04be203c2936cc52a9e7a2912a3475a73d1cd76c8c2f33`。本机 `clean verify` 的 H2 服务端 113 项、Java 客户端 109 项均通过。原始输出和分页截图在 Git 忽略目录 `docs/delete/Config-Plan31/`。

## Config-Plan30 · 2026-12-02

服务端 JAR 的 `/config-history/index.html` 提供本地只读历史对照。页面用现有配置列表 GET 读当前值，用历史 GET 读最近 50 个版本。输入保留大小写、首尾空格等精确名称。选择历史版本后，可比较值与说明，并查看动作、时间、操作人和回滚原因。审查基线 `b3e6dffe62a58078f2914552427bcaf5b25fc53b` 的实包配置列表返回 200，历史页面入口返回 404。 [本机打开与复跑方式](../../README.md#browse-configuration-history)

在隔离 loopback H2 中用 API 创建 v1/10，保存 v2/20，再回滚产生 v3/10。独立 HTTP 读取当前 v3，历史按 `[3, 2, 1]` 返回。Edge 158.0.4370.45 和 Playwright WebKit 26.5 渲染的页面均通过下表验收。

| 操作 | 页面观察 |
| --- | --- |
| 用键盘提交包含首尾空格、斜杠、中文、加号及百分号的键 | 命中精确键。无首尾空格的另一个同名键也存在。 |
| 用当前 v3 对比 v2 | 当前值为 10，所选为 20，显示值与版本不同。 |
| 切换为当前 v3 对比 v1 | 两个值均为 10，显示值相同、版本不同，历史带有 v3 的回滚原因。 |
| 查询大小写不同的键、注入历史接口 503、返回不匹配的当前与历史 | 分别显示空结果、HTTP 状态及追踪号、重新查询提示，比较区收起。 |
| 快速提交下一次查询 | 取消前一次历史请求，页面显示后一次查询的结果。 |
| 用受控响应返回相邻的两个 19 位版本号 | 两个版本号均逐位原样显示。 |
| 桌面 1440×900 与窄屏 390×844 | 桌面并列，窄屏上下排列，页面无横向溢出。 |

含尖括号的历史说明以纯文本显示。观察到的页面请求均为同源 GET。浏览器测试使用 Windows 上的 Python 3.14.6、Playwright 1.61.0 与 JDK 17.0.12，窄屏为桌面浏览器视口。测试使用的服务端 JAR SHA-256 为 `2ac215321e90fae15ef49aaa0343bc00214f1de7887e46e4426d0a716497b5af`。本机 `clean verify` 通过 H2 113 项和客户端 109 项，无失败、错误或跳过。复用 H2 启动入口的默认 CLI 和导出恢复场景也在本机实包通过。原始浏览器验收与截图位于 Git 忽略的 `docs/delete/Config-Plan30/`，可用上面的命令重新生成。

## Config-Plan29 · 2026-12-02

在 Java 导出示例中加上 `--demo.export.deduplicateFlag=<精确旗标名>` 后，输入可带 `userId` 和记录数组 `ids`。每个有效批次调用现有灰度评估并输出采用的决定。命中时按首次出现顺序去重，再应用当批的配置上限。评估失败时保留重复项并给出错误。审查基线 `919455ccff862a3e1814f526a187a9588c68865e` 的评估接口已能返回白名单命中，其 CLI 对带用户的对象输入返回数组格式错误，数组输入保留重复项。 [实包复跑和交互用法](../../README.md#roll-out-export-deduplication)

最终演练在隔离 H2 中将导出上限固定为 5。PID 3016 九次接收相同的合成 ID 序列 `[14, 14, 03, 12, 03, 07]`，这里省略 `record-` 前缀。夹具逐项比较每批导出的 ID、顺序、配置版本和评估结果，并独立请求服务端。

| 场景 | 评估 | 实际返回的 ID |
| --- | --- | --- |
| 创建关闭的旗标 v1，白名单 `qa+rollout` | 关闭，桶 -1 | `[14, 14, 03, 12, 03]` |
| 开启 v2，50% 灰度，白名单 `qa+rollout` | 命中，桶 -1 | `[14, 03, 12, 07]` |
| v2 的普通用户 `user-20`，连续两批 | 桶 49，开启 | 两批均为 `[14, 03, 12, 07]` |
| v2 的普通用户 `user-16`，连续两批 | 桶 50，关闭 | 两批均为 `[14, 14, 03, 12, 03]` |
| 回滚至 v1 的旗标内容，产生 v3 | 白名单和桶 49 的用户均关闭 | 两批均为 `[14, 14, 03, 12, 03]` |
| 评估接口连续返回三次 503 | 报告 `HTTP_503 after 3 attempts` | `[14, 14, 03, 12, 03]` |

独立 HTTP 读回旗标当前版本 3、历史 `[3, 2, 1]` 及回滚动作。旗标切换和回滚期间，配置当前值 v1/5、配置历史和 Watch revision 1 一致。代理核对每次评估的实际请求用户和旗标。八批健康评估各发一次无条件 GET，故障批次发出三次。客户端在 EOF 后退出 0。

Windows JDK 17.0.12 下 Maven Wrapper 的 `clean verify` 通过。H2 113 项、客户端 109 项均通过，无失败、错误或跳过。用同批 JAR 复跑默认 CLI、配置变更、正常导出和导出恢复四项实包检查均通过。实包使用 Python 3.14.6，服务端 SHA-256 为 `f5cfd43704aa0a0f7dbdcb5491dcf163e4e0935644f6d064274c525c83d90ebf`，客户端为 `58970eb8dc21a662696961c629e4fc93a9edc389d52b3c1c9d058a4218740390`。本机演练输出在 Git 忽略的 `docs/delete/Config-Plan29/`。CI 的 `build-test` 使用当次构建运行同一场景。

## Config-Plan28 · 2026-12-02

同一个 Java 导出进程在配置补读连续收到 503 时仍能处理批次。补读恢复后，它自行采用已提交的上限。演练从 Plan27 交付 `e83e69341e54779122a4d203c65a4c0b53818ba7` 开始，使用指纹与 Plan27 记录一致的服务端和客户端 JAR。写入与独立读回直连隔离 H2 服务，只有消费端的 GET 经过 loopback 测试代理。 [复跑命令](../../README.md#export-during-a-configuration-read-outage) · [Plan27 构建身份](#config-plan27--2026-12-02)

| 时刻 | Watch 观察 / 已确认游标 | 对同一批 15 个 ID 的实际导出 |
| --- | --- | --- |
| 已采用 v1，上限 10 | 1 / 1，已同步 | v1，前 10 条 |
| 已提交 v2，上限 20，列表 GET 连续三次返回 503 | 2 / 1，待同步，列表读取回退到旧缓存 | v1，原先采纳的策略继续交付相同的 10 条 |
| 恢复列表读取 | 2 / 2，HTTP 200，已同步 | v2，全部 15 条 |
| 在线提交 v3，值为 `invalid` | 3 / 3，HTTP 200，已同步 | 提示 `export limit must be a positive integer`，仍按合法的 v2 交付 15 条 |

Windows、JDK 17.0.12、Python 3.14.6 的最终演练中，PID 5792 的四批结果均逐项核对 ID 和顺序，EOF 后退出 0。代理记录显示，从 `sinceVersion=1` 的 Watch 通知到补读成功，只出现配置列表重试。解除故障前后分别直读当前值、历史和 revision，结果均为 v2/20、历史 [v2/20, v1/10]、revision 2。随后才单独写入非法的 v3。断路器等待期间仍可导出，此次 Watch 报告的恢复耗时为 5065 ms。

新增的 `export-recovery` 实包检查接入 `build-test`。本机另行复跑了 Plan27 正常导出，以及 Plan06 原 CLI 代理的离线、首次在线 200、有效 304 路径。原始输出保存在 Git 忽略的 `docs/delete/Config-Plan28/`。本轮调整限于测试夹具、CI 和文档。验收的故障是配置列表补读返回 503，Watch 和服务端仍然可用。

## Config-Plan27 · 2026-12-02

Java 客户端可显式开启 `--demo.export.key=<精确键名>`，按照读到的上限导出输入记录。在 Windows、JDK 17.0.12 和 Python 3.14.6 上，隔离 H2 服务与一个持续运行的消费进程完成下表。每次从标准输入发送同一批 15 个非排序的合成 ID，夹具逐项比对标准输出的 ID、顺序及键版本，并通过 HTTP 独立读取当前值、历史与 namespace revision。审查基线为 `53d1cddf59284cb7a1e8cdf15050634eb1e78baf`。 [交互用法和实包复跑](../../README.md#export-records-with-a-live-configuration-limit)

| 操作 | 消费者实际交付 | 服务端独立证据 |
| --- | --- | --- |
| 尚未创建配置 | 返回 `export key missing` | 随后创建 v1，同一进程继续接收批次 |
| 创建上限 10 | v1，输入中的前 10 个 ID | 当前 v1/10，revision 1 |
| 带编号更新为 20 | v2，全部 15 个 ID | 首次写入该编号，当前 v2/20，revision 2 |
| 以旧版本再次写入 | v2，仍为原 15 个 ID | HTTP 409/4091，当前、历史和 revision 均与冲突前相同 |
| 回滚至 v1 内容 | v3，与首次导出相同的 10 个 ID | 当前 v3/10，历史版本为 3、2、1，revision 3 |
| 重放 v2 的原编号和原内容 | v3，仍为相同的 10 个 ID | `Idempotency-Replayed: true`，返回原 v2/20，当前、历史和 revision 与回滚后相同 |

消费进程 PID 27772 完成五次成功导出后，在输入结束时退出 0。额外实包验证了初始非法上限、含占位符样式字符的字面键名、UTF-8 ID、空数组、非法批次后继续导出、管道输入及空输入退出。导出结果使用配置项自身的业务版本，同一命名空间的其他键也会推进 revision。

本机 `clean verify` 通过，最终客户端调整后重跑模块 `clean verify`。服务端 H2 113 项、客户端 102 项（含 17 项导出回归）均通过，零失败、错误或跳过。Python 进程生命周期 7 项通过。同批 JAR 的默认 CLI 冒烟和 Plan25 配置变更场景均通过。服务端 SHA-256 为 `eb9255f00b77d13b547767c13fb56fbd1089187bb4c0b01b02aae9d4541147a8`，客户端为 `e4869a246e71156735f69b64126abacd65ff8edcd4080c0cf4bce0b1eadff663`。本机演练记录在 Git 忽略的 `docs/delete/Config-Plan27/`，子进程日志在 `target/standalone-cli-*/`。CI 的 `build-test` 使用当次构建运行相同的导出场景。故障期间继续处理批次与恢复后的业务效果留待下一轮实包验收。

## Config-Plan26 · 2026-12-02

`build-test` 在 JDK 17 构建与原独立 CLI 冒烟通过后，使用同批 JAR 运行 Plan25 的 `--scenario config-change`。若该作业失败，现有 `standalone-cli-logs` 归档收集两个场景目录中的 JVM 日志。审查基线 `baecde69e15efc94b29a5b993f0c235a01ab2694` 的 CI 只跑了原冒烟。 [基线 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46827057659) · [工作流](../../.github/workflows/ci.yml) · [本机复跑命令](../../README.md#rehearse-a-configuration-change)

本机用 Plan25 的同批 JAR 复跑新增步骤所调用的场景。同一个 CLI 确认 revision `1`、`2`、`3`，读到 `10`、`20`、`10`，最终退出 `0`。过期写入返回 `409/4091`，重放返回原 v2，当前保持 `v3/10`。已解析候选工作流并核对步骤顺序、失败条件和日志路径。交付提交的实际运行以 `build-test` 中 `Rehearse configuration changes with the standalone CLI` 步骤为准。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan25 · 2026-12-02

构建后可用 `standalone_cli.py --scenario config-change` 复演一条配置的写入、冲突、回滚和编号重放。夹具启动隔离的 loopback H2 实包，以独立缓存运行同一个 CLI JAR，在后续写入前核对已确认游标及下一轮 Watch 已登记。通过独立 HTTP 请求读回单条配置、完整的三条以内历史和命名空间 revision。初始审查基线与实际远端均为 `d4a42defa2a7f878e8169275db4f7319364827d5`。 [构建与复跑命令](../../README.md#rehearse-a-configuration-change)

| 操作 | 实际结果 |
| --- | --- |
| 创建 v1 | HTTP 200，值 `10`。CLI 确认 revision `1`，补读命中 304。 |
| 编号更新 v2 | HTTP 200，`Idempotency-Replayed: false`。CLI 从 HTTP 200 读到 `20`，确认 revision `2`。 |
| 过期版本写入 | HTTP 409、`4091`。当前、历史和 revision 与更新后逐项一致。 |
| 回滚到 v1 | HTTP 200，新建 v3。CLI 从 HTTP 200 读到 `10`，确认 revision `3` 并正常退出。 |
| 重放原编号 | HTTP 200，`Idempotency-Replayed: true`，返回原 v2 数据并带本次 trace。当前仍为 `v3/10`，历史为 `[3, 2, 1]`，revision 为 `3`，没有等待位残留。 |

在 Windows、JDK 17.0.12、Python 3.14.6 下，从 `clean verify` 生成的两个 JAR 重复演练通过。服务端 H2 113 项、客户端 85 项通过，零失败、错误或跳过。原默认冒烟通过首次读取、第二次 304 和旗标评估。两份实包指纹如下，执行时脚本也会输出实际指纹。

- 服务端 SHA-256 `eab5491872f496d8246f6f1c3daf4871b5ee7eb5c94d7b8489e9f767cfdb79b1`
- 客户端 SHA-256 `a1a2b0862a8a92db0381f057f8c46c694d28bb8d16c794e237d07c82562c7c52`

受控失败在 CLI 确认 revision `1` 且下一轮 Watch 已登记后触发。观察到两个子 JVM 均退出，失败信息保留具体阶段和两个日志位置。演练验证的是单机 H2 上的公开接口和 CLI 行为。本机 JVM 日志在 `target/standalone-cli-*/`，命令输出在 Git 忽略目录 `docs/delete/Config-Plan25/`。

## Config-Plan24 · 2026-12-02

Watch 登记后补读 revision 抛出异常时，服务端立即释放该请求的等待位，再由原异常处理器返回 HTTP 500、`5000`、`系统异常`、`data: null` 和原 trace。队列复用带锁的移除操作，通知已移除该等待位时再次移除不会扣减计数。 [Issue #23](https://github.com/MyKr-YSteinsK/config-center/issues/23)

开始时本机与实际远端均为审查基线 `6590d5929b174e7ac7f24aee0b80d3500ae68027`。在该基线上只加测试。MockMvc 首次读取时队列还未增加，补读时已增加一条。注入异常后请求没有进入 Servlet 异步处理，状态、错误体和 trace 均符合原契约。无其他等待者时，失败后等待位/命名空间仍为 `1/1`，预期为 `0/0`。同命名空间已有一条等待时，失败后为 `2/1`，预期为 `1/1`。这两个场景在触发通知或超时前就能断言残留。

候选用同样的接缝验证，两个场景恢复为 `0/0` 和 `1/1`，拒绝数保持原值。测试还在异常前先通知并移除故障请求，确认再次清理不影响同命名空间的等待者。恢复读取后，新 Watch 在下一次成功提交后收到 `changed=true`、revision 1。原等待者在 revision 2 提交后才收到通知。另一个用例在首次读取与登记之间提交 revision 1，补读随即完成 Watch 并清空队列。

Windows JDK 17.0.12 的 Watch 与限流专项 29 项通过，`clean verify` 服务端 H2 113 项、客户端 85 项均通过，零失败或跳过。Plan12 的 loopback H2 实包验证了超时和提交唤醒各返回 HTTP 200，普通限流与 Watch 容量拒绝各返回 HTTP 429、`4290`，各自只增加对应的拒绝计数。故障注入在 MockMvc/H2 完成，本机 MySQL 未运行。原始日志在 Git 忽略目录 `docs/delete/Config-Plan24/`，实包 JVM 日志在 `docs/delete/Config-Plan12/watch-limit-ccs01mey/`。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

在仓库根使用 JDK 17 执行以下命令。

```powershell
.\mvnw.cmd -q -B -pl config-center-server '-Dtest=ConfigWatchIntegrationTest,ConfigWatchCapacityIntegrationTest,RateLimitIntegrationTest' test
.\mvnw.cmd -q -B clean verify
python -B config-center-server/src/test/fixtures/watch_rate_limit.py
```

## Config-Plan21 · 2026-12-02

CLI 的 Maven `package` 现在生成 Java 17 可执行 JAR。拷出单个文件即可用 `java -jar` 连接已有服务，源码检出仍支持 `spring-boot:run`。审查基线和开始时实际远端均为 `fa77e201f64c4e2b218ffef6399fc9925b964d71`。旧包用 `java -jar` 复现了缺少启动清单。 [Issue #20](https://github.com/MyKr-YSteinsK/config-center/issues/20) · [启动与复验](RUNBOOK.md#config-plan21-cli-独立-jar)

Windows 和 JDK 17.0.12 下，从仓库外对隔离 loopback H2 运行复制出的包。首次读取到合成配置和白名单旗标，第二进程收到 304 并从独立缓存读回相同配置，两次均退出 0。原 Maven 启动入口完成五轮 Watch，注入三次 503 后重新同步到 revision 2 并退出 0。`clean verify` 通过服务端 109 项、客户端 85 项，无失败或跳过。CI 的 `build-test` 包含独立 JAR 实包检查。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan20 · 2026-12-02

服务端将单进程 Java 锁的固定条带数调整为 256。同一命名空间的写入仍走同一把锁。Plan19 的原 B 组从 8 个不同命名空间共用一把锁，分散到四把锁，分别分配 3、2、2、1 个。实际远端与开始时的审查基线均为 `c31fedefaf7e101f5d85331a10ca4a9c863489d0`。 [Issue #19](https://github.com/MyKr-YSteinsK/config-center/issues/19) · [逐对结果](MYSQL_STRIPE_COMPARISON.md) · [复跑命令](RUNBOOK.md#config-plan20-固定名单的-64-与-256-条带对照)

两份普通 JAR 在独立 MySQL 8.0.46 上按原名单执行三对 A/B/C。18 轮的 28,800 次正式写入全部成功，独立 SQL 核对了当前值、版本、历史、revision、非目标行和回执。B 的吞吐为原来的 2.40–2.57 倍，P95 下降 60.5–66.8%。A、C 个别对次波动，未见可重复退化。共享 revision 行的额外成本仍未归因，结论限于本轮 8 worker 的固定合成负载。原始证据保存在本机忽略目录 `docs/delete/Config-Plan20/`。

本机 H2 109 项、客户端 85 项、隔离 MySQL 46 项通过。首次并发写入同一命名空间的不同 key 后仍只有一行 revision。版本冲突、事务撤销、历史、回执和 Watch 提交后通知均通过回归。Plan11 与 Plan19 原 64 条带入口小跑通过。 [回归明细](MYSQL_STRIPE_COMPARISON.md#回归) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan19 · 2026-12-01

同一把 Java 条带锁会让不同命名空间的写入排队。正式对照用基线 `c1374babd2d72476173073410e035d926ff5e594` 构建的普通包和诊断包，各跑 A 集中、B 条带碰撞、C 分散三轮。隔离原生 MySQL 8.0.46 上共 28,800 次计时写入成功，版本、当前值、历史和 revision 全部经独立 SQL 核对。 [Issue #18](https://github.com/MyKr-YSteinsK/config-center/issues/18) · [逐轮报告](MYSQL_WRITE_ATTRIBUTION.md) · [复跑命令](RUNBOOK.md#config-plan19-mysql-写入等待对照)

B、C 均更新不同 revision 行。C 的成功吞吐在普通包为 B 的 3.73–4.20 倍，在诊断包为 3.99–4.17 倍。诊断包正式轮的 14,400 个请求均匹配锁获取事件，B 等待 P95 为 57.88–69.35 ms，C 低于 1 微秒。A 与 B 差异背后的共享 revision 行成本仍未归因。下一轮可评审扩大固定条带后复测，仍需保护同一命名空间和事务的串行语义。

两种构建各 72 次独立小跑通过。本机 `clean verify` 通过 H2 服务端 109 项和客户端 85 项，另一隔离 MySQL 的 Failsafe 46 项通过。Plan11 原入口小跑与 JVM 生命周期 7 项通过。 [验证明细](MYSQL_WRITE_ATTRIBUTION.md#回归) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan18 · 2026-12-01

本轮验收交接文档。审查基线和开始时实际远端均为 `725ed7d8d6335e90a59472c031b03c7236a24630`。在线接手从此文件查最近有运行结果的条目。在该基线上是 Plan17 的客户端专项与全量回归，交付提交的两项 CI 均通过。运行验收沿用原条目的构建和环境。 [Issue #17](https://github.com/MyKr-YSteinsK/config-center/issues/17) · [Plan17 运行验收](#config-plan17--2026-12-01) · [基线 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46590424389)

| 静态走查 | 核对结果 |
| --- | --- |
| Codex 根入口 | 从 `AGENTS.md` 定位项目目标和当前状态，找到 Plan17 的实测与限制。路线图按已验收范围与待审条件恢复，后续范围由所有者决定。 |
| GPT Project 同提交资料 | 用交接页核对项目指令及两份附件同源，把同步资料 SHA、快照的 Plan18 审查基线、实际远端和运行证据提交分别记录。在线按远端提交读取根入口和当前状态。 |
| GPT Project 旧 Plan10 附件 | 读取 Plan10 交付 `124d20f63ed57491af3f9e48878d5451d24e18f2` 的原文件。附件中的 Plan09 按历史证据处理，在线仍从实际远端定位运行验收。 |
| 模拟远端不可读 | 只用可用附件报告已知快照、证据和限制。远端 SHA 和当前验收标为未核验，资料来源缺证时单独注明。 |

验收覆盖 UTF-8、链接和锚点、`git diff --check` 与变更边界。仅通过可读文件静态走查。同步资料 SHA 以实际签出的交付提交为准，GPT Project 由所有者手动同步并在新对话确认。 [接手与同步](../项目源文件/00-START_HERE.md#手动同步-gpt-project) · [固定证据索引](../项目源文件/PROJECT_CONTEXT.md#固定证据索引) · [待审条件](../项目源文件/UPGRADE_ROADMAP.md#待审优先级)

## Config-Plan17 · 2026-12-01

CLI Watch 遇到终止 HTTP 或协议错误时，在原错误字段后追加 `failureStage`。首次读取为 `initial-fetch`，长轮询为 `watch-poll`，观察后的补读为 `watch-refresh`。取消、恢复预算耗尽和正常完成沿用原摘要。 [Issue #16](https://github.com/MyKr-YSteinsK/config-center/issues/16) · [诊断说明](RUNBOOK.md#如何读懂进度和时间)

在审查基线 `e0342b0839841c9df845f77a3cb8e9c77917e21b` 上只加入断言，7 项终止用例因缺少字段失败。候选用同一个 `HTTP_429_TOO_MANY_REQUESTS` 错误验证三个阶段。首次读取失败时未启动 Watch。轮询失败时观察与确认游标均为 1。补读失败时观察值为 2、确认游标仍为 1，且 `pendingSync=true`。三条路径都抛出原异常，保留原缓存，没有恢复等待、重试或 Feature Flag 评估。补读坏包仍报 `HTTP_200_PROTOCOL_ERROR: CONFIG_DATA_TYPE`，保留旧缓存和待同步状态。夹具直接注入客户端 HTTP 结果，阶段字段无法辨别服务端 429 来源。原始日志在本机忽略目录 `docs/delete/Config-Plan17/`。

Windows JDK 17.0.12 下客户端专项 58 项通过。`clean verify` 的服务端 H2 109 项、客户端 85 项通过，零失败、错误和跳过。回归覆盖 304、503、取消、恢复预算、单次读取及正常完成。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

```powershell
.\mvnw.cmd -q -B -pl config-center-client '-Dtest=WatchCliTest,ConfigClientTest,ClientConfigurationTest' test
.\mvnw.cmd -q -B clean verify
```

## Config-Plan16 · 2026-12-01

两个 CLI 缓存实例可以共用目标路径，每次保存独占一个同目录临时文件。快照写完后按原有策略替换目标，清理只处理本次创建的临时文件。最后一次成功替换决定磁盘快照，并行实例之间仍可能覆盖彼此的缓存条目。 [Issue #15](https://github.com/MyKr-YSteinsK/config-center/issues/15) · [缓存边界](../project-map.md#9-known-limits)

审查基线 `db6766d21e41a89e7a83e196d340e41e02e65112` 仅加入交错用例时，第一次移动发布了第二份 JSON，第二次移动报 `NoSuchFileException`。候选在相同顺序下分别发布第一份、第二份完整 JSON，最终目录只剩包含第二份快照的正式缓存文件。测试使用两个独立实例、同一 JUnit 临时目录和 `CacheFileMover` 接缝，直接控制两次暂存和移动的顺序。

客户端专项还核对了不支持原子移动时回退到替换、ETag 和正文读回，以及注入替换失败时旧目标逐字节保留。失败清理只移除本次暂存文件，同目录的其他暂存文件保留。原始日志在本机忽略目录 `docs/delete/Config-Plan16/`。

Windows JDK 17.0.12 下 `ClientConfigurationTest` 16 项通过，`clean verify` 的服务端 H2 109 项、客户端 83 项通过，零失败、错误和跳过。客户端回归覆盖配置读取、304、瞬时失败回退、Watch 游标和终止。按交付 SHA 查看 CI。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

```powershell
.\mvnw.cmd -q -B -pl config-center-client '-Dtest=ClientConfigurationTest#interleavedSavesFromIndependentCaches_publishTheirOwnSnapshots' test
.\mvnw.cmd -q -B clean verify
```

## Config-Plan15 · 2026-12-01

根路径 `/mvnw text eol=lf` 让 Windows 检出保留 Linux 容器执行所需的 LF。审查基线 `bb44da15ede3a83805d2879f40901038b54a9028` 与只含该规则的候选 `4c9f5d6bc3deb5cd7bb9b4509871eb11cccf2321` 均在 Git for Windows 2.54.0 的独立干净检出中启用仓库本地 `core.autocrlf=true`。基线为 295 个 CRLF，候选为 295 个 LF、零 CR。候选字节与原 blob `bd8896bf2217b46faa0291585e01ac1a3441a958` 相同，索引模式仍为 `100755`，两份检出的 `mvnw.cmd` 均为 CRLF。 [Issue #14](https://github.com/MyKr-YSteinsK/config-center/issues/14)

Docker Desktop 4.90.0 启动后，使用 Linux Engine 29.7.2、Compose v5.5.1，直接从候选工作树运行 `docker compose build --no-cache`。仓库 Dockerfile 的两次 `./mvnw` 均成功，镜像 ID 为 `sha256:0bc46a7c10a1125d73d52b346e46245f4895f60166dacbb1d79f33a0347a00ca`，容器内 JAR SHA-256 为 `f27acc63fe1d237df6a8363f4b60b0557c525a7a12061c56cc9d57a7fda3acc9`。

首次空卷启动后两个容器均健康，但验收脚本未能从 PowerShell HTTP 结果提取 `status`。改用 `curl.exe`，用同一镜像在新项目 `config-center-plan15-0e5dc746fc` 和另一个空卷复验。MySQL 8.4.10 未发布主机端口，服务仅发布到 `127.0.0.1:5871`，使用 MySQL profile 应用 Flyway V1–V5。两个容器健康，主机访问 `/actuator/health` 收到 HTTP 200，顶层与 MySQL 组件的 `status` 均为 `UP`。两个项目的本轮容器及网络已清理，保留本轮独立卷 `config-center-plan15-fd149372dd_mysql-data` 和 `config-center-plan15-0e5dc746fc_mysql-data`。启动前已有的卷和容器状态核对一致。原始结果在本机忽略目录 `docs/delete/Config-Plan15/`。本次覆盖 Windows 检出、容器构建及独立空卷启动。

在相同候选检出上用 JDK 17.0.12 执行 `.\mvnw.cmd -q -B clean verify`，服务端 H2 109 项、客户端 82 项通过，零失败、错误和跳过。按交付 SHA 查看常规 CI。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

### 复跑 Windows 检出与 Compose

在 Windows 的新目录中检出含该规则的提交。用空闲的 loopback 端口替换示例端口，并在没有同名 Compose 插值变量的终端运行。

```powershell
git clone -c core.autocrlf=true https://github.com/MyKr-YSteinsK/config-center.git config-center-windows-check
Set-Location config-center-windows-check
git check-attr eol -- mvnw
git ls-files --eol -- mvnw mvnw.cmd

$project = "config-center-plan15-$([guid]::NewGuid().ToString('N').Substring(0,10))"
$testDir = "docs/delete/$project"
New-Item -ItemType Directory -Path $testDir -Force | Out-Null
$testEnv = Join-Path $testDir '.env'
$port = 18080
@(
    "MYSQL_DATABASE=config_center_it"
    "MYSQL_USER=plan15_app"
    "MYSQL_PASSWORD=$([guid]::NewGuid().ToString('N'))"
    "MYSQL_ROOT_PASSWORD=$([guid]::NewGuid().ToString('N'))"
    "CONFIG_CENTER_API_KEY=$([guid]::NewGuid().ToString('N'))"
    "SERVER_BIND_ADDRESS=127.0.0.1"
    "SERVER_PORT=$port"
) | Set-Content -Encoding ascii $testEnv

docker compose -p $project --env-file $testEnv build --no-cache
docker compose -p $project --env-file $testEnv up -d --no-build --wait --wait-timeout 180
curl.exe --noproxy 127.0.0.1 --fail-with-body --write-out '\n%{http_code}\n' "http://127.0.0.1:${port}/actuator/health"
docker compose -p $project --env-file $testEnv down
.\mvnw.cmd -q -B clean verify
```

预期根 `mvnw` 显示 `eol: lf` 和 `w/lf`，Compose 构建成功且两项服务健康，HTTP health 返回 200，JSON 顶层 `status` 为 `UP`。示例的 `down` 保留独立测试卷。 [README 持久化入口](../../README.md#persistent-start-mysql--docker-compose)

## Config-Plan14 · 2026-12-01

从空测试卷启动现行 Compose 路径后，编号写入返回 v1。保留测试卷重建 MySQL 和服务端两个容器，再读仍为同一条配置和一条 v1 历史。原编号重放返回初次响应的 `data`，独立 SQL 核对六表、revision 和 Flyway 记录。 [Issue #13](https://github.com/MyKr-YSteinsK/config-center/issues/13) · [从空卷到重放的复跑路径](../../README.md#verify-a-numbered-write-across-a-volume-preserving-rebuild)

实跑使用 Docker Desktop 4.90.0、Linux Engine 29.7.2、Compose v5.5.1、MySQL 8.4.10。从 `5615eec14bd1dba32f06cc5e9b7ea2605a772667` 的干净归档和仓库 Dockerfile 构建。项目为 `config-center-plan14-363196f360`，服务端仅发布到 `127.0.0.1:8696`，MySQL 没有主机端口。独立环境文件和合成凭证在本机忽略目录生成。

| 验收点 | 实测 |
| --- | --- |
| 空卷与上线 | 预检确认项目资源和目标卷尚不存在。两服务达健康状态，HTTP health 为 UP。服务端使用 MySQL profile。SQL 确认库为 `config_center_it`，Flyway V1–V5 均成功，Hibernate 初始化完成。 |
| 首次写入 | HTTP 200，v1，`Idempotency-Replayed: false`。当前配置和历史均读到 v1。 |
| 保卷重建 | MySQL 容器 `ada4e61369f3` → `b4b792f7f6c4`，服务端容器 `f5551cf82d76` → `4ba88b2f683b`。两次镜像 ID 相同。挂载卷 `config-center-plan14-363196f360_mysql-data` 的创建时间和挂载位置相同，MySQL UUID 保持 `1ea4bfaa-ece3-11f1-9f6f-026bc9763b16`。两服务恢复健康，Flyway 报无需迁移。 |
| 原编号重放 | 独立 GET 和历史在重放前均为 v1。重放返回 HTTP 200、`Idempotency-Replayed: true`，原 `data` 逐字节相同。重放后仍为 1 条当前记录、1 条 v1 历史、revision 1 和 1 条回执。六表及完整 Flyway 记录逐行一致。 |
| 收尾 | 本轮容器及网络已移除，测试卷保留。实际卷清单仍包含原有 `config-center_mysql-data`。 |

服务端镜像 ID 为 `sha256:e3ef710acb78c69c1f4a51b71b4c6f4690ea4eac4cc574d41bec2687ef38d5ed`，MySQL 镜像 ID 为 `sha256:c592c15aaf4a1961e15d82eb31ea5987dda862d1c4b1e93424438c0e91dc1f8d`。两次容器内 JAR SHA-256 均为 `c5aa8ed2708c24517e26d5563af260e5f7401c3a7a9dda097fb77cdb53825942`。初次响应和重放响应的 `data` SHA-256 均为 `da2e239b7aeea9697faf663877cc65403a6db24308d3946495abb854870913a6`，本机 `evidence.json` 中回执的 `result_json` 也核对为同一摘要。原始日志与证据在 `docs/delete/Config-Plan14/`。结论覆盖本次本地单实例、合成数据和保卷重建场景。

首次归档受 Windows Git 换行设置影响，容器执行 `mvnw` 时退出 127，发生在创建任何测试卷之前。夹具用单次 `git -c core.autocrlf=false -c core.eol=lf archive` 保留 Linux shell wrapper 的 LF，重新验证后完成实跑。

本机 `clean verify` 通过服务端 H2 109 项和客户端 82 项，零失败、错误和跳过。常规 MySQL 回归按同一交付 SHA 查询 CI。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan13 · 2026-12-01

把含成功回执的 V5 备份恢复到另一套 MySQL 后，重发原编号取得了当时的 v2。独立 GET 仍读到后来写入的 v3。重放前后的当前行、历史、revision 和回执均无新增或改写。 [Issue #12](https://github.com/MyKr-YSteinsK/config-center/issues/12) · [实包复跑命令](RUNBOOK.md#config-plan13-v5-备份恢复与写入回执重放)

Windows 上以 JDK 17.0.12、Maven Wrapper 3.9.16 从审查基线 `25bd55924bb44adfab28c7dec31f926c65e693cd` 构建两端共用的 JAR。JAR SHA-256 为 `f2a0f17e27979577ffea753aee450ad102a7d6022ece50930123afe2e2370c6c`。夹具使用 Python 3.14.6 和原生 MySQL 8.0.46。两库均为 loopback 的 `config_center_it`，使用各自新生成凭证的 `it_app@127.0.0.1`。独立 SQL 核对了实例身份及各自的空起点。

| 本次实例 | MySQL 端口 | @@server_uuid | 夹具内数据目录 |
| --- | ---: | --- | --- |
| A 源库 | 14285 | `62576eb5-ecdd-11f1-bc25-bc6ee265846a` | `source-mysql/data` |
| B 恢复库 | 9594 | `70e71abc-ecdd-11f1-9264-bc6ee265846a` | `target-mysql/data` |

A 对 `Plan13-restore/dev/recovery-key` 连续写入 `seed-v1`、带原编号的 `numbered-v2` 和普通写入 `overwrite-v3`。v2 请求省略 `expectedVersion`，首次返回 200、`Idempotency-Replayed: false`，头和 body 使用 `plan13-first`。停写后导出的单事务备份为 11,093 字节，SHA-256 为 `d303658c84ae3adbdb4f3413194a5136ce1baed4b937d9938da52ef92f71ea84`。导出中确认有六张业务和回执表以及 `flyway_schema_history`。

B 从同一文件导入后，独立 SQL 与 A 的备份点一致。B 的 JAR 日志确认 JDBC 连到端口 9594、Flyway 校验 5 项且无需迁移，Hibernate schema 校验完成。重放使用同一 API key、编号和请求体，trace 换为 `plan13-replay`。响应为 200、`Idempotency-Replayed: true`，头和 body 均使用新 trace。原始 v2 的 `data` 逐字节相同，包括时间字段，SHA-256 为 `b46daaa3b84edabd456fd0a94e11401adf2be4c73ea04bc7893c97d939044df8`。独立 GET 返回 v3 和 `overwrite-v3`。

| SQL 核验项 | A 备份点、B 导入后、B 启动后、B 重放并 GET 后 |
| --- | --- |
| `config_item` | 1 行，当前 v3，`overwrite-v3` |
| `config_item_history` | 3 行，按同一 owner 归属，版本 v1/v2/v3 |
| `config_namespace_revision` | 1 行，revision 3 |
| `write_receipt` | 1 行，原编号的 `CONFIG_UPSERT`，intent 和 snapshot 版本均为 1，原摘要、时间和 v2 结果保持 |
| 旗标及旗标历史 | 均为 0 行 |
| Flyway 与表结构 | V1 至 V5 的 5 条完整成功记录一致，列和索引一致 |

四个 SQL 快照文件逐字节相同，SHA-256 为 `4391f243ce761cb0873e6e59d68e9514c98e81c0669ca6989584d5cf8c659366`。两套 MySQL 均有正常关闭日志，各自的数据库及 JVM PID 已退出。原始实包、SQL、备份和 HTTP 明细留在本机忽略目录 `docs/delete/Config-Plan13/receipt-restore-*/`。结论覆盖该构建、环境和备份点内的这次成功配置保存。

本机 `clean verify` 通过服务端 H2 109 项、客户端 82 项，零失败、零错误和零跳过。常规 MySQL 回归使用同一交付 SHA 的 `mysql-integration` CI。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan12 · 2026-12-01

基线实包中，一条已准入的 Watch 在异步回包时被再次判定，结果被普通限流的 429 覆盖。候选在首次扣减成功后给当前 HTTP 请求加标记，仅在有该标记的 `ASYNC` 回包阶段跳过再次限流。新请求即便复用 traceId，仍执行原限流。 [Issue #11](https://github.com/MyKr-YSteinsK/config-center/issues/11) · [复跑命令](RUNBOOK.md#config-plan12-watch-异步回包与限流)

| 隔离实包场景 | 基线 | 候选 |
| --- | --- | --- |
| 自然超时，1 个令牌且零补充 | 首次请求占到 1 个等待位。回包日志出现 `ASYNC`，期间只有这一条 Watch。返回 429/4290，普通拒绝 +1、容量拒绝 +0 | 仍经历 `ASYNC`。返回 200、`changed=false`、revision 0，响应头与 body 保有原 trace，两个拒绝计数均 +0 |
| 超时后发起同 traceId 的新 Watch | 429/4290，仅普通拒绝 +1 | 429/4290，仅普通拒绝 +1，等待位保持为 0 |
| 等待位满，2 个令牌且零补充 | 第二个 Watch 触发容量拒绝。`ASYNC` 回包后为 429/4290，普通拒绝和容量拒绝各 +1 | 429/4290，保持原 trace。仅容量拒绝 +1，已有等待位仍为 1 |
| 写入提交后唤醒首个 Watch | `ASYNC` 回包被普通限流覆盖，429/4290。仅普通拒绝再 +1 | 200、`changed=true`、revision 1，保持原 trace，两个拒绝计数均 +0 |

两组实包的等待位和等待命名空间数在结束后均归零。取证使用现有 Spring MVC dispatch 日志、HTTP 与 Actuator 计数，复现的是回包时的二次拒绝判定。两份实包由 Windows 上的 JDK 17.0.12、Maven Wrapper 3.9.16 构建，使用 loopback H2 和合成数据。基线为 `d7788ff70d5de728673ff9ac3dbf0b200bdcecf8`，JAR SHA-256 为 `27f47ce90a25df53f54e93ac3ad796f403a81081714bd017806419b2be9739ba`。候选 JAR SHA-256 为 `d2e24b8de9fe3d7304859b692c8ea326ed239a8caacbc901fa6ad7ea2dac740d`。4 个实包 JVM 均已退出，日志位于本机忽略目录 `docs/delete/Config-Plan12/`。

本地 `clean verify` 通过服务端 H2 109 项和客户端 82 项，零失败、错误和跳过。新增的 MVC 回归验证单令牌下回包成功、相同 traceId 的新请求仍被限流。现有用例覆盖 Watch 等待位容量及回收、通知与 CLI 的 429 终止、恢复和取消。实包取证覆盖 H2 loopback，MySQL 回归按本轮交付 SHA 查现行 CI。 [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan11 · 2026-11-25

8 个 worker 写入不同 key 时，本次把写入分散到 8 个命名空间的做法，在四对测试里都更快。每对的成功吞吐约为集中组的 3.4–4.1 倍，四对共 12,800 次计时写入成功。每轮的当前版本、历史和 revision 均按真实 MySQL 读回核对。端到端差异尚未拆解到各段等待和开销。 [Issue #10](https://github.com/MyKr-YSteinsK/config-center/issues/10) · [逐轮数据、设置与限制](MYSQL_WRITE_BASELINE.md)

审查基线为 `master@124d20f63ed57491af3f9e48878d5451d24e18f2`。新增可复跑的 MySQL 夹具与文档。JDK 17 下 `clean verify` 通过服务端 H2 108 项及客户端 82 项，独立 MySQL 8.0.46 上的 `-Pmysql-it verify` 另通过 Failsafe 46 项。两次均为零失败、零错误和零跳过。测量与回归使用各自的 loopback `config_center_it` 与专用非 root 账号，收尾后核对了这次的进程退出。 [复跑命令](RUNBOOK.md#config-plan11-mysql-配置并发写入基线)

## Config-Plan10 · 2026-11-25

本轮从审查提交 `db32187e02bf64e56826ae8ef1d6791be6943e34` 更新接手与同步文档，采用工作流 `f50e2b1682af21842a730f20c8533cbc3372a72f`。同时核对两份可选全局候选与上游源文件一致。最近运行验收仍见 Plan09，其审查基线为 `44b4bb6`。下一轮候选为低基数诊断、固定数据集性能基线。 [Issue #9](https://github.com/MyKr-YSteinsK/config-center/issues/9) · [接手与同步](../项目源文件/00-START_HERE.md) · [待审优先级](../项目源文件/UPGRADE_ROADMAP.md#待审优先级)

- **Codex 静态走查**用实际 Issue #9 的完整正文核对文档范围、必要验收与 D-011。由根入口定位项目目标、当前状态、Maven 命令和隔离 MySQL 边界。按明确授权直接执行，Issue 暂不可读时有完整正文或获授权的可读私有文件可用于续接。 [根入口](../../AGENTS.md) · [运行与数据](RUNBOOK.md#数据地图) · [交接决定](DECISIONS.md#交接与恢复)
- **GPT Project 静态走查**从交接页定位同一提交的粘贴文本和两份上传附件，再沿固定证据链接进入 Plan09 与待审列表。用 `b546f7b` 中的初期附件模拟冲突。旧附件描述 V1/V2 和早期路线，最小核验为比对附件源提交、交付版本的实际迁移与 Plan09 证据。已核对 V1 至 V5 和 Plan09 验收，旧附件按历史来源处理。如果读不到关键证据，保留待审决定并继续有依据的核对。用户另行手动同步 GPT Project，并在新对话确认实际读取内容。 [Plan09 实证](#config-plan09--2026-11-25) · [同步步骤](../项目源文件/00-START_HERE.md#手动同步-gpt-project)

## Config-Plan09 · 2026-11-25

复演时，已经退出的服务有时会在日志里留下端口。旧夹具会拿着这个端口继续运行。现在会先确认这次启动的进程仍存活，失败时给出阶段、日志路径和可用退出码。场景出错后也会收尾，并保留原来的错误。

审查基线为 `master@44b4bb60a13d90bfb2cb4967336bdfde96a52382`，开始时与配置的 `origin/master` 一致。三份本地 `Popen`、Tomcat 端口判定和终止等待收敛到 `jar_process.py`，两份 JDK 发现合为一处。Watch 保有重启和编号日志，断连夹具保有 profile、隔离环境及 `server.log`，迁移夹具保有各阶段参数、日志和一次性命令结果。MySQL 用自己的 SQL 就绪检查和优雅停止。现行 Java/HTTP、V1–V5、构建、Compose 和测试工作流均以审查提交为准。 [Issue #8](https://github.com/MyKr-YSteinsK/config-center/issues/8) · [复现和诊断](RUNBOOK.md#config-plan09-实包进程与失败诊断)

| 验收 | 实测 |
| --- | --- |
| 失败与进程清理 | 旧夹具接受了已经退出的进程日志中的端口 43123。相同条件下候选报告 `dead-with-port: child exited before port handoff (exit code 23)` 与绝对日志路径，无端口行的退出对照也返回 23。存活无端口 1.5 秒后超时，真实子进程已结束。正常结束、场景异常和中断均确认回收，场景异常保留原错误。实际缺失可执行文件有独立诊断。一次性命令保留退出码 7 和完整输出。直接回归 7 项通过，强制终止的两次有界等待及失败诊断由替身检验。 |
| Watch CLI | 原 `watch_recovery.py all` 退出 0。五个场景均验证 200→304。三次 503 后约 5.08 秒发出探测并确认游标 2。H2 重启后为 3→0→1。持续 503、拒连、读超时分别在 6009、6005、7308 ms 结束恢复，三个 CLI 均按预期退出 1。 |
| 写入断连 | `write_outcome.py` 的 `local` 与 `mysql` 均退出 0。转发 1 次时读到 v2、新历史及推进后的 revision。转发 0 次时保留原状态，另有后写覆盖、相同内容与刻意重放对照。MySQL 用独立 SQL 核对当前、历史和 revision。 |
| V3 升级和恢复 | `identity_upgrade.py` 验证无映射预检非零、匹配映射预检退出 0 且保持原库。实际部分 DDL 留下首张历史表的 `owner_id`，常规启动拒绝失败的 Flyway 标记。在另一隔离库恢复备份，旧 JAR 读到原数据。候选用真实 CLI 跳过旧缓存，读到 200 和新验证器的 304。精确历史、回滚、Watch、分桶及无额外迁移的重启均通过。 |
| V5 断连重放 | `idempotency_replay.py` 从 V4 样本升级并退出 0。用新的服务进程取回配置保存和旗标回滚的原结果。JAR 日志的 PID 为 7428→13032，重放无新增历史与回执，Watch revision 保持 7。零转发样本的首次重试写入一次。 |
| V5 写入链对照 | `write_chain_comparison.py` 退出 0。两份结果 JSON 的 37 个 HTTP/OpenAPI 项及六张表 29 行一致。在同一旧库切换时，四份旧回执的 `data` 逐字节相同，Watch revision 保持 3。随后新编号写入及两类旧历史回滚通过。 |
| Maven | `clean verify` 执行服务端 H2 108 项、客户端 82 项。本机独立源码副本和隔离 MySQL 重跑 `-Pmysql-it verify`，执行同样的 108、82 项及 MySQL Failsafe 46 项。最终两套均为零失败、零错误、零跳过。首轮本机 MySQL 验证由外层 480 秒时限提前关闭数据库，重跑取消该包装时限并使用新隔离实例。 |

本机实包环境为 Windows x64（26200）、JDK 17.0.12、Maven Wrapper 3.9.16、Python 3.14.6 与原生 MySQL 8.0.46。MySQL 使用各自独占的 loopback `config_center_it` 和专用非 root 账号。直接回归输出、命令总日志和实包指纹保存在本机忽略目录 `docs/delete/Config-Plan09/`，各场景的原始服务日志随各自运行目录保留。

| 实包 | 源码来源 | JAR SHA-256 |
| --- | --- | --- |
| V3 | `52e887daab5881974ec7d9bf06a707d2110fb378` | `1076e4f4cd4dd8c9c26308031bfea7b09eea6a767c0a0e640e0a1f22d63bb9d7` |
| V4 | `5e1353811cceb76d5effb164342ccf5b9e822f8b` | `f4e5891f3a77dcce81c225e812eebf0e8efe98bc1d5c480de77b917b95afd064` |
| V5 对照 | `0e65ac86c51e1f05edec5ab52fc85805114636b1` | `039927a7d8e28d4dab6577cf6b8c6c04f5e355c49bc97abbfce244a103bd88ac` |
| 本轮候选 | 本轮工作树，Java 源与 `44b4bb6` 相同 | `be58dd762301f53e242c460ff3308962e93203dfcb094557c2b59842c4a6e1e0` |

候选与 Plan08 已核对的 JAR 中，`BOOT-INF/classes` 与 `BOOT-INF/lib` 共 174 个文件内容逐一相同。复演收尾后，原始日志中记录的 36 个 JVM PID 与 9 个独立 MySQL PID 均已退出。启动检查依赖 Tomcat 日志与进程存活观察，没有新增 HTTP 探测。按最终交付 SHA 查看两个 CI 作业。[GitHub Actions](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

## Config-Plan08 · 2026-11-25

保存和回滚原来各写一遍收尾。现在配置和旗标各自共用保存与记录历史的路径，四个接口共用权限和请求头处理。实包对照中，两个版本返回相同的业务结果，新版本也逐字取回了旧版本保存的四份回执。

审查基线 `master@0e65ac86c51e1f05edec5ab52fc85805114636b1`，重构、测试与复演脚本位于 `3cecf15a95302998251e223df1af83b9c964c515`。按最终交付 SHA 查看两项 CI。[Issue #7](https://github.com/MyKr-YSteinsK/config-center/issues/7) · [实现提交](https://github.com/MyKr-YSteinsK/config-center/commit/3cecf15a95302998251e223df1af83b9c964c515) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

| 验收 | 前后对照与实测 |
| --- | --- |
| 结构收益 | 两域各用一个私有 `persistChange`，配置专有的 revision 和提交后通知留在配置服务。共同的版本校验、回滚原因进入 `WriteRules`。四条路由交给一个 HTTP 适配器，编号执行器只管事务、回执和争用后的新事务读回。[前后职责](../project-map.md#numbered-writes) |
| HTTP 合同 | 在相同 V5 输入的两个隔离库，37 个实际 HTTP/OpenAPI 对照项一致。覆盖校验先于授权、授权先于非法编号、精确名称、403/400/404/409、编号首写及重放、页游标、灰度、ETag、请求 trace 和 Watch。完整 OpenAPI 只归一化随机端口。 |
| 事务与历史 | 六张表共 29 行，行 ID、owner、业务及锁版本、历史顺序、revision 与回执摘要一致。归一化仅用于各自新生成的时间和由它派生的 ETag，历史顺序及 ETag 对实际快照另行验证。保留原测试的独立 SQL、并发屏障、flush 后中止、争用、成功只通知一次及失败零副作用。 |
| 旧 V5 原库 | 先用基线 V5 写出四类回执，再停旧进程。候选连接同一库，四份 `data`（含 Instant）逐字节一致。原行、索引、迁移记录和 Watch revision 3 保持。Flyway 验证 5 个版本并报告无需迁移，Hibernate 完成 schema 校验。随后一次新编号写入成功，含旧拼写的两域历史均可正常回滚。 |
| 真实 CLI 和断连 | Plan04 三次配置 GET 503 后约 5.05 秒发出探测，随后确认游标 2，CLI 退出 0。Plan06 真实 CLI 忽略旧别名缓存，首次精确 GET 200，随后用新验证器取 304，`a+b` 传输正确。Plan07 配置保存及旗标回滚在实际响应丢失、重启后仍返回原结果，零转发对照只写一次。 |
| 本机全量 | 基线源码与候选均实际执行 `clean verify` 和隔离 `-Pmysql-it verify`，服务端 108、客户端 82、MySQL 46 项，零失败、错误和跳过。候选 MySQL 的编号唯一约束与等待超时分别验证，实际占位等待约 5.01 秒。 |

生产统计覆盖服务端 `src/main/java` 的物理行。相对同一基线，生产 Java 58→60 个文件、3907→3931 行，7 个生产文件涉及改动（+127/−103）。测试及复演单列，3 个文件（+366/−13），保留既有 Java 用例和断言。文档在 7 个现行文件中更新。构建依赖和迁移文件保持原值。以后调整保存收尾、写授权或编号处理时，各有一个共用入口。

Watch、CLI 和读取路径本来已有各自的状态与职责，本轮沿用其实现并用实包回归保护。V5 的意图、编码和 SQL 已有独立文件，保留原实现与序列化合同。

实包 SHA-256 分别为基线 V5 `039927a7d8e28d4dab6577cf6b8c6c04f5e355c49bc97abbfce244a103bd88ac`、候选 V5 `22ec0cf6e1948ec7c0fec51b52e2a08dfb70fd4b08c6840f17122dda1526a805`。混合历史样本来自 V3 实包 `1076e4f4cd4dd8c9c26308031bfea7b09eea6a767c0a0e640e0a1f22d63bb9d7`，其原始拼写和 owner 归属均保留。环境为 Windows、JDK 17.0.12、Maven Wrapper 3.9.16、独立 MySQL 8.0.46，专用非 root `config_center_it`。同一库的两个构建顺序启动。[运行手册与复现](RUNBOOK.md#config-plan08-写入调用链对照)

## 后续工作

评估低基数的写入和 Watch 诊断。Watch、CLI 各段已有验证过的等待和恢复职责，按实际故障定位价值决定局部整理。性能先固定数据、并发和引擎，再测历史查询、编号写入与重放以及 Watch 完成时间。[后续优先级与验收](../项目源文件/UPGRADE_ROADMAP.md#待审优先级) · [历史整理](HISTORY.md)

## Config-Plan07 · 2026-11-25

保存成功但回信丢失后，用原编号和原请求可以取回第一次的结果。旧 V4 JAR 对同一编号重复保存，产生 v1 和 v2。本轮在真实 MySQL 上让代理等到服务端返回成功再断开，随后换进程连接同一库。重试拿到了原结果，历史和 Watch 进度保持。

审查基线 `master@5e1353811cceb76d5effb164342ccf5b9e822f8b`。实现、测试、实包脚本与 CI 位于 `1f499059b00e6677830cd112dd78f780caaf936d`。根据最终交付提交 SHA 查看两项 CI。[Issue #6](https://github.com/MyKr-YSteinsK/config-center/issues/6) · [实现提交](https://github.com/MyKr-YSteinsK/config-center/commit/1f499059b00e6677830cd112dd78f780caaf936d) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

| 验收 | 本机实测 |
| --- | --- |
| 四个入口与原结果 | 保存和回滚均经真实 HTTP 核对 200、首次 `false`、重放 `true`、本次 trace 和完整 data。每个编号只有一次提交。后来有新版本时，重放仍返回原版本、时间、值或灰度规则。无编号写入保留原来的版本条件和重复行为。 |
| 意图与授权 | 四条固定 SHA-256 向量与逐字段变体验证通过。JSON 顺序和排版可换，DTO 等价的缺省/null 可重放。换操作、值、版本、审计字段或 allowlist 顺序冲突。无效或重复编号返回 400。当前无权、跨精确名称或撤销的 key 均为 403，并在读回执前拦截。另一把现有授权 key 可取回原结果。 |
| 并发 | H2 和 MySQL 通过受控屏障、独立请求与连接验证。同意图为 200/200，异意图为 200/409，败方实际命中回执唯一约束。首占位者失败为 500/200。保持首占位不放行时，H2 约 2.00 秒、MySQL 约 5.01 秒结束竞争，败方 409 后按原编号重放成功。不同编号争同一业务版本只提交一笔，同编号可在两个精确 scope 独立绑定。 |
| 原子性 | 配置和旗标分别覆盖旧版本、找不到回滚目标、回执编码故障和完全 flush 后的提交前中止。暂停的事务能看到本次变更，独立连接的六张表仍为旧状态。失败后无回执或通知，同编号可再次成功。损坏、未完成或不受支持的已存回执为 500/5000。 |
| 实包断连与重启 | 配置保存和旗标回滚各转发一次并在上游 200 后断开，独立 HTTP/SQL 核对 v2 与 v3。后续写入分别推进到 v3 与 v4。更换进程（PID 6952→4168）和授权 key 后仍重放原 v2/v3，Watch 超时于 revision 7，历史和回执数保持。零转发对照重试才首次写入。相同内容使用不同编号各有一个回执。 |
| V5 升级 | 空库安装、V2→V3→V4→V5 分段升级、Flyway/Hibernate 校验和重复 migrate=0 通过。真实 V4 JAR 写入的配置、旗标、历史、revision、索引和 V1–V4 记录在升级后逐项相符，回执初始为空。V1–V4 源文件与审查基线一致。 |
| 回归 | JDK 17.0.12 和 Maven 3.9.16 的 `clean verify` 通过服务端 108 项、客户端 82 项。MySQL 8.0.46、`REPEATABLE-READ`、非 root `config_center_it` 的 Failsafe 通过 46 项，其中回执套件 15 项。全部零失败、错误和跳过。真实 CLI 在三次 503 后约 5.04 秒发出探测并恢复到游标 2。无编号断连与 V4 混合旧库的 CLI、Watch、回退恢复演练也通过。 |

回执 SQL 测得普通配置、最大字段配置和最大字段旗标的快照分别为 140、14,988、4,854 字节。计入 scope、编号、操作名和摘要后的变长数据为 237、15,454、5,319 字节，固定列、页和索引另占空间。每笔成功编号写入保留一条回执，与业务表使用一致性备份。

首轮远端 MySQL 的异意图竞争返回约定的 409，测试却要求底层必须是唯一约束冲突。调整后的唯一约束用例先让第二个事务读到空，再等首笔提交才发出第二次 INSERT。另一个用例继续持有首个占位，验证真实锁等待、409 和原编号重放。[首轮 MySQL CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/45535439211/job/138940777679)

实包基线 V4 JAR SHA-256 为 `f4e5891f3a77dcce81c225e812eebf0e8efe98bc1d5c480de77b917b95afd064`，本轮 V5 JAR SHA-256 为 `ca97fd5d196969dbc3c1b378e744cd332ce8a6fc32e498d2eb579c85c2149cdb`。本机用独立 mysqld、随机 loopback 端口和合成数据。安全重放依赖已提交回执留在与业务一致的持久库，以及所有写入者都支持协议。[写入回执合同](WRITE_RECEIPTS.md) · [复现与切换](RUNBOOK.md#config-plan07-幂等写入与回执)

## Config-Plan06 · 2026-11-25

以前两个不同拼写可能共用一条 MySQL 数据。升级后，它们各自拥有配置、写权限和更新进度。旧历史仍显示当时的名字，只能通过经确认的当前对象读取和回滚。遇到归属不清的旧库，升级会先停下来。隔离演练也证实，中途改表失败可以通过恢复备份重新开始。

审查基线 `master@52e887daab5881974ec7d9bf06a707d2110fb378`，服务端、客户端、夹具与 CI 实现位于 `bf39bded3d1438652c5032feefbcc284af8a725e`。按交付提交 SHA 查看远端两项 CI。[Issue #5](https://github.com/MyKr-YSteinsK/config-center/issues/5) · [实现提交](https://github.com/MyKr-YSteinsK/config-center/commit/bf39bded3d1438652c5032feefbcc284af8a725e) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

| 验收 | 本机实测 |
| --- | --- |
| 精确身份 | H2 和 MySQL 经真实 HTTP 与参数化 SQL 按 app、env、key、name 分别验证大小写、重音、前后空格、组合字符、中文和补充字符。未写入的拼写为空或 404，分别创建后各为 v1。MySQL 当前身份列使用 `utf8mb4_0900_bin` / `NO PAD`。实际旧 JAR 接受孤立代理项并存为 HEX `3F`，现行两类写入和回滚拒绝该名称，返回 400/4001。 |
| 授权、Watch 和灰度 | 交叉写为 403/4031，五张表无变化。两个已挂起 Watch 按各自精确 scope 唤醒，保持各自 trace 和容量清理。固定向量 `cafe/Cafe/café/cafe␠` 得到 3/68/4/58，关闭和 allowlist 优先级通过。 |
| 并发和事务 | 保留同版本、同键首次创建、同 scope 多键、回滚竞争和 flush 通知回归。受控异名首次交错本机两笔均成功，各有 v1 和 revision 1。若 InnoDB 回滚一笔，测试核对 409/4091、没有部分提交，再用同一权限补写。V4 实包断连实验仍可用独立 HTTP/SQL 核对历史中的效果。 |
| 空库及 V2/V3 升级 | V1–V4 空库、分步 V2→V3→V4、再次 migrate 为 0 和校验通过。V1–V3 文件原字节及已存校验和一致。V3 扩列前后保留原字段；V4 新增 owner 约束、保留无关列及两类 533 长度回滚表示。 |
| 混合旧数据和映射 | 旧 JAR 与真实 V3 SQL 两套样本都验证归属。单 scope 的混合 key/name 可自动迁移。混合 scope、孤立历史、异常 revision 或错误/过期映射阻止升级。正确映射后，逐行对照原始历史与业务字段、ID、lock_version、版本和共享 revision。 |
| 备份、故障与实包 | 缺映射时五张表的行、列和索引不变，实际启动记下 V4 `success=0`。DDL 权限故障留下第一张表的 `owner_id`，正常重启拒绝。导入备份到另一隔离实例后，V3 JAR 读回原数据。该副本再升 V4，两类历史可分页，回滚生成 v4；旧拼写独立创建为 v1，Watch 分别到 5 和 1，旗标 bucket 分别为 68 和 3。 |
| 缓存与全量 | CLI 忽略两代旧别名缓存，实际离线请求无回退，联网先拿 200，再用新 ETag 拿 304。JDK 17.0.12、Maven 3.9.16 上 `clean verify` 通过服务端 88 和客户端 82 项。隔离 MySQL 8.0.46、`REPEATABLE-READ`、非 root 账户及独占 `config_center_it` 下 Failsafe 通过 31 项，五个套件分别为 3、6、1、10、11 项。 |

实包演练使用 V3 JAR SHA-256 `1076e4f4cd4dd8c9c26308031bfea7b09eea6a767c0a0e640e0a1f22d63bb9d7` 与 V4 JAR SHA-256 `f4e5891f3a77dcce81c225e812eebf0e8efe98bc1d5c480de77b917b95afd064`。合成逻辑备份为 13,161 字节，SHA-256 为 `b8254c1585978a0c300b5ecebdbfb2ff36f0a3ce7f27cbf0787a3ff461aaca4a`。三套演练实例各用独立数据目录和 loopback 端口。主库、Compose 卷及真实配置未参与。本机 Docker 引擎不可用，使用独立 mysqld。退回旧服务使用匹配的 V3 备份副本。本轮只验证了单版本切换和既有写授权边界。[迁移合同](IDENTITY_MIGRATION.md) · [复现与恢复](RUNBOOK.md#config-plan06-精确名称与迁移)

用本轮源码构建的 H2 JAR 和真实 CLI 重跑 Plan04 的五种 Watch 演练。一次写入后在最后一次 503 约 5.03 秒后补取并确认，H2 重启后从 0 重新订阅。持续 503、拒绝连接和无响应分别在约 6.01、6.00、7.25 秒结束，进程退出 1，保留已确认游标 1。[Watch 演练](RUNBOOK.md#config-plan04-watch-演练)

## Config-Plan05 · 2026-11-25（V3 基线）

真实 MySQL 验证同时保存时写进去的是哪一笔，并用断连演练证明可以查到想要的效果是否曾出现。修复前，等值拼写争用首条 revision 时，被数据库回滚的一笔返回系统异常。现在它返回明确的写入冲突，成功方仍有完整的记录与通知。

基线 `master@eb84b51f67f103373b7999ec601cc708ab205591`，实现与验证位于 `5c259f47df1899f44e8a55adea274c93660a401d`。按最终交付 SHA 查询两项 CI。[Issue #4](https://github.com/MyKr-YSteinsK/config-center/issues/4) · [实现提交](https://github.com/MyKr-YSteinsK/config-center/commit/5c259f47df1899f44e8a55adea274c93660a401d) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

| 验收面 | 实际结果 |
| --- | --- |
| 同版本、首次创建及回滚竞争 | 两类资源从同一旧版本、缺行以及 upsert/rollback 的受控交错均为一个 200、一个 409/4091。胜者和完整历史均可读回。不同键在同 namespace 首写均 200，revision 到 2，已存在时并行更新到 4。 |
| 原子性与通知 | 写入三部分 flush 后、提交前，独立连接仍读到旧值，Watch 等待中。提交后可读到新值且只通知一次。注入事务失败时五张表和通知计数保持，随后合法写入可用，Watch 资源释放。 |
| 实际修复 | MySQL 的两个等价 app 拼写走不同条带，首条 revision 同时缺行时触发 1213/40001。基线返回 HTTP 500/code 5000，当前返回 409/4091。保留成功方唯一 v1 与 revision 1，败方提交无效且不通知。随后合法补写产生 revision 2。 |
| 名称与授权 | MySQL 在已测案例折叠大小写、重音和尾空格，H2 独立。授权交叉用错拼写返回 403/4031。各用获授权拼写时，MySQL 可写同一行。已挂起的原拼写 Watch 带正确 trace 超时，下一轮看到 3。固定用户在 50% 灰度下，`cafe/Cafe` 得到 bucket 3/68。 |
| 提交后断连 | H2 和 MySQL 实包均覆盖：只转发一次且上游 200 后断连、转发 0 次、后写覆盖、另一请求提交相同内容及重复写入对照。MySQL 独立 SQL 与 HTTP 当前、历史、revision 一致。目标效果可核对，完全相同的效果不能唯一归因。 |
| 回归与环境 | Windows、JDK 17.0.12、Maven Wrapper 3.9.16。`clean verify` 服务端 86、客户端 83 项。独立 MySQL 8.0.46、`REPEATABLE-READ`、专用非 root `config_center_it` 下，Failsafe 执行 18 项，其中并发 10、名称 1、原持久化 6、V2 升级 1。全部无失败或跳过。Docker 引擎不可用，本机使用独立 mysqld。 |

本机 H2 与 MySQL 演练使用同一服务端 JAR，SHA-256 为 `1076e4f4cd4dd8c9c26308031bfea7b09eea6a767c0a0e640e0a1f22d63bb9d7`。实际矩阵、读回和候选方案见 [写入证据](WRITE_CONSISTENCY.md)，命令见 [运行手册](RUNBOOK.md#config-plan05-并发与结果读回)。

## Config-Plan04 · 2026-11-24

服务端通知有更新时，如果客户端一时取不到新值，会继续显示旧值并标明待同步。恢复后客户端自己补取，一直失败则提示最后一次确认进度并以失败结束。用真实 H2 JAR 和 Java CLI 演练时，服务端只在旧值确认后写了一次新值，客户端仍成功跟上。

审查基线 `master@1060563b3bc94e658a0c07efe4be23c4dbd1d85e`。实现和回归脚本位于 `0017d7de7c9b6f766ba00b5db5e1ba71a36c9f21`，后续文档提交一并交付。按最终 SHA 查看两项 CI。[Issue #3](https://github.com/MyKr-YSteinsK/config-center/issues/3) · [实现提交](https://github.com/MyKr-YSteinsK/config-center/commit/0017d7de7c9b6f766ba00b5db5e1ba71a36c9f21) · [CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)

| 验收面 | 结果 |
| --- | --- |
| 观察、读取与确认 | 首个 Watch 从 0 开始，取得观察后重新读取，包括观察到空库的 revision 0。`confirmedCursor` 最多确认列表读取前的 `observedRevision`。有效 200 和发送了具体缓存验证器的有效 304 可确认。旧缓存、非法 304、协议错误和 4xx（含 429）不会误确认。受控读写交错验证了下一轮能追赶后来写入。 |
| 单次写入后的恢复 | 先用 304 确认旧值和游标 1，写入一次后收到 revision 2。配置 GET 连续三次 503，旧缓存待同步，断路器实际开放。最后一次 503 后约 5.08 秒发送探测，HTTP 200 应用 `recovered` 并更新磁盘缓存，游标 2 随后实际用于订阅。第 2/5 轮在原轮内恢复，五轮结束 `cacheHit=2, etag304=1`，退出 0。 |
| H2 实包重启 | 已确认 3 的 CLI 收到较小观察 0，返回 `changed=false`。读取 `[]` 后确认 0，随后一次写入从该游标观察并应用 revision 1。退出 0。超时的 `latestVersion` 是注册时捕获的值。重建后 revision 已追平或超过旧值时，现有协议无法辨认。 |
| 预算、断路器和取消 | 默认 30 秒恢复调度窗口，失败后至少等 1000 ms。受控 6 秒窗口、250 ms 间隔、900 ms 配置读取超时下，持续 503、拒绝连接和无响应分别于 6001、6001、7197 ms 结束恢复，均退出 1，仍确认 1、待同步 2。计时从首次可恢复失败返回起，包含最后在途调用。确定性测试验证同一窗口、到期不再发起外层调用、在途成功可确认、取消优先。真实 socket 读期间取消的回归验证 I/O 返回后无额外请求，并验证了半开槽释放和等待中断。 |
| 全量回归 | Windows、JDK 17.0.12、Maven Wrapper 3.9.16。`clean verify` 服务端 85 项、客户端 83 项，零失败或跳过。修复前两条 CLI 回归分别复现缺少补取、持续故障成功退出。真实 CLI 也验证了健康两轮、Watch 关闭和零轮三种入口。MySQL 沿用最终提交的隔离 CI。 |

本机运行的服务端 JAR SHA-256 为 `39c3fbc84bb8e07c059301a125246c6800424c2c303e9e8d1b76a6b255a0f420`，CLI 通过同一源码的 `spring-boot:run` 启动。对应客户端打包文件 SHA-256 为 `acbf92c390dca4b1baaeb7361252b15db982d210157bc269e41fe94f87d606ce`。对持续送达部分字节的慢响应，请求周期仍取决于已有传输行为。可用 [运行手册](RUNBOOK.md#config-plan04-watch-演练) 复演正常、重启、恢复失败和仅一次写入的场景。

## Config-Plan03 · 2026-11-24

审查基线为 `master@b546f7b6e402c2de4c3ad82323a592f509770505`。该轮生产代码、测试和 CI 位于 `928f39e25c40a8bec3e2932a3c123116876eac5f`。交付包括后续文档提交。最终交付 `1060563` 的 H2 和 MySQL 8.4.13 两项 CI 成功。[工作范围](https://github.com/MyKr-YSteinsK/config-center/issues/2) · [实现提交](https://github.com/MyKr-YSteinsK/config-center/commit/928f39e25c40a8bec3e2932a3c123116876eac5f) · [Config-Plan03 CI](https://github.com/MyKr-YSteinsK/config-center/actions/runs/45386328123)

| 验收面 | 实际读回 |
| --- | --- |
| CLI 传输 | 六组参数逐组经过配置、Watch、开关评估的 builder 和真实 loopback transport。接收端解码一次得到原值，涵盖加号、空格、中文、百分号和字面量 `%2B`。MySQL 实包上，CLI 的 `a+b` 与 HTTP 的 `a%2Bb` 返回完全相同的评估数据，`enabled=true`、`bucket=-1`。同一缓存第二次运行 `cacheHit=1, etag304=1`。运行手册的 PowerShell 冒烟另在新 H2 进程复演通过。 |
| 回滚与事务 | 两类 HTTP 回滚保留缺省、空串、空白、中文、满长 ASCII/中文及 250 个补充字符的原表示。501 返回 400/4001，五张业务表内容保持一致。两类写入在同一测试事务内 flush 后注入异常，退出事务独立查询，当前行、完整历史和 revision 回到原值，未调用 Watch 通知器。 |
| 条件读取 | 空列表与非空列表都有表示。独立 `*`、同一弱标签、等价强标签和包含匹配项的列表均返回空 body 的 304，并携带 ETag 和 trace 响应头。不匹配返回当前 200 envelope，非法参数返回 400。按单一有序快照计签，响应字段变化或重建后内容变化均使旧标签失效。 |
| 全量快测 | Windows、JDK 17.0.12、Maven Wrapper 3.9.16。`clean verify` 服务端 85 项、客户端 44 项，零失败、零错误、零跳过。修复前的回归在同一环境复现了三项问题。 |
| MySQL | 本机 Docker 引擎不可用。使用独立数据目录、loopback 端口、MySQL Community 8.0.46 和专用非 root 账户，在 `config_center_it` 跑完 `-Pmysql-it verify`。`MysqlPersistenceIT` 6 项、`MysqlV2UpgradeIT` 1 项均通过。真实 V2 数据升至 V3 后，两列可空且宽 600，五张业务表旧行、索引定义、原迁移校验和与 revision 保全。再 migrate 为 0，Hibernate validate 通过。两类回滚均读回 19 位目标版本加 500 长度原因的 533 长度表示。 |
| 新旧实包 | 本轮服务端 JAR SHA-256 为 `47bb894d97177602c48ad68b78217fb15a4152f262d6b9ae71d6f582c51781bd`。新 JAR 经 MySQL HTTP 从 v2 回滚到 v1 快照并生成 v3，配置与开关的 500 字中文原因逐字相符。用 `b546f7b` 旧 JAR 接同一 V3，Flyway 提示数据库版本较新，应用成功启动，两类历史 v3/v2/v1 可读，旧 API 的 500 字回滚均生成 v4。 |

复现命令、数据库边界与构建回退见 [运行手册](RUNBOOK.md)。构建文件名沿用 `1.0.0`，上述哈希标识本机实际运行的 JAR。历史标签 `v1.0.0` 指向 `0bce90c`，版本与发布另行决定。
