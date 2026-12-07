# 保存、回滚和导出

希望用一条命令演示保存、断线重试和分批开放时，可从 [三分钟面试演示](INTERVIEW.md) 开始。

这条本地演示用同一个 Java 导出进程处理同一批 15 条记录。它读取 `demo-app / dev` 的 `export.limit`。保存调高上限后，导出记录增加。回滚恢复原上限，历史页记录了第三次写入。

| 步骤 | 当前配置 | 同一批数据导出 |
| --- | --- | ---: |
| 创建 | v1，最多 10 条 | 10 条 |
| 保存更大的值 | v2，最多 20 条 | 15 条 |
| 恢复 v1 的值 | v3，最多 10 条 | 10 条 |

## 1. 启动服务

准备 JDK 17、PowerShell 和一个浏览器。以下三个终端都在仓库根目录。终端一先构建，再启动只在本机 18080 端口运行的 H2 演示服务。第一次构建需要下载 Maven 与依赖。演示进程使用单独的写入密钥和内存数据库。

```powershell
.\mvnw.cmd -q -B -DskipTests package
java -jar config-center-server/target/config-center-server-1.0.0.jar `
  --spring.config.location=classpath:/ --spring.profiles.active=local `
  --server.address=127.0.0.1 --server.port=18080 --rate-limit.enabled=false `
  '--security.api-keys[0].key=interview-demo-only' `
  '--security.api-keys[0].app=demo-app' '--security.api-keys[0].env=dev'
```

等到终端一显示服务已启动。演示使用新启动的空库。重新演示时先停止本轮服务，再启动一次。

## 2. 创建导出上限

在终端二运行整段命令。先确认连上的是空的 H2 演示库，再写入配置。成功时显示 `UP`、配置版本 1 和值 10。保留这个终端，后续保存会使用相同的配置身份。

```powershell
$base = 'http://127.0.0.1:18080'
$health = Invoke-RestMethod "$base/actuator/health" -ErrorAction Stop
if ($health.status -ne 'UP' -or $health.components.db.details.database -ne 'H2') {
  throw '请先启动第 1 步的 H2 演示服务，并核对端口。'
}
$existing = Invoke-RestMethod "$base/api/configs?app=demo-app&env=dev" -ErrorAction Stop
if ($existing.data.Count -ne 0) {
  throw '演示已有配置。请停止终端一中的 H2 演示服务，再启动一次。'
}
$health.status
$headers = @{ 'X-API-Key' = 'interview-demo-only' }
$identity = @{
  app = 'demo-app'
  env = 'dev'
  key = 'export.limit'
}

function Save-DemoConfig($path, $fields) {
  $body = ($identity + $fields) | ConvertTo-Json
  $result = Invoke-RestMethod -Method Post -Uri "$base$path" -Headers $headers `
    -ContentType 'application/json' -Body $body -ErrorAction Stop
  $result.data | Select-Object version, value
}

Save-DemoConfig '/api/configs' @{ value = '10'; reason = 'Start with ten records' }
```

## 3. 让导出进程接收变更

在终端三启动导出进程。它把演示缓存写到 `target` 下的新目录。

```powershell
$cache = Join-Path (Get-Location).Path "target/interview-client-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $cache -Force | Out-Null
java "-Duser.home=$cache" -jar config-center-client/target/config-center-client-1.0.0.jar `
  --spring.config.location=classpath:/ --demo.baseUrl=http://127.0.0.1:18080 `
  --demo.app=demo-app --demo.env=dev --demo.export.key=export.limit
```

看到 `Export policy` 中的版本 1 和上限 10 后，把下面一整行贴入终端三并按回车。结果里的 `ids` 是原顺序的前 10 条。接下来的两次导出也使用这同一行。

```json
["record-14","record-03","record-12","record-07","record-01","record-15","record-04","record-09","record-11","record-02","record-10","record-13","record-06","record-08","record-05"]
```

回到终端二保存 v2。终端三收到版本 2 后，再提交一次记录，结果有 15 条。

```powershell
Save-DemoConfig '/api/configs' @{ value = '20'; expectedVersion = 1; reason = 'Allow a larger batch' }
```

仍在终端二回滚到 v1 的值。终端三收到版本 3 后，再提交一次记录，结果恢复为 10 条。

```powershell
Save-DemoConfig '/api/configs/rollback' @{ targetVersion = 1; reason = 'Restore the original export limit' }
```

## 4. 查看历史

在终端二运行 `"$base/config-history/index.html"`，把输出的地址在浏览器打开。填写 **应用** `demo-app`、**环境** `dev`、**配置键** `export.limit`，点 **查询**。打开 **逐行差异**，可以看到从 v2 到当前 v3 删除值 `20`、增加值 `10`。历史里的 v3 带有回滚原因。再把 v1 设为起始版本，页面显示 **值相同，版本不同**。v1 和 v3 都是 10，两条记录对应两次不同的写入。 [打开 18080 端口的历史页](http://127.0.0.1:18080/config-history/index.html)

结束时在终端三按 Ctrl+Z 再按回车，在终端一按 Ctrl+C。下一次启动 H2 会重新得到空库。

## 从空库导出两份结果文件

准备 Python 3，按 [第 1 步](#1-启动服务) 启动新的 H2 演示服务。在第二个终端从仓库根目录运行下面一段。程序先检查空库，再把上限设为 3，用同一份含五条 ID 的文件导出第一版。结果和日志写入 `target` 下的本轮目录。

```powershell
$ErrorActionPreference = 'Stop'
$base = 'http://127.0.0.1:18080'
$headers = @{ 'X-API-Key' = 'interview-demo-only' }
$scope = 'app=demo-app&env=dev'
$empty = Invoke-RestMethod "$base/api/configs?$scope"
if ($empty.data.Count -ne 0) { throw 'Start a fresh H2 demo before running this walkthrough.' }

function Save-FileDemoLimit($fields) {
  $identity = @{ app = 'demo-app'; env = 'dev'; key = 'export.limit' }
  $body = ($identity + $fields) | ConvertTo-Json
  (Invoke-RestMethod -Method Post -Uri "$base/api/configs" -Headers $headers `
    -ContentType 'application/json' -Body $body).data | Select-Object version, value
}

$folder = Join-Path (Get-Location).Path "target/file-export-demo-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $folder | Out-Null
$batch = Join-Path $folder 'batch input.jsonl'
'["r-3","中文","r-1","é","r-2"]' | Set-Content -LiteralPath $batch -Encoding utf8

function Export-FileDemo($name) {
  $result = Join-Path $folder "$name.jsonl"
  $log = Join-Path $folder "$name.log"
  python -B config-center-client/scripts/export_jsonl.py --input $batch --output $result --log $log -- `
    java "-Dfile.encoding=UTF-8" "-Duser.home=$folder" -jar config-center-client/target/config-center-client-1.0.0.jar `
    --spring.config.location=classpath:/ "--demo.baseUrl=$base" `
    --demo.app=demo-app --demo.env=dev --demo.export.key=export.limit
  if ($LASTEXITCODE -ne 0) { throw "Export failed. See $log" }
  Get-Content -LiteralPath $result -Encoding utf8
}

Save-FileDemoLimit @{ value = '3'; reason = 'Start file export' }
Export-FileDemo 'before'
```

第一份 `before.jsonl` 显示版本 1，保留输入的前三条。保持服务运行，在同一个终端把上限调到 5，再用原输入生成 `after.jsonl`。

```powershell
Save-FileDemoLimit @{ value = '5'; expectedVersion = 1; reason = 'Raise file export limit' }
Export-FileDemo 'after'
(Invoke-RestMethod "$base/api/configs/history?$scope&key=export.limit").data |
  Select-Object version, value, reason
$folder
```

第二份文件显示版本 2，按原顺序包含五条。历史从新到旧显示 v2 的 5 和 v1 的 3，原因对应两次保存。现场可以并排打开两份结果，指出每份文件的版本、条数和保存原因。结束后在第一个终端按 Ctrl+C。 [实测记录](CURRENT_STATE.md#config-plan81--2026-12-04)

每次导出结束时看 `Export summary`。`Published` 表示这次的文件已经交付，后面会列出成功批次、错误批次和总批次。出现错误行号时，用它定位输入文件里的原行，再看结果文件同一行的 `error`。超过十条错误时，汇总会列出前十条的行号和其余条数。 [汇总与验收](RUNBOOK.md#读懂导出结束汇总)

## 导出失败后重跑

如果导出命令失败，先保留上一次成功的结果文件。在本次日志里找 `Watch ended`。如果 `failure` 显示 `CIRCUIT_OPEN`，程序当时已暂停发请求。本轮有实际请求失败时，同一行的 `lastRequestFailure` 会给出原因，例如连接被拒绝、服务回 503 或等不到完整响应。日志可能已有本次生成的部分结果。等服务恢复后，用同一份输入重跑原命令，程序会从第一批重新计算。退出码为 0 后再读取新文件。 [故障提示说明](RUNBOOK.md#怎样判断最后一次请求为什么失败)

一段恢复过程中，日志会合并连续相同的警告。看到 `Watch round … complete`，就可以核对已经读到的进度。看到 `Watch ended`，就可以查结束原因。两行里的 `suppressedRecoveryWarnings` 都表示本轮合并了多少条重复警告。

构建两个 JAR 后，在仓库根执行下面的演练。脚本自行准备临时 H2 和三批记录，依次补齐缺失上限、修正坏行，再用同一个输出路径验证断线后重跑。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/export_file_recovery.py
```

| 本次看到的线索 | 下一步与预期结果 |
| --- | --- |
| 已交付，三行都报 `export key missing` | 用命令里的应用和环境读取配置列表，核对 `--demo.export.key` 的精确名称。确认缺少后创建上限，用原输入重跑，三批均成功。 [创建上限](#2-创建导出上限) |
| 已交付，第 2 行提示输入格式错误 | 打开输入文件第 2 行，修复该行的 JSON 后重跑。演练中第 1、3 行逐字节保留，三批恢复正常。 |
| 交付失败，日志记录拒绝连接或订阅持续收到 503 | 保留旧文件。恢复原地址上的服务后，确认 `/actuator/health` 返回 `UP`，再执行原命令。失败均退出 1，重跑退出 0，顺序生成三批。 |

脚本打印的 `Logs` 目录保存缺配置结果、坏行输入和结果、断线前后的文件、各次终端摘要及共用诊断日志。结束后打开 `config-history.json`，可核对实际读回的当前值、两次保存原因和订阅进度。 [现场讲解顺序](INTERVIEW.md#从空库演示导出中断和恢复) · [证据位置](RUNBOOK.md#导出中断与整批重跑)

## 导出已成功但环境选错

`Published` 说明文件已交付。碰到条数不符合预期时，先看摘要里的 `Selected scope`，核对应用 `app`、环境 `env` 和配置键 `key`。在正在运行的本机服务上，按这三个值读取 `/api/configs/<key>?app=<app>&env=<env>`，再用日志里的 `Export policy` 和输出中的记录核对本次用到的上限。如果选错环境，先确认目标路径允许替换，再用正确环境和原输入执行一遍。平时分别指定两个环境的输出路径和诊断日志。 [按环境交付文件](RUNBOOK.md#按环境交付导出文件)

构建两个 JAR 后，在仓库根运行现有双环境演练。它在隔离 H2 中故意先选 `qa`，再改用 `dev`，两次使用同一份输入、缓存目录和结果路径。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/export_environments.py
```

| 选择的环境 | 汇总与文件内容 |
| --- | --- |
| `qa` | 摘要显示 `"env": "qa"`。退出 0，两批都成功。配置为 v1，每批前 4 条。 |
| `dev` | 摘要显示 `"env": "dev"`。退出 0，两批都成功。配置也为 v1，原结果路径换成每批前 2 条。 |

在脚本打印的 `Logs` 目录中，`scope-retry-evidence.json` 记录两次实际读取的请求与配置，`scope-qa-results.jsonl` 和 `scope-dev-results.jsonl` 保存两次结果。 [验收记录](CURRENT_STATE.md#config-plan128--2026-12-07)

## 自动检查

打包后可用浏览器夹具快速核对整条演示。Windows 已安装 Edge 时可选下面的命令。Python 与 Playwright 的安装见 README。运行结果显示每次 Watch 确认的版本和实际导出的 ID，回滚截图及日志在 `target/config-history-*/` 下。 [浏览器验收准备](../../README.md#browse-configuration-history)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/config_history_browser.py --walkthrough --browser msedge
```

## 重启服务后继续导出

页面和导出客户端都保持打开。脚本在导出客户端等待变更时停掉测试服务，在原端口启动新的服务进程。用两个 JAR、Python 和 Playwright 运行下面的 H2 命令，观察内存库清空时两端各自怎么提示。全部数据由脚本生成，测试完成后会关闭本轮进程。 [浏览器验收准备](../../README.md#browse-configuration-history)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/mysql_export_walkthrough.py --h2
```

PATH 上有 `mysqld`、`mysql` 和 `mysqladmin` 时，去掉 `--h2` 可用独立 MySQL 演练。脚本自行准备空测试库，并在重启应用时保留该库。两条命令都可加 `--browser msedge` 使用本机已安装的 Edge。

| 时点 | 历史页 | 导出客户端 |
| --- | --- | --- |
| 正常保存和回滚 | 三条历史，当前 v3。 | 同一批输入依次导出 10、15、10 条。 |
| 服务停机 | 重新查询同一配置，页面标出上次成功读取的对照，原来选中的版本和逐行差异还能看。 | 报告连接失败，沿用已确认的 v3，继续导出 10 条。 |
| H2 恢复 | 点击 **查询** 后显示该应用和环境下没有配置，旧对照清除。 | 订阅确认进度 0，报告上限配置缺失。已有进程仍按上一次可用的 v3 导出 10 条。 |
| MySQL 恢复 | 点击 **查询** 后重新读到 v3 和三条历史，包括回滚原因。 | HTTP 304 确认原配置，仍按 v3 导出 10 条。 |
| 再保存一次 | H2 显示新库的 v1，MySQL 显示 v4。 | 同一个进程读到新上限，按输入顺序导出前 8 条。 |

平时遇到断线，可以保留历史页，在本机服务健康后重新点 **查询**。CLI 的 `confirmedCursor` 描述订阅读到了哪里，`Export result` 中的版本说明本批到底用了哪一份上限。 [日志和截图位置](RUNBOOK.md#浏览器和-cli-同时跨服务重启)

## 看懂导出客户端的状态

脚本在本机启动一套临时 H2 和一个 Java 导出进程。进程启动后用同一批数据验证断线、重启后缺少上限、上限无效和恢复四种情况。准备两个 JAR 后，在仓库根运行。 [构建说明](../../README.md#prerequisites-and-build)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/export_limit_diagnostics.py
```

| 终端出现的状态 | 本批用了什么 |
| --- | --- |
| `configuration temporarily unavailable` | 服务暂时读不到，沿用第 3 版，上限 10。 |
| `export key missing` | 服务已返回空配置，仍用第 3 版，上限 10。 |
| `configuration version 1 has an invalid export limit` | 新库第 1 版的上限超过 `1..2147483647`，仍用第 3 版，上限 10。 |
| `configuration confirmed` | 读到可用的第 2 版，导出前 8 条。 |

启动后还没有可用上限时，服务返回缺失或无效的配置会让对应批次返回错误。只读到旧磁盘缓存时，首批继续等服务确认。每批实际使用的版本看 `Export result`，提示看 `Export status`。用文件导出时，前者进入结果文件，后者进入日志。 [验收和日志位置](RUNBOOK.md#导出状态和实际批次)

## 给部分用户开启导出去重

两位测试用户提交同一批含重复 ID 的记录。我们先保留原来的导出方式，再给名单里的用户开启去重，然后把普通用户的开放比例设为 50%，最后撤回。整个过程用同一个导出程序，每批最多导出 5 条。

### 准备一份可回滚的开关

按 [第 1 步](#1-启动服务) 启动一个新的 H2 空库。终端二运行下面的命令。它将导出上限设为 5，再保存一份关闭的开关作为回滚目标。开关配置中预先填入了 50% 和测试名单，关闭时两位用户都按原方式导出。

```powershell
$demoUrl = 'http://127.0.0.1:18080'
(Invoke-RestMethod "$demoUrl/actuator/health" -ErrorAction Stop).status
$demoHeaders = @{ 'X-API-Key' = 'interview-demo-only' }
$demoScope = @{ app = 'demo-app'; env = 'dev' }
$demoFlag = @{ name = 'export.deduplicate'; allowlist = @('qa+rollout') }

function Save-RolloutDemo($route, $fields) {
  $body = ($demoScope + $fields) | ConvertTo-Json
  (Invoke-RestMethod -Method Post -Uri "$demoUrl$route" -Headers $demoHeaders `
    -ContentType 'application/json' -Body $body -ErrorAction Stop).data
}

Save-RolloutDemo '/api/configs' @{ key = 'export.limit'; value = '5' } |
  Format-Table version, value
Save-RolloutDemo '/api/features' ($demoFlag + @{ enabled = $false; rolloutPercentage = 50 }) |
  Format-Table version, enabled, rolloutPercentage
```

在终端三启动导出程序，等待 `Export policy` 显示版本 1、上限 5。

```powershell
$cache = Join-Path (Get-Location).Path "target/interview-rollout-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $cache -Force | Out-Null
java "-Duser.home=$cache" -jar config-center-client/target/config-center-client-1.0.0.jar `
  --spring.config.location=classpath:/ --demo.baseUrl=http://127.0.0.1:18080 `
  --demo.app=demo-app --demo.env=dev --demo.export.key=export.limit `
  --demo.export.deduplicateFlag=export.deduplicate
```

把下面两行逐行贴入终端三，每行按一次回车。每次切换开关后都提交这两行，两个输入只有用户 ID 不同。

```jsonl
{"userId":"qa+rollout","ids":["record-14","record-14","record-03","record-12","record-03","record-07"]}
{"userId":"user-20","ids":["record-14","record-14","record-03","record-12","record-03","record-07"]}
```

### 先给名单里的用户开启

终端二把普通用户的开放比例设为 0%，开启总开关。保存成 v2 后，用同一导出程序提交上面两行，只有 `qa+rollout` 的输出去重。

```powershell
Save-RolloutDemo '/api/features' ($demoFlag + @{ enabled = $true; rolloutPercentage = 0; expectedVersion = 1 }) |
  Format-Table version, enabled, rolloutPercentage
```

### 将开放比例设为 50%

终端二把比例提高到 50%。保存成 v3 后再提交两行，`user-20` 也开始去重。结果的 `deduplication` 字段会说明名单命中或分桶结果。普通用户 `user-20` 对这个开关的分桶编号为 49，所以在编号 0 至 49 的开放范围内。

```powershell
Save-RolloutDemo '/api/features' ($demoFlag + @{ enabled = $true; rolloutPercentage = 50; expectedVersion = 2 }) |
  Format-Table version, enabled, rolloutPercentage
```

### 撤回并核对记录

终端二回滚到 v1 的关闭状态。导出程序仍在运行，再提交两行时，两位用户都恢复原输出。用终端二读取历史，最上面一条是 v4，动作是 `ROLLBACK`，下面依次是 v3、v2、v1。

```powershell
Save-RolloutDemo '/api/features/rollback' @{ name = 'export.deduplicate'; targetVersion = 1; reason = 'End the rollout demo' } |
  Format-Table version, enabled, rolloutPercentage
(Invoke-RestMethod "$demoUrl/api/features/history?app=demo-app&env=dev&name=export.deduplicate" -ErrorAction Stop).data |
  Format-Table version, action, enabled, rolloutPercentage, reason -Wrap
```

| 开关版本 | 名单里的 `qa+rollout` | 普通用户 `user-20` |
| --- | --- | --- |
| v1，关闭 | 5 条，保留重复项 | 5 条，保留重复项 |
| v2，名单，普通用户 0% | 4 条，已去重 | 5 条，保留重复项 |
| v3，名单，普通用户 50% | 4 条，已去重 | 4 条，已去重 |
| v4，撤回 | 5 条，保留重复项 | 5 条，保留重复项 |

5 条对应 `14, 14, 03, 12, 03`，4 条对应 `14, 03, 12, 07`，这里省略 `record-` 前缀。可以指着最后的 `07` 解释，程序先去重，再取最多 5 条，所以末尾的唯一记录也能保留下来。导出结果里的 `version` 始终为 1，指 `export.limit` 的版本。开关的四个版本在自己的历史里。

演示结束后，在终端三按 Ctrl+Z 再按回车，在终端一按 Ctrl+C。自动检查还验证了 50% 时编号 50 的用户仍保留重复项，以及评估暂时失败时的导出。 [自动检查](../../README.md#roll-out-export-deduplication)

## 保存成功但没收到回复

假设你把导出上限从 10 改到 20，发送请求后连接突然断了。当时只能确认没收到回信。这个演示会让测试代理等服务保存成功，再断开连接，重现这段过程。

准备 JDK 17 和 Python 3.11 或更新版本，先打包服务端和客户端。在仓库根目录运行下面的命令。脚本自行启动一套本机 H2 空库和一个 Java 导出进程，每次用同一批 15 条合成记录，结束后关闭进程。 [构建说明](../../README.md#prerequisites-and-build)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export
```

给这次保存留一个请求编号 `config-change-update`。保存已经成功时，只要服务还保有回执，用同一个编号和原请求内容重试，就能取回那次保存的结果。若要保存不同的内容，为那次新操作生成新编号。 [写入编号合同](WRITE_RECEIPTS.md)

| 操作 | 调用方收到的结果 | 当前上限与历史条数 | 实际导出 |
| --- | --- | --- | ---: |
| 创建初始配置 | v1，上限 10 | v1，10，1 条历史 | 10 条 |
| 带编号保存新上限，响应丢失 | 连接断开 | v2，20，2 条历史 | 15 条 |
| 用原编号和原内容重试 | v2，上限 20，返回已保存的结果 | v2，20，2 条历史 | 15 条 |
| 用过期版本另发一次保存 | HTTP 409，版本冲突 | v2，20，2 条历史 | 15 条 |
| 回滚到最初的上限 | v3，上限 10 | v3，10，3 条历史 | 10 条 |
| 再用原编号和原内容重试 | 仍返回 v2 的结果 | v3，10，3 条历史 | 10 条 |

在输出里先找 `Caller` 和 `Injector`。前者显示调用方断开，后者记录服务端已成功保存。再看 `replayed=true` 的两行，那里分别列出重试返回的版本、当前版本和历史。最后一次重试返回的是旧的 v2，导出仍使用当前 v3。这三条历史对应创建、带编号的保存和回滚。

要对照 MySQL 里的原回执和实际历史，可以打开另一轮从空库开始的演练。材料同时展示了请求没送达和保存后丢回信，包含原编号重试前后的 SQL 读回。 [下载保存断线与原回执演示](INTERVIEW.md#下载保存断线与原回执演示)

## 排查写入拒绝和断线

用同一个合成配置 `write-diagnostics / dev / batch-limit` 演练权限不足、版本冲突和没收到回复。先把服务端打包，再从仓库根运行。脚本自己启动本机 H2 和一次性故障代理。结束后会关闭它们。 [构建说明](../../README.md#prerequisites-and-build) · [隔离 MySQL 与报告位置](RUNBOOK.md#config-plan120-写入故障排查)

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/write_diagnostics.py
```

演练里的两个 HTTP 409 都带业务码 `4091`，看正文的 `message` 才能区分原因。

| 看到的结果 | 先查什么，再做什么 |
| --- | --- |
| HTTP 403，说当前应用和环境无权限 | 确认密钥对 `app`、`env` 有写权限。修正授权后，再判断原操作是否仍要做。已有回执也需要当次写权限才能取回。 |
| HTTP 409，说当前版本和 `expectedVersion` 不同 | 先读当前值和历史。仍需要修改时，按当前版本决定一次新保存，并给新操作生成编号。 |
| HTTP 409，说编号已用于不同写入 | 查这个编号原来对应的请求。要取回原结果就用原请求，要保存不同内容就为新操作生成编号。 |
| 请求发出后连接断开 | 先读当前值和历史。如果原请求带了编号，在原应用和环境用同一路径、编号和内容再次提交。`Idempotency-Replayed: false` 表示这次完成首次保存，`true` 表示取回之前的保存结果。原请求没有编号时，先用读回结果决定是否需要另发一次。相同的历史内容也可能来自另一笔写入。 |

两次断线在调用方看起来相同。第一次请求没送到，原编号重发才保存 v3，值为 20。第二次已保存 v4，值为 25，只是回信丢了。演练接着把当前值保存为 v5 的 30，再用 v4 的原编号重发。此时回执仍是 v4 的 25，当前值和五条历史都保持。两类拒绝和两次重试前后都能在报告中对照。

追踪号 `X-Trace-Id` 对应某一次 HTTP 请求。用它在日志中核对请求和状态。保存编号 `Idempotency-Key` 用来取回原保存结果，重试同一个编号会有新的追踪号。看系统正在用哪个值时，用 GET 读当前配置。 [编号与回执的适用条件](WRITE_RECEIPTS.md)
