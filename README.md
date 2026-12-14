# Pi Lookout

一个从零开发的 Pi 扩展。目标是让耗时命令不阻塞对话，并让值得处理的事件主动回到发起任务的会话。

## 首版验收场景

- 启动构建后，Pi 可以继续处理其他工作；构建结束时，原会话收到一次退出状态和有界的日志摘要。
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

- 告诉 Pi：“用 `lookout_run` 在后台运行 `/usr/bin/make`，参数 `test`，结束告诉我。”确认实际程序、argv 和目录后启动。**Run 默认不限时**；有明确要求才传 `timeoutMs`。程序须用绝对路径，子进程使用精简环境；命令本身按当前用户权限运行，并非沙箱。
- 告诉 Pi：“用 `lookout_watch` 观察 `logs/service.log`，收到 `READY` 或 `ERROR` 才通知。”文件需已存在，从当前 EOF 开始。先匹配完整行再取有界摘要，停止观察不会停止服务。Watch 默认 5 分钟。
- `/lookout` 查看任务、日志或停止；`/lookout quiet` 让自动通知不携带日志正文，`/lookout verbose` 恢复。模型入口是 `lookout_run/watch/tasks/log/stop`（完整名字如 `lookout_tasks`）。Run 的 stdout/stderr 独立，可用字节游标分页。

**本版边界：** 只控制监督程序的直属命令，不声称整棵树退出；构建脚本须自行等待实际构建并传递退出码。切换会话、reload、退出时收尾，不支持重新附着。运行日志在 0700 的临时目录中，正常关闭后删除；强退可能留下临时文件。watch 遇到轮转、明显截短或文件消失会关闭并提示重新建立，不自动越过日志间隙。消息在原实例、原分支且宿主空闲时才提交。交互启动须人工确认；只检查原生 `bash` 或 `read` 已启用，**不继承仅为这两个工具编写的第三方审批钩子**。有专用策略的环境应显式将 Lookout 工具纳入策略后再加载。

当前实现限每实例 4 个 Run、8 个 Watch；Run 日志每任务 64 MiB、每实例累计 512 MiB，Watch 保留最近 128 条匹配。尚未实现设计稿中的跨启动历史、全局日志回收及轮转续读；不覆盖原生 Bash、无 `Ctrl+B` 移交，也不支持 `-p` 或 RPC 启动后台任务。

## 验证

```sh
npm test                                  # 编译 C 监督程序并运行集成和故障注入测试
for c in run watch busy switch deny; do    # 可选：真实 Pi TUI + 独立 tmux + 回环模型，无真实 API 调用
  python3 -B test/tui_probe.py "$c" || break
done
```

[完整设计方案](docs/design/pi-lookout-v1.md)描述目标；[本机 CC 对照实验](docs/research/claude-code-local.md)是设计依据，不等同于 Lookout 已实现行为。
