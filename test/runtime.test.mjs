import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { Runtime, lineMatcher } from "../src/runtime.mjs";

async function fixture(t) {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(), "lookout-test-"));
  const events = [];
  const r = new Runtime(cwd, (task, e) => events.push({ id: task.id, ...e }));
  t.after(async () => {
    await r.close();
    fs.rmSync(cwd, { recursive: true, force: true });
  });
  return { r, cwd, events };
}
async function until(check) {
  for (let i = 0; i < 150; i++) {
    if (check()) return;
    await delay(20);
  }
  throw Error("timed out");
}
const run = (r, program, args = [], extra = {}) =>
  r.start("run", { program, args, description: "probe", ...extra });
const watch = (r, file, extra = {}) =>
  r.start("watch", {
    path: file,
    containsAny: ["ERROR", "就绪"],
    description: "watch",
    ...extra,
  });

test("Run returns before exit, separates streams, preserves argv, pages logs, submits one terminal", async (t) => {
  const { r, events } = await fixture(t);
  const task = await run(r, "/bin/sh", [
    "-c",
    'sleep .15; printf %s "$1"; echo err >&2; exit 7',
    "sh",
    "x; $(false)",
  ]);
  assert.equal(task.state, "running");
  assert.equal(r.get(task.id).timer, undefined);
  await r.get(task.id).done;
  assert.equal(r.log(task.id).text, "x; $(false)");
  assert.equal(r.log(task.id, "stdout", 3, 3).text, "$(" + "f");
  assert.equal(r.log(task.id, "stderr").text, "err\n");
  assert.equal(events.length, 1);
  assert.equal(events[0].summary, "err\n");
  assert.equal(events[0].exitCode, 7);
  assert.equal(r.stop(task.id).alreadyTerminal, true);
});
test("failed launch differs from an exit code; unknown/foreign IDs never route", async (t) => {
  const { r } = await fixture(t),
    other = (await fixture(t)).r;
  await assert.rejects(run(r, "/no/such/lookout"), /spawn/);
  const job = await run(r, "/bin/sleep", ["2"]);
  assert.throws(() => other.stop(job.id), /not_found/);
  assert.equal(r.stop(job.id).state, "stopping");
  await r.get(job.id).done;
  assert.equal(r.get(job.id).state, "stopped");
});
test("explicit deadline stops target; session cleanup and overlapping stop are idempotent", async (t) => {
  const { r, events } = await fixture(t);
  const job = await run(r, "/bin/sleep", ["10"], { timeoutMs: 100 });
  await r.get(job.id).done;
  assert.equal(events[0].reason, "timeout");
  assert.equal(events[0].state, "stopped");
  const job2 = await run(r, "/bin/sleep", ["10"]);
  r.stop(job2.id);
  await r.close();
  assert.equal(r.get(job2.id).state, "stopped");
});
test("literal crosses UTF-8 chunks at long-line tail; no loss of absolute byte offsets", () => {
  const hits = [];
  const m = lineMatcher(["就绪"], (v) => hits.push(v));
  const buf = Buffer.from("x".repeat(90000) + "就绪\r\nno\n就绪");
  m.write(buf.subarray(0, 90002));
  m.write(buf.subarray(90002));
  m.end();
  assert.equal(hits.length, 2);
  assert.equal(hits[0].offset, 0);
  assert.equal(hits[1].end, buf.length);
  assert.match(hits[0].excerpt, /就绪/);
});
test("watch starts at EOF; stop leaves independent producer running", async (t) => {
  const { r, cwd, events } = await fixture(t);
  const file = path.join(cwd, "service.log");
  fs.writeFileSync(file, "ERROR historical\n");
  const producer = spawn(
    process.execPath,
    [
      "-e",
      `const fs=require('fs');let i=0;const timer=setInterval(()=>{fs.appendFileSync('service.log','ERROR #'+i+++'\\n');if(i===100)clearInterval(timer)},25)`,
    ],
    { cwd },
  );
  t.after(() => {
    producer.kill();
  });
  const w = await watch(r, "service.log");
  await until(() => events.some((e) => e.kind === "match"));
  assert.ok(
    r.log(w.id).matches.every((x) => !x.excerpt.includes("historical")),
  );
  r.stop(w.id);
  await r.get(w.id).done;
  const count = r.log(w.id).matches.length,
    size = fs.statSync(file).size;
  await delay(150);
  assert.ok(fs.statSync(file).size > size);
  assert.equal(r.log(w.id).matches.length, count);
});
test("rejects traversal, symlink and FIFO; rotation closes instead of following replacement", async (t) => {
  const { r, cwd } = await fixture(t);
  fs.writeFileSync(path.join(cwd, "log"), "");
  fs.symlinkSync(cwd, path.join(cwd, "link"));
  assert.equal(
    spawnSync("/usr/bin/mkfifo", [path.join(cwd, "fifo")]).status,
    0,
  );
  for (const file of ["../secret", "link/log", "fifo"])
    await assert.rejects(watch(r, file), /not_regular_file/);
  const task = await watch(r, "log");
  fs.renameSync(path.join(cwd, "log"), path.join(cwd, "log.old"));
  fs.writeFileSync(path.join(cwd, "log"), "ERROR new\n");
  await r.get(task.id).done;
  assert.equal(r.get(task.id).reason, "source_changed_rearm");
});
test("Run does not wait indefinitely for inherited pipes", async (t) => {
  const { r, events } = await fixture(t);
  const job = await run(r, "/bin/sh", ["-c", "sleep 1 & exit 0"]);
  await r.get(job.id).done;
  assert.equal(events[0].exitCode, 0);
  assert.equal(events[0].logIncomplete, true);
});
test("native ownership fault injection: no signal for ECHILD or already reaped target", async (t) => {
  const { cwd } = await fixture(t);
  const bin = path.join(cwd, "guard");
  const c = spawnSync("cc", [
    "-std=c11",
    "-Wall",
    "-Werror",
    "test/ownership.c",
    "-o",
    bin,
  ]);
  assert.equal(c.status, 0, c.stderr.toString());
  for (const scenario of ["lost", "exited", "owned"]) {
    const p = spawnSync(bin, [scenario], {
      stdio: ["ignore", "pipe", "pipe", "pipe"],
    });
    assert.equal(p.status, 0, scenario + ": " + p.output[3]);
  }
});

test("unresponsive direct child receives escalation only after grace period", async (t) => {
  const { r, cwd } = await fixture(t);
  const task = await run(r, process.execPath, [
    "-e",
    "process.on('SIGTERM',()=>{});require('fs').writeFileSync('ready','ok');setInterval(()=>{},1000)",
  ]);
  await until(() => fs.existsSync(path.join(cwd, "ready")));
  const start = Date.now();
  r.stop(task.id);
  await r.get(task.id).done;
  assert.equal(r.get(task.id).signal, 9);
  assert.ok(Date.now() - start >= 1900);
});

test("abrupt host exit closes control pipe; direct worker heartbeat stops", async (t) => {
  const { cwd } = await fixture(t);
  const beat = path.join(cwd, "beat");
  const url = new URL("../src/runtime.mjs", import.meta.url).href;
  const host = spawn(
    process.execPath,
    [
      "--input-type=module",
      "-e",
      `import{Runtime}from ${JSON.stringify(url)};import fs from 'node:fs';const r=new Runtime(process.cwd());await r.start('run',{program:process.execPath,args:['-e',"const f=require('fs');setInterval(()=>f.appendFileSync('beat','.'),30);setTimeout(()=>process.exit(),5000)"],description:'EOF'});while(!fs.existsSync('beat')||fs.statSync('beat').size<2)await new Promise(r=>setTimeout(r,20));process.exit(0);`,
    ],
    { cwd, env: { ...process.env, TMPDIR: cwd }, stdio: "ignore" },
  );
  const code = await new Promise((resolve) => host.once("exit", resolve));
  assert.equal(code, 0);
  await delay(250);
  const n = fs.statSync(beat).size;
  await delay(250);
  assert.equal(fs.statSync(beat).size, n);
});
