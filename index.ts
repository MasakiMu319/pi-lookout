import type {
  ExtensionAPI,
  ExtensionContext,
} from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { Runtime } from "./src/runtime.mjs";
import { Text } from "@earendil-works/pi-tui";
import { Notifications, printable } from "./src/notifications.mjs";

const text = Type.String({ minLength: 1, maxLength: 240 });
const timeoutMs = Type.Optional(
  Type.Integer({
    minimum: 1,
    description: "仅在用户明确要求时设置 Run 超时；省略不设时限。",
  }),
);
const result = (data: unknown) => ({
  content: [{ type: "text" as const, text: JSON.stringify(data) }],
  details: data,
});
const description = Type.String({
  minLength: 1, maxLength: 240,
  description: "简短的单行任务名称，不要复制命令或参数。",
});

export default function lookout(pi: ExtensionAPI) {
  let current: ReturnType<typeof bind> | undefined;
  function bind(ctx: ExtensionContext) {
    const owner = ctx.sessionManager.getSessionId();
    const notifications = new Notifications();
    const runtime = new Runtime(ctx.cwd, (task: any, event: any) =>
      notifications.enqueue(task, event),
    );
    function submit(send: (message: Parameters<ExtensionAPI['sendMessage']>[0]) => void) {
      if (!notifications.pending.size || current?.runtime !== runtime ||
          ctx.sessionManager.getSessionId() !== owner) return;
      const branch = new Set(ctx.sessionManager.getBranch().map((e) => e.id));
      notifications.submit(branch, send);
    }
    const timer = setInterval(() => {
      if (!notifications.pending.size || !ctx.isIdle() || ctx.hasPendingMessages()) return;
      submit((message) => pi.sendMessage(message, { triggerTurn: true }));
    }, 200);
    timer.unref();
    return {
      runtime,
      owner,
      notifications,
      submit,
      dispose() {
        clearInterval(timer);
        notifications.pending.clear();
        return runtime.close();
      },
    };
  }
  pi.registerMessageRenderer("lookout-event", (message, { expanded }) => {
    const details = message.details as { titles?: string[] } | undefined;
    const content = !expanded && details?.titles ? details.titles.join("\n") : String(message.content);
    return new Text(content, 0, 0);
  });
  pi.on("turn_end", (event, ctx) => {
    if (!current || current.owner !== ctx.sessionManager.getSessionId() ||
        event.outcome !== "completed" || !Array.isArray(event.entries)) return;
    // Pi reuses the next tool-result request if one is already due.
    const entries = [...event.entries];
    current.submit((message) => entries.push({ type: "custom_message", ...message }));
    if (entries.length > event.entries.length) return { entries, continue: true };
  });
  pi.on("session_start", (_e, ctx) => {
    if (process.platform === "darwin" && ctx.mode === "tui")
      current = bind(ctx);
  });
  pi.on("session_shutdown", async () => {
    const old = current;
    current = undefined;
    await old?.dispose();
  });
  function active(ctx: ExtensionContext) {
    if (
      !current ||
      ctx.mode !== "tui" ||
      current.owner !== ctx.sessionManager.getSessionId()
    )
      throw Error("Lookout 需要 macOS 交互式本会话");
    return current;
  }
  async function launch(
    kind: "run" | "watch",
    toolCallId: string,
    p: any,
    signal: AbortSignal | undefined,
    ctx: ExtensionContext,
  ) {
    const host = active(ctx);
    if (
      ctx.cwd !== host.runtime.cwd &&
      (await import("node:fs")).realpathSync(ctx.cwd) !== host.runtime.cwd
    )
      throw Error("工作目录已变化，请重新加载");
    const anchor = ctx.sessionManager.getLeafId();
    if (!anchor) throw Error("无法确认发起分支");
    if (signal?.aborted || active(ctx) !== host) throw Error('启动已取消或上下文已变化');
    return result(await host.runtime.start(kind, p, anchor, toolCallId));
  }
  pi.registerTool({
    name: "lookout_run",
    label: "Lookout Run",
    description:
      "显式后台执行绝对路径程序及 argv，PATH 仅 /usr/bin:/bin:/usr/sbin:/sbin。无默认时限，启动不代表成功，终态自动通知。",
    parameters: Type.Object({
      program: Type.String({ pattern: "^/" }),
      args: Type.Array(Type.String(), { maxItems: 256 }),
      description,
      timeoutMs,
    }),
    async execute(_id, p, s, _u, ctx) {
      return launch("run", _id, p, s, ctx);
    },
  });
  pi.registerTool({
    name: "lookout_watch",
    label: "Lookout Watch",
    description:
      "从 EOF 观察工作目录内现有普通文件。仅送出字面匹配，不启动或停止服务。",
    parameters: Type.Object({
      path: text,
      containsAny: Type.Array(Type.String({ minLength: 1, maxLength: 128 }), {
        minItems: 1,
        maxItems: 16,
      }),
      description,
      timeoutMs,
    }),
    async execute(_id, p, s, _u, ctx) {
      return launch("watch", _id, p, s, ctx);
    },
  });
  pi.registerTool({
    name: "lookout_tasks",
    label: "Lookout Tasks",
    description: "列出本运行实例的任务及通知状态。",
    parameters: Type.Object({}),
    async execute(_id, _p, _s, _u, ctx) {
      return result(active(ctx).runtime.list());
    },
  });
  pi.registerTool({
    name: "lookout_stop",
    label: "Lookout Stop",
    description: "停止本实例拥有的任务。stopping 是请求，不是退出。",
    parameters: Type.Object({ id: text }),
    async execute(_id, p, _s, _u, ctx) {
      return result(active(ctx).runtime.stop(p.id));
    },
  });
  pi.registerTool({
    name: "lookout_log",
    label: "Lookout Log",
    description: "读取本任务输出；cursor 单位为字节。观察器返回最近匹配。",
    parameters: Type.Object({
      id: text,
      stream: Type.Optional(
        Type.Union([Type.Literal("stdout"), Type.Literal("stderr")]),
      ),
      cursor: Type.Optional(Type.Integer({ minimum: 0 })),
      limitBytes: Type.Optional(Type.Integer({ minimum: 1, maximum: 16384 })),
    }),
    async execute(_id, p, _s, _u, ctx) {
      return result(
        active(ctx).runtime.log(p.id, p.stream, p.cursor, p.limitBytes),
      );
    },
  });
  pi.registerCommand("lookout", {
    description: "查看或停止本会话的后台任务",
    handler: async (_args, ctx) => {
      const host = active(ctx);
      const mode = _args.trim();
      if (["quiet", "normal", "verbose"].includes(mode)) {
        host.notifications.mode = mode;
        ctx.ui.notify(
          mode === "quiet" ? "自动通知仅发送状态" : mode === "verbose" ? "自动通知包含日志摘要" : "仅观察通知包含匹配摘要",
          "info",
        );
        return;
      }
      const rows = host.runtime.list();
      if (!rows.length) {
        ctx.ui.notify("没有 Lookout 任务", "info");
        return;
      }
      const line = await ctx.ui.select(
        "Lookout：选择任务",
        rows.map((t) => `${t.id}  ${t.state}  ${printable(t.description)}`),
      );
      if (!line || current !== host) return;
      const id = line.split(" ")[0];
      const action = await ctx.ui.select("任务操作", [
        "查看输出",
        "查看 stderr",
        "停止",
      ]);
      if (!action || current !== host) return;
      if (action === "停止") {
        ctx.ui.notify(printable(host.runtime.stop(id)), "info");
        return;
      }
      ctx.ui.notify(
        printable(
          host.runtime.log(id, action === "查看 stderr" ? "stderr" : "stdout"),
        ),
        "info",
      );
    },
  });
}
