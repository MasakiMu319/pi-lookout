import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { randomUUID } from "node:crypto";
import { fileURLToPath } from "node:url";
import { createInterface } from "node:readline";

const helper = fileURLToPath(new URL("../build/lookout", import.meta.url));
const MiB = 1024 ** 2;
const active = (t) => !t.finished;
const view = (t) => ({
  id: t.id,
  kind: t.kind,
  description: t.description,
  state: t.state,
  started: t.started,
  reason: t.reason,
  exitCode: t.exitCode,
  signal: t.signal,
  logIncomplete: t.incomplete,
  notification: t.notification,
});

// Search byte literals across chunk boundaries while retaining only a bounded context per line.
export function lineMatcher(words, onMatch) {
  const needles = words.map((w) => Buffer.from(w)),
    keep = Math.max(...needles.map((b) => b.length)) - 1;
  let overlap = Buffer.alloc(0),
    hit,
    offset = 0,
    start = 0;
  function finish() {
    if (hit !== undefined)
      onMatch({ offset: start, end: offset, excerpt: hit });
    overlap = Buffer.alloc(0);
    hit = undefined;
    start = offset;
  }
  return {
    write(chunk) {
      let i = 0;
      while (i < chunk.length) {
        const lf = chunk.indexOf(10, i),
          j = lf < 0 ? chunk.length : lf;
        if (hit === undefined) {
          const b = Buffer.concat([overlap, chunk.subarray(i, j)]);
          for (const w of needles) {
            const k = b.indexOf(w);
            if (k >= 0) {
              hit = b
                .subarray(
                  Math.max(0, k - 80),
                  Math.min(b.length, k + w.length + 128),
                )
                .toString("utf8")
                .replace(/\r$/, "");
              break;
            }
          }
          overlap = Buffer.from(b.subarray(Math.max(0, b.length - keep)));
        }
        offset += j - i;
        if (lf < 0) break;
        offset++;
        finish();
        i = j + 1;
      }
    },
    end: finish,
  };
}

export class Runtime {
  constructor(cwd, notify = () => {}) {
    this.cwd = fs.realpathSync(cwd);
    this.notify = notify;
    this.tasks = new Map();
    this.closed = false;
    this.cwdFd = fs.openSync(
      this.cwd,
      fs.constants.O_RDONLY |
        fs.constants.O_DIRECTORY |
        fs.constants.O_NOFOLLOW,
    );
    this.dir = fs.mkdtempSync(path.join(os.tmpdir(), "pi-lookout-"));
    this.total = 0;
  }
  list() {
    return [...this.tasks.values()].map(view);
  }
  get(id) {
    const t = this.tasks.get(id);
    if (!t) throw Error("not_found");
    return t;
  }
  stop(id, reason = "user") {
    const t = this.get(id);
    if (t.state === "unknown") throw Error("stop_refused");
    if (t.finished) return { ...view(t), alreadyTerminal: true };
    if (!t.reason) {
      t.reason = reason;
      t.state = "stopping";
      t.proc.stdin.end();
    }
    return view(t);
  }
  log(id, stream = "stdout", cursor, limit = 4096) {
    const t = this.get(id);
    if (t.kind === "watch")
      return {
        matches: [...t.matches],
        overwritten: t.overwritten,
        source: t.source,
      };
    if (!["stdout", "stderr"].includes(stream)) throw Error("invalid stream");
    const size = t.sizes[stream],
      len = Math.min(16384, Math.max(1, limit)),
      from = Math.min(size, Math.max(0, cursor ?? size - len));
    const fd = fs.openSync(path.join(this.dir, id + "." + stream), "r");
    try {
      const b = Buffer.alloc(Math.min(len, size - from));
      const n = fs.readSync(fd, b, 0, b.length, from);
      return {
        id,
        stream,
        from,
        next: from + n,
        size,
        text: b.subarray(0, n).toString("utf8"),
      };
    } finally {
      fs.closeSync(fd);
    }
  }
  async start(kind, p, anchor, toolCallId) {
    if (this.closed || process.platform !== "darwin")
      throw Error("unsupported or closed session");
    if (!["run", "watch"].includes(kind)) throw Error("invalid kind");
    if (
      [...this.tasks.values()].filter((t) => t.kind === kind && active(t))
        .length >= (kind === "run" ? 4 : 8)
    )
      throw Error("limit_reached");
    if (kind === "run" && !path.isAbsolute(p.program))
      throw Error("program must be absolute");
    if (
      kind === "watch" &&
      (!p.containsAny?.length ||
        p.containsAny.length > 16 ||
        p.containsAny.some((w) => !w || [...w].length > 128))
    )
      throw Error("invalid literal filters");
    const timeout = p.timeoutMs ?? (kind === "watch" ? 300000 : undefined);
    if (
      timeout !== undefined &&
      (!Number.isSafeInteger(timeout) ||
        timeout < 1 ||
        timeout > Number.MAX_SAFE_INTEGER - Date.now() ||
        (kind === "watch" && timeout > 7200000))
    )
      throw Error("invalid timeout");
    fs.accessSync(helper, fs.constants.X_OK);
    const id = (kind === "run" ? "r_" : "w_") + randomUUID(),
      t = {
        id,
        kind,
        description: p.description,
        anchor,
        toolCallId,
        started: Date.now(),
        state: "starting",
        sizes: { stdout: 0, stderr: 0 },
        matches: [],
        overwritten: 0,
        source: p.path,
        base: 0,
      };
    const fds = {};
    try {
      if (kind === "run")
        for (const s of ["stdout", "stderr"])
          fds[s] = fs.openSync(path.join(this.dir, id + "." + s), "wx", 0o600);
      t.proc = spawn(
        helper,
        kind === "run"
          ? ["run", p.program, ...(p.args ?? [])]
          : ["watch", p.path],
        {
          detached: true,
          env: {
            PATH: "/usr/bin:/bin:/usr/sbin:/sbin",
            HOME: os.homedir(),
            LANG: "en_US.UTF-8",
          },
          stdio: ["pipe", "pipe", "pipe", "pipe", this.cwdFd],
        },
      );
    } catch (e) {
      for (const fd of Object.values(fds)) fs.closeSync(fd);
      throw e;
    }
    this.tasks.set(id, t);
    const cp = t.proc;
    cp.stdin.on("error", () => {});
    let ok,
      bad,
      done,
      ready = false,
      status;
    const launched = new Promise((r, j) => {
      ok = r;
      bad = j;
    });
    t.done = new Promise((r) => (done = r));
    const matcher =
      kind === "watch"
        ? lineMatcher(p.containsAny, (m) => {
            m.offset += t.base;
            m.end += t.base;
            t.matches.push(m);
            if (t.matches.length > 128) {
              t.matches.shift();
              t.overwritten++;
            }
            if (!t.batch) t.batch = { count: 0 };
            t.batch.count++;
            t.batch.last = m;
            if (!t.flush) t.flush = setTimeout(() => flush(), 250);
          })
        : null;
    const flush = () => {
      clearTimeout(t.flush);
      t.flush = null;
      if (t.batch && !this.closed)
        this.notify(t, { kind: "match", ...t.batch });
      t.batch = null;
    };
    const store = (s, b) => {
      if (t.finished) return;
      if (matcher) {
        if (s === "stdout") matcher.write(b);
        return;
      }
      const n = Math.max(
        0,
        Math.min(
          b.length,
          64 * MiB - t.sizes.stdout - t.sizes.stderr,
          512 * MiB - this.total,
        ),
      );
      try {
        let off = 0;
        while (off < n) {
          const wrote = fs.writeSync(fds[s], b, off, n - off);
          if (!wrote) throw Error("short write");
          off += wrote;
          t.sizes[s] += wrote;
          this.total += wrote;
        }
        if (n < b.length) throw Error("log_limit");
      } catch {
        t.incomplete = true;
        this.stop(id, "log_incomplete");
      }
    };
    cp.stdout.on("data", (b) => store("stdout", b));
    cp.stderr.on("data", (b) => store("stderr", b));
    if (matcher) cp.stdout.pause();
    for (const s of [cp.stdout, cp.stderr])
      s.on("error", () => {
        t.incomplete = true;
      });
    const rl = createInterface({ input: cp.stdio[3] });
    rl.on("error", () => {});
    rl.on("line", (line) => {
      const [op, a, b] = line.split(" ");
      if (op === "READY") {
        ready = true;
        t.base = Number(a) || 0;
        if (matcher) cp.stdout.resume();
        if (!t.reason) t.state = kind === "run" ? "running" : "watching";
        ok(view(t));
      } else if (op === "EXIT" || op === "SIGNAL") {
        if (op === "EXIT") t.exitCode = Number(a);
        else t.signal = Number(a);
        status =
          Number(b) > 0
            ? "stopped"
            : op === "EXIT" && a === "0"
              ? "exited"
              : "failed";
      } else if (op === "CLOSED")
        status = t.reason === "timeout" ? "expired" : "closed";
      else if (op === "CHANGED") {
        status = "closed";
        t.reason = "source_changed_rearm";
      } else if (op === "ERROR") {
        status = ready && kind === "run" ? "unknown" : "failed";
        t.reason = line;
      }
    });
    let drain;
    cp.once("exit", () => {
      drain = setTimeout(() => {
        for (const s of [cp.stdout, cp.stderr])
          if (!s.readableEnded) {
            t.incomplete = true;
            s.destroy();
          }
      }, 250);
    });
    cp.once("error", (e) => {
      t.reason = e.message;
    });
    cp.once("close", () => {
      clearTimeout(drain);
      clearTimeout(t.timer);
      matcher?.end();
      flush();
      t.finished = true;
      t.state = status ?? (ready ? "unknown" : "failed");
      for (const fd of Object.values(fds)) fs.closeSync(fd);
      if (!ready) bad(Error(t.reason ?? "helper did not start"));
      else if (!this.closed) {
        let summary = "";
        if (kind === "run") {
          const s =
            t.sizes.stderr && t.state !== "exited"
              ? "stderr"
              : t.sizes.stdout
                ? "stdout"
                : "stderr";
          try {
            summary = this.log(id, s, undefined, 1400).text;
          } catch {
            t.incomplete = true;
          }
        }
        this.notify(t, { ...view(t), type: "terminal", summary });
      }
      done();
    });
    // Node timers above ~24.8 days overflow. Chain timers, never invent a Run deadline.
    if (timeout !== undefined) {
      const end = Date.now() + timeout;
      const arm = () => {
        if (t.finished) return;
        const left = end - Date.now();
        if (left <= 0) this.stop(id, "timeout");
        else t.timer = setTimeout(arm, Math.min(left, 2147483647));
      };
      arm();
    }
    return launched;
  }
  async close() {
    if (!this.closed) fs.closeSync(this.cwdFd);
    this.closed = true;
    const all = [...this.tasks.values()];
    for (const t of all) if (!t.finished) this.stop(t.id, "session_end");
    const cleanup = Promise.all(all.map((t) => t.done)).then(() =>
      fs.rmSync(this.dir, { recursive: true, force: true }),
    );
    let timer;
    try {
      await Promise.race([
        cleanup,
        new Promise((r) => {
          timer = setTimeout(r, 3200);
        }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  }
}
