import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { config } from '../../api/config.mjs';
import { logAudit, verifyAudit, closeAudit } from '../../api/audit.mjs';

test('R-08: аудит — хэш-цепочка переживает ротацию и обнаруживает подмену', async () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'eng6-chain-'));
  const old = { file: config.audit.file, maxBytes: config.audit.maxBytes, maxFiles: config.audit.maxFiles };
  try {
    config.audit.file = path.join(dir, 'audit.ndjson');
    config.audit.maxBytes = 1200;
    config.audit.maxFiles = 4;
    for (let i = 0; i < 14; i++) {
      logAudit({ event: 'chain_test', i, actor: 'tester', pad: 'x'.repeat(80) });
    }
    await closeAudit();
    const good = verifyAudit();
    assert.equal(good.ok, true, JSON.stringify(good.broken_at));
    assert.equal(good.legacy, 0);
    assert.ok(good.checked >= 10, `проверено ${good.checked}`);
    assert.equal(good.broken_at, null);
    assert.ok(good.last_hash && good.last_hash.length === 64);

    // Подмена содержимого без пересчёта hash должна ломать цепочку.
    const lines = readFileSync(config.audit.file, 'utf8').trim().split('\n');
    assert.ok(lines.length >= 2, 'в current должно быть минимум 2 записи');
    const rec = JSON.parse(lines[1]);
    rec.actor = 'подменён';
    lines[1] = JSON.stringify(rec);
    writeFileSync(config.audit.file, lines.join('\n') + '\n');
    const bad = verifyAudit();
    assert.equal(bad.ok, false);
    assert.equal(bad.broken_at.reason, 'hash_mismatch');
    assert.equal(bad.broken_at.line, 2);
  } finally {
    await closeAudit();
    config.audit.file = old.file;
    config.audit.maxBytes = old.maxBytes;
    config.audit.maxFiles = old.maxFiles;
    rmSync(dir, { recursive: true, force: true });
  }
});
