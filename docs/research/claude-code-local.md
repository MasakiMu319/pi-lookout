# CC 2.1.341：一条后台命令怎样回到发起它的会话

配合[公开行为基线](claude-code-background.md)阅读。基线回答「产品承诺什么」，这里回答「本机这一版实际交给工具、宿主和模型的分别是什么」。范围限 Lookout 关心的后台机制，不含云端任务或整个 CC 的实现。

## 如何复核

样本：`~/.local/share/claude/versions/2.1.341`，macOS arm64 Mach-O，SHA-256 `d8764aa714ef64a5b11dfc56015586a1c93f9d013444c721a86d9bc8b1fbebcd`。`claude --bg` 是把**会话**交给后台宿主，`claude attach/stop` 操作的是那个会话；本文测的是会话**内部**的工具任务，不能把这两种 ID 混用。

[探针](probes/cc_local.py)只用 Python 标准库。它在临时 HOME 和 cwd 中运行本机 `claude -p`，把 Messages API 指向 loopback，以固定的工具调用和 `local ack` 替代真实模型。实际执行 shell、发放 task ID、写文件、分帧、决定何时再次请求模型的都是 CC；没有让真实模型做决策。只为当前探针允许指定工具，不改用户设置。CC 自己的任务输出可能在临时 HOME 以外。以下是观察程序而非兼容性断言：退出码为零不代表事件内容正确，复核要看对应输出。

```sh
P=docs/research/probes/cc_local.py
python3 "$P" Bash normal
python3 "$P" Bash transfer
python3 "$P" Monitor normal
python3 "$P" Monitor burst
python3 "$P" Monitor expiry
python3 "$P" Monitor stop
python3 "$P" Monitor invalid
```

`schema` 是 CC 发给模型的工具定义；`model input` 是下一次请求最后一条消息（长文本仅打印前缀）；`host` 是 CLI 的 stream-json 输出；`terminal output file` 才是从终态通知指向的文件读出的字节。后两组在探针内分开打印，不要据打印位置计算跨通道时延。

## 1. Bash：移交控制，不移交成另一份命令

| 使用方式 | 本机回执 | 后续读法 |
|---|---|---|
| `Bash({command, description, run_in_background:true})` | 立即拿到 ID 和 `…/<session-id>/tasks/<task-id>.output`；`is_error:false` 表示启动成功 | 中途要进度就 `Read` 返回的路径；否则等完成通知，不需轮询 |
| 不设后台，传 `timeout:1000`，打印 `once`、等待 2 秒、打印 `done` | 1 秒时回执先带已有的 `once`，再说已移到后台，给 ID、路径、本次 10 分钟后台时限，并明确不要重启 | 相同 ID 的完成通知；文件有一次 `once`、一次 `done` 和退出码 0。不要把回执中的输出和文件从首字节起再拼接 |
| 交互中按 `Ctrl+B` | 手动移交回执带 ID 和输出路径；同一 PID 继续执行（第 8 节） | 用 `/tasks` 查看或停止；区分「请求移交」和「已在后台」 |

**失败的两个层次。** `Bash normal` 的启动成功，但命令最后 `exit 7`。SDK 终态是 `failed`，摘要带退出码，模型收到的是 `task-id / tool-use-id / output-file / status / summary`，不是整份日志。文件里既有 stdout 又有 `stderr-only`，末尾有 CC 添加的 `[exited with code 7]`。它是任务日志，不是原始 stdout 的字节副本。

## 2. Monitor：一份输入，三种表示

**调用。** 如要看到本文的最小路径，可传 `{"command":"printf 'ready\\n'","description":"等待就绪","timeout_ms":5000}`。对持续运行的已有服务，应启动独立的读日志脚本，让它只把要处理的行写到 stdout，而不是再次启动服务。取消时 `TaskStop({task_id:…})` 停的是观察任务。

另一种输入是 `ws:{url, protocols?}`，不是 URL 字符串；`protocols` 是字符串数组。注册给模型的 JSON Schema 要求 `description`、`timeout_ms`，禁止额外字段；timeout 默认值 300000，字段范围 1000–3600000 ms，但这次单提示宿主给模型的说明说实际截到 600000 ms。`invalid` 同时给一个合法形状的 `ws` 与 `command`，在打开连接前收到 `exactly one of command or ws`，无任务快照。**形状校验、两个源的互斥、执行期限是三层不同的约束。** WS 消息/关闭行为与审批见基线，本次没有建立 WS 连接。

**分帧实测（`Monitor normal`）。** stdout 依次输出 `out-1`、空行、`err-1`（名字虽叫 err，走的是 stdout），stderr 输出 `stderr-only`，一秒后 stdout 写无换行的 `tail-no-lf`，进程退出 7。

| 观察面 | 实际拿到什么 |
|---|---|
| 磁盘 | `out-1\n\nerr-1\n[stderr] stderr-only\ntail-no-lf\n[exited with code 7]\n`；保留了空行并标注 stderr |
| 模型：中间事件 | **一条** `<event>out-1\nerr-1</event>`。空行没有进入这个批次，stderr 也没混进来 |
| 模型：终态 | 同一任务的 `failed` 通知，带输出文件和 `<event>tail-no-lf</event>`；最后一行不用以换行结束，终态本身也可能携带数据 |
| SDK | `task_type:local_bash`，不是用一个名为 `monitor` 的类型区分；终态为 `failed`。模型收到的每个 `<event>` 不对应一个 SDK `task_notification` |

**突发输入不是可靠队列。** `burst` 连写 500 行 `event-0` 到 `event-499`，暂停一秒再写 `end`。一次实测首批模型输入中只找到 311 个不同的编号（0–310），结尾 `end` 随完成通知到达。编号统计针对未截断的请求对象，不是从屏幕预览计数。这个样本足以反驳「每行必触发一次推理」和「模型一定看到每条完整数据」；不足以推出固定的 311 行上限、丢弃位置或批处理周期。需要查全时读输出文件，不靠模型消息重建日志。

后续对照见第 11 节：311 是该文本在批次截断位置前恰好容纳的完整行数，不是固定条数。

**三种结束并非同义。** 源自然结束示例中，0 返回 `completed`，7 返回 `failed`。`expiry` 让脚本等待 8 秒而期限为 1 秒：先收到 `armed`，随后模型得到含期限和已交付计数的到期事件，SDK 却报 `stopped`，不是 `failed`。`stop` 显式停止同样报 `stopped`，工具回执含 `task_id/task_type/command`；本次在停止回执之后模型仍收到了先前已产生的 `armed`。所以不能靠一个 `stopped` 区分手停和期限，也不能用「停后还有消息」证明进程仍在运行。

## 3. 通知怎样叫醒 `-p`

`Bash normal` 的宿主序列（省略常规消息）：活跃快照含任务 → `task_started` → 首轮 `result:success` → `task_updated` → `task_notification:failed` → 空快照 → 新一轮 `result:success`。**首个 result 既不是任务成功，也不是进程退出。** 在 Monitor 中间事件和最终事件还可分别引发一轮。顺序是这些样本的轨迹，不是全局并发顺序保证。

- 活跃快照给 `task_id, run_id, task_type, description, start_time`；面板按快照替换集合。`tool_use_id` 用来回指启动调用；不要用可能重复的 description 对账。
- 模型侧是 `role:user` 消息中的 `<system-reminder>`，内容明确标为自动后台通知、不是人的回答或同意。消费者只看 role 会把系统事件当真人输入。中间事件甚至不必含 `status`，不要和 SDK 终态共用一种解析假设。
- 会话宿主是否继续等待、watch 自身期限和命令退出状态是三件事。探针把 `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS` 设成 10000，`expiry` 仍在 1 秒结束。基线中的 EOF、预算或宿主断开规则不能简化成「一直等所有任务」。

## 4. 插件 monitor：由宿主装配，不靠模型调用

下面是有效内联声明的最小形状（放 `.claude-plugin/plugin.json`）；`ready` 是插件内的监视器名，不是一次执行的 task ID。

```json
{"name":"lookout-probe","experimental":{"monitors":[{"name":"ready","command":"echo ready","description":"probe"}]}}
```

本机对临时插件执行 `claude plugin validate <目录>`：单条返回 0，`Provides: monitors: ready`；复制同名条目返回 1；设 `when:"on-skill-invoke:"` 也返回 1，指出必须给技能名。目录上架材料警告与 manifest 是否有效是两套检查。**validate 不会证明观察进程已经启动。**

安装包字节偏移 79893234 附近的字段说明明确将 `name` 用于重载/重复技能调用去重，并将插件脚本列为与 hooks 同一信任级别，不是每次由模型提议一条 Bash 命令。默认位置 `monitors/monitors.json`；`always` 或 `on-skill-invoke:<skill>`、仅交互会话启动、禁用插件不追杀已启动实例，来自[基线第四节](claude-code-background.md)。此次运行验证了声明和错误分支，未实测交互 reload 后的进程数量。

## 5. 对 Lookout 的取舍与仍未拆实的部分

1. **执行句柄、观察句柄、投递记录分开。** 命令可能活过当前轮次，观察器可以结束而服务继续，已入队通知又可能晚于停止回执。只维护一个 `running` 布尔值表达不了三者。
2. **先设计日志，再设计通知。** 日志负责查全；通知负责提示模型何时看、去哪里看，以及末批是否还有数据。面板还需要独立的活跃集合。这三份数据不应互相当作无损副本。
3. **不从接口结果推断 macOS 的安全停止算法。** 本机测到了停止回执，没有测到 PID 复用、脱离进程组的子孙回收、异常退出或恢复时的归属验证。父/子代理生命周期、5 GB/内存压力回收、长行精确截断阈值、WS 帧、交互 Ctrl+B/reload 和跨崩溃通知去重仍是基线或未决问题，不是本地已证实的实现。尤其不能把 `TaskStop` 成功当成 Lookout 可安全 `kill(pid)` 的依据。

## 6. 追测：TaskStop 实际停了谁？（macOS）

这一节补测上节的进程归属问题。分两次让本机 CC 分别以 `Monitor(command)` 和 `Bash(run_in_background:true)` 启动[同一棵进程树](probes/pulse_tree.py)。树中有观察脚本、同 PGID 的普通子进程、另起 SID/PGID 但父进程仍是观察脚本的子进程。第四个进程是测试宿主预先启动的独立服务；观察脚本检查它的心跳文件，但不拥有它。四者每 50 ms 向各自的文件追加一个字节；均有 8 秒自然截止，不靠向记录的 PID 发信号收尾。

```sh
P=docs/research/probes/cc_local.py
PYTHONDONTWRITEBYTECODE=1 python3 "$P" Monitor tree
PYTHONDONTWRITEBYTECODE=1 python3 "$P" Bash tree
```

**时序很重要。** 探针先等四份心跳都增长，再按 CC 发放的任务 ID 调 `TaskStop`。收到成功回执后，故意让本地模型端点暂不回复 1 秒，在 **CC 仍然活着时**检查四份心跳和记录的 PID。随后让 CC 正常退出，再等 0.7 秒复查。这把「任务停止」和「会话退出顺带清理」区分开了。

| 对象 | 收到停止回执后的 1 秒（一次 Monitor 样本） | 该窗口末端的 `ps` | CC 退出后 0.7 秒 |
|---|---|---|---|
| 观察脚本 | 2 → 3 字节 | 已不在 | 3 → 3 |
| 普通子进程 | 2 → 2 | 已不在 | 2 → 2 |
| 独立 SID/PGID 的子进程 | 2 → 2 | 已不在 | 2 → 2 |
| 观察树外的服务 | 5 → 24 | 仍在 | 25 → 38 |

两种工具各跑两次，均观察到任务树停止、外部服务继续。一次额外心跳说明不能把工具回执当成所有进程已静止的同步屏障。另一个关键区别：这个子进程**脱离了进程组，但没有脱离父子关系**。结果不能仅用「向原 PGID 广播信号」解释，但也不能据此判定 CC 用的是进程树枚举、标签扫描还是其他手段；它不证明会回收已被重新托管的孤儿，更没有验证 PID 复用安全性。

## 7. 追测：插件 reload 是补启动，不是活跃任务对账

运行 `python3 docs/research/probes/plugin_tty.py`（需要 `tmux`）。[TTY 探针](probes/plugin_tty.py)使用私有 tmux socket、临时配置和插件目录，启动真正的交互式 CC，模型端点指到本机未提供模型服务的地址。插件命令只往私有文件写启动记录、PID、cwd 和心跳，不向 stdout 发送事件，也无需一轮模型调用。

| 操作 | 界面和进程证据 |
|---|---|
| 启动带 `--plugin-dir` 的 CC，不发提示 | 状态栏 `1 monitor`；`ticker` 自行产生心跳，启动时 cwd 是会话的 `workspace`，不是插件目录 |
| 在 manifest 增加 `second`，输入 `/reload-plugins` | 界面确认 `Reloaded: 1 plugin`，计数变 2；`second` 产生自己的启动记录；原 `ticker` 仍是原 PID，整个文件只有一次启动记录 |
| 删除 `ticker` 声明，再次 `/reload-plugins` | 界面再次确认重载，计数仍为 2；已删声明的 `ticker` 在随后半秒内从 40 行增至 45 行，不是面板显示了一个已死的任务 |
| 正常 `/exit` | 独立 tmux 会话结束；原任务心跳不再增长，新增任务的文件大小复查也是 562 → 562 字节。观测发生在脚本自身的 30 秒截止前 |

因此，这个版本对**仍在运行的默认 `always` monitor**，重载能够添加新实例并保留原实例；从 manifest 删除声明不是停止操作。这个实验没有禁用整个插件，没有更改同名条目的命令，也没触发 `on-skill-invoke:`，不能把结果推广到这些路径。

**对 Lookout 的直接影响：** 把「不再为未来启动这个观察器」和「停止当前实例」设计为两种操作。停止实例后的验收检查实际心跳是否收敛、外部服务是否继续，而不是只断言 `TaskStop` 成功或面板 ID 消失。

## 8. 追测：Ctrl+B 移交的是同一次执行，Esc 取消谁取决于移交进度

**用法。** 在 Bash 前台运行期间按 `Ctrl+B`。看到 `this command will move to the background if it can` 时还只是请求；如果目的是留下任务继续工作，不要立刻按 Esc。等待 `command moved to the background`、后台 shell 计数或含任务 ID 的工具回执。要停止已经移交的任务，选对应的后台任务停止，不要把 Esc 当作它的停止键。

[交互探针](probes/handoff_tty.py)用独立 tmux socket 驱动真实 CC；本机 Messages 端点只发一次前台 `Bash(command="bash beat.sh")`，没有 `run_in_background`，也不设短 timeout。命令每次启动都会追加一条 `start PID`，随后追加 PID 和连续递增序号；另把 `begin PID`、`done PID` 写到 stdout。按键时脚本还远未到自身截止。`send-keys C-b` 直接送入 pane，不用模拟用户穿过 tmux 前缀。复跑：

```sh
for c in normal before adjacent pending after; do
  python3 docs/research/probes/handoff_tty.py "$c" || break
done
```

| 操作与同步点 | 任务 / 心跳证据 | 模型或界面证据 |
|---|---|---|
| `normal`：只按 Ctrl+B，待回执后允许脚本结束 | 一次样本中按键前是 PID 17529、第 11 跳；最终同一 PID 连续到第 78 跳，只有一次启动。任务文件里 `begin`、`done` 各一次，退出码 0 | 回执明确为 `manually backgrounded by user`，包含 ID 和文件路径；最终模型通知的 ID 与该文件一致，状态 `completed` |
| `before`：前台直接按 Esc | 两次均在第 13 跳停住，脚本没有收到探针的正常结束标记 | 未观察到移交回执 |
| `adjacent`：同一次 `send-keys` 连发 Ctrl+B、Esc | 两次分别停在第 13、12 跳 | `Interrupted`、`No result recorded for 1 call`，没有移交回执 |
| `pending`：单独发 Ctrl+B，**等界面实际出现** `will move … if it can`，且尚无回执，然后按 Esc | 第 13 跳停住。这排除了仅仅因为两个键被终端合并才取消的解释 | 界面显示 `Interrupted`，模型端未收到后台 ID |
| `after`：等模型端拿到手动移交 ID，暂扣下一次模型响应，再按 Esc | 同一 PID 继续写心跳；放行脚本后同一任务完成，最终通知仍回到会话 | 界面同时显示 `Interrupted` 和 `1 shell`。中断的是当时未完成的模型轮次，不是该后台 shell |

**证据边界。** 这证明按键请求和成功交接在界面上是两个可观察阶段，不证明内部加锁、信号顺序或固定的毫秒分界。`pending/adjacent` 是特定时序的样本，不能保证每次抢按 Esc 都由取消获胜。脚本的连续序号证明没有重跑，不是对调度时延的测量。

**Lookout 验收用例：** 前台→请求中→后台不能在按键瞬间就显示「已完成移交」。确认后台接管后，取消当前轮次不得连带杀死后台执行；若取消先完成，不应给调用方一个声称仍在运行的任务 ID。两条路径都要用真实输出和进程身份验收，不能只检查快捷键是否被处理。

## 9. 追测：TaskStop 的任务身份，与 macOS 的进程身份不是一回事

**操作结论。** `TaskStop` 用原会话拿到的活跃 task ID。不要从历史日志抄旧 ID，也不要在另一个新会话里重试。`No task found with ID` 本身区分不了「已完成」「已停止」和「仍在另一个会话运行」；不能据此宣告目标进程已死。

[身份探针](probes/stop_identity.py)让 A 等到第一次执行的 `completed` 通知后，再用**相同命令、相同描述、相同 cwd** 启动第二次执行。新任务每 50 ms 追加一个心跳。A 保持运行时，另起本机 CC 进程 B，共用 HOME、配置目录、用户和 cwd，**不同 session ID**，同样允许 `TaskStop`。所有 ID 都来自本次测试，未触碰其他任务。后台 Bash 和命令型 Monitor 两条路径得到相同结果：

| 调用 | 工具结果 | 同一条新任务的独立证据（一次 Bash 样本） |
|---|---|---|
| A 用刚刚完成的旧 ID 停止 | `is_error:true`，`No task found with ID` | 心跳 6 → 11；没有按相同命令或描述误停新任务 |
| B 用 A 的**正确且仍活跃**的新 ID 停止 | 同样报找不到 | 心跳 22 → 28；相同工作区和正确 ID 不足以在新 CC 进程里定位它 |
| A 用同一个新 ID 停止 | `Successfully stopped task` | 随后心跳稳定在 28；A 的 SDK 收到新任务 `stopped` |
| A 紧接着再次停止新 ID | 再次报找不到，并非幂等成功回执 | A 的 SDK 全程只有旧任务 `completed` 和新任务 `stopped` 两条终态 |

复跑：`python3 -B docs/research/probes/stop_identity.py Bash`，再将 `Bash` 换为 `Monitor`。程序会断言错误标志、心跳变化与 SDK 终态，不以 CLI 正常退出代替断言。

**实现线索及限制。** 加 `--observe-ps` 会在两个探针会话的 PATH 前放一个只记录参数、原样执行 `/bin/ps` 的观察脚本。两个 worker 各主动查询一次自己的 PID 作为阳性对照，两次都捕获到了；三个停止窗口中没有额外的 PATH `ps` 记录。这不排除按绝对路径调用、预先收集或使用原生 API。固定样本的字节偏移 `306461426` 附近能看到 `_proc_listchildpids`、`_proc_pidinfo`、`_proc_pidpath` 符号；`88587900` 附近有「身份未经核实的后代未被发信号」的 **runner** 文案。前者没有调用链，后者不是本地 Bash 的执行记录。两者都不能证明本地 `TaskStop` 在发信号前重新验证了 PID 的出生时间。

**Lookout 验收分两层。** 第一层是请求是否命中当前会话的这一次执行；上述实验能检验这层，不区分 CC 用会话命名空间还是进程内任务表。第二层是即使记录命中，当前 OS 进程是否仍是原实例。应单设「任务记录仍在、进程身份已变化或无法读取」的测试，检查信号发送次数为零。此次没有制造内核 PID 复用，也没有观察 `kill(2)` 调用，故不把第二层标为已验证。

## 10. 追测：启动脚本退出时，任务、子进程和日志可以在不同时间结束

**实际使用：** 如果「构建完成」指工作进程完成，启动脚本就应等待工作进程并传递其退出码。不要让脚本在派发工作后立即返回 0，再把 CC 的 `completed` 当成构建通过。若需要最终日志摘要，也不能把 `[exited with code 0]` 当成可靠的文件结束标记。

[macOS 探针](probes/leader_exit.py)先等工作进程写出第一条心跳，并在启动脚本和工作进程都活着时为两者注册 `kqueue / EVFILT_PROC / NOTE_EXIT`，然后才允许启动脚本退出。心跳同时记 PID 和 PPID。`kqueue` 是**探针的观察手段**，不是对 CC 内部实现的推断。三个对照分别用后台 Bash、命令型 Monitor 执行：

| 启动脚本怎么做 | CC 的任务终态 | 工作进程与日志的实测结果 |
|---|---|---|
| 不等待；工作进程继承 stdout/stderr（`inherit`） | 脚本退出 0 后，两种工具都报 `completed`，不等工作进程退出 | 工作进程 PPID 变为 1，CC 正常退出后心跳仍增长；探针随后用结束标记收尾。Bash 的日志在终态之后仍被追加；Monitor 的日志没有收录该晚到行 |
| 不等待；工作进程的 stdout/stderr 改为 `/dev/null`（`private`） | 同样 `completed` | 心跳同样越过 CC 的正常退出。因此前一组不是 CC 被继承的输出通道拖住、尚未退出 |
| 等工作进程，并原样返回其退出码（`join`） | 两种工具均报 `failed` | 工作进程先写最后一行并返回 7，随后启动脚本退出；两边日志都有最后一行和 `[exited with code 7]` |

**一个具体时间线（Bash / inherit）。** 0.301 s 观察到启动脚本退出，0.310 s 模型拿到终态，0.779 s 原会话用刚完成的同一 ID 调 `TaskStop` 得到 `No task found`。这时工作进程的心跳是第 9 次、PPID 为 1。CC 返回后再次采样已经到第 27 次；1.818 s 才观察到工作进程退出。SDK 只报告该 ID 的一次 `completed`。这和第 6 节并不矛盾：第 6 节停止的是**还有活跃任务记录**的运行树，这里是在脚本自然完成、任务已经结算之后查询。

**两种日志为什么表现不同？** 在 `inherit` 样本中直接对工作进程的 fd 1 做 `fstat`。后台 Bash 的 fd 1 是普通文件，设备号和 inode 均与任务 `.output` 相同。终态当时读到 `launcher exiting → [exited with code 0]`，两个进程都退出后重读，同一文件在退出标记后多了 `child output at EOF`。命令型 Monitor 的 fd 1 则是 socket，不是 `.output` 的 inode；相同的晚到输出没有出现在任务文件里。这个对照解释了为什么「终态通知」「所有写入者退出」「日志不再变化」不能互相替代，不代表所有模式一律使用这种 fd 类型。

```sh
for tool in Bash Monitor; do
  python3 -B docs/research/probes/leader_exit.py "$tool" inherit --stop-after || break
  python3 -B docs/research/probes/leader_exit.py "$tool" private || break
  python3 -B docs/research/probes/leader_exit.py "$tool" join || break
done
```

**边界：** 这里验证的是本机 2.1.341、`-p`、脚本自然退出后的行为，不是活跃任务遭遇崩溃、强制退出或内存压力时的策略。没有复用 PID，也不据此建议向历史 PID 补发停止信号。Lookout 应明确通知里报告的是谁的退出状态，以及摘要在何时取样；除非能证明所有相关进程均已退出，否则不要写「整棵进程树已清理」。

## 11. 追测：为什么 500 行突发输出只看到了 311 行？

**答案是两次文本截断，而不是 311 行配额。** 对本机 2.1.341、`-p`、命令型 Monitor 的这些样本，以下规则生成的文本与模型请求中真实 `<event>` 正文逐字相同：

1. 每行最多保留前 **500 个 UTF-16 码元**；超出时紧跟字面串 `...(truncated)`，不换行。500 恰好完整保留，501 才截。
2. 用换行拼接同批处理后的各行（上一步的截断标记也占长度）。批正文最多保留前 **3000 个 UTF-16 码元**；超出时再加换行和 `...(truncated)`。正文长 2999、3000、3001 的对照中，仅最后一个被截。截断点可以在一行中间；看到了行号，不等于看到了整行。

| 送入 stdout 的文本 | 模型实际拿到的内容（不计末尾验证标记） |
|---|---|
| 一次输出 `event-0` 到 `event-499` | 完整行 311 条；与 3000 码元前缀加批截断标记逐字相等。不是探针缩短屏幕预览所致 |
| 500 行，每行固定宽 8 / 64 个 ASCII 字符 | 分别是 333 / 46 条完整行。64 字符组中第 47 个编号可见，但那行内容不完整 |
| 同样 500 行、宽 8，分两批 250 行，相隔 800 ms | 完整交付 500 条；两个正文各 2249 字符。与一次写入相比，源行和顺序不变 |
| 单行宽 6000，分别填 ASCII、汉字和 emoji | 三者截后都为 514 个 UTF-16 码元（500 加 14 个标记字符），UTF-8 字节数却分别为 514、1502、1008；不是按字节或 Unicode 码点计数 |
| 10 条各 700 字符的长行 | 先对每行截断再拼接、再对批截断的预测完全匹配；只套一个批上限不能重建相同正文 |

**批次与模型忙闲。** 让写端按固定间隔 flush 10 条短行：一次运行中 50 ms 间隔交付为 4/4/2 条，120 ms 为每批 2 条，200 ms 附近有单条也有双条，300 ms 和 600 ms 均逐条交付。另将模型端的启动回执请求延迟 2.7 秒，两批相隔 800 ms 的 250 行仍分别投递，没有因为模型正在等待响应就合成一条。这个对照支持「批次有时间窗口」，**不能把观测出的约 200 ms 当成固定调度契约**，也不能推出积压队列无限。

**证据与复跑。** [探针](probes/monitor_delivery.py)对照生成的源字节、剥掉 CC 退出标记的 `.output` 和后续请求中的完整事件（不算历史消息重放）。`--check-caps` 不只比长度：它逐字断言预测的有序事件列表、单独的末尾标记及磁盘字节。以上截断组的文件都保留源数据；单行宽 90000 的 emoji 样本也通过了字节对照。这不代表磁盘错误或超大任务仍无损。

```sh
P=docs/research/probes/monitor_delivery.py
python3 -B "$P" 500 8 --original --check-caps
python3 -B "$P" 10 299 --last-extra 2 --check-caps  # 批正文 3001
python3 -B "$P" 1 6000 --fill 😀 --check-caps
python3 -B "$P" 500 8 --batches 2 --hold-ms 2700 --check-caps
python3 -B "$P" 10 24 --batches 10 --gap-ms 50    # 观察分批，不断言固定时间
```

**对 Lookout 的直接影响：** 如果目标是「遇到错误才通知」，要在完整源行上做匹配，然后再缩短通知。若反过来只匹配给模型看的前缀，第 501 个码元以后的错误信息就可能被漏掉。摘要应标明截断并附原日志位置，不让调用方把半行当成完整诊断。
