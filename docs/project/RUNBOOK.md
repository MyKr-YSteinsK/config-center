# 本地运行与恢复

## 环境与入口

在实际仓库根目录执行下列命令。JDK 17 是构建和运行基线，Maven Wrapper 固定 3.9.16，首次获取 Maven 和依赖需要网络。Windows 运行 `.\mvnw.cmd`，Unix 和 CI 运行 `./mvnw`。默认使用 Maven 的用户缓存。Docker Desktop 和 Compose 只用于容器持久化或本地隔离 MySQL 测试。

```powershell
git status --short --branch
java -version
.\mvnw.cmd -version
.\mvnw.cmd -q -B clean verify
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=local
```

[README](../../README.md) 提供 H2 写入、条件读取、灰度、Watch、客户端命令，以及直接 MySQL 和 Compose 的参数。两模块的 Surefire、JaCoCo 输出位于各自的 `target/`。默认 H2 快测和 CLI 单测均不依赖 Docker。

第一次上手可从内存 H2 开始，体验一次保存和回滚如何改变导出条数，并在浏览器里找回历史。接着可给部分用户开启去重，或用隔离 MySQL 检查服务重启后能否继续导出。 [保存、回滚和导出](DEMO.md) · [用户灰度](DEMO.md#给部分用户开启导出去重) · [MySQL 重启演示](DEMO.md#重启服务后继续导出)

保存成功后断开连接的演示会核对原编号取回的结果、当前配置和实际导出。 [原编号重试](DEMO.md#保存成功但没收到回复)

| 目的 | 命令或证据 |
| --- | --- |
| 只验证服务端 | `.\mvnw.cmd -q -B -pl config-center-server test` |
| 只验证客户端 | `.\mvnw.cmd -q -B -pl config-center-client test` |
| 验证持久层 | 启动独立 `config_center_it` 后运行 `.\mvnw.cmd -q -B -Pmysql-it verify`，结果在服务端 `target/failsafe-reports/` |
| 验证候选提交的远端环境 | [Actions CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml) 以 SHA 核对同一次运行的十八项作业 |

### 查看 GitHub CI

`build-test` 运行两模块 Maven 验证，交付本次构建的两个 JAR，以及 Surefire 和 JaCoCo 报告。构建成功后，`watch-recovery-and-capacity`、四项 CLI 与导出检查、`mysql-write-reply`、`mysql-restart` 和八项备份恢复检查下载同次运行的 JAR，并行执行。`mysql-integration` 从工作流开始就独立运行。 [既有作业耗时与报告对照](CURRENT_STATE.md#config-plan116--2026-12-06)

| 作业 | 主要验收 | 报告与失败产物 |
| --- | --- | --- |
| `build-test` | 服务端 H2、客户端单测，以及打包 | `surefire-reports`、`jacoco-report` |
| `watch-recovery-and-capacity` | 真实 HTTP 500 后导出恢复、持续失败后重启、名额回收、两类 429 的客户端诊断、同时与错峰补读、导出启动确认 | `watch-export-500-surefire`、`watch-export-500-logs`、`watch-capacity-and-startup-logs` |
| `cli-recovery` | CLI 启动、缓存、订阅、限流后按进程恢复和文件输出 | `standalone-cli-logs` |
| `export-and-history` | 环境隔离、开关、回执、面试流程与 Chromium 历史页 | `flag-rollout-demo`、`export-cli-logs`、`config-history-browser` |
| `export-recovery` | 导出配置切换、读失败后的重试与恢复 | `export-recovery-logs` |
| `export-files-and-receipts` | 开关断线、跨环境回执与回滚、JSONL 文件成功与失败路径 | `export-files-and-receipts-logs` |
| `interview-evidence` | 四项演示都通过后，从同一次 CI 下载并核对提交、JAR 和文件指纹 | `config-center-interview-demos` |
| `mysql-integration` | 六组 MySQL 迁移、持久化、一致性和回执用例 | `mysql-failsafe-reports`、`mysql-integration-reports` |
| `mysql-write-reply` | 配置保存丢回复、原编号重放，以及前后 SQL 对照 | `write-reply-demo` |
| `mysql-restart` | 同库重启后 CLI 续订，以及原编号回执与导出 | `mysql-restart-reports` |
| `mysql-flag-restore (matching-version)` | 版本仍匹配时，源库备份后的原编号可在恢复库补写一次 | `mysql-flag-restore-matching-version-reports` |
| `mysql-flag-restore (version-conflict)` | 恢复后已有更新时，旧请求因版本冲突而拒绝，读回并换新编号后才能保存 | `mysql-flag-restore-version-conflict-reports` |
| `mysql-flag-restore (numbered-rollback)` | 恢复库保存新版本后，原回滚编号取回旧回执，重用编号改变回滚目标时拒绝 | `mysql-flag-restore-numbered-rollback-reports` |
| `mysql-flag-restore (rollback-missing-receipt)` | 恢复库缺少原回滚回执时，原请求执行一次新回滚，之后可重放这次结果 | `mysql-flag-restore-rollback-missing-receipt-reports` |
| `mysql-config-restore (numbered-rollback)` | 只读工具核对配置回滚回执，客户端在重放后保持同一订阅进度 | `mysql-config-restore-numbered-rollback-reports` |
| `mysql-config-restore (rollback-missing-receipt)` | 工具识别缺少回执，客户端在回滚实际执行时读到新版本并确认进度 | `mysql-config-restore-rollback-missing-receipt-reports` |
| `mysql-rollback-snapshot (concurrent-write)` | 恢复后在批量核对期间写入，比较原报告和重新查询的结果 | `mysql-rollback-snapshot-concurrent-write-reports` |
| `mysql-watch-restore (cutover)` | 恢复旧库后，验证进度降低、进度相同、一次短断线与原编号重试 | `mysql-watch-restore-cutover-reports` |

CLI 的混合输入和输出管道检查、导出的配置和开关隔离检查，各自共用一次 H2 启动。每个场景用独立的应用、缓存和日志目录。Watch 两类 429 各用自己的数据库、端口和限流额度。第二个服务的启动与第一组的请求验证重叠。 [混合输入与输出管道](#导出接收端提前关闭) · [导出环境隔离](#按环境启用导出去重) · [三组对照](CURRENT_STATE.md#config-plan118--2026-12-06)

八项恢复检查各自启动两套空的 MySQL 8.4 服务。夹具用各自的非 root 测试账户核对端口、数据库身份和空库状态，再运行备份、导入和 SQL 对照。失败产物包含数据库与 JVM 日志，以及相应的回执、导出或订阅证据。`mysql-watch-restore-cutover-reports` 和批量核对报告在成功时也会上传。 [开关恢复步骤](#恢复较早备份后重试开关保存) · [配置恢复步骤](#恢复后核对配置回滚与订阅)

`mysql-integration` 与 `mysql-restart` 各有一个初始为空的 MySQL 8.4 实例，作业开头记录各自的实例标识。前者的成功产物 `mysql-failsafe-reports` 包含六组 XML。后者使用构建作业的 JAR，在自己的数据库里先验证同一 CLI 续订，再验证旧编号重放及新保存的文件结果。`mysql-restart-reports` 在成功或失败时收录实际生成的 JVM、SQL 和导出证据。 [实包与数据库核对](CURRENT_STATE.md#config-plan116--2026-12-06)

可在 Actions 用提交 SHA 打开对应的工作流运行，再查看每项作业和失败的步骤。下载失败时先核对该次运行的 `packaged-jars` 产物和构建状态。 [工作流](../../.github/workflows/ci.yml) · [GitHub 产物共享说明](https://docs.github.com/en/actions/tutorials/store-and-share-data)

若 MySQL CI 在 Maven Wrapper 下载时失败，先看 `Verify MySQL integration` 的第一条错误。即使 Maven 尚未创建 `target/`，失败步骤也会创建目录并将容器的两条输出流保存到 `config-center-server/target/mysql-service.log`，可从 `mysql-integration-reports` 产物取回。容器日志能确认数据库是否就绪，Wrapper 的下载错误仍以 Maven 步骤为准。 [故障现场](https://github.com/MyKr-YSteinsK/config-center/actions/runs/46714830283/job/142883934773) · [修复验收](https://github.com/MyKr-YSteinsK/config-center/issues/22)

## 数据地图

| 数据 | 位置与恢复 |
| --- | --- |
| H2 运行及测试 | `local` 使用内存 `configdb`，重启即重新开始。`test` 使用随机内存库和 `create-drop`，只服务测试。两者均禁用 Flyway。 |
| 持久 MySQL | 默认 Compose 项目把数据放在 `config-center_mysql-data`，手工 MySQL 则使用用户指定的实例。应用使用专用非 root 账户，Flyway 迁移后由 Hibernate validate。需要跨机保留时，通过私有备份渠道导出和恢复数据库。 |
| MySQL 测试 | 使用专用 `config_center_it`。Compose 路径用 `compose.mysql-it.yml` 隔离项目和卷，loopback 端口默认 `33306`；独立 MySQL 可使用专用数据目录、loopback 端口和非 root 测试账户。验证前核对实际 URL 与项目名，保持主库数据卷完整。 |
| 写入回执 | MySQL 的 `write_receipt` 与五张业务表同库，保存编号、摘要与原成功结果。与业务及 Flyway 元数据一并备份和恢复，按配置历史的保密要求保管。 |
| 本地配置 | 从 [模板](../../.env.example) 创建缺失的 `.env`，实际密码和 API key 通过私有方式恢复。手工运行 MySQL JAR 另外设置 README 列出的必需环境变量。 |
| 客户端缓存 | `${user.home}/.config-center-client-cache-exact-v1.json`。旧两代文件独立保留，详情见本页客户端切换。缓存可能含配置明文。 |
| IDE 和构建输出 | `.idea/`、`target/`、Maven 用户缓存位于本地。接管前废旧工作区材料的去向见 [历史整理](HISTORY.md)。 |

直接运行 JAR 由 `SERVER_ADDRESS` 控制监听，默认 `127.0.0.1`。持久 Compose 的 `0.0.0.0` 只在容器内监听，主机侧由 `SERVER_BIND_ADDRESS` 控制并默认为 loopback。Swagger、H2 Console、Actuator 以及实验用 API key 在这个边界内使用。

用相同的两条写入实测了 H2 重启与隔离 Compose 保卷重建。临时模式重启后可重新执行本地演示来填入样例。长期保存模式重建时沿用原项目和数据库卷，再读当前值及历史确认结果。 [重启对照](CURRENT_STATE.md#config-plan43--2026-12-02)

## Config-Plan21 CLI 独立 JAR

在仓库根用 JDK 17 打包。运行时可把客户端 JAR 复制到其他目录，带上服务地址直接执行。`-Duser.home` 放在 `-jar` 前，可将缓存写入一个已存在的隔离目录。

```powershell
.\mvnw.cmd -q -B -pl config-center-client package
java -jar config-center-client/target/config-center-client-1.0.0.jar --demo.baseUrl=http://127.0.0.1:8080 --demo.watch.enabled=false
```

配合已经构建的两个 JAR，从项目根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py`。夹具启动一个临时 loopback H2 服务，从检出目录外两次运行复制出的 CLI。第一次根地址读取返回 200。夹具向隔离缓存加入一个类型错误的无关条目，第二次读取核对原条目的 304、旗标评估和进程退出。随后通过只接收指定编码路径前缀的 loopback 代理运行一次 CLI，核对配置、Watch、补读和旗标求值。日志和隔离缓存位于 `target/standalone-cli-*/`。GitHub CI 的 `cli-recovery` 也执行这项检查。

同一个应用环境里保存多项配置时，Watch 的 revision 记录整组发生了几次配置变更，历史页的版本号按每个键单独递增。README 的浏览器验收会在同一隔离 H2 中同时启用 CLI，通过创建、更新和单键回滚核对整组 revision 1 到 5。日志位于 `target/config-history-*/server.log` 和 `target/config-history-*/client-multi-key.log`。 [浏览器验收入口](../../README.md#browse-configuration-history) · [Plan49 实测](CURRENT_STATE.md#config-plan49--2026-12-03)

遇到 `WARN: failed to load cache file`，可按提示的路径定位损坏文件，并在服务可读时重跑。有效的 HTTP 200 可以重建缓存。遇到 `WARN: failed to save cache file`，先检查占用和目录写权限。本次运行可以使用新下载的值。服务不可读时，重启后的客户端只能从上次保存的有效文件读取。恢复文件写入后，再联网取新值并重启，核对能否用缓存验证读取。

在同一夹具命令末尾加 `--scenario cache-recovery`，可用合成数据验证写入失败、服务返回 503、损坏文件及重启。Windows 用打开的文件句柄阻止替换，Linux CI 临时移除隔离缓存目录的写权限。两种方法都允许读取原文件。 [Plan47 实测](CURRENT_STATE.md#config-plan47--2026-12-03)

普通模式收到无效的旗标决定时输出 `ERROR: evaluate failed`。导出模式将同类失败写入该批次的 `deduplication.error`，并保留重复记录。两个入口都核对 HTTP 状态、响应字段和请求里的旗标名、用户 ID。

普通导出和按用户去重都支持标准输入开头的一个 UTF-8 BOM。只含 BOM 的输入按空输入处理。可用 `./mvnw -q -B -pl config-center-client -Dtest=RecordExporterTest test` 验证首行、后续行和 EOF。 [导出使用方式](../../README.md#export-records-with-a-live-configuration-limit)

构建两个 JAR 后，运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-mixed`，可检查有效行和错误行混在同一文件的表现。逐条读取 `Export result` 可定位错误批次。处理完文件时，进程仍可退出 0。 [Plan73 实测](CURRENT_STATE.md#config-plan73--2026-12-04)

## Config-Plan20 固定名单的 64 与 256 条带对照

在仓库根使用 JDK 17、Maven Wrapper、Python 3.11+ 和 PATH 上同版本的 `mysqld`、`mysql`、`mysqladmin`、`mysqldump`。夹具需要本地 Git 历史中的审查基线 `c31fedefaf7e101f5d85331a10ca4a9c863489d0`。它归档该提交，只在归档副本更新条带数，从两份源码构建普通 JAR。当前工作树的生产源码不参与实验构建。

```powershell
python -B config-center-server/src/test/fixtures/mysql_stripe_comparison.py
if ($LASTEXITCODE -ne 0) { throw 'The paired comparison failed' }
.\mvnw.cmd -q -B clean verify
```

正式入口先跑两份构建的三组小跑，也可加 `--smoke-only` 单跑小样。每对都复用 Plan19 的 A/B/C 名单，组别与构建顺序按报告轮转。原始数据、候选差异、字节码及构建指纹在 Git 忽略目录 `docs/delete/Config-Plan20/stripes-*/`。隔离 MySQL 集成回归复用 [Plan11 的独立实例入口](#config-plan11-mysql-配置并发写入基线)。[逐轮结果与选择](MYSQL_STRIPE_COMPARISON.md)

## Config-Plan19 MySQL 写入等待对照

本节是 64 条带的历史实验。复跑时使用 [Plan19 的完整源码及夹具](https://github.com/MyKr-YSteinsK/config-center/tree/c31fedefaf7e101f5d85331a10ca4a9c863489d0)。在当前版本对照 64 与 256 请使用上一节。

在干净检出的仓库根使用 JDK 17、Maven Wrapper、Python 3.11+ 和 PATH 上同版本的 `mysqld`、`mysql`、`mysqladmin`、`mysqldump`。JDK 需含 `javac`、`javap`、`jcmd` 和 `jfr`。小跑先核对三组 scope、HTTP 和 SQL，每组每种构建各 24 次写入。正式入口为两种构建分别跑小跑和三轮对照。

```powershell
python -B config-center-server/src/test/fixtures/mysql_write_attribution.py --smoke-only
if ($LASTEXITCODE -ne 0) { throw 'The three-group smoke run failed' }
python -B config-center-server/src/test/fixtures/mysql_write_attribution.py
if ($LASTEXITCODE -ne 0) { throw 'The write attribution run failed' }
.\mvnw.cmd -q -B clean verify
```

夹具构建当前提交的普通 JAR，只在本轮忽略目录生成带 JFR 探针的副本。两种构建依次连接同一新建的 loopback `config_center_it`。输出包括构建摘要、每轮 HTTP 计时及 SQL 检查、JFR 和匹配摘要，均在 `docs/delete/Config-Plan19/write-attribution-*/`。归因依据为各轮通过检查的 HTTP 和 Java 等待样本。单独运行 MySQL 集成回归时，复用 [Plan11 的独立 MySQL 回归入口](#config-plan11-mysql-配置并发写入基线)另建测试实例。逐轮结果及限制见 [Plan19 实测报告](MYSQL_WRITE_ATTRIBUTION.md)。

## Config-Plan13 V5 备份恢复与写入回执重放

在仓库根使用 JDK 17、Maven Wrapper、Python 3.11+ 及 PATH 上同版本的 `mysqld`、`mysql`、`mysqladmin`、`mysqldump`。夹具自行启动两套仅监听 loopback 的 `config_center_it`，每套使用新数据目录和单独生成凭证的非 root 账号。

```powershell
.\mvnw.cmd -q -B clean verify
if ($LASTEXITCODE -ne 0) { throw 'Build or regression tests failed' }
python -B config-center-server/src/test/fixtures/write_receipt_restore.py
```

夹具先把实包复制到本次运行目录，A 和 B 都使用该副本。A 经 HTTP 写入 v1、带编号的 v2 和普通写入的 v3。停掉 A 的写入服务后，使用 `mysqldump --single-transaction` 导出包含六张业务和回执表及 Flyway 元数据的完整逻辑备份。夹具核对 B 的端口、数据目录和 MySQL UUID 与 A 不同，并确认 B 在导入前没有表。

B 导入后先比较 SQL 备份点与恢复内容。启动 JAR 时从 Flyway 日志核对实际连接的 B 端口、校验通过且无需迁移，再确认框架完成 Hibernate schema 校验。以同一个编号和请求体重放，预期响应为 `200` 和 `Idempotency-Replayed: true`，原 v2 的 `data` 字节保持一致，独立 GET 读到 v3。比较重放前后的六张表及 Flyway 元数据，定位有无新增或改写。

实包、备份、SQL 快照、HTTP 原始响应及进程日志位于 `docs/delete/Config-Plan13/receipt-restore-*/`。若失败，按 A 的备份点、B 的导入、B 的启动及重放前后 SQL 快照定位阶段。此演练的结论适用于完整备份中已保存的回执。 [实测验收](CURRENT_STATE.md#config-plan13--2026-12-01)

## Config-Plan12 Watch 异步回包与限流

在仓库根使用 JDK 17、Maven Wrapper 和 Python 3.11+。夹具各启动一个仅监听 loopback 的 H2 实包，使用合成配置。两个场景分别使用 1 和 2 个令牌、零补充和 1 个 Watch 等待位。启动参数临时开启 Spring MVC 的 dispatch 日志。夹具同时核对真实 HTTP、等待位和两个拒绝计数。

从交付提交复跑时，先从审查基线构建对照包。下面的 PowerShell 命令把旧源码和产物放在忽略目录。等每个命令结束再运行下一条。

```powershell
$old = (New-Item -ItemType Directory -Force "docs/delete/Config-Plan12/baseline-$([guid]::NewGuid())").FullName
git archive --format=zip -o "$old/source.zip" d7788ff70d5de728673ff9ac3dbf0b200bdcecf8 -- .mvn mvnw mvnw.cmd pom.xml config-center-server config-center-client
if ($LASTEXITCODE -ne 0) { throw 'Could not archive the baseline' }
Expand-Archive -LiteralPath "$old/source.zip" -DestinationPath "$old/source"
Push-Location "$old/source"
try {
    .\mvnw.cmd -q -B -DskipTests clean package
    if ($LASTEXITCODE -ne 0) { throw 'Baseline build failed' }
} finally { Pop-Location }
python -B config-center-server/src/test/fixtures/watch_rate_limit.py --baseline --jar "$old/source/config-center-server/target/config-center-server-1.0.0.jar"
if ($LASTEXITCODE -ne 0) { throw 'Baseline evidence did not match expectations' }
.\mvnw.cmd -q -B clean verify
if ($LASTEXITCODE -ne 0) { throw 'Candidate build or tests failed' }
python -B config-center-server/src/test/fixtures/watch_rate_limit.py
```

查看 `docs/delete/Config-Plan12/watch-limit-*/` 中的 JVM 日志。夹具输出 JAR 指纹、dispatch、HTTP 状态、trace 和现有指标。前一个 Watch 的等待位证明首次进入已准入，同一条请求回包前后的普通拒绝计数用于判断实际副作用。提交后通知和容量拒绝在同一实包中分别核对。 [验收记录](CURRENT_STATE.md#config-plan12--2026-12-01)

客户端报 429 时，按 `traceId=` 后的编号查服务端日志。需要复查时，把 `com.example.configcenter.web.RateLimitInterceptor` 和 `com.example.configcenter.service.ConfigWatchNotifier` 的日志级别设为 `DEBUG`。`Rate limit rejected request` 表示该类请求发得太快，对应 `config_center_rate_limit_blocked`。`Watch waiting limit rejected request` 表示等待位已满，对应 `config_center_watch_rejected`。两个计数是进程内累计值，单次拒绝用同一个追踪号核对。

构建当前服务端与客户端 JAR 后，在上述夹具命令末尾加 `--check-cli`，可让同一测试用真实 CLI 触发这两种错误并核对同号日志。第一个服务取得端口后启动第二个，先检查超时与普通限流，再检查等待位占满和写入唤醒。日志位于 `target/watch-limit-*/`，CI 的 `watch-recovery-and-capacity` 作业失败时可从 `watch-capacity-and-startup-logs` 取回。 [Plan46 实测](CURRENT_STATE.md#config-plan46--2026-12-03)

要检查等待名额和回收，构建服务端 JAR 后运行 `python -X utf8 -B config-center-server/src/test/fixtures/watch_capacity.py`。夹具在独立 H2 进程中设全服务 3 个名额，每组精确 `app/env` 2 个。它用真实 HTTP 先区分两种 429，再用 `config_center_watch_pending` 和 `config_center_watch_namespaces` 对照更新、自然超时、客户端提前断开与下一次入队。断开后可继续观察这两个数，直到该请求完成。测试输出记录实际回收耗时，服务日志位于 `target/watch-capacity-*/`。 [Plan48 实测](CURRENT_STATE.md#config-plan48--2026-12-03)

CI 在 `watch-recovery-and-capacity` 作业执行这条命令。容量检查使用自己的 H2 进程和容量设置，失败日志在 `watch-capacity-and-startup-logs`。 [分段计时与作业安排](CURRENT_STATE.md#config-plan115--2026-12-06)

Watch 在异步回包时遇到 Tomcat 确认的客户端断连，诊断日志级别为 `DEBUG`。将 `com.example.configcenter.exception.GlobalExceptionHandler` 设为 `DEBUG` 后，可用 `Watch response discarded after client disconnect` 和原请求追踪号查找。夹具还核对了连接重置后名额归零和下一条 Watch 的正常回包。其他处理失败沿用系统错误响应和日志。 [Plan67 实测](CURRENT_STATE.md#config-plan67--2026-12-03)

客户端收到 Watch 的 HTTP 500 和业务错误码 `5000` 时，可用响应头 `X-Trace-Id` 或错误正文的 `traceId` 查服务日志中的 `Unhandled server exception`。两处响应字段和错误日志使用同一个原请求追踪号。请求未附追踪号时，服务生成一个供本次请求沿用。 [异步失败实测](CURRENT_STATE.md#config-plan68--2026-12-03)

## Config-Plan11 MySQL 配置并发写入基线

本节是 64 条带的历史实验。完整复跑使用 [Plan11 交付的源码及夹具](https://github.com/MyKr-YSteinsK/config-center/tree/d7788ff70d5de728673ff9ac3dbf0b200bdcecf8)。

在仓库根使用 JDK 17、Maven Wrapper、Python 3.11+ 和 PATH 上同版本的 `mysqld`、`mysql`、`mysqladmin`、`mysqldump`。下面的夹具自建随机 loopback 端口的 `config_center_it`、数据目录和专用非 root 测试账户，再启动测量用的 JAR。服务只在这次进程中关闭限流。预跑和正式跑均使用隔离的合成数据。

```powershell
.\mvnw.cmd -q -B clean verify
if ($LASTEXITCODE -ne 0) { throw 'Build or H2/client regression failed' }
python -B config-center-server/src/test/fixtures/mysql_write_baseline.py --smoke-only
if ($LASTEXITCODE -ne 0) { throw 'The private MySQL smoke run failed' }
python -B config-center-server/src/test/fixtures/mysql_write_baseline.py
```

正式命令自带两组小跑，然后按集中→分散、分散→集中交替四对。每轮确认 SQL 种子状态和写入结果，输出当前版本、历史和 revision 的核对结果。失败类别、样本和核验结果写入 `docs/delete/Config-Plan11/write-baseline-*/rounds.jsonl`。原始 JVM 和 MySQL 日志在同一目录。发现失败或读回不符时，该轮标为无效。若发现实际 429，排查限流配置，并用一致条件重跑对照。逐轮数据、环境和计时口径见 [实验记录](MYSQL_WRITE_BASELINE.md)。

常规 MySQL 回归另建专用实例。以下 Windows 命令复用夹具的原生 MySQL 启停，在 Maven 完整退出后关闭独立测试库。该 profile 会重建部分测试表。

```powershell
@'
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path.cwd()
sys.path.insert(0, str(root / "config-center-server/src/test/fixtures"))
from identity_upgrade import private_mysql

qa = root / "docs/delete/Config-Plan11"
qa.mkdir(parents=True, exist_ok=True)
run = Path(tempfile.mkdtemp(prefix="mysql-verify-", dir=qa))
with private_mysql(run / "mysql") as (_, env, _):
    result = subprocess.run([str(root / "mvnw.cmd"), "-q", "-B", "-Pmysql-it", "verify"],
                            cwd=root, env=env)
raise SystemExit(result.returncode)
'@ | python -B -
```

回归结果读取 `config-center-server/target/failsafe-reports/` 和两模块的 `target/surefire-reports/`。避免在计时期间并行跑 Maven，Windows 如遇系统临时目录 ACL 问题参考 [换机与排障](#换机和排障)。

在同类空测试库里，可以将上面 Maven 参数改成 `-q -B -pl config-center-server -Pmysql-it test-compile failsafe:integration-test failsafe:verify`，复跑 CI 的 MySQL 专项。它先编译服务端及测试，再运行并核对六组 MySQL 结果。完整命令可同时核对两模块的常规测试和打包。 [命令与报告对照](CURRENT_STATE.md#config-plan116--2026-12-06)

## Config-Plan09 实包进程与失败诊断

在仓库根用 Python 3.11+ 执行直接回归。测试用可控 Python 子进程写日志，既不启动 JAR 也不占用端口。检查已退出的子进程、就绪超时、正常停止、场景异常、中断和一次性命令。终止超时后的强制清理使用替身验证调用与两次有界等待。

```powershell
python -B config-center-server/src/test/fixtures/test_jar_process.py
```

Watch、写入断连和迁移脚本共用 `jar_process.py`。它通过 `java.home` 找到实际的 JVM，读取新子进程的 Tomcat 端口日志，在交出端口前检查该子进程仍存活。没有额外的 HTTP 就绪请求。启动诊断包含阶段、绝对日志路径及可用退出码。原 `server-1.log`、`server-2.log`、`server.log` 和迁移阶段日志继续记录原始 stdout/stderr，可据此查 PID。Watch 等待监听最多 75 秒，写入断连及迁移监听等待 80 秒。一次性预检仍等待最多 85 秒并返回退出码与完整日志。

停止时先终止并等待。Watch 和写入断连等 15 秒，迁移等 18 秒。到期后强制终止，再等同样的时限。先前的错误会保留，清理结果附在错误后或写到 stderr。Windows 的两种终止方法使用同一个系统调用，替身检查的是超时处理和再次等待的顺序。端口检查只代表当次观察，子进程仍可能随后停止。MySQL 仍以实际 SQL 认证判定就绪，并用 `mysqladmin shutdown` 收尾。

### 基线对照

从审查提交 `44b4bb6` 取旧夹具，替换其 `Jars.launch` 的进程来源。子进程打印日志并主动退出后才开始判定。以下脚本会断言旧夹具错误接受了端口，候选的直接回归断言相同条件下拒绝并报告退出码 23。

```powershell
$reviewFixture = (New-Item -ItemType Directory "docs/delete/plan09-$([guid]::NewGuid())").FullName
git archive --format=zip -o "$reviewFixture/fixtures.zip" 44b4bb6 -- config-center-server/src/test/fixtures
if ($LASTEXITCODE -ne 0) { throw 'Baseline fixture archive failed' }
Expand-Archive -LiteralPath "$reviewFixture/fixtures.zip" -DestinationPath $reviewFixture
@'
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "config-center-server/src/test/fixtures"))
from identity_upgrade import Jars

log = root / "exited.log"
with log.open("wb") as sink:
    child = subprocess.Popen([sys.executable, "-c",
        "print('Tomcat started on port 43123', flush=True); raise SystemExit(23)"],
        stdout=sink, stderr=subprocess.STDOUT)
    assert child.wait(10) == 23

@contextmanager
def launch(*args):
    yield child, log

jars = Jars.__new__(Jars)
jars.launch = launch
with jars.serving(None, None, "baseline-exited") as port:
    assert port == 43123 and child.poll() == 23
    print(f"Baseline accepted port {port} after exit {child.returncode}. Log: {log}")
'@ | python -B - $reviewFixture
```

### 原命令回归

在 JDK 17 下先用 `.\mvnw.cmd -q -B clean verify` 构建当前 JAR。按下列各节的 `git archive` 步骤取得三个旧包。将 `$v3`、`$v4`、`$v5` 设为相应 JAR 的完整路径，用 `Get-FileHash -Algorithm SHA256` 记录四个包的身份。 [V3 · `52e887d`](#合成演练和失败恢复) · [V4 · `5e13538`](#测试与实包断连演练) · [V5 · `0e65ac8`](#config-plan08-写入调用链对照)

```powershell
python -B config-center-client/src/test/fixtures/watch_recovery.py all
python -B config-center-server/src/test/fixtures/write_outcome.py --profile local
# 以下第一条需要事先配置独占、loopback 的 config_center_it 和专用非 root 账号
python -B config-center-server/src/test/fixtures/write_outcome.py --profile mysql
# 以下三条将各自启动隔离的原生 MySQL
python -B config-center-server/src/test/fixtures/identity_upgrade.py --baseline-jar $v3
python -B config-center-server/src/test/fixtures/idempotency_replay.py --baseline-jar $v4
python -B config-center-server/src/test/fixtures/write_chain_comparison.py --baseline-jar $v5 --legacy-jar $v3
```

写入断连的 MySQL profile 需要隔离 MySQL 的环境变量。后面三条需要 `mysqld`、`mysql`、`mysqladmin` 和 `mysqldump`。使用 Maven 启动 CLI 的场景顺序运行。日志、合成库、备份和缓存按场景写在 `docs/delete/` 下。 [隔离 MySQL 环境变量](#快测与真实-mysql-http) · [实测记录](CURRENT_STATE.md#config-plan09--2026-11-25)

本机执行 `.\mvnw.cmd -q -B -Pmysql-it verify` 时，等完整 Maven 命令结束再关闭这次的隔离 MySQL。Windows 外层命令提早超时可能先关闭数据库，让仍在运行的 Failsafe JVM 报连接失败。复跑时使用新的隔离库。

## Config-Plan08 写入调用链对照

同一组合成操作分别走旧、新 JAR 的 HTTP 入口。脚本比较实际响应和数据库，并让新 JAR 直接连接旧 JAR 刚写过的 V5 库，重放四类旧回执。其余迁移、并发、故障和 CLI 场景仍可按各节独立复演。

在仓库根准备 JDK 17、Python 3.11+、`mysqld`、`mysql`、`mysqladmin` 和 `mysqldump`。以下命令把两个旧构建放进 Git 忽略区，并用当前工作树的 Maven 产物作候选。合成 V3 样本用于重建含混合拼写历史的 V5 输入。

```powershell
.\mvnw.cmd -q -B clean verify
if ($LASTEXITCODE -ne 0) { throw 'Candidate build failed' }
$bundle = (New-Item -ItemType Directory -Force "docs/delete/plan08-$([guid]::NewGuid())").FullName
$refs = [ordered]@{
    baseline = '0e65ac86c51e1f05edec5ab52fc85805114636b1'
    legacy = '52e887daab5881974ec7d9bf06a707d2110fb378'
}
foreach ($entry in $refs.GetEnumerator()) {
    $archive = Join-Path $bundle "$($entry.Key).zip"
    $source = Join-Path $bundle $entry.Key
    git archive --format=zip -o $archive $entry.Value -- .mvn mvnw mvnw.cmd pom.xml compose.yml config-center-server config-center-client
    if ($LASTEXITCODE -ne 0) { throw 'git archive failed' }
    Expand-Archive -LiteralPath $archive -DestinationPath $source
    Push-Location $source
    try {
        .\mvnw.cmd -q -B -DskipTests package
        if ($LASTEXITCODE -ne 0) { throw 'Baseline package failed' }
    } finally { Pop-Location }
}
python -B config-center-server/src/test/fixtures/write_chain_comparison.py `
  --baseline-jar "$bundle/baseline/config-center-server/target/config-center-server-1.0.0.jar" `
  --legacy-jar "$bundle/legacy/config-center-server/target/config-center-server-1.0.0.jar"
```

对照脚本自建独占 `config_center_it` 和专用非 root 账号，使用随机 loopback 端口。它在基线 V5 上造数并保存相同起点的副本，再分别跑前后 HTTP 序列。两次执行中新生成的时间使用同一检查与占位表示，历史时间顺序及 ETag 与快照关系单独校验。行 ID、owner、版本、顺序和摘要直接比较。切换到同一库的重放严格比较原 `data` 字节（含时间）以及六张表和索引。日志、两份 JSON 对照记录和合成备份位于 `docs/delete/Config-Plan08/`。

单独配置 [README 的 MySQL 测试环境](../../README.md#persistent-start-mysql--docker-compose)，可跑 `.\mvnw.cmd -q -B -Pmysql-it verify` 核对锁、回滚和提交后 Watch。真实 CLI 的三次 503、健康读取和 304 用 `python -B config-center-client/src/test/fixtures/watch_recovery.py recover`，精确名称和旧缓存切换已包含在上面的实包对照。

## Config-Plan07 幂等写入与回执

重试同一笔保存时发送原编号和原请求。原操作成功时，客户端会拿到当时的结果和本次 trace。另发一笔新操作时使用新编号。若响应显示 409 是占位竞争，用原请求再试。编号复用冲突应先核对请求。字段、权限和存储合同见 [写入回执](WRITE_RECEIPTS.md)。

### 测试与实包断连演练

在仓库根使用 JDK 17。准备 `mysqld`、`mysql`、`mysqladmin` 与 Python 3。实包脚本自建一次性 MySQL、合成账号和数据。先构建当前 JAR，再从审查基线重建旧 V4 JAR，输出放在本机 Git 忽略区。

```powershell
.\mvnw.cmd -q -B clean verify
$old = (New-Item -ItemType Directory -Force "docs/delete/v4-$([guid]::NewGuid())").FullName
git archive --format=zip -o "$old/src.zip" 5e1353811cceb76d5effb164342ccf5b9e822f8b -- .mvn mvnw mvnw.cmd pom.xml config-center-server config-center-client
Expand-Archive -LiteralPath "$old/src.zip" -DestinationPath "$old/src"
Push-Location "$old/src"
try { .\mvnw.cmd -q -B -DskipTests package } finally { Pop-Location }
python -B config-center-server/src/test/fixtures/idempotency_replay.py --baseline-jar "$old/src/config-center-server/target/config-center-server-1.0.0.jar"
```

日志位于 `docs/delete/Config-Plan07/`。脚本启动旧 JAR 写入真实 V4 样本，比较 V5 升级前后的旧表和迁移记录。代理在收到配置保存和旗标回滚的 HTTP 200 后断开调用方连接。独立 HTTP 与 SQL 读回原提交。另有后写覆盖、相同内容不同编号和零转发对照。重启同一持久库的应用后，旧 key 验证 403，当前获授权 key 取回原结果。已有历史与 revision 保持，已挂起 Watch 走无变化超时。零转发场景的第一次重试才写入。

在另一个独占的 `config_center_it` 设置 [README 的 MySQL 验证环境](../../README.md#persistent-start-mysql--docker-compose)，确保实际认证账号为专用非 root 账户。Failsafe 会清理和重建隔离测试表。

```powershell
.\mvnw.cmd -q -B -Pmysql-it verify
Get-Content config-center-server/target/failsafe-reports/*Mysql*IT.txt
```

用 [examples.http](../../examples.http) 也可手工验证首次写入、同编号重放、冲突和新编号。开始时使用空库与合成 key，按顺序发送请求。运行重启后的示例时保持同一隔离的 MySQL，先停止旧进程再启动当前 JAR。H2 内存库适合即时重放演示。

用当前值和历史核对重放的影响。实包浏览器测试在同一条配置上先制造版本竞争，再丢弃已提交的响应，随后保存一条新版本。重试得到原回执，历史页显示后来生效的值和实际保存的次数。 [逐步验收](CURRENT_STATE.md#config-plan45--2026-12-02) · [入门说明](../../README.md#follow-a-save-in-the-history-page)

### V5 切换与恢复

1. 在隔离复本确认实际 catalog、账号、当前 Flyway 版本及备份可恢复。对存量 V3 保持 V4 预检和映射步骤。V4 完整后，V5 执行单条 `CREATE TABLE`，既有五张业务表保持。
2. 停掉早期构建和其他写入者后，用批准的配置启动当前构建，核对 Flyway 成功记录及 Hibernate validate。V4 首次升级后，预期回执表为空。先用合成编号跑一次写入与重放，再启用依赖该协议的调用方。
3. 如果升级失败，先在隔离环境读取 `flyway_schema_history` 并核对 `write_receipt` 的实际结构。保留故障现场。使用升级前的一致性备份恢复到独立实例并校验，再选择重试。V5 表变更由 Flyway 管理。上线后回执进入相同的一致性备份。只恢复业务表会丢失重放依据。

```sql
SELECT version, script, checksum, success FROM flyway_schema_history ORDER BY installed_rank;
SELECT table_name FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='write_receipt';
```

旧 JAR 会忽略编号。依赖编号的客户端只向支持 V5 协议的服务写入。恢复到旧备份后先核对哪些请求与回执已保全，再恢复这些调用方。

## Config-Plan06 精确名称与迁移

升级后，客户端应使用为对象选定的精确名字。旧历史里的拼写继续可见。先在隔离副本确定归属，再用匹配的构建切换。完整规则、映射格式、DDL 与恢复边界见 [精确名称与 V4 迁移](IDENTITY_MIGRATION.md)。

### 检查 V3 副本及正常启动

使用 JDK 17、MySQL 8.0.17+、utf8mb4 连接。核对隔离实例与 `config_center_it`，使用专用非 root 帐户。沿用 README 的 MySQL 连接环境变量与授权配置。关停连接该库的旧实例及其他写入者。先保存升级前备份，并验证能恢复到另一个独立实例。

```powershell
.\mvnw.cmd -q -B clean verify
$jar = 'config-center-server/target/config-center-server-1.0.0.jar'
java -jar $jar --spring.profiles.active=mysql --check-identity-migration
```

有多个可能归属时，输出 `IDENTITY_V4_GROUP` 和明确拒绝信息。检查命令不修改表或 Flyway 历史。如果需要映射，按报告填写合成或私下批准的映射文件。使用相同的有效授权配置复查，然后在这个隔离副本启动。

```powershell
$mapping = 'D:\path\to\approved-private-map.json'
java -jar $jar --spring.profiles.active=mysql --check-identity-migration "--config-center.identity-mapping-file=$mapping"
java -jar $jar --spring.profiles.active=mysql "--config-center.identity-mapping-file=$mapping"
```

`IDENTITY_V4_READY (read only)` 表示映射与检查快照一致。无歧义旧库正常启动可自动迁移，空库会顺序应用 V1–V5。成功后确认 Flyway V4/V5、Hibernate validate、精确读取、历史和 Watch。映射文件只在执行 V4 时读取，归档检查和审批证据后常规重启可省略映射。正常启动保持既有 loopback 和 API 设置。

### 合成演练和失败恢复

先在仓库根构建本轮包。旧包从本次审查基线重建，产物放本机忽略区。Windows 使用以下命令。在 PATH 准备 `mysqld`、`mysql`、`mysqladmin`、`mysqldump` 与 Python 3。

```powershell
.\mvnw.cmd -q -B clean verify
$baseline = (New-Item -ItemType Directory -Force "docs/delete/v3-$([guid]::NewGuid())").FullName
git archive --format=zip -o "$baseline/src.zip" 52e887daab5881974ec7d9bf06a707d2110fb378 -- .mvn mvnw mvnw.cmd pom.xml config-center-server config-center-client
Expand-Archive -LiteralPath "$baseline/src.zip" -DestinationPath "$baseline/src"
Push-Location "$baseline/src"
try { .\mvnw.cmd -q -B -DskipTests package } finally { Pop-Location }
python -B config-center-server/src/test/fixtures/identity_upgrade.py --baseline-jar "$baseline/src/config-center-server/target/config-center-server-1.0.0.jar"
```

脚本使用不同随机 loopback 端口、各自的数据目录和一次性非 root 账户。它会生成合成 V3、逐项读回、导出逻辑备份、验证缺映射拒绝及部分 DDL 后启动失败，然后将备份恢复到另一隔离实例，运行旧 JAR 和本轮 JAR。预期看到旧表未改时的预检拒绝、第一条 DDL 已提交的权限故障、V3 恢复可用、V4 后独立的 v1 与旧历史、各自的 Watch 和真实 CLI 200/304。证据位于 `docs/delete/Config-Plan06/`。Failsafe 中的空库、V2→V3→V4 和异常归属检查可使用另一个独占 `config_center_it` 重现。

```powershell
.\mvnw.cmd -q -B -Pmysql-it verify
Get-Content config-center-server/target/failsafe-reports/*Mysql*IT.txt
Get-FileHash -Algorithm SHA256 config-center-server/target/config-center-server-1.0.0.jar
```

恢复时保留现有失败实例和日志供比对。检查失败库实际的 Flyway 状态和 owner 列，该命令用失败库单独的客户端配置，只做查询。

```powershell
mysql.exe "--defaults-extra-file=$failedOptions" --database=config_center_it --execute="SELECT version, success FROM flyway_schema_history ORDER BY installed_rank; SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.COLUMNS WHERE TABLE_SCHEMA=DATABASE() AND COLUMN_NAME='owner_id';"
```

从升级前备份导入一个空的独立 V3 副本。手工演练可用下列命令，`$sourceOptions` 与 `$restoreOptions` 分别指向私有 MySQL 客户端配置文件（`[client]` 节）。先核对两份配置指向不同的 loopback 端口，两个实例中的授权、catalog 以及恢复目标为空。备份的数据库名为 `config_center_it`。

```powershell
$dumpDir = (New-Item -ItemType Directory -Force 'docs/delete').FullName
$dump = Join-Path $dumpDir "v3-backup-$([guid]::NewGuid()).sql"
mysqldump.exe "--defaults-extra-file=$sourceOptions" --single-transaction --no-tablespaces --set-gtid-purged=OFF --skip-lock-tables --skip-add-drop-table "--result-file=$dump" config_center_it
if ($LASTEXITCODE -ne 0) { throw '备份失败' }
Get-FileHash -Algorithm SHA256 -LiteralPath $dump
mysql.exe "--defaults-extra-file=$restoreOptions" --database=config_center_it "--execute=source $($dump.Replace('\','/'))"
if ($LASTEXITCODE -ne 0) { throw '恢复失败' }
```

先核对恢复库的五张表、约束及 V1–V3 的 Flyway 记录，再用旧 JAR 读回历史。复跑 V4 时只在这个已验证副本重做预检。以上 Python 演练会自动核对并执行整套流程。

### 客户端切换

1. 稳定 V4 后再启用新 CLI。先核对目标精确 `app/env` 和要评估的 flag name，把仍用旧别名的调用方切换到已批准的名字。
2. 保留或私下归档用户目录中的 `.config-center-client-cache.json` 与 `.config-center-demo-client-cache.json`。新 CLI 使用独立的 `.config-center-client-cache-exact-v1.json`，会忽略这两个旧文件，首次有效 200 写入新文件，后续才使用新 ETag 和回退缓存。
3. 从新 CLI 输出确认初始读取的 `source=http-200`、实际配置与 scope，并在第二次读取观察合法 `etag-304`。新 CLI 连到旧服务端时仍会得到旧比较结果。若误用旧服务端填充了新文件，切换前把这份新文件也隔离。旧 CLI 的离线缓存只能在客户端停止或归档。

## Config-Plan05 并发与结果读回

同时保存时，用返回的版本和独立读回区分哪个请求成功。保存后连接中断时，先核对当前、历史和 revision，再判断目标效果是否出现。测试故障由夹具引入，使用测试账号与数据。

### 快测与真实 MySQL HTTP

在仓库根使用 JDK 17。MySQL 命令开始前，依照 [README 的隔离 MySQL 步骤](../../README.md) 配置 `CONFIG_CENTER_DB_URL`、`CONFIG_CENTER_DB_USERNAME`、`CONFIG_CENTER_DB_PASSWORD` 和测试 API key，确认 URL 实际指向 loopback 上独占的 `config_center_it` 及专用非 root 账户。该 profile 包含重建测试表的 V2 升级 fixture，须使用可丢弃测试库。

```powershell
.\mvnw.cmd -q -B clean verify
.\mvnw.cmd -q -B -Pmysql-it verify
Get-Content config-center-server/target/failsafe-reports/com.example.configcenter.Mysql*IT.txt
```

两类写入在 `MysqlWriteConsistencyIT` 中经真实 HTTP 和不同数据库连接交错。测试输出连接号、隔离级别及 HTTP 状态。现行 `MysqlNameIdentityIT` 与 `H2NameIdentityTest` 检查 V4 精确合同。要重复 V3 等值对照，按上文的 `git archive` 方式从 `52e887d` 提取旧源码，在另一份隔离测试库运行该版本的测试。关键结果见 [写入证据](WRITE_CONSISTENCY.md)。

### 实包响应丢失

先执行上述构建。若运行 MySQL 实包，保留独立测试库及同一套环境变量，将 MySQL 命令行客户端加入 PATH。脚本核验实际 catalog 和认证账户，再从随机 loopback 端口启动 JAR。使用合成 app 和 key，限流只在该进程关闭。日志保存在 Git 忽略的 `docs/delete/Config-Plan05/`。

```powershell
python config-center-server/src/test/fixtures/write_outcome.py --profile local
python config-center-server/src/test/fixtures/write_outcome.py --profile mysql
Get-FileHash -Algorithm SHA256 config-center-server/target/config-center-server-1.0.0.jar
```

- `Caller` 输出调用方看到的断连。`Injector` 分别输出转发 1 次且上游 HTTP 200 的 trace，或转发 0 次。
- `Reader` 经独立 HTTP 请求读回版本、历史和 revision。MySQL 场景另从新 SQL 连接打印并校验同一结果。已提交场景显示 v2/v1 和 revision 加一，未到达场景维持旧状态。
- 后写覆盖时，当前 v3 和历史中的目标 v2 同时存在。另一客户端提交相同内容时，快照可证明效果存在，当前历史无法唯一归因。只在单独的重复写入对照中测试发送旧前置版本和无条件重复，预期分别为 409 和新增版本。

## Config-Plan120 写入故障排查

先用 Maven Wrapper 打包服务端，再在仓库根运行 [H2 演练](DEMO.md#排查写入拒绝和断线)。要连同数据库里的历史、订阅进度和回执一起核对，在命令后加 `--mysql`。这个选项需要 PATH 上的 `mysqld`、`mysql`、`mysqladmin`，会启动一个独立的空 MySQL，使用 loopback、`config_center_it` 和专用非 root 账户。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/write_diagnostics.py --mysql
```

输出中的 `Evidence` 给出本轮目录，位于 `docs/delete/Config-Plan120/`。看 `report.json` 的 `writes` 核对调用方结果、请求追踪号、编号和服务实际回复，用 `snapshots` 核对当前值、历史、订阅进度与 MySQL 回执。准备阶段使用的密钥只用于本轮服务。 [本机验收结果](CURRENT_STATE.md#config-plan120--2026-12-07)

MySQL 演练还会打印 `Demo evidence:`，给出适合展示的五个文件。CI 的 `mysql-write-reply` 用同次构建的服务端 JAR，在该作业的独立空库中运行同一套断线和重试检查，成功后提供 `write-reply-demo` 下载。 [讲解与下载](INTERVIEW.md#下载保存断线与原回执演示)

在 `server.log` 搜索报告的 `trace`。服务端请求日志记录了 403、两种 409 和已经保存但没送达的 200。演练中未转发的请求没有服务端记录。对照 `replayed` 和当时的读回，复查重发是首次保存还是取回以前的回执。

## Config-Plan04 Watch 演练

客户端会先记下服务器观察到的变更。配置读取失败时，旧值可以继续显示并标为待同步。连接恢复后客户端直接补取，成功应用后才用确认的游标订阅下一轮。持续失败时，它给出最后进度并以失败退出。

### 正常运行

使用 JDK 17，在仓库根验证并启动新的本机 H2 进程。

```powershell
.\mvnw.cmd -q -B clean verify
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=local --server.address=127.0.0.1
```

在第二个终端运行 [README 的演练写入](../../README.md#local-walkthrough) 后，使用一个隔离的缓存目录运行两轮。首次 Watch 后有一次读取，可以用有效 304 确认。接下来没有新的写入时，无变化响应直接计一轮。

```powershell
$watchCache = (New-Item -ItemType Directory -Force "docs/delete/watch-normal-$([guid]::NewGuid())").FullName
.\mvnw.cmd -q -B -pl config-center-client spring-boot:run "-Dspring-boot.run.jvmArguments=-Duser.home=`"$watchCache`"" '-Dspring-boot.run.arguments=--demo.baseUrl=http://127.0.0.1:8080 --demo.watch.rounds=2 --demo.watch.timeoutSeconds=1'
```

预期两轮结束均为 `pendingSync=false`，最终 `reason=completed`，然后运行功能评估。用 `--demo.watch.enabled=false` 或 `--demo.watch.rounds=0` 可单次读取和评估。

### 故障、重启和预算耗尽

构建两个 JAR 后，在仓库根执行下列命令。演练脚本使用 Python 3 标准库，在随机 loopback 端口启动独立的 H2 JAR、受控 HTTP 服务和 Java CLI JAR。每次使用隔离缓存和合成数据，日志写入 `docs/delete/Config-Plan04/`。

```powershell
python config-center-client/src/test/fixtures/watch_recovery.py recover
python config-center-client/src/test/fixtures/watch_recovery.py restart
python config-center-client/src/test/fixtures/watch_recovery.py 503
python config-center-client/src/test/fixtures/watch_recovery.py connection
python config-center-client/src/test/fixtures/watch_recovery.py timeout
# 用 all 一次运行上述场景
python config-center-client/src/test/fixtures/watch_recovery.py all
```

| 场景 | 预期请求与输出 |
| --- | --- |
| `recover` | 先确认旧值和 revision 1，再写入一次新值。配置 GET 连续 3 次收到 503，CLI 显示 `source=stale-cache`、`confirmedCursor=1`、`pendingSync=true`。断路器等待后，补取 200 并将新值写入缓存，确认游标 2。下一次为 `WATCH since=2`。默认 5 轮正常完成。 |
| `restart` | 确认 revision 3 后重启 H2。下一次 Watch 返回 `changed=false, latestVersion=0`，补取空列表后确认 0。随后一条写入使 `WATCH since=0` 观察到 revision 1，新值应用成功。 |
| `503`、`connection`、`timeout` | 一次更新通知之后持续拒绝配置读取、拒绝连接或不返回响应。缩短为 6 秒调度窗口和 250 ms 重试间隔，普通读取超时设为 900 ms。CLI 输出 `reason=recovery-budget-exhausted`、`confirmedCursor=1`、`pendingSync=true` 和失败原因，缓存仍为旧值，进程失败退出。脚本断言这些结果并打印实测恢复时长。 |

### 怎样判断最后一次请求为什么失败

查看 `Watch ended`。恢复窗口用尽时，`failure` 显示末次失败。如果它显示 `CIRCUIT_OPEN`，程序当时已暂停发请求。本轮有实际请求失败时，同一行的 `lastRequestFailure` 会显示最近一次的原因。末次请求本身失败时，原因直接在 `failure`。成功确认一轮后，后续恢复重新记录自己的失败原因。

首次失败会打印 `WARN: Watch recovery pending`。后面的警告在请求阶段、订阅进度、失败原因和追踪号都相同时合并。变化时会再打印一行。成功确认的 `Watch round` 或终止的 `Watch ended` 会用 `suppressedRecoveryWarnings` 汇总本轮省略的警告。断路器暂停期间也会检查是否到重试时间，实际请求数可以从故障代理的请求记录核对。 [警告和实际请求对照](CURRENT_STATE.md#config-plan125--2026-12-07)

| 摘要里的原因 | 优先检查 |
| --- | --- |
| `ConnectException` | 服务是否在运行，地址和端口是否一致。 |
| `HTTP_503` | 服务能接收请求，但暂时无法处理。有 `lastHttpTraceId` 时用它查本轮最近一次 HTTP 错误对应的服务日志。 |
| `SocketTimeoutException` | 请求没能在超时前收到完整响应。核对服务处理时间、连接以及读取超时设置。 |

运行 `python -X utf8 -B config-center-client/src/test/fixtures/watch_recovery.py all --recovery-seconds 3`。三组持续故障使用 3 秒的恢复窗口，其余两个用例照原来验证恢复和重启。CI 的 `cli-recovery` 使用短窗口核对真实读取超时，`export-files-and-receipts` 核对启动拒绝连接、持续 503 及原命令重跑。 [前后对照](CURRENT_STATE.md#config-plan124--2026-12-07)

### 带旧缓存启动导出

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-startup`。夹具先通过真实读取缓存 v1，再保存 v2。新进程从文件接收一批记录，配置列表请求暂时收到本地代理的 503。程序显示正在等服务确认，首批保持等待。

持续故障用例使用 3 秒的恢复窗口，核对退出码 1、零导出和磁盘缓存不变。恢复用例清除故障后核对 HTTP 200、v2 缓存以及恰好一次的有序导出，进程以 0 退出。两次的日志都在 `target/standalone-cli-*/`。 [Plan71 实测](CURRENT_STATE.md#config-plan71--2026-12-04)

将同一命令的场景参数改为 `--scenario export-startup-304`，可对照服务确认原缓存有效的 304，以及代理替换校验标签的 304。前一种按已确认的缓存只导出一次，后一种带 `HTTP_304_ETAG_MISMATCH` 退出。两种都核对磁盘缓存与原始文件逐字节一致。 [Plan72 实测](CURRENT_STATE.md#config-plan72--2026-12-04)

改用 `--scenario export-startup-confirmation` 可像 CI 的 `watch-recovery-and-capacity` 作业一样共用一次临时服务启动。两组分别使用独立的应用、故障代理、CLI 缓存及日志。第二组结束后会再次读回第一组的配置、历史和订阅进度，核对第一组缓存的字节内容。发生失败时，在 `watch-capacity-and-startup-logs` 内查看共用的 `server.log` 及两个场景子目录中的客户端日志。 [合跑对照](CURRENT_STATE.md#config-plan115--2026-12-06)

### 导出上限修复和回滚

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-limit-repair`。同一导出进程先遇到无效上限，再收到有效更新、无效更新和回滚。核对 `confirmedCursor` 与 `Export result` 的版本：确认收到新配置后，导出仍可能保留上一次可用的上限。 [Plan74 实测](CURRENT_STATE.md#config-plan74--2026-12-04)

### 导出状态和实际批次

运行 [导出状态演练](DEMO.md#看懂导出客户端的状态) 后，从 `Evidence` 找到 `docs/delete/Config-Plan122/export-notices-*/` 下的日志。两个 JVM 日志对应原地址上的两次服务启动。用 `client-export.log` 对照 `Export status`、`Export result` 和 `confirmedCursor`，核对恢复后的配置读到了哪里，以及每批用了哪个上限。连续等待恢复时会播报一次导出状态。Watch 会另记实际失败和暂停请求的变化，恢复后汇总重复警告。 [前后实测](CURRENT_STATE.md#config-plan122--2026-12-07)

### 批次处理期间更新上限

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-limit-switch`。夹具暂缓第一批的去重判断回包，将相同数据送入下一批，再调高上限。待客户端确认新上限后放行，核对先后两批分别使用的版本。用回滚重复同一顺序，对照四批记录和配置历史。 [Plan76 实测](CURRENT_STATE.md#config-plan76--2026-12-04)

### 去重重试期间调整设置

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-retry-switch`。夹具暂缓首条评估失败的 503，先送入下一批，再调高导出上限并关闭去重。等 Watch 确认写入且读回新开关后放行。重试读到关闭的开关，当批按原上限输出 3 条，下一批按新上限输出 5 条。两批都保留重复 ID，各输出一次。 [Plan77 实测](CURRENT_STATE.md#config-plan77--2026-12-04)

### 去重服务持续报错后恢复

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-breaker-recovery`。夹具让去重查询连续返回三次 503，并在第三次回包放行前上调导出上限。等 Watch 确认且本机缓存更新后，再核对原批次、暂停查询期间的一批，以及恢复后的两批。暂停期间没有发出去重查询，恢复后的两批各查一次。 [Plan78 实测](CURRENT_STATE.md#config-plan78--2026-12-04)

### 导出为下游结果文件

用现有 CLI 处理 UTF-8 输入。Java 正常退出且结果数与输入批次数一致后，辅助脚本发布结果文件。输入按 Java 的规则跳过开头的一个 BOM，识别 CR、LF 和 CRLF，空白行也算一批。真正的空输入可以发布空结果。初次运行可新建结果文件，后续成功会替换旧结果。脚本将诊断追加到所选日志。程序退出失败或结果缺少、多出时，返回非零并保留旧文件。下游先检查退出码，成功后再检查每条结果的顶层 `error`。 [命令示例](../../README.md#save-export-results-for-another-program)

如果替换结果文件失败，终端和诊断日志会标出目标路径，原文件保留。Windows 上关闭正在使用该文件的程序后，可用同一份输入重跑。日志追加本次记录，判断重跑结果时先看本次退出码。

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-jsonl`。复验包括空输入、正常多批、坏行、结果数量不符和目标路径阻断后重跑。Windows 使用独立进程持有旧文件，Linux 使用目标路径是目录的对照。 [Plan82 计数实测](CURRENT_STATE.md#config-plan82--2026-12-04) · [Plan83 替换实测](CURRENT_STATE.md#config-plan83--2026-12-04)

CI 在 `export-files-and-receipts` 作业执行这条命令。失败归档中 `standalone-cli-*` 目录包含每种情况的诊断日志与已生成的 JSONL 文件。 [作业分配与实包核对](CURRENT_STATE.md#config-plan114--2026-12-06)

### 读懂导出结束汇总

文件辅助脚本把 `Export summary` 写到终端的标准错误，日志路径可写时也追加到所选日志。结果文件按输入顺序保存每批 JSON。逐行查顶层 `error` 可以找到每个错误批次。终端关闭时可以从日志查看汇总。

| 汇总显示 | 如何判断 |
| --- | --- |
| `Published`，两批成功、零批有错 | 文件已完整替换，两批都产生了正常结果。 |
| `Published`，两批成功、两批有错 | 四批结果均已写入。按摘要给出的输入行号，在结果文件同一行读取错误详情。 |
| `File delivery failed` | 本次发布失败，已有文件继续代表上次成功交付。去日志查进程错误、行数差异或文件替换失败的原因。 |

摘要末尾的 `Selected scope` 给出 Java 已选定的 `app`（应用）、`env`（环境）和 `key`（配置键）。连接失败时也可以看到本次尝试使用哪套配置。是否读到配置以及具体上限要查日志中的 `Export policy`。如果程序在选定配置之前就退出，或旧版客户端没有发出该信息，摘要只报告交付结果。

汇总列出前十个错误批次的输入行号，从 1 开始。输入空行也占一个位置。错误更多时，汇总给出剩余条数，结果文件保存每行的实际结果。开关评估退回默认行为时，只要已经产出该批记录，这批计为成功。用原 `export-jsonl`、中断重跑和并行文件验收可复核这些结果。 [本机前后对照](CURRENT_STATE.md#config-plan126--2026-12-07)

### 导出中断与整批重跑

用 [导出失败演练](DEMO.md#导出失败后重跑) 核对三种排障操作。从 `Logs` 找到 `target/export-file-recovery-*/`。先读 `missing-limit-results.jsonl` 并核对缺失的上限，再用 `bad-line-input.jsonl` 和 `bad-line-results.jsonl` 定位输入第 2 行。两种情况修复后各交付三批。断线阶段用 `startup-console.log` 和 `partial-console.log` 核对退出 1，再验证原地址健康并执行原命令。对照 `previous-results.jsonl` 和 `output/results.jsonl` 可读到原上限和恢复后的上限。`export.log` 保留各次摘要和中断前已生成的首批。

服务退出后，从 `config-history.json` 可查看恢复时独立读回的当前配置、历史与订阅进度。两次写入的版本、值和原因可以与前后的结果文件一起展示。 [从空库开始的面试演示](INTERVIEW.md#从空库演示导出中断和恢复)

CI 在 `export-files-and-receipts` 用同次构建的 JAR 运行这条演练，成功后提供 `export-recovery-demo` 下载，内含合成样本、前后结果、历史、讲解顺序和构建指纹。失败时可从 `export-files-and-receipts-logs` 取回该目录的诊断、新旧结果及输入样本。 [下载方法](INTERVIEW.md#下载演示材料) · [本机排障对照](CURRENT_STATE.md#config-plan127--2026-12-07)

### 并行导出文件

需要同时保留两次导出时，为每次运行指定不同的结果和日志路径。共用结果路径时，每次成功替换交付一份完整文件，最终读取到最后一次成功发布的结果。

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_parallel.py`。每组两个 Java 进程都先完成导出，夹具暂缓辅助脚本的文件替换。三组分别核对独立路径、共用路径先交付 2 批和共用路径先交付 3 批。每次替换后按字节对照实际文件，并核对各自的诊断和等待位回收。 [Plan84 实测](CURRENT_STATE.md#config-plan84--2026-12-04)

### 按环境交付导出文件

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_environments.py`。隔离 H2 为同一个应用的 `dev` 和 `qa` 各保存同名配置。先用同一份输入生成两份文件，再让两个 Java 客户端持续订阅，只把开发环境的上限从 2 改到 5。测试环境继续用上限 4。最后复跑文件导出，浏览两边的历史、订阅进度和实际 ID。 [Plan85 实测](CURRENT_STATE.md#config-plan85--2026-12-04)

演练在变更版本前补跑了一次选错环境。两个环境的同名键都是 v1，且都成功交付两批。先选 `qa` 每批得到 4 条，改用 `dev` 后在同一路径交付每批前 2 条。`scope-retry-evidence.json` 记录精确的配置和 Watch 请求，每次首次读取均为 HTTP 200。缓存中两条配置分别对应原来的应用与环境。平时给两个环境分配独立的结果和诊断路径。CI 的 `export-and-history` 随双环境检查一起运行，失败时从 `export-cli-logs` 查找这组证据。 [操作演练](DEMO.md#导出已成功但环境选错) · [本机核对](CURRENT_STATE.md#config-plan128--2026-12-07)

### 按环境启用导出去重

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_environment_flags.py`。同一个隔离服务分别在 `dev` 和 `qa` 保存同名的去重开关，上限都设为 5。夹具给两边传入相同的试点用户和普通用户批次，先比较关闭时的文件，再只打开开发环境的开关，核对同一进程及重跑文件的实际输出。 [Plan86 实测](CURRENT_STATE.md#config-plan86--2026-12-04)

用文件辅助脚本时，将对应的 `--demo.env` 和 `--demo.export.deduplicateFlag` 传给 Java CLI。每行结果的 `version` 对应导出上限的版本。去重开关自己的版本和保存原因可从旗标历史读回。

加 `--with-config-isolation` 可按 CI 的方式合跑配置和开关隔离。配置场景在另外一个应用的 `dev`、`qa` 中运行，最后重新核对该应用的配置、历史、订阅进度及两个缓存。两组共用的 `server.log` 和开关场景结果位于 `target/export-environment-flags-*/`，配置场景结果在下属的 `config-isolation/`。失败时可从 `export-cli-logs` 取回两组日志。 [合跑对照](CURRENT_STATE.md#config-plan118--2026-12-06)

### 两个环境用同一编号保存开关

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_environment_flags.py --numbered`。隔离 H2 中的开发和测试环境各用自己的写入密钥，在同一个请求编号下分别保存开启和关闭两种去重设置。待两次保存成功后生成文件，再交换顺序用各自原请求重试。夹具核对回执标头和返回数据、两边的版本历史，以及重试前后的文件内容。 [Plan87 实测](CURRENT_STATE.md#config-plan87--2026-12-04)

同一命令继续把开发开关回滚至 v1 的关闭设置，保存为 v3，再重试旧的开启请求。比较原 v2 回执、开发环境当前 v3 和新的导出结果，并核对测试环境的历史与文件。生产操作时，通过开关列表确认当前值，通过原编号查询某次保存的结果。 [Plan88 实测](CURRENT_STATE.md#config-plan88--2026-12-04)

随后带正确的前置版本 v3，把开发环境的全量去重设置发到原编号。服务返回 HTTP `409` 和业务码 `4091`，旧回执仍可取回，历史和导出保持一致。只换一个新编号再提交相同的请求体，保存 v4。两批开发数据各去重为 4 条，测试环境两批仍各有 5 条。 [Plan90 实测](CURRENT_STATE.md#config-plan90--2026-12-04)

### 并发使用同一编号保存开关

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_flag_receipt_race.py`。每轮由两个线程就绪后一起发送，分别测试两份相同的试点设置，以及一份全量去重和一份保留重复项的不同设置。两轮各用一个新编号，单轮内两次请求用同一编号。

每轮应只有一笔新保存。已有回执时，相同内容返回原业务数据，不同内容返回编号冲突。若先收到编号还在竞争的提示，夹具等本轮两个请求结束后用原请求核对最终回执。每轮重新导出开发和测试环境的文件，核对当前开关、完整历史、配置上限版本与 ID 顺序。

带 `--mysql` 可在同一场景直接对照 MySQL 的回执与旗标历史。此模式要求 PATH 中有 `mysqld`、`mysql` 和 `mysqladmin`，每次新建只监听本机的测试实例并在退出时关闭。 [Plan91 实测](CURRENT_STATE.md#config-plan91--2026-12-04)

### 保存开关时连接断开

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_flag_write_disconnect.py`。本机代理在两轮均直接关闭调用方连接。第一轮不转发请求，第二轮等待服务端保存成功并收到回复，再断开调用方。

每轮先直接查询服务并生成开发和测试环境的 JSONL 文件，然后用原编号和原请求体重试。未送达的请求在重试时首次保存，返回 `Idempotency-Replayed: false`。已保存的请求重试返回原回执，标记为 `true`。对照每轮重试前后的文件、当前开关与完整历史，就能看出设置在哪一步生效。

CI 的 `export-files-and-receipts` 用同次构建的 JAR 执行此命令及跨环境编号回执、JSONL 文件检查。三个夹具各自启动测试服务和临时目录。JAR 下载成功且运行仍在进行时，前一步失败后仍会执行后续检查。作业保留失败状态，并在 `export-files-and-receipts-logs` 中归档已生成的日志、状态报告和 JSONL 文件。 [断线分段计时](CURRENT_STATE.md#config-plan113--2026-12-06) · [调度及归档](CURRENT_STATE.md#config-plan114--2026-12-06)

同一命令带 `--mysql` 可运行隔离 MySQL 版本。它用独立 SQL 核对每个阶段的当前行、历史和成功回执，数据库启动条件沿用上节。 [Plan92 实测](CURRENT_STATE.md#config-plan92--2026-12-05)

### 重启服务后重试开关保存

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_flag_receipt_restart.py`。将 `mysqld`、`mysql` 和 `mysqladmin` 放入 PATH。脚本新建独立的本机 MySQL，并用同一个数据库启动两次服务。每次启动分别分配 HTTP 端口，导出端按实际端口连接。

第一个服务进程保存全量去重设置后，代理让写入方丢失回复。停止服务后用 SQL 读回，再向新进程用原编号和请求体重试。随后用新编号关闭去重，旧编号再次重试时仍返回第一次的业务数据。开关列表、写入历史与实际文件分别核对当前行为。

日志目录由程序启动时打印。`restart.json` 保存两次 JVM 的进程身份和同一数据库的迁移记录，`replies.json` 保存重启后的三次写入响应。三次导出各生成开发和测试环境的文件，停机期间另存 SQL 快照。 [Plan93 实测](CURRENT_STATE.md#config-plan93--2026-12-05)

### 恢复较早备份后重试开关保存

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_flag_receipt_restore.py`。需要 PATH 中有 `mysqld`、`mysql`、`mysqladmin` 和 `mysqldump`。脚本启动两套独立本机 MySQL，确认端口和服务器 UUID 不同，在恢复目标没有任何表时导入备份。

源库先保存开启全量去重的第 2 版并备份，再保存关闭去重的第 3 版。恢复目标先用备份中的原编号取回第 2 版回执，再用备份后那笔保存的原编号和请求体补写第 3 版。后者只有在前置版本仍匹配时才能保存。再重试两个编号可对照各自的成功回执。

日志目录中有 `flag-v2.sql`、备份摘要、各阶段 SQL 和实际导出文件。用备份点的文件对照恢复库第一次重试，再用源库第 3 版的文件对照恢复库补写结果。源库保留到对照结束。 [Plan94 实测](CURRENT_STATE.md#config-plan94--2026-12-05)

### 恢复库已有更新时重试开关保存

在上一节命令末尾加 `--version-conflict`。同样先把第 2 版备份导入空测试库，验证其中的旧回执。随后在恢复库保存一个自己的第 3 版，仅为试点用户去重。

此时再发源库备份后的原保存请求，该请求仍带 `expectedVersion=2`。脚本核对返回 `409/4091`，并比较冲突前后的当前开关、历史、回执和实际导出文件。随后读回当前版本，以新编号提交关闭去重的设置，保存为第 4 版。最后重试第 2 版和第 4 版各自的请求，核对回执和最终导出。 [Plan95 实测](CURRENT_STATE.md#config-plan95--2026-12-05)

现场讲解时可并排展示两次的回执、历史和导出文件。 [面试对照](INTERVIEW.md#演示恢复备份后的两种重试结果)

### 恢复备份后重试原开关回滚

在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/export_flag_receipt_restore.py --numbered-rollback`，沿用上方的两个 JAR 和四个 MySQL 命令。用合成数据生成备份，并导入另一套独立空库。

第 2 版对所有用户去重。源库用新编号回滚到第 1 版，形成关闭去重的第 3 版，再做备份。恢复库先读回第 3 版，再用另一个编号保存只对试点用户去重的第 4 版。用原编号和原回滚目标重试，返回原第 3 版回执。把回滚目标改成第 2 版并沿用编号，应收到 `409/4091`。

对照 `target-before-retry-sql.json`、`target-after-replay-sql.json` 和 `target-after-retry-sql.json`。三个快照核对业务表和回执表。开发环境的两批仍分别导出 4 条和 5 条，测试环境两批仍各 5 条。 [面试对照](INTERVIEW.md#演示恢复后重试原开关回滚)

### 恢复回滚前的备份

沿用前一节的 JAR 和 MySQL 命令，将脚本的参数换成 `--rollback-missing-receipt`。这次在第 2 版做备份，然后源库才用编号回滚到第 1 版，形成第 3 版。恢复库导入第 2 版后，保存只对试点用户去重的设置，形成自己的第 3 版。两边同为第 3 版时，生效的设置不同。

此时重发源库原回滚请求，首次返回第 4 版和 `Idempotency-Replayed: false`。开发环境从分别导出 4 条和 5 条变为各 5 条，第 3 版试点设置仍在历史里。再重发一次返回第 4 版和 `Idempotency-Replayed: true`。对照目录里的 `backup-point-sql.json`、`target-before-retry-sql.json` 和 `target-rollback-applied-sql.json`，查看备份里缺少的回执、恢复后的另存版本和新生成的回滚。 [实测记录](CURRENT_STATE.md#config-plan100--2026-12-05)

### 恢复后如何核对待重试的回滚

1. 对照备份点和原请求保存的信息。用下方工具在恢复库按精确的 `app`、`env` 和编号核对原回执、当前设置与目标版本历史。
2. 回执确实属于原请求时，可用原编号、完整原请求和有效授权取回已保存的结果。用当前查询确认正在生效的设置。
3. 回执缺失或无法确认归属时，先暂停这笔回滚的自动重试。核对恢复后的新设置和目标历史，确认仍需要回滚再用新编号提交。随后复核当前值、历史和使用方结果。 [编号与回执合同](WRITE_RECEIPTS.md#调用合同)

#### 只读核对命令

用 JDK 17 构建服务端 JAR。从仓库根目录执行下列命令，把端口、库名、编号和文件路径换成实际恢复库和原请求。JSON 文件使用原回滚请求体，`targetVersion` 为整数。配置回滚使用 `key`，开关回滚使用 `name`。保留 `app`、`env` 及当时提交的 `operator` 和 `reason`。

在当前终端的私有环境中提供 `CONFIG_CENTER_READONLY_USER` 和 `CONFIG_CENTER_READONLY_PASSWORD`。该非 root 账户需要恢复库的 `write_receipt` 表 SELECT 权限。查配置还需要 `config_item`、`config_item_history` 和 `config_namespace_revision` 表的 SELECT 权限，查开关则需要 `feature_flag` 和 `feature_flag_history` 表的 SELECT 权限。

```powershell
java "-Dloader.main=com.example.configcenter.receipt.RollbackRecoveryCheck" `
  -cp config-center-server/target/config-center-server-1.0.0.jar `
  org.springframework.boot.loader.launch.PropertiesLauncher 3307 config_center_it rollback-42 .\original-rollback.json
```

工具访问 loopback 上指定的 MySQL，核实只读事务后读取同一份快照。JSON 报告中的 `receipt` 是匹配的旧结果摘要，`current` 是正在生效的记录，`target` 是当前对象归属的目标历史，缺少的记录显示为 `null`。通过 `database` 与 `serverUuid` 核对读取的是哪套库。

开关摘要包含版本、状态、灰度比例和白名单人数。配置摘要显示各自的版本。`currentMatchesTarget` 表示配置值和说明是否都与目标一致，缺少任一记录时为 `null`。`namespaceRevision` 是这个应用环境的订阅进度。

| 退出码 | 报告状态 | 如何处理 |
| --- | --- | --- |
| 0 | `MATCHING_RECEIPT` | 回执与原请求意图一致。用仍有效的授权可以取回这笔结果。 |
| 2 | `NO_RECEIPT` | 该编号没有成功记录，先人工核对当前和目标历史。 |
| 2 | `DIFFERENT_REQUEST` | 该编号已对应其它请求，检查原请求和编号。 |
| 2 | `INVALID_RECEIPT` | 回执不完整、损坏或版本不受支持，核查备份与恢复结果。 |
| 1 | 命令失败 | 检查入参、数据库连接、表结构和读权限。 |

状态是读取当时的证据。切库、恢复或再次写入后以新一次核对为准。 [开关实测](CURRENT_STATE.md#config-plan101--2026-12-05) · [配置实测](CURRENT_STATE.md#config-plan102--2026-12-05)

#### 批量只读核对

同一套恢复库有多笔待核对请求时，把原编号和原请求体成对写入一个 JSON 数组。配置、开关和不同的 `app`、`env` 可放在同一份清单里。原请求中的 `operator` 和 `reason` 也随请求一同保留。

```json
[
  {"number":"config-42","request":{"app":"demo","env":"dev","key":"batch.limit","targetVersion":1}},
  {"number":"flag-51","request":{"app":"demo","env":"dev","name":"export-dedupe","targetVersion":2}}
]
```

沿用单条命令的 JAR 和账户。混合清单需要该账户拥有两类对象对应表的 SELECT 权限。

```powershell
java "-Dloader.main=com.example.configcenter.receipt.RollbackRecoveryCheck" `
  -cp config-center-server/target/config-center-server-1.0.0.jar `
  org.springframework.boot.loader.launch.PropertiesLauncher --batch 3307 config_center_it .\pending-rollbacks.json
```

整份清单先完成格式校验，再从同一个只读数据库快照查询。`reports` 按输入顺序逐条给出与单条命令相同的结果，包括重复编号。`total`、`matched` 和 `needsReview` 分别统计总数、回执匹配数和需人工确认数。全部匹配时退出码为 0，至少一条需要确认时仍会输出完整报告，退出码为 2。输入校验或数据库读取失败时退出码为 1，报告只在全部查询成功后输出。可解析清单中的无效条目会给出序号，从 1 开始。 [批量实测](CURRENT_STATE.md#config-plan103--2026-12-05)

同一次核对会复用相同应用、环境和编号查到的回执，并用每一条原请求单独确认归属。相同对象与目标版本共用当前和历史摘要，配置订阅进度按应用和环境只读取一次。每次运行都从当时的数据库快照开始。 [查询对照](CURRENT_STATE.md#config-plan104--2026-12-05)

### 恢复后核对配置回滚与订阅

构建服务端和客户端 JAR 后，从仓库根目录运行。沿用开关备份演练的四个 MySQL 命令，每次各启动一对独立空库。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/config_rollback_restore.py
python -X utf8 -B config-center-server/src/test/fixtures/config_rollback_restore.py --missing-receipt
```

第一轮的备份含原回滚回执。恢复库另存第 4 版配置后，重试原编号会取回第 3 版结果，客户端仍使用恢复库现值，订阅进度保持 5。第二轮在原回滚前备份，恢复库另存第 3 版后首次重试会执行回滚。客户端收到新版本，将进度从 4 确认到 5。随后原编号取回同一回执，进度仍为 5。

打开 `target-check-before.json` 区分回执状态和当前订阅进度，再用 `client.log` 对照已确认进度与配置内容。每轮的 `backup.json` 记录该轮备份点和两套数据库的身份。 [两轮实测](CURRENT_STATE.md#config-plan102--2026-12-05)

#### 比较批量核对的查询次数

让 `$checkpointDir` 指向上面第一轮生成的合成备份目录，其中保留 `config-rollback-v3.sql`、`backup.json` 和 `target-batch-mixed-input.json`。把 `$baselineJar` 和 `$candidateJar` 分别设为旧版和新版普通服务端 JAR 的路径。旧版也可从 Plan103 的 `packaged-jars` 下载。 [Plan103 构建](https://github.com/MyKr-YSteinsK/config-center/actions/runs/47529073723)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/rollback_batch_benchmark.py `
  --checkpoint $checkpointDir --before $baselineJar --after $candidateJar
```

夹具新建独立 MySQL，从合成备份恢复并报告 10、100、1,000 条的三次计时和查询数。每一组比较两份 JAR 的完整报告，另核对六张表的内容。`measurements.json` 与各组的输入和报告位于 `docs/delete/Config-Plan104/` 的本次目录。 [实测数据](CURRENT_STATE.md#config-plan104--2026-12-05)

在同一命令后加 `--distinct-objects`，可比较同一应用环境中的不同配置键，以及各自属于不同应用的配置。两组都用不同编号，每个配置都有可读的当前第 2 版和目标第 1 版。结果位于 `docs/delete/Config-Plan105/` 下本次生成的目录。交换两个 JAR 的参数位置可复测运行顺序的影响，各包的 SHA-256 记录在 `measurements.json` 中。 [全不同对象实测](CURRENT_STATE.md#config-plan105--2026-12-05)

#### 在批量核对期间提交一次回滚

用同一套 JDK、Python 和 MySQL 命令，从仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/rollback_batch_snapshot.py`。夹具启动独立空库和服务端 JAR，用合成请求写入两个应用环境。测试连接锁住开关历史表，并从数据库进程列表确认批量核对停在第二条。随后服务端通过 HTTP 提交另一个应用环境的带编号回滚。 [MySQL 表锁](https://dev.mysql.com/doc/refman/8.0/en/lock-tables.html)

先看 `commit-while-waiting.json` 确认 HTTP 返回 200、独立 SQL 读到第 3 版且核对连接仍在等待。再比较 `before.json`、`overlap.json` 和 `fresh.json`。交错运行的报告与写入前一致，重新运行才读到新回执、历史和订阅进度。 [并发实测](CURRENT_STATE.md#config-plan105--2026-12-05)

#### 从空库演示备份恢复与并发核对

构建服务端 JAR，确认 PATH 中有 JDK 17、Python 3.11+、`mysql`、`mysqld`、`mysqldump` 和 `mysqladmin`。从仓库根运行。夹具自建两个隔离 MySQL，用合成数据完成备份和恢复后，在恢复库运行同一套并发核对。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/rollback_batch_snapshot.py --restore-demo
```

出现 `PASS` 后，按面试页的顺序打开 `Evidence:` 目录中的报告。`rows-before.json` 和 `rows-after.json` 保留恢复库的六张表，`identity.json` 记录两套实例和所用 JAR，终端会验证测试端口已关闭。 [演示讲稿](INTERVIEW.md#演示从旧备份恢复时怎样核对回滚)

GitHub Actions 的 `mysql-rollback-snapshot (concurrent-write)` 用同次构建的 JAR 和该任务自己的两套空 MySQL 服务复跑。只读核对使用拥有 SELECT 权限的独立账号。运行结束可下载 `mysql-rollback-snapshot-concurrent-write-reports`。先看 `rollback-batch-snapshot.log` 找到停在哪一步，再看已生成的 `backup-replay.json`、`before.json`、`commit-while-waiting.json`、`overlap.json` 或 `fresh.json`。如果停在锁表，打开 `history-lock.log` 查 MySQL 的原始错误。归档只收录合成报告和日志。失败时附两套 MySQL 服务日志。 [CI 配置](../../.github/workflows/ci.yml)

### 配置读取与去重同时故障

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-recovery-orders`。与 CI 的 `export-recovery` 作业一样，两组共用一台临时 H2 服务，分别使用自己的应用、模拟写入密钥、Java 导出进程、缓存目录和故障代理。两组都结束后再次读回第一组的配置、历史、订阅进度和缓存，核对与第二组启动前一致。 [Plan112 对照](CURRENT_STATE.md#config-plan112--2026-12-06)

改用 `--scenario export-flag-first` 或 `--scenario export-config-first` 可分别启动独立 H2 服务调查某个恢复顺序。每组代理让配置列表和去重判断返回 503，Watch 通知仍会送达。夹具核对故障期的旧缓存和确认游标、只恢复一项时的输出，以及两项都恢复后自动用上最新设置。最后再改一次上限，确认同一进程继续收到更新。合跑时 `server.log` 在 `Logs:` 指向的目录内，两个 `client-export.log` 在各自的场景子目录内。CI 失败时可以从 `export-recovery-logs` 一起下载。 [Plan79 实测](CURRENT_STATE.md#config-plan79--2026-12-04)

### 导出接收端提前关闭

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-closed-output`。夹具收到首批后关闭标准输出的读取端，再送入第二批。保持标准输入打开，检查退出码 1、标准错误中的 `ERROR: could not write export output`，以及隔离服务的 Watch 等待位归零。 [Plan75 实测](CURRENT_STATE.md#config-plan75--2026-12-04)

改用 `--scenario export-output-handling` 会像 CI 一样先核对有效与无效批次混合的文件，再验证输出管道关闭。两项用同一服务的不同应用和各自的缓存。共享的服务日志和两个场景子目录都在 `target/standalone-cli-*/`，失败日志可从 `standalone-cli-logs` 取回。 [合跑对照](CURRENT_STATE.md#config-plan118--2026-12-06)

### 导出时 Watch 收到 500

在仓库根先用 `./mvnw -q -B clean verify` 构建客户端 JAR，再用 `./mvnw -q -B -pl config-center-server -Dtest=ConfigWatchExport500Scenario test` 单独运行专项。Windows 用 `.\mvnw.cmd`，并把 `-Dtest=ConfigWatchExport500Scenario` 放入引号。测试启动独立的 H2 和真实 Java 导出进程。短故障用例核对 500 的响应和服务日志、故障时导出使用的版本、解除故障后自动补读，以及后续更新。 [Plan69 实测](CURRENT_STATE.md#config-plan69--2026-12-03)

CI 的 `watch-recovery-and-capacity` 使用这条专项命令和同次构建的客户端 JAR。`watch-export-500-surefire` 保存两个用例的报告。失败时可从 `watch-export-500-logs` 找到客户端与重启日志。 [原专项验收](CURRENT_STATE.md#config-plan111--2026-12-06)

持续故障用例将恢复窗口设为 3 秒，保持故障到进程自行退出。它核对退出码、原缓存和终止摘要中的 `lastHttpTraceId`，随后解除故障，用原缓存重启并核对已经保存的新值。原进程和重启的日志位于服务端模块的 `target/watch-export-500-*/`。 [Plan70 实测](CURRENT_STATE.md#config-plan70--2026-12-03)

### 浏览器和 CLI 同时跨服务重启

使用 [重启演练](DEMO.md#重启服务后继续导出) 的两种模式。夹具先保存、更新并回滚到 v3，确认导出客户端正在等待变更，再结束本轮 Java 服务进程。浏览器和导出客户端均保留到最后一次保存。重启时服务用原 HTTP 端口，CLI 实验的恢复窗口为 120 秒。

从命令输出的 `Evidence` 进入本轮目录。H2 输出在 `docs/delete/Config-Plan121/h2-export-*/`，MySQL 输出沿用 `docs/delete/Config-Plan63/mysql-export-*/`。用 `history-offline.png` 看断线时的旧对照，`history-recovered.png` 和 `history-next-save.png` 分别记录恢复和下一次保存。`exporter/client-export.log` 可对上订阅进度、使用的上限和实际批次结果。MySQL 路径另外写出重启前、中、后及最后一次保存后的 SQL 与 HTTP 快照。 [本轮对照](CURRENT_STATE.md#config-plan121--2026-12-07)

### MySQL 服务重启

构建两个 JAR 后，用 JDK 17、Python 3.11+ 和 PATH 中的 `mysqld`、`mysql`、`mysqladmin` 运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_restart.py`。脚本自建独立 loopback MySQL 和专用非 root 账户。它只重启应用 JVM，并用原地址接回同一个 CLI。CI 运行同一场景，使用 MySQL 作业的专用测试实例。

验收先确认整组 revision 5，在下一轮 Watch 已登记时直接停止测试应用进程，等待 CLI 报告实际断连。重启后核对两项当前值、历史和数据库版本，等待 CLI 用条件 GET 收到 HTTP 304，然后保存一次并确认 revision 6。夹具使用 10 秒 Watch 和 120 秒恢复窗口给两个 JVM 的启动和检查留出时间。应用默认恢复窗口见下节。日志和快照位于 `docs/delete/Config-Plan50/` 下本次生成的目录。 [同编号对照](CURRENT_STATE.md#config-plan53--2026-12-03)

### MySQL 较早备份恢复

在 Windows 构建两个 JAR 后，准备 JDK 17、Python 3.11+ 及 PATH 中的 `mysqld`、`mysql`、`mysqladmin` 和 `mysqldump`，运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_restore.py`。夹具先从独立源库取 revision 2 的备份，在另一个空库导入。两套实例通过专用账号、端口和服务器 UUID 核对，原库保留到验收结束。CI 使用 MySQL 作业内的两套隔离实例执行同一检查。

保持同一个 CLI，先确认源库的 revision 4，再将原服务地址切到恢复库。夹具用 10 秒 Watch 和 120 秒恢复窗口，等待旧游标观察到 revision 2，再检查两项缓存和重新订阅。向恢复库保存一次后，CLI 在确认 revision 3 时退出。 [Watch 验收](CURRENT_STATE.md#config-plan51--2026-12-03)

随后重发三个原编号。备份里的通知模式编号应返回 v1 的回执，当前值仍为 v2。备份后保存的两个编号在恢复库都缺失。通知模式的原请求应因版本不同返回 409，批量上限的原请求应保存为 v2 并生成新回执。再次重发批量上限编号应返回这份新回执。对照每阶段的当前值、历史、revision 和回执，确认恢复库只新增一笔保存，源库记录完整保留。 [编号重试验收](CURRENT_STATE.md#config-plan52--2026-12-03)

两库都到 revision 4 后，源库的通知模式为 `compact`，恢复库为 `quiet`。夹具先通过本机代理验证短故障。前两轮请求走源库，第 3 轮首次 Watch 请求收到一次受控 503，代理在内部重试前切到前一个场景仍在运行的恢复服务。重试和下一轮空等都收到相同的 revision。对照代理记录，CLI 只在有重试的一轮补读一次，并缓存 `quiet`。恢复服务的日志在本次目录的 `restored-server.log`，短故障的客户端和请求记录在 `short-retry/`。 [短故障验收](CURRENT_STATE.md#config-plan54--2026-12-03) · [服务复用对照](CURRENT_STATE.md#config-plan117--2026-12-06)

短故障结束时会停止前一场景使用的恢复服务。随后在 Watch 等待时直接停止源库测试应用进程，以真实连接中断验证另一种等值切换。在原 HTTP 地址启动连接恢复库的服务后，CLI 应补读一次列表、缓存 `quiet` 并继续从 4 等待。下一轮空等只轮询，再保存一笔后应确认 revision 5。SQL 备份、HTTP 响应、快照和日志写入 `docs/delete/Config-Plan54/` 下的本次目录。 [同编号恢复验收](CURRENT_STATE.md#config-plan53--2026-12-03)

### 如何读懂进度和时间

- `Invalid --demo.baseUrl` 提示检查地址协议、主机和端口。已有地址被拒绝连接时，先确认服务已启动，再核对端口。主机名无法解析时，核对 `--demo.baseUrl` 的主机名。
- `Export status` 说明暂时不可达、配置缺失、上限不可用或已恢复，并显示实际沿用或采用的版本与上限。新启导出只有旧缓存时先等服务确认。每批实际生效的版本看 `Export result`。 [实测与日志](#导出状态和实际批次)
- Watch 因 HTTP 或协议错误终止时，`failureStage=initial-fetch` 表示首次读配置失败，`watch-poll` 表示长轮询失败，`watch-refresh` 表示收到观察后的配置补读失败。该字段定位客户端请求阶段。仅凭摘要里的 `429` 无法区分服务端普通限流与 Watch 等待位已满。
- `observedRevision` 是 Watch 的观察值。长轮询超时时返回的是注册时的 revision。`confirmedCursor` 是在该观察之后成功读取所覆盖的下界。列表可能已经包含更晚的写入，下轮仍从确认的观察值追赶。
- `source=http-200` 表示读取成功。`source=etag-304` 表示服务端验证了这次发送的具体 ETag，客户端可采用对应缓存。`source=stale-cache` 表示瞬时失败后暂用旧值，待同步的观察仍保留。`cacheHit` 包括两类缓存使用，`etag304` 只计验证成功。
- `HTTP_200_PROTOCOL_ERROR: CONFIG_ROW_TYPE` 表示配置列表含非对象元素。在线响应和缓存内容都用同一校验。Watch 补读遇到该错误时报告 `watch-refresh`，终止时的 `confirmedCursor` 表示上一次有效读取确认的游标。
- 初次订阅一律从 0 开始。首个有效 Watch 观察后，再读取或验证一次列表，包括 revision 0 的空库。已同步后的较小观察值也会先读取，再采用较小的游标。轮询经 HTTP 内部重试成功，或 CLI 报告可恢复的轮询错误后收到下一次有效结果时，即使编号相同也补读一次。有变化用 200 更新，有效的 304 继续使用现有缓存。轮询首次就成功且编号相同时，CLI 继续等待后续变更。
- `demo.watch.rounds` 默认 5。有效观察和所需读取都成功后才完成一轮。临时故障共享同一个恢复窗口，窗口自第一次可恢复失败起按单调时间计。`recoveryTimeoutSeconds` 默认为 30，`recoveryRetryIntervalMs` 默认为 1000。临近截止时，最后一次等待缩短为剩余时间。已观察待同步的更新会直接重试列表。Watch 暂不可达时会用已确认游标继续观察。
- 恢复窗口用尽时，`failure=` 显示最后一次失败。它显示 `CIRCUIT_OPEN` 时，`lastRequestFailure` 补充本轮已有的实际请求失败记录。如果最后一次失败没有追踪号，且同一段恢复中最近一次 HTTP 失败有号，可用 `lastHttpTraceId` 查询对应的服务端日志。一次成功的 Watch 轮次会清除这两项记录。 [排查说明](#怎样判断最后一次请求为什么失败)
- 连接失败、读超时、HTTP 200 正文传输中断、5xx 和半开前的断路器拒绝可在窗口内恢复。4xx（含 429）、不合规的 304 和完整送达的无效响应是终止错误。调度到期后，已进入 `getWithRetry` 的请求可完成最多三次内部尝试。有效读取可以确认，线程取消时保留中断并停止后续调用及确认。连接与读取超时沿用各自的传输设置，持续输送字节的响应可能超过本次测得的时长。

### 多键更新与断线补读

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/watch_multi_key_recovery.py`。默认使用隔离 H2。加 `--mysql` 可用 PATH 上的 `mysqld`、`mysql`、`mysqladmin` 启动一套独立空库，另外核对当前行、历史和命名空间进度的 SQL 读回。

同一个 CLI 确认进度 2 后，本机代理暂时关闭其 Watch 连接，同时向服务保存三笔，涉及两个键。恢复时 Watch 先看到进度 5。夹具暂缓列表请求，在列表发送给服务前再保存一笔。随后列表返回进度 6 时的两个值，CLI 先确认 5，再从 5 订阅，以匹配新缓存的 HTTP 304 确认 6。

从 `Evidence:` 进入 `target/watch-multi-key-*/`，对照 `client.log`、`requests.json`、`state.json` 和前后缓存。断开的请求没有 HTTP 状态。CI 的 `cli-recovery` 执行 H2 路径，失败材料在 `standalone-cli-logs`。 [本机验收](CURRENT_STATE.md#config-plan137--2026-12-07)

### 响应正文中断

构建 CLI JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/cli_response_body.py`。夹具在本机随机端口发送分块截断、少于 `Content-Length` 的正文和完整的错误 JSON，记录实际请求顺序与缓存。两种传输中断均应重试并完成同步。列表补读连续三次被截断时，CLI 先保留旧缓存和游标，随后直接补读配置。完整的错误 JSON 在轮询或补读阶段报协议错误。被截断的 429 仍为终止错误。日志和请求记录位于 `docs/delete/Config-Plan55/` 下本次生成的目录。 [实测验收](CURRENT_STATE.md#config-plan55--2026-12-03)

### 无报错切库与定期核对

先用 Java 17 和 Maven Wrapper 打包两个模块，确认 `mysqld`、`mysql`、`mysqladmin`、`mysqldump` 在 PATH 上。在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_silent_switch.py`。脚本创建两套同机独立的 `config_center_it`，将合成备份导入空的目标库。两个服务共用 CLI 所见的 loopback 入口，代理在指定轮切换到已就绪的目标服务。切换前后所有 Watch 请求都成功。

每轮试验固定八次无变更等待，等待参数为 2 秒。三组独立的测试探针分别每隔 1、2、4 次无变更结果做一次实际条件读取，并各自保存内容标签。读取次数包含切换前的定期核对。发现时间从代理切换到首次读完新内容计算。最后一轮向恢复库写一次，检查 CLI 能继续确认新编号。原始日志、备份、HTTP 序列、SQL 对照和 `summary.json` 位于 `docs/delete/Config-Plan56/` 下本次生成的目录。 [实测验收](CURRENT_STATE.md#config-plan56--2026-12-03)

在订阅或导出命令末尾加 `--demo.watch.recheckOnIdle=true` 即可开启定期核对。连续两次正常空等后补读一次列表。正常更新或恢复完成的读取也从头计数。核对失败时沿用原轮次等待恢复，临时使用上次的配置。每次核对都会增加一次列表请求，哪怕标签相同、服务端只回 304。

在上述夹具命令后加 `--check-cli` 可验收开关。默认组在切换后的两次空等中应保持旧缓存。开启组先用同库 304 核对，再在两库同为 revision 4 时用上限 12 取代原上限 20。这批 15 条数据实际导出 15 → 12 条。夹具会在下一次核对时主动关闭本机列表连接，恢复后直接重读列表。最后在恢复库保存一次，导出应调整为 8 条。MySQL 在退出时关闭，日志与独立 SQL 对照留在 `docs/delete/Config-Plan57/`。 [实测验收](CURRENT_STATE.md#config-plan57--2026-12-03)

### 多客户端核对开销

沿用上节的本机 JDK、打包文件和 MySQL 命令，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_recheck_load.py`。夹具用两套独立 MySQL 和 64 项合成配置，以 4、8 个实包 CLI 对照关闭及开启，按两种顺序各跑一对。只想检查环境时可加 `--smoke`，以两个客户端和两次保存运行同一路径。

每轮先量四次空等中的列表请求，再在第二次空等回包时并行发起保存。日志记录实际重叠的核对请求、保存响应和最后一个客户端使用新编号的时间。最后切到已具有相同变更编号的恢复库，以客户端发出下一次 Watch 的时刻确认它已读到新内容。代理统一放行各轮 Watch，监听队列设为 32，Watch 超时参数设为 1 秒。测试服务关闭限流。原始 HTTP 时间、SQL、CLI 日志和汇总保存在 `docs/delete/Config-Plan58/` 下该轮目录。 [多客户端实测](CURRENT_STATE.md#config-plan58--2026-12-03)

### 默认限流下的订阅

使用同一组实包与本机 MySQL 命令，从仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_default_limits.py`。两组各启动五个 CLI，保留包内 10 秒等待和服务端默认限流。代理分开启动时的首次列表与首次补读。分别记录正常空等、额外一个同来源列表读取和下一次保存后的确认。

用 CLI 的追踪号可在服务端 DEBUG 日志区分两种 429。普通频率拒绝记录 `Rate limit rejected request`，对应 `config_center_rate_limit_blocked`。等待位拒绝记录 `Watch waiting limit rejected request`，对应 `config_center_watch_rejected`。夹具另用原有 Watch HTTP 入口检查同来源的短突发与默认命名空间等待位。等待位阶段用 60 秒参数维持已登记请求。每个阶段各用正常保存检查通知并独立查询 MySQL。日志、指标与请求对照保存在 `docs/delete/Config-Plan59/`。 [实测验收](CURRENT_STATE.md#config-plan59--2026-12-03)

### 多个客户端同时重连

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/watch_group_recovery.py`。每组各启动一个空 H2 服务和五个 CLI，共用同一个 loopback 代理。保留服务端默认限流与等待位上限，演练用 3 秒 Watch。代理确认五个客户端都遇到连接中断后放行，期间保存两个键。

| 场景 | 普通列表读取 | 让五个客户端补读 |
| --- | ---: | --- |
| 仅客户端 | 0 | 同时放行 |
| 同时补读 | 2 | 同时放行 |
| 错峰补读 | 2 | 放前三个，收到响应后等 500 毫秒，再放后两个 |

从夹具发起本批请求开始计时。当客户端发出携带新游标的下一次 Watch 时，记为已确认最新配置。成功的客户端还要核对两个新值和退出码。收到 429 的客户端保留旧缓存，追踪号应对应普通频率限流。额度随时间补充，同时放行时的实际 429 数量取决于到达时刻。各组最终的等待请求和等待命名空间均需归零。

`Evidence:` 下的 `requests.json`、`disconnects.json` 和 `result.json` 可对照请求、追踪号、逐客户端确认耗时、两批实测间隔及指标。CI 在 `watch-recovery-and-capacity` 执行，失败日志在 `watch-capacity-and-startup-logs`。 [本机验收](CURRENT_STATE.md#config-plan139--2026-12-07)

### 同时启动与保存后的 429

沿用同一组打包和本机 MySQL 工具，从仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_rate_limit_hints.py`。夹具先把六个新 CLI 的首次读请求同时放行，再将五个真实的首次补读与一个普通读取放在同一批请求里，最后在五个 Watch 已登记时保存一次并让 CLI 立即继续轮询。服务端沿用默认限流，CLI 请求 10 秒等待。加 `--baseline` 可以核对 Plan59 的旧客户端输出。

新提示在 `Watch ended` 后面单独显示。首次读取被拒时，等额度恢复后可逐个启动客户端。收到 Watch 回包后的读取被拒时，重启以核对当前配置。继续等待时被拒，可以从终止摘要的追踪号核对是请求太密还是等待位已满。若保存后刚刚通过列表读取确认，新游标和磁盘缓存可以说明退出前已经读到哪一版。原始请求和 SQL 对照位于 `docs/delete/Config-Plan60/`。 [实测验收](CURRENT_STATE.md#config-plan60--2026-12-03)

### 429 后手动恢复

从终止摘要取追踪号，核对服务端是请求频率拒绝还是等待位已满。前者等流量缓下来，后者等现有请求超时或收到通知，释放等待位。使用相同服务地址、`app`、`env` 和用户目录重启命令行，以便读到原缓存。首次读取可能是确认已有缓存的 304，也可能是带回当前内容的 200。订阅从 0 重新确认，下一轮使用刚确认的变更编号。导出时可核对 `Export policy` 的版本和上限，再提交待处理的批次。

在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/mysql_watch_manual_restart.py` 可用隔离 MySQL 验证这两条路径。夹具使用默认请求频率限制，将测试命名空间的等待位设为 1 以独立触发容量拒绝。每组从一次真实 429 退出开始，用原缓存启动新进程，最后保存一次并核对导出的记录及数据库。请求序列、追踪号、缓存和 SQL 位于 `docs/delete/Config-Plan61/`。 [实测验收](CURRENT_STATE.md#config-plan61--2026-12-03)

### 只重启被限流的客户端

同一批客户端中只有部分退出时，让仍在订阅的进程继续运行。用追踪号确认是请求频率限制，并等额度恢复。只重启退出的进程，沿用相同服务地址、`app`、`env` 和用户目录。核对首次读取是否带回当前值，再看它们能否继续订阅，并与一直在线的客户端确认相同的进度。

构建两个 JAR 后，在仓库根运行 `python -X utf8 -B config-center-server/src/test/fixtures/watch_group_restart.py`。测试额度容量为 5，每秒补充 1 次。第一次保存唤醒五个客户端，两个普通读取先占用额度，两个客户端在补读时收到真实 429 并退出。第二次保存发生在这两个客户端重新请求当前值、另外三个仍在等更新时。

加 `--mysql` 可用新建的隔离 MySQL 同时核对配置、历史和命名空间进度。CI 在 `cli-recovery` 跑 H2 版。运行输出 `Evidence:` 所指的 `result.json`、`requests.json` 和子目录日志记录原进程、重启后的进程、请求、缓存及等待位。 [实测验收](CURRENT_STATE.md#config-plan140--2026-12-07)

同一演练还给五个导出进程送入 `input.jsonl`。两个重启进程在等待首次读取时收到输入，确认新版之后才产出结果。五份 `exports/cli-*.jsonl` 各有三行，使用第 3 版上限，按输入顺序分别输出 30、30、7 条。夹具复用文件导出脚本的结果提取，将原进程和重启进程实际生成的结果写入文件。 [现场讲解](INTERVIEW.md#演示限流恢复后的五份导出) · [实测验收](CURRENT_STATE.md#config-plan141--2026-12-08)

## Config-Plan03 实包复现

在第一个终端运行 `clean verify`，用 JDK 17 启动本轮 JAR。H2 适合从空库快速复现。已准备独占测试库时，按 README 设置 MySQL 连接、非 root 账户和 `CONFIG_CENTER_API_KEY`，把 `local` 改为 `mysql`。本轮实测使用后者。

```powershell
.\mvnw.cmd -q -B clean verify
Get-FileHash config-center-server/target/config-center-server-1.0.0.jar -Algorithm SHA256
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=local --server.address=127.0.0.1 --rate-limit.enabled=false
```

第二个终端从同一仓库执行，使用新启动的合成演示库。`local` 默认为 `kr-dev-key`；MySQL 使用启动服务时传入的 key。以下两个 rollback 的返回版本都是 3。读回的历史最新项为 v1 的快照，原因含完整的 500 个「文」。再次针对同一数据执行会继续追加新版本。

```powershell
$base = 'http://127.0.0.1:8080'
$key = if ($env:CONFIG_CENTER_API_KEY) { $env:CONFIG_CENTER_API_KEY } else { 'kr-dev-key' }
function Write-Demo($path, $fields) {
    $body = @{ app='demo-app'; env='dev' } + $fields
    Invoke-RestMethod -Method Post -Uri "$base/api/$path" -Headers @{'X-API-Key'=$key} -ContentType 'application/json; charset=utf-8' -Body ($body | ConvertTo-Json -Compress)
}
foreach ($v in 1,2) {
    (Write-Demo 'configs' @{key='sample'; value="$v"}).data.version
    (Write-Demo 'features' @{name='new-checkout'; enabled=($v -eq 1); rolloutPercentage=0; allowlist=@('a+b')}).data.version
}
$reason = '文' * 500
(Write-Demo 'configs/rollback' @{key='sample'; targetVersion=1; reason=$reason}).data.version
(Write-Demo 'features/rollback' @{name='new-checkout'; targetVersion=1; reason=$reason}).data.version
foreach ($path in 'configs/history?app=demo-app&env=dev&key=sample','features/history?app=demo-app&env=dev&name=new-checkout') {
    $rows = (Invoke-RestMethod "$base/api/$path").data
    ($rows.version -join ',')                  # 3,2,1
    $rows[0].reason -ceq "rollback-to=1, $reason"  # True
}
curl.exe -si -H 'If-None-Match: *' -H 'X-Trace-Id: plan03' "$base/api/configs?app=demo-app&env=dev"
curl.exe -si -H 'If-None-Match: *' -H 'X-Trace-Id: plan03' "$base/api/configs?app=empty&env=test"
(Invoke-RestMethod "$base/api/features/evaluate?app=demo-app&env=dev&name=new-checkout&userId=a%2Bb").data
$demoCache = (New-Item -ItemType Directory -Force "docs/delete/cli-$([guid]::NewGuid())").FullName
1..2 | ForEach-Object {
    .\mvnw.cmd -q -B -pl config-center-client spring-boot:run "-Dspring-boot.run.jvmArguments=-Duser.home=`"$demoCache`"" '-Dspring-boot.run.arguments=--demo.baseUrl=http://127.0.0.1:8080 --demo.watch.enabled=false --demo.userId=a+b'
}
```

两次 curl 应看到 304、ETag、`X-Trace-Id: plan03` 和空响应体。直接请求及两次 CLI 均应返回 `userId=a+b`、`enabled=true`、`bucket=-1`；CLI 第二次配置读取应显示 `cacheHit=1, etag304=1`。

## V3 升级与构建回退

本节记录 Plan03 在 V3 上验证过的旧构建回退。要重现该历史结论，从 `1060563` 的源码运行下面的测试，并使用独占的 `config_center_it`。现行测试会在验证 V3 后继续迁移到 V4。V4 构建回退见 [V4 恢复步骤](#合成演练和失败恢复)。主 Compose 实例不参与。

```powershell
.\mvnw.cmd -q -B -Pmysql-it verify
Get-Content config-center-server/target/failsafe-reports/com.example.configcenter.Mysql*IT.txt
```

新库从 V1 顺序迁移至 V3。旧 V2 库只新增 V3，将两列历史原因扩为 `VARCHAR(600) NULL`。测试在迁移前后对照全部既有业务行、索引键及唯一性、V1/V2 的脚本名与校验和，检查再次 migrate 为 0，随后 Hibernate 启动校验并执行满长回滚。在需保留数据的环境升级前，先保存可恢复的私有备份。

**只回退应用构建。** 在同一专用 MySQL 上，用新 JAR 跑过上一节冒烟并停止新服务后，保留 V3 结构、连接、授权和数据。以下命令从实际审查基线重建旧 JAR，输出位于本机待清理区。

```powershell
$old = (New-Item -ItemType Directory -Force "docs/delete/base-$([guid]::NewGuid())").FullName
git archive --format=zip -o "$old/src.zip" b546f7b6e402c2de4c3ad82323a592f509770505 -- .mvn mvnw.cmd pom.xml config-center-server config-center-client
Expand-Archive -LiteralPath "$old/src.zip" -DestinationPath "$old/src"
Push-Location "$old/src"
try { .\mvnw.cmd -q -B -DskipTests package } finally { Pop-Location }
java -jar "$old/src/config-center-server/target/config-center-server-1.0.0.jar" --spring.profiles.active=mysql --server.address=127.0.0.1
```

旧包在本机 MySQL 8.0.46 上记录 schema 3 高于内置迁移 2 的警告，Flyway 与 Hibernate 随后完成启动。两个 history GET 均读到 `3,2,1` 及完整原因。再用两个 `Write-Demo` rollback 提交满长原因，均生成业务版本 v4。此结论限 `b546f7b` 与 V3 schema。切回该构建也会恢复旧条件请求行为，旧 CLI 仍有查询编码缺陷。若必须恢复 V2 数据库，在独立实例还原升级前备份并核对数据。直接缩列可能破坏 V3 已写入的长原因。

## 换机和排障

1. 从 `MyKr-YSteinsK/config-center` 检出 `master`，核对 GitHub 账号与上游，先完成 H2 快测。
2. 按需以密码管理器恢复私有配置，同时保留已有 `.env`。只有需要旧持久数据时才恢复私有数据库备份。代码、迁移与私有运行状态通过各自的渠道恢复。
3. Maven Wrapper 下载失败时先区分用户缓存可写性、网络和仓库依赖解析。历史 Windows 环境发生过 JUnit 临时目录清理失败。遇到同类错误可在当前终端给测试 JVM 设置 `-Djava.io.tmpdir=<已创建的仓库内临时目录>`，并确认该路径被 Git 忽略。
4. Docker 报 `dockerDesktopLinuxEngine` 管道不可用时先核实引擎是否运行。Compose 配置能解析只说明配置语法通过，实际启动、恢复和保卷重启应查看对应运行结果。
5. GitHub 推送使用本机凭证管理器，提交身份与认证账号分别检查。TLS 故障先诊断本机传输与认证设置，保留证书校验。
6. Windows 上 Maven 清理报 JAR 被占用时，确认 PID 对应本次演练启动的进程并正常停止。脚本可从 `java.home` 定位实际 JDK 的 `bin/java.exe`，便于退出时关闭启动的 JVM。
