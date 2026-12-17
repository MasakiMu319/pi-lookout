# Pi Lookout

一个从零开发的 Pi 扩展。目标是让耗时命令不阻塞对话，并让值得处理的事件主动回到发起任务的会话。

## 首版验收场景

- 启动构建后，Pi 可以继续处理其他工作；构建结束时，原会话收到一次退出状态，模型可按需读取日志。
- 观察服务日志时，匹配到就绪或错误信息才通知。停止观察不停止被观察的服务。
- 在 macOS 上，若无法确认进程仍属于当前任务，就拒绝发送停止信号。

## 本地试用（0.1.0，macOS 交互版）

需要 Pi（本机验证 1.10.0）、Node.js/npm 和 Xcode Command Line Tools。进入本仓库先编译监督程序，再在要运行任务的项目中启动 Pi。扩展使用 Pi 自带的 `typebox`，无需安装运行时 npm 依赖。

```sh
npm run build
LOOKOUT="$PWD/index.ts"
cd /path/to/your/project
pi -e "$LOOKOUT"
```

- 告诉 Pi：“用 `lookout_run` 在后台运行 `/usr/bin/make`，参数 `test`，结束告诉我。”直接启动。**Run 默认不限时**；有明确要求才传 `timeoutMs`。程序须用绝对路径，子进程使用精简环境（`PATH=/usr/bin:/bin:/usr/sbin:/sbin`，脚本解释器也受此限制）；命令本身按当前用户权限运行，并非沙箱。
- 告诉 Pi：“用 `lookout_watch` 观察 `logs/service.log`，收到 `READY` 或 `ERROR` 才通知。”文件需已存在，从当前 EOF 开始。先匹配完整行再取有界摘要，停止观察不会停止服务。Watch 默认 5 分钟。
- `/lookout` 查看任务、日志或停止；`/lookout normal`（默认）仅 Watch 携带匹配摘要；`/lookout quiet` 不带正文，`/lookout verbose` 也附 Run 日志摘要。模型入口是 `lookout_run/watch/tasks/log/stop`（完整名字如 `lookout_tasks`）。Run 的 stdout/stderr 独立，可用字节游标分页。
- 通知按批提交：Pi 完成一轮模型响应和工具执行后，Lookout 在 `turn_end` 将积压事件附到下一次请求；没有后续工作时请求一次继续。空闲时按批主动唤醒。不同时间到达的事件仍可能分开唤醒。`submitted` 指已提交给宿主，不代表模型已读。TUI 默认显示短标题，展开可看结构化内容。

**本版边界：** 只控制监督程序的直属命令，不声称整棵树退出；构建脚本须自行等待实际构建并传递退出码。切换会话、reload、退出时收尾，不支持重新附着。运行日志在 0700 的临时目录中，正常关闭后删除；强退可能留下临时文件。watch 遇到轮转、明显截短或文件消失会关闭并提示重新建立，不自动越过日志间隙。消息只在原实例、发起节点所在分支提交。工具由 Pi 按名字管理。要限制后台执行或观察，请直接禁用 `lookout_run` 或 `lookout_watch`，或将其纳入相应的宿主策略。

当前实现限每实例 4 个 Run、8 个 Watch；Run 日志每任务 64 MiB、每实例累计 512 MiB，Watch 保留最近 128 条匹配。尚未实现设计稿中的跨启动历史、全局日志回收及轮转续读；不覆盖原生 Bash、无 `Ctrl+B` 移交，也不支持 `-p` 或 RPC 启动后台任务。

## 验证

```sh
npm test                                  # 编译 C 监督程序并运行集成和故障注入测试
for c in run watch busy batch switch standalone; do    # 可选：真实 Pi TUI + 独立 tmux + 回环模型，无真实 API 调用
  python3 -B test/tui_probe.py "$c" || break
done
```

[完整设计方案](docs/design/pi-lookout-v1.md)描述目标；[本机 CC 对照实验](docs/research/claude-code-local.md)是设计依据，不等同于 Lookout 已实现行为。
