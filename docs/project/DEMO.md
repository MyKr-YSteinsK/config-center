# 跑一次真实演示

用同一批合成记录串起配置、版本、订阅和开关。演示启动隔离的 H2 服务及 CLI，运行完自动回收。结果日志在脚本打印的路径。

1. 用 JDK 17 按 [README](../../README.md#prerequisites-and-build) 构建服务端与 CLI。
2. 在仓库根目录运行下方命令。Python 需为 3.11 或更新版本。
3. 看每批输出条数、版本、回执是否重放，以及最后的配置和旗标历史。

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/interview_demo.py
```

| 阶段 | 可以看到什么 |
| --- | --- |
| 保存上限 10 | 同一输入批次导出 10 条。 |
| 更新上限到 20 并丢失回信 | 实际导出该批全部 15 条。原编号重试拿回第 2 版，历史只有两笔保存。 |
| 回滚到最初上限 | 新版本恢复为 10，旧编号仍可取回原第 2 版。 |
| 给少量用户开启去重再撤回 | 三组用户按名单和分桶得到不同结果，回滚后都恢复原结果。 |

## 手动看历史

按 [README](../../README.md#quick-start-h2) 启动服务，用 [examples.http](../../examples.http) 保存 `demo-app/dev` 里的配置。打开 [本机历史页](http://127.0.0.1:8080/config-history/index.html)，填相同应用、环境和键。两次保存后选两个版本可看值的差异，回滚后会多一条历史。

要看 Java 调用方在自己环境拿到什么值，跟随 [独立客户端演练](INTEGRATION.md#本仓库内验证)。要讲 MySQL 断连和恢复，用 [面试演示下载](INTERVIEW.md#面试演示索引) 中验证过的文件继续。
