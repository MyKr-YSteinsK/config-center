# config-center｜接手与同步

Codex 从仓库根入口恢复，GPT Project Main 从同一提交的项目指令和两份附件恢复。两条在线路径都从当前仓库的 `CURRENT_STATE.md` 找最近的运行验收、对应构建和限制。附件记录的是它所标明的审查基线。[Codex 入口](../../AGENTS.md) · [当前验收入口](../project/CURRENT_STATE.md) · [主要待审问题](UPGRADE_ROADMAP.md#待审优先级)

Config-Plan10 采用工程孵化器 `f50e2b1682af21842a730f20c8533cbc3372a72f` 的交接规则，沿用现有目录和任务编号。工作流源提供 01–06 Markdown 供孵化使用，现有仓库通过自己的项目文件继续维护。[孵化器源](https://github.com/MyKr-YSteinsK/ai-workflow-assets/tree/f50e2b1682af21842a730f20c8533cbc3372a72f/项目孵化器) · [落地约定](https://github.com/MyKr-YSteinsK/ai-workflow-assets/blob/f50e2b1682af21842a730f20c8533cbc3372a72f/项目孵化器/03-BOOTSTRAP_CONTRACT.md)

## Codex 接手

核对实际工作区、分支、上游和已有改动，再从根入口进入项目目标和当前状态。找最近有运行结果的条目，区分文档静态验收与运行验收，按任务读取运行手册或决定。目标和授权明确的常规任务直接在当前对话推进。正式交接使用获授权的 Issue 完整正文，核对基线、范围、必要验收与 D-011。Issue 读不到时可用用户提供的完整正文或获授权的可读私有文件，缺少必要依据时暂停依赖该依据的动作。重大路线、接口、数据、跨仓库和发布决定由所有者选择。[开发入口](../../AGENTS.md) · [交接与恢复决定](../project/DECISIONS.md#交接与恢复)

## 手动同步 GPT Project

1. 选定实际交付 SHA。在 GitHub 打开该提交中的本目录，使用同一个 SHA 取得下面三份文件。
2. 把项目指令全文粘贴到 GPT Project 的项目指令。[PROJECT_INSTRUCTIONS.md](PROJECT_INSTRUCTIONS.md)
3. 上传接手快照与升级路线两份 Markdown。[PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) · [UPGRADE_ROADMAP.md](UPGRADE_ROADMAP.md)
4. 开一个新对话，发送下方接手消息。用三份文件的实际内容核对资料 SHA，把它与附件正文标示的审查基线、在线读到的远端 SHA 分别记录。出现旧版或混版时逐份指出可确认的来源，缺证的文件标为来源未核实。

> 接手 MyKr-YSteinsK/config-center，资料提交为 <实际交付 SHA>。请核对同一提交的 PROJECT_INSTRUCTIONS.md、PROJECT_CONTEXT.md 和 UPGRADE_ROADMAP.md，指出实际读到的版本、快照审查基线以及旧版或混版附件。能读 GitHub 时，核对当前 master 的 SHA，并从该 SHA 的 AGENTS.md 进入 CURRENT_STATE.md，找最近有实际运行结果的条目。先用通俗话说明验证了什么，再分别给出资料 SHA、实际远端 SHA、验收对应的构建或提交、证据限制及仍待所有者决定的范围。读不到远端或当前状态时，请说明缺的是哪部分，只按可用的已知快照恢复，现状标为未核验。若连资料来源也无法确认，请注明，并指出需要补哪份可读材料。

以仓库的实际交付提交为同步来源。GPT Project 的指令与附件由所有者手动更新，以新对话读到的内容确认生效。项目事实、长期决定和运行方法分别从现行文档核对。[目标](../project/PROJECT_BRIEF.md) · [当前状态](../project/CURRENT_STATE.md) · [决定](../project/DECISIONS.md) · [运行手册](../project/RUNBOOK.md)

## 可选全局候选

以下两份与上述工作流提交同源。Codex 候选用于按需对照个人全局规则，ChatGPT 候选用于按需对照账号级自定义指令。实际生效取决于用户安装或粘贴。项目接手使用根入口、项目指令和两份项目附件。

- [CODEX_GLOBAL_AGENTS.md](CODEX_GLOBAL_AGENTS.md) · [上游 Codex 全局 AGENTS](https://github.com/MyKr-YSteinsK/ai-workflow-assets/blob/f50e2b1682af21842a730f20c8533cbc3372a72f/Codex全局AGENTS/AGENTS.md)
- [GPT_GLOBAL_CUSTOM_INSTRUCTIONS.txt](GPT_GLOBAL_CUSTOM_INSTRUCTIONS.txt) · [上游 ChatGPT 自定义指令](https://github.com/MyKr-YSteinsK/ai-workflow-assets/blob/f50e2b1682af21842a730f20c8533cbc3372a72f/GPT自定义信息/GPT网页版-ChatGPT%20自定义指令.txt)
