import test from 'node:test';
import assert from 'node:assert/strict';
import { config } from '../../api/config.mjs';
import { ApiServer, normalizeMetricRoute } from '../../api/server.mjs';
import { TaskStore } from '../../api/tasks.mjs';
import { WorkerPool, autoWorkerHeapMb } from '../../api/pool.mjs';

test('metric route normalization не создаёт серию на каждый URL (P1-07)', () => {
  assert.equal(normalizeMetricRoute('GET /healthz'), 'GET /healthz');
  assert.equal(normalizeMetricRoute('POST /api/v1/plan/sync'), 'POST /api/v1/plan/sync');
  assert.equal(normalizeMetricRoute('GET /api/v1/tasks/abc-123'), 'GET /api/v1/tasks/{id}');
  assert.equal(normalizeMetricRoute('GET /api/v1/random/one'), 'GET /api/v1/__unknown__');
  assert.equal(normalizeMetricRoute('GET /random/one'), 'GET /__static__');
  assert.equal(normalizeMetricRoute('GET /random/two'), 'GET /__static__');
  assert.equal(normalizeMetricRoute('POST /random/one'), 'POST /__other__');
});

test('TaskStore соблюдает maxResultBytes (P2-03)', () => {
  const store = new TaskStore({ maxResultBytes: 32, maxStoredResults: 8 });
  store.create({ taskId: 't1', actor: 'a', requestId: 'r', endpoint: '/x', inputSha256: 'h', inputBytes: 1, nodes: 1, links: 0, demands: 0, mode: 'async' });
  const rec = store.setResult('t1', { ok: true, payload: 'x'.repeat(100) });
  assert.equal(rec.resultRef, null);
  assert.equal(rec.resultTooLarge, true);
  assert.ok(rec.resultBytes > 32);
  const view = TaskStore.view(rec, { includeResult: true });
  assert.equal(view.result, undefined);
  assert.equal(view.resultTooLarge, undefined); // флаг не обязан попадать в публичное view
});

test('autoWorkerHeapMb учитывает constrainedMemory и остаётся в разумных границах', () => {
  const one = autoWorkerHeapMb(1);
  const two = autoWorkerHeapMb(2);
  assert.ok(one >= 192 && one <= 1536);
  assert.ok(two >= 192 && two <= 1536);
  assert.ok(two <= one);
});

test('trySubmit не пропускает задачу при заполненной очереди', () => {
  const p = Object.create(WorkerPool.prototype);
  p.closed = false;
  p.queue = [{ taskId: 'a' }];
  p.maxQueue = 1;
  p.taskTimeoutMs = 1000;
  p.size = 1;
  p.stats = { rejectedQueueFull: 0 };
  const r = p.trySubmit('b', {}, {});
  assert.equal(r.ok, false);
  assert.equal(r.error.code, 'QUEUE_FULL');
  assert.equal(p.queue.length, 1);
});

test('invalid JSON и пустое тело не оставляют inflight-байты (P0-03)', async () => {
  const cfg = {
    ...config,
    env: 'test',
    http: { ...config.http, host: '127.0.0.1', port: 0, maxBodyBytes: 1024 * 1024 },
    pool: { ...config.pool, maxInflightBytes: 1024 * 1024 },
    auth: { ...config.auth, enabled: false, requireRequestor: false },
    metrics: { ...config.metrics, enabled: true },
  };
  const fakePool = {
    status: () => ({ queueLength: 0, maxQueue: 8, busy: 0, workers: 1, ready: 1, maxQueue: 8 }),
    trySubmit: () => ({ ok: false, error: Object.assign(new Error('not used'), { code: 'POOL_CLOSED' }) }),
    submit: () => Promise.reject(new Error('not used')),
    close: async () => {},
  };
  const app = new ApiServer({ config: cfg, pool: fakePool });
  const info = await app.listen();
  const url = `http://127.0.0.1:${info.port}/api/v1/plan/sync`;
  try {
    for (const body of ['{', '{"bad":', '']) {
      const r = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body });
      assert.ok([400, 422].includes(r.status), `unexpected ${r.status}`);
    }
    assert.equal(app.inflightBytes, 0, 'inflight-bytes должны вернуться в 0');
    const health = await fetch(`http://127.0.0.1:${info.port}/healthz`);
    assert.equal(health.status, 200);
  } finally {
    await app.close();
  }
});
