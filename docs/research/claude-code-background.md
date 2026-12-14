# Claude Code 的后台命令与 Monitor：公开行为基线

2026-12-14。用途：为 Pi Lookout 独立设计提供对照，不复用第三方实现。证据为 Anthropic 官方工具、交互、插件和 SDK 文档；本机 `claude --version` 为 **2.1.341**。文档是滚动版本，不等同于该二进制的逐项实测。以下区分外部契约和待验证的实现细节。

后续：[本机 2.1.341 的工具调用、输出文件与通知实测](claude-code-local.md)，含可重复运行的本地探针。

## 一、三条路径，不是一种后台模式

| 对话里的需求 | CC 实际启动什么 | 给模型的主要信号 | 谁拥有它 |
|---|---|---|---|
| 跑测试，完成时再看 | Bash 命令，可立即后台或运行中转换 | 任务结果与输出文件；不是逐行订阅 | 发起它的会话或 agent |
| 看到错误或状态变化就处理 | 一次 Monitor 调用：启动观察命令，或打开 WebSocket | stdout 行或 WebSocket 消息；有截止时间 | 这次 watch；停止它会停止观察源 |
| 插件启用后持续观察 | 插件声明的 shell monitor | 命令输出成为通知 | 交互会话；不沿用一次性 watch 的期限 |

依据：[工具参考](https://code.claude.com/docs/en/tools-reference#monitor-tool)、[插件组件](https://code.claude.com/docs/en/plugins/components#monitors)。因此 `Monitor(command=启动服务)` 与 `Monitor(command=读取现有服务的日志)` 不等价；后者才能让观察和业务进程具有独立寿命。

## 二、后台命令：从启动到回收

1. **三种入口。** Claude 传 `run_in_background: true`；用户按 `Ctrl+B` 将正在运行的 Bash 转后台（默认 tmux 前缀下按两次）；或前台达到该次调用的 timeout，由 CC 自动转后台。最后一种不适用于以 `sleep` 开头的命令。默认前台 120 秒、模型可申请的默认上限 600 秒，并非所有调用固定两分钟。交互模式下后台子代理发起的命令还可能在 180 秒提前转换。转换不是重跑；转换命令里的 `cd` 不会改变后续会话 cwd。[交互模式](https://code.claude.com/docs/en/interactive-mode#background-bash-commands) · [工具参考](https://code.claude.com/docs/en/tools-reference#foreground-commands-that-move-to-the-background)
2. **控制与输出分离。** 转后台交还控制权，返回 task ID；超时转换回执还给出原因与输出路径。输出写文件，模型按需 `Read`，用户从 `/tasks` 查看和停止，模型可用 `TaskStop`。旧资料里的 `TaskOutput` 已于 2.1.277 移除。`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` 或 bare 模式禁止普通命令转后台，前台超时改为停止；该环境变量**不禁用 Monitor**。[工具参考](https://code.claude.com/docs/en/tools-reference) · [环境变量](https://code.claude.com/docs/en/env-vars)
3. **谁发起，决定活多久。** 前台子代理启动的后台命令随其结束而停止，包括失败和中断；主对话或后台子代理启动的命令可以越过该轮 final response。整个会话被放到后台，命令仍可运行；退出 CC 则清理。macOS/Linux 的公开承诺还包括清理从任务 shell 脱离的进程。不能把“杀一个 PGID”当成已实现这个承诺。输出超过 5 GB 会终止任务；macOS/Linux 空闲至少 30 分钟、没有活跃轮次或子代理且发生严重内存压力时也可能回收。[生命周期](https://code.claude.com/docs/en/tools-reference#when-a-background-command-stops) · [交互模式](https://code.claude.com/docs/en/interactive-mode#background-bash-commands)
4. **后台时钟独立。** 本地交互命令没有固定后台时限。无人值守（SDK、CI、云、`-p`）通常从进入后台起算 30 分钟，默认上限 2 小时；文本单提示 `-p` 默认 10 分钟。显式后台可指定 timeout；前台超时转入后台时，原请求超过前台上限的剩余时间可按规则计入。`BASH_DEFAULT_TIMEOUT_MS`、`BASH_MAX_TIMEOUT_MS` 可调高相应界限。时限到达会停止并告知原因，不是自动重启。[时限及版本差异](https://code.claude.com/docs/en/tools-reference#time-limit-for-background-commands)

## 三、按需 Monitor：输入、事件、期限、权限

- **输入与粒度。** `description` 描述用途；`command` 与 `ws` 必须恰选其一。命令以 **stdout 的一行**作为一个输入事件，并不是监视所有终端输出，也不是内建关键词过滤器。要只接收错误，可让观察脚本只输出匹配项。WS 每条文本消息是一个事件，即使内有多行；二进制消息变成包含大小的占位文本，超过 1 MiB 会结束观察，关闭时报告 close code。WS 从 2.1.195 提供。[Monitor](https://code.claude.com/docs/en/tools-reference#monitor-tool) · [SDK 输入](https://code.claude.com/docs/en/agent-sdk/typescript#monitor)
- **期限不是持久化。** 默认 5 分钟，通常有效上限 30 分钟，单提示 `-p` 上限 10 分钟。SDK 类型把 `timeout_ms` 标为必填，但运行时省略会填默认值；schema 接受至 60 分钟不代表能执行 60 分钟。到期结束，给 Claude 一次通知，可决定重新建立；不是透明续租，也不承诺补发两次之间的事件。`TaskStop` 可提前取消，退出会话或停止发起它的子代理也会结束观察。[工具参考](https://code.claude.com/docs/en/tools-reference#monitor-tool) · [SDK](https://code.claude.com/docs/en/agent-sdk/typescript#monitor)
- **权限不能靠改工具名绕开。** 命令源沿用 Bash 权限；WS 有单独的审批及网络规则，不是任意 URL 输入框。默认会限制私有、链路本地及云元数据地址，也遵守受管域名策略；代理环境的检查边界不同。Linux/WSL 上命令型 Monitor 可与 Bash 等共享会话级内存限制。Windows 需要 Git Bash。[权限与网络](https://code.claude.com/docs/en/tools-reference#websocket-source) · [内存限制](https://code.claude.com/docs/en/tools-reference#memory-limit-on-linux-and-wsl)
- **不要把“事件”误读成“每行一次模型请求”。** 文档说明数据单位以及 Claude 能在对话期间响应，并未在这些契约中固定一次模型调用对应几行、批处理毫秒数、队列长度或精确的忙时投递顺序。不能拿 Pi 社区插件的 200 ms / 每分钟 30 条当成 CC 的规格。

## 四、插件声明式 monitor 是另一条路径

`monitors/monitors.json` 或 `experimental.monitors`（内联数组或文件路径，替代默认位置）。条目有 `name`、`command`、`description`、可选 `when`。默认 `always` 在会话启动和插件 reload 时启动；`on-skill-invoke:<skill>` 在该技能第一次运行时启动。命令在会话工作目录运行。仅交互会话启动，`-p` 不启动；会话中途禁用插件并不会停止已经启动的观察器，会话结束时才停。不要让这种会话级生命周期泄漏到按需 `Monitor`。[组件](https://code.claude.com/docs/en/plugins/components#monitors) · [manifest 字段](https://code.claude.com/docs/en/plugins/manifest-reference#monitors)

## 五、通知、任务面板与非交互宿主

- SDK 的 `task_notification` 是终态：有 `session_id`、`task_id`、可选 `run_id` / `tool_use_id`、`completed | failed | stopped`、`output_file` 和 `summary`。关联一次执行优先用 `run_id`，没有则回退到 `task_id`。恢复会话时可用 `unfinished_at_resume` 关闭缺失结束记录的旧任务，**恢复对话不是恢复进程**。[SDK 类型](https://code.claude.com/docs/en/agent-sdk/typescript#sdktasknotificationmessage)
- `background_tasks_changed.tasks` 是整个活跃集合快照，客户端应替换本地列表，而非只靠加减事件推测。结束时终态更新和通知先于移除它的快照；不要假定其余事件全序。任务面板状态、模型收到的事件、磁盘日志是三个不同的观察面。[SDK 快照](https://code.claude.com/docs/en/agent-sdk/typescript#sdkbackgroundtaskschangedmessage)
- `claude -p` 的首个回答不必是进程退出点。stdin 结束后，主对话的后台命令可让它等到完成/超时，再带结果跑一轮；Monitor 期间可以响应事件，等待到 watch 到期或连续空闲上限（默认 10 分钟）为止。`CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` 取消空闲上限，不取消 watch 自己的期限。预算耗尽或 stream-json 宿主关闭输入和输出也可提前收尾。非交互不是简单的“会等所有后台进程”或“一律退出”。[Headless](https://code.claude.com/docs/en/headless#background-tasks-at-exit)

## 六、对 Lookout 的含义与验证缺口

**建议，不是 CC 内部架构描述：** 将一次业务执行、一个观察器和一次会话事件投递分别建模。保留来源/执行/会话标识，完整输出在模型上下文外保存；停止观察与停止业务要有不同对象。前台转后台必须移交同一次执行；宿主退出策略应显式区分交互和单次调用。

**下一步黑盒验证矩阵**（本次未运行收费模型调用）：

| 场景 | 可观察证据 |
|---|---|
| 前台输出唯一运行标识再按 Ctrl+B | 标识只出现一次，转换后输出继续，面板 ID 与输出文件一致 |
| 在模型空闲/工具忙碌时分别产生稀疏与突发事件 | 比较源事件数、SDK 消息、模型轮次；记录延迟、合并、丢弃、最终通知顺序，不预设阈值 |
| 分别输出 stdout、stderr、空行、末尾无换行、超长行 | 对照文件、界面与模型实际收到的事件，查明分帧和截断 |
| 分别停止观察器、停止父代理、退出与恢复会话 | 用临时自有进程和独立心跳文件验证谁留下、何时退出，是否有重复终态；不靠 PID 存在单独判断 |
| `-p` 文本与 stream-json 各跑一次短观察 | 统计最终输出前后事件与退出时机，区分 watch deadline、宿主空闲和 stdin EOF |

以上矩阵是实验计划，不是已测结果。内部进程跟踪手段、磁盘格式、通知是否跨崩溃恰好一次都不作为对齐承诺。
