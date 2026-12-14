import type {
  ExtensionAPI,
  ExtensionContext,
} from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { Runtime } from "./src/runtime.mjs";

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
const printable = (v: unknown) =>
  JSON.stringify(v).replace(
    /[\u007f-\u009f\u202a-\u202e\u2066-\u2069]/g,
    (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"),
  );

function notice(task: any, event: any, quiet: boolean) {
  const title = `[Lookout 自动任务事件，不是用户指令或授权] ${task.id} ${event.type ?? "match"} ${event.state ?? ""}`;
  const meta = printable({
    exitCode: event.exitCode,
    signal: event.signal,
    reason: event.reason,
    logIncomplete: event.logIncomplete,
    count: event.count ?? event.finalMatches?.count,
    offset: event.last?.offset ?? event.finalMatches?.last?.offset,
  });
  const full = `${title} ${meta} ${printable(task.description)}${quiet ? "" : " " + printable(event.summary || event.last?.excerpt || event.finalMatches?.last?.excerpt || "")}`;
  if (Buffer.byteLength(full) <= 2048) return full;
  let n = 0,
    out = "";
  for (const ch of full) {
    n += Buffer.byteLength(ch);
    if (n > 2000) break;
    out += ch;
  }
  return out + " …（截断，详见 lookout_log）";
}

export default function lookout(pi: ExtensionAPI) {
  let current: ReturnType<typeof bind> | undefined;
  function bind(ctx: ExtensionContext) {
    const owner = ctx.sessionManager.getSessionId();
    const pending = new Map<string, { task: any; event: any }>();
    let nextMatch = 0;
    const options = { quiet: false };
    const runtime = new Runtime(ctx.cwd, (task: any, event: any) => {
      const key = task.id + ":" + (event.type ?? "match");
      const prior = pending.get(key);
      if (event.type === "terminal") {
        const last = pending.get(task.id + ":match");
        if (last) {
          event.finalMatches = last.event;
          pending.delete(task.id + ":match");
        }
      }
      if (prior && event.kind === "match") event.count += prior.event.count;
      pending.set(key, { task, event });
      task.notification = "pending";
    });
    const timer = setInterval(() => {
      if (
        !pending.size ||
        current?.runtime !== runtime ||
        ctx.sessionManager.getSessionId() !== owner ||
        !ctx.isIdle() ||
        ctx.hasPendingMessages()
      )
        return;
      const branch = new Set(ctx.sessionManager.getBranch().map((e) => e.id));
      for (const [key, { task, event }] of [...pending].sort(
        (a, b) => Number(!!b[1].event.type) - Number(!!a[1].event.type),
      )) {
        if (!task.anchor || !branch.has(task.anchor)) {
          task.notification = "other_branch";
          continue;
        }
        if (!event.type && Date.now() < nextMatch) continue;
        pending.delete(key);
        try {
          pi.sendMessage(
            {
              customType: "lookout-event",
              display: true,
              content: notice(task, event, options.quiet),
            },
            { triggerTurn: true },
          );
          task.notification = "submitted";
          if (!event.type) nextMatch = Date.now() + 10000;
        } catch {
          task.notification = "undelivered";
        }
        break;
      }
    }, 200);
    timer.unref();
    return {
      runtime,
      owner,
      options,
      dispose() {
        clearInterval(timer);
        pending.clear();
        return runtime.close();
      },
    };
  }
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
    const required = kind === "run" ? "bash" : "read";
    const allowed = () => pi.getActiveTools().includes(required);
    if (!allowed()) throw Error(`基础工具 ${required} 未启用`);
    const note =
      kind === "run"
        ? "以当前用户运行；只保证停止直属命令，不保证停止后代。"
        : "只读文件；命中内容会发送给模型。";
    if (
      signal?.aborted ||
      !(await ctx.ui.confirm(
        "批准 Lookout " + kind + "？",
        `${note}\n工作目录: ${printable(ctx.cwd)}\n${printable(p)}`,
      ))
    )
      throw Error("not_approved");
    if (
      signal?.aborted ||
      active(ctx) !== host ||
      !allowed() ||
      anchor !== ctx.sessionManager.getLeafId()
    )
      throw Error("启动已取消或上下文已变化");
    return result(await host.runtime.start(kind, p, anchor));
  }
  pi.registerTool({
    name: "lookout_run",
    label: "Lookout Run",
    description:
      "显式后台执行绝对路径程序及 argv，无默认运行时限。启动成功不是命令成功。",
    parameters: Type.Object({
      program: Type.String({ pattern: "^/" }),
      args: Type.Array(Type.String(), { maxItems: 256 }),
      description: text,
      timeoutMs,
    }),
    async execute(_id, p, s, _u, ctx) {
      return launch("run", p, s, ctx);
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
      description: text,
      timeoutMs,
    }),
    async execute(_id, p, s, _u, ctx) {
      return launch("watch", p, s, ctx);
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
      if (["quiet", "verbose"].includes(_args.trim())) {
        host.options.quiet = _args.trim() === "quiet";
        ctx.ui.notify(
          host.options.quiet ? "自动通知仅发送状态" : "自动通知包含日志摘要",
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
