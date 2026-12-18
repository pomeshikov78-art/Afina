import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, existsSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { config } from '../../api/config.mjs';
import { logAudit, auditStats, closeAudit } from '../../api/audit.mjs';

test('P2-08: NDJSON-аудит ротируется и не теряет записи', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'eng6-audit-'));
  const old = { file: config.audit.file, maxBytes: config.audit.maxBytes, maxFiles: config.audit.maxFiles };
  try {
    config.audit.file = path.join(dir, 'audit.ndjson');
    config.audit.maxBytes = 1024;
    config.audit.maxFiles = 3;
    for (let i = 0; i < 12; i++) {
      assert.equal(logAudit({ event: 'rotation_test', i, pad: 'x'.repeat(200) }).event, 'rotation_test');
    }
    assert.ok(existsSync(config.audit.file));
    assert.ok(existsSync(config.audit.file + '.1'), 'должен быть архив .1');
    assert.ok(existsSync(config.audit.file + '.2'), 'должен быть архив .2');
    const lines = readFileSync(config.audit.file, 'utf8').trim().split('\n');
    for (const line of lines) {
      const rec = JSON.parse(line);
      assert.equal(rec.service, 'eng6-plan');
    }
    const st = auditStats();
    assert.ok(st.writtenBytes <= config.audit.maxBytes);
    assert.ok(st.ringSize >= 12);
    // ротация не должна оставлять файл больше лимита
    for (const f of [config.audit.file, config.audit.file + '.1', config.audit.file + '.2']) {
      if (existsSync(f)) assert.ok(readFileSync(f).length <= config.audit.maxBytes, f);
    }
  } finally {
    await closeAudit();
    config.audit.file = old.file;
    config.audit.maxBytes = old.maxBytes;
    config.audit.maxFiles = old.maxFiles;
    rmSync(dir, { recursive: true, force: true });
  }
});
