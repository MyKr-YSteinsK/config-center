# config-center 架构

| 模块 | 职责 | 入口 |
| --- | --- | --- |
| `config-center-server` | HTTP 路由、写授权、配置和开关版本、回执、数据库、Watch、只读历史页 | [服务端启动类](../config-center-server/src/main/java/com/example/configcenter/ConfigCenterServerApplication.java) |
| `config-center-client` | 可执行演示、网络重试与熔断、磁盘缓存、订阅确认、流式导出 | [DemoRunner](../config-center-client/src/main/java/com/example/democlient/DemoRunner.java) |
| `config-center-consumer` | 普通 Java 依赖，一个精确命名空间的条件读取和开关评估 | [ConfigCenterReader](../config-center-consumer/src/main/java/com/example/configcenter/consumer/ConfigCenterReader.java) |

## 写入、事务和可恢复结果

```mermaid
sequenceDiagram
    participant C as 调用方
    participant S as 服务端
    participant D as 数据库
    participant W as Watch 客户端
    C->>S: 保存配置，携带请求编号
    S->>S: 按精确命名空间授权
    S->>D: 提交当前行、历史、revision、成功回执
    D-->>S: commit
    S-->>W: 通知新 revision
    W->>S: 带 ETag 读当前列表
    W->>W: 有效 200 或匹配 304 后确认进度
    C->>S: 如果回信丢失，重发原编号和请求
    S->>S: 再次授权并比对原意图
    S-->>C: 返回原成功回执
```

两类当前对象以自己的精确作用域保存。历史用当前对象的主键归属，历史原始名称保留供追溯。配置保存和回滚共用持久化路径。版本条件和数据库约束处理并发。Watch 的 revision 代表一整个 `app + env` 的变化，和单个键的业务版本独立。 [配置服务](../config-center-server/src/main/java/com/example/configcenter/service/ConfigService.java) · [旗标服务](../config-center-server/src/main/java/com/example/configcenter/service/FeatureFlagService.java) · [历史和迁移](project/IDENTITY_MIGRATION.md)

编号写入由共用 HTTP 适配器授权并解析请求。回执占位与业务事务同进退，匹配的重放读取原结果，冲突保持原结果和业务数据。没有编号时走原写入语义。 [WriteHttpAdapter](../config-center-server/src/main/java/com/example/configcenter/web/WriteHttpAdapter.java) · [IdempotentWrites](../config-center-server/src/main/java/com/example/configcenter/receipt/IdempotentWrites.java) · [回执合同](project/WRITE_RECEIPTS.md)

## 读取、订阅和消费

- 列表与弱 ETag 从同一有序快照生成。静态历史页以游标读历史并比较两份已选版本。 [配置 HTTP 路由](../config-center-server/src/main/java/com/example/configcenter/controller/ConfigController.java) · [历史页](../config-center-server/src/main/resources/static/config-history/index.html)
- Watch 使用长轮询。未变更请求使用等候位，超时、取消、提交唤醒都会释放资源。全局和单命名空间容量受限，容量拒绝和普通频率限制各自提供 429 和诊断信息。 [Watch 等候位](../config-center-server/src/main/java/com/example/configcenter/service/ConfigWatchNotifier.java) · [HTTP 限流](../config-center-server/src/main/java/com/example/configcenter/web/RateLimitInterceptor.java)
- CLI 只在成功补读后确认订阅进度。受控恢复期间保留已确认进度。磁盘缓存做原子替换；离线时能展示已验证的旧数据，导出启动需要服务确认。 [WatchSession](../config-center-client/src/main/java/com/example/democlient/WatchSession.java) · [HttpDiskCache](../config-center-client/src/main/java/com/example/democlient/HttpDiskCache.java)
- 旗标服务按总开关、名单、用户稳定分桶的顺序作决定。导出把配置版本、分桶或失败信息写进批次结果，文件交付在成功后整体替换。 [FeatureEvaluator](../config-center-server/src/main/java/com/example/configcenter/service/FeatureEvaluator.java) · [RecordExporter](../config-center-client/src/main/java/com/example/democlient/RecordExporter.java) · [JSONL 交付脚本](../config-center-client/scripts/export_jsonl.py)
- 普通 Java 应用直接引用独立只读包。它用现有 HTTP 读配置或评估旗标。应用拥有自己的快照、刷新节奏和故障策略。 [消费接口](project/INTEGRATION.md)

## 运行边界

| 环境 | 数据与验收 |
| --- | --- |
| `local` | 内存 H2，适合开发和演示 |
| `test` | 隔离 H2，验证服务交互与事务 |
| `mysql` | MySQL + Flyway V1 至 V5，Hibernate 校验结构 |
| `mysql-it` | 只连接专用 `config_center_it`。检查空库、存量升级、名称、并发和回执 |
| Compose | 服务器和单个 MySQL，主机默认仅 loopback，普通停止可保留 MySQL 卷 |

Swagger、trace ID、Actuator 和 Micrometer 提供调试入口。当前为单实例，等待位和频率计数位于进程内。生产级网络、读取权限与多实例协作需要单独设计。 [运行手册](project/RUNBOOK.md) · [分环境证据](project/EVIDENCE.md)
