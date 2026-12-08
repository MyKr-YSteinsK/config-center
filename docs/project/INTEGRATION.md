# 对接其他应用

Java 应用可以通过 `config-center-consumer` 读取本应用一个环境的配置，并为某位用户查询开关决定。应用可以先用合成数据跑通这条链路。控制开关和保存配置仍由配置中心现有的操作方负责。 [实包验收](EVIDENCE.md#当前验收入口)

## Java 依赖

用 JDK 17 在配置中心仓库根目录构建并安装到本机 Maven 缓存。这里使用仓库现有的开发版本。

```powershell
.\mvnw.cmd -q -B -pl config-center-consumer -am install
```

以后接入的应用在自己的 POM 添加如下依赖。Jar 从 `config-center-consumer/target/` 或同提交的 `packaged-jars` 构建产物取得。本机 Maven 安装同时提供 POM 和 Jackson 传递依赖。

```xml
<dependency>
    <groupId>com.example</groupId>
    <artifactId>config-center-consumer</artifactId>
    <version>1.0.0</version>
</dependency>
```

Java 使用普通类。一个长寿命的 reader 对应一个确切的地址、应用名和环境，也可在 Spring 应用里注册成 Bean。

```java
import com.example.configcenter.consumer.ConfigCenterReader;
import java.net.URI;
import java.time.Duration;

// 前提是操作方已在 demo-app/dev 创建 export.limit 和 export.deduplicate。
var reader = new ConfigCenterReader(
        URI.create("http://127.0.0.1:8080"), "demo-app", "dev", Duration.ofSeconds(3));
var snapshot = reader.read();
var exportLimit = snapshot.settings().get("export.limit");
if (exportLimit != null) {
    System.out.printf("limit=%s version=%d%n", exportLimit.value(), exportLimit.version());
}

snapshot = reader.refresh(snapshot);
var decision = reader.evaluate("export.deduplicate", "synthetic-user");
System.out.println(decision.enabled() + " " + decision.explanation());
```

## 调用方负责什么

| 遇到的情况 | 处理 |
| --- | --- |
| 启动或准备开始一批工作 | 读一份配置快照，把配置字符串转换成自己的业务类型，保留版本给日志。 |
| 之后再查一次 | 把原快照交给同一地址和命名空间的 reader。收到有效 304 时复用原对象，收到 200 时返回新快照。 |
| 查询某个用户的开关 | 使用服务给出的 `enabled`、`bucket` 和 `explanation`。文案用来解释，开关分支以布尔值为准。 |
| 无配置键、查不到开关或请求失败 | 空配置列表是合法快照。找不到开关则返回 HTTP 404 错误。根据本项目需求决定是否短暂沿用上次确认值或停止受影响的操作。 |
| 请求失败 | `ResponseException` 可读取状态和服务返回的 trace ID。超时及连接失败通过 `IOException` 向上返回，取消由 `InterruptedException` 通知调用方。 |
| 需要订阅、重试或写入 | 本轮集成按需读。现有 CLI 演示 Watch 与恢复。写入走配置中心的既有授权接口，应用与操作凭证分开管理。 |

reader 使用 JDK HTTP 客户端和 Jackson，具有接收完整响应的时间上限。条件读取携带精确 URL 对应的 ETag。调用方持有快照和刷新频率，保留已有状态或停止本次动作都可由实际业务决定。 [Java 17 HTTP 客户端](https://docs.oracle.com/en/java/javase/17/docs/api/java.net.http/java/net/http/HttpClient.html)

## 其他语言通过 HTTP 接入

应用后端可直接调用相同的两个读接口。对 `app`、`env`、`name` 和 `userId` 分别做 UTF-8 URL 编码，并保留大小写和首尾空格。 [现有请求示例](../../examples.http)

| 读取目标 | 现行协议 |
| --- | --- |
| `GET /api/configs?app=…&env=…` | 收到 HTTP 200 且 `code=0` 时，从 `data` 读配置和版本，并保存响应头 `ETag`。同一个 URL 用 `If-None-Match` 携带原 ETag，匹配的 304 使用原数据。 |
| `GET /api/features/evaluate?app=…&env=…&name=…&userId=…` | `data.enabled` 是服务给出的开关决定。`bucket` 和 `decision` 供解释，可分别记录请求和返回状态。 |

调用方给请求和响应设置期限，用 `X-Trace-Id` 关联服务端日志。管理凭证由写入方保管。先在当前单机信任边界演练。新主机或浏览器访问另行评估。

## 本仓库内验证

先构建服务端与 consumer，再复制该库的运行时依赖。下面的演练用独立 JVM 在只含 consumer JAR 和 Jackson 的 classpath 上运行，Python 夹具启动本机隔离 H2 并用操作方身份准备数据。

```powershell
.\mvnw.cmd -q -B package -DskipTests
.\mvnw.cmd -q -B -pl config-center-consumer dependency:copy-dependencies -DincludeScope=runtime
python -X utf8 -B config-center-server/src/test/fixtures/consumer_smoke.py
```

检查 `FIRST_READ_CONFIRMED`、`UPDATE_CONFIRMED` 和 `MISSING_FLAG_CONFIRMED`。两个只差一个尾部空格的环境分别读到 10 和 99。第一次刷新读到 304，更新一个环境后读到 20/v2，另一个环境保留 99/v1。测试也验证了名单内外、另一个环境的关闭结果和缺失开关的 404。 [独立 Java 调用程序](../../config-center-consumer/src/test/fixtures/ConsumerSmoke.java)

## 真实对接的起点

优先选择一个能独立演练、关掉后不影响核心结果的业务行为。每个应用先定自己的 `app/env`、目标配置键、谁负责写、读失败的具体处理和可撤回路径。

| 候选 | 第一个场景 | 对接前要确认 |
| --- | --- | --- |
| ACGN 作品管理 | 为少量测试用户开启一个可选的作品列表展示，或读取一个分页上限 | 找到实际列表功能负责人、用户标识和默认关闭行为。用合成作品和用户演练。 |
| RunProof | 给非核心的演示任务读取批大小，或启用一项可选展示 | 配置开关与证明生成、结果校验、访问权限隔离。先核对现行契约和具体使用者。 |

同机可信环境是当前可工作的拓扑。若未来需要不同主机、浏览器直接访问或多个安全主体，先设计读取权限和网络边界。证据应包括另一个真实应用使用自己的环境读值、回滚后恢复和断连时明确的行为。 [下一阶段验收](../项目源文件/UPGRADE_ROADMAP.md)
