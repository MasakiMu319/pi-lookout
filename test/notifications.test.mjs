import test from 'node:test';
import assert from 'node:assert/strict';
import { Notifications } from '../src/notifications.mjs';

const task = (id, anchor = 'here') => ({
  id, anchor, kind: 'run', description: 'build\n\x1b[31mfoo', toolCallId: `call-${id}`,
});
const exit = () => ({ type: 'terminal', state: 'exited', exitCode: 0, summary: 'noisy' });
const match = (offset) => ({ kind: 'match', count: 1, last: { offset, excerpt: 'READY' } });
const branch = new Set(['here']);
const records = (message) => message.content.split('\n').slice(1).map(JSON.parse);

test('one submission for eligible tasks, no replay, other branch remains pending', () => {
  const queue = new Notifications();
  const messages = [];
  const send = m => messages.push(m);
  const other = task('c', 'elsewhere');
  for (const t of [task('a'), task('b'), other]) queue.enqueue(t, exit());
  queue.submit(branch, send);
  queue.submit(branch, send);
  assert.equal(messages.length, 1);
  assert.deepEqual(records(messages[0]).map(r => r.toolCallId), ['call-a', 'call-b']);
  assert.doesNotMatch(messages[0].content, /noisy/);
  assert.doesNotMatch(messages[0].details.titles[0], /[\n\x1b]/);
  assert.equal(other.notification, 'other_branch');
  queue.mode = 'verbose';
  queue.submit(new Set(['elsewhere']), send);
  assert.equal(records(messages[1])[0].excerpt, 'noisy');
  assert.equal(other.notification, 'submitted');
});

test('throttled matches merge into terminal without delaying it; quiet omits excerpts', () => {
  const queue = new Notifications();
  const watch = { ...task('w'), kind: 'watch' };
  const messages = [];
  const send = m => messages.push(m);
  queue.enqueue(watch, match(0));
  queue.submit(branch, send, 0);
  assert.equal(records(messages[0])[0].excerpt, 'READY');
  queue.enqueue(watch, match(10));
  queue.enqueue(watch, match(20));
  queue.submit(branch, send, 1);
  assert.equal(messages.length, 1);
  queue.mode = 'quiet';
  queue.enqueue(watch, { type: 'terminal', state: 'closed' });
  queue.submit(branch, send, 2);
  const [r] = records(messages[1]);
  assert.equal(r.count, 2);
  assert.equal(r.offset, 20);
  assert.equal(r.excerpt, undefined);
  assert.equal(r.state, 'closed');
});

test('failed idle send marks the entire batch undelivered', () => {
  const queue = new Notifications();
  const tasks = [task('a'), task('b')];
  for (const t of tasks) queue.enqueue(t, exit());
  queue.submit(branch, () => { throw Error('closed'); });
  assert.ok(tasks.every(t => t.notification === 'undelivered'));
});
