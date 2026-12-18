/**
 * api/audit.mjs — журнал аудита (требование «Военпреда»).
 *
 * «Каждый запуск алгоритма должен логироваться: кто запросил, какие входные
 * параметры (хэш), время старта, время завершения, статус».
 *
 * Реализация:
 *  • append-only NDJSON-файл (var/audit.ndjson) — внешний аудит, расследование;
 *  • кольцевой буфер в памяти — быстрый GET /api/v1/audit без чтения диска;
 *  • входные данные НЕ логируются целиком (только SHA-256 канонического JSON,
 *    размер и размеры графа) — это и требование режима, и защита от раздувания;
 *  • запись синхронная с fsync (P2-08): событие не теряется при падении процесса;
 *  • ротация по ENG6_AUDIT_MAX_BYTES с архивами .1…N (P2-08).
 */
import {
  closeSync, existsSync, fsyncSync, mkdirSync, openSync, renameSync, statSync, writeSync,
} from 'node:fs';
import path from 'node:path';
import { config } from './config.mjs';
import { canonicalHash } from '../core/validate.mjs';

let fd = null;
let writtenBytes = 0;
let writeErrors = 0;
const ring = [];
let ringPos = 0;

function ensureDir() {
  mkdirSync(path.dirname(config.audit.file), { recursive: true });
}

function ensureFd() {
  if (fd !== null) return fd;
  ensureDir();
  fd = openSync(config.audit.file, 'a');
  writtenBytes = existsSync(config.audit.file) ? statSync(config.audit.file).size : 0;
  return fd;
}

function closeFd() {
  if (fd !== null) {
    try { closeSync(fd); } catch { /* уже закрыт */ }
    fd = null;
  }
}

/** Сдвиг архивов: audit.ndjson → .1 → .2 …; старейший удаляется. */
function rotate() {
  closeFd();
  for (let i = config.audit.maxFiles - 1; i >= 1; i--) {
    const src = `${config.audit.file}.${i}`;
    const dst = `${config.audit.file}.${i + 1}`;
    if (existsSync(src)) {
      try { renameSync(src, dst); } catch { /* конкурент/нет прав — не рвём расчёт */ }
    }
  }
  if (existsSync(config.audit.file)) {
    try { renameSync(config.audit.file, `${config.audit.file}.1`); } catch { /* см. выше */ }
  }
  writtenBytes = 0;
}

/**
 * Хэш и «отпечаток» запроса: SHA-256 канонического JSON + размеры.
 * Отпечаток позволяет доказать, что два запуска получили идентичный вход,
 * не раскрывая содержимого (координаты — охраняемые данные, NFR-02).
 */
export function fingerprint(request) {
  try {
    const nodes = request?.topology?.nodes?.length ?? 0;
    const links = request?.topology?.links?.length ?? 0;
    const demands = request?.demands?.length ?? 0;
    const fleet = request?.fleet?.length ?? 0;
    return {
      sha256: canonicalHash(request ?? null),
      bytes: Buffer.byteLength(JSON.stringify(request ?? null)),
      nodes,
      links,
      demands,
      fleet,
    };
  } catch (err) {
    return { sha256: null, error: String((err && err.message) || err), bytes: 0, nodes: 0, links: 0, demands: 0, fleet: 0 };
  }
}

/**
 * Записать событие аудита.
 * @param {object} rec
 */
export function logAudit(rec) {
  const entry = {
    ts: new Date().toISOString(),
    ...rec,
    service: 'eng6-plan',
    version: config.version,
    env: config.env,
    pid: process.pid,
  };
  if (config.audit.logPayload && rec.payload !== undefined) entry.payloadLogged = true;
  else delete entry.payload;
  ring.push(entry);
  if (ring.length > config.audit.ringSize) ring.shift();
  if (!config.audit.enabled) return entry;
  const line = JSON.stringify(entry) + '\n';
  const bytes = Buffer.byteLength(line);
  try {
    ensureFd();
    if (writtenBytes + bytes > config.audit.maxBytes) rotate();
    ensureFd();
    writeSync(fd, line);
    // fsync: событие аудита не должно исчезнуть при внезапном падении.
    fsyncSync(fd);
    writtenBytes += bytes;
  } catch (err) {
    writeErrors++;
    closeFd();
    process.emitWarning?.(`audit: ошибка записи журнала: ${err.message}`);
  }
  return entry;
}

/** Последние записи журнала (новейшие первыми). */
export function queryAudit({ limit = 50, requestId = null, actor = null, status = null } = {}) {
  const out = [];
  for (let i = ring.length - 1; i >= 0 && out.length < Math.min(limit, ring.length); i--) {
    const e = ring[i];
    if (requestId && e.requestId !== requestId) continue;
    if (actor && e.actor !== actor) continue;
    if (status && e.status !== status) continue;
    out.push(e);
  }
  return out;
}

export function auditStats() {
  return {
    ringSize: ring.length, ringCapacity: config.audit.ringSize, file: config.audit.file,
    writeErrors, enabled: config.audit.enabled, writtenBytes, maxBytes: config.audit.maxBytes,
    maxFiles: config.audit.maxFiles,
  };
}

void ringPos;

/** Закрыть журнал (graceful shutdown). */
export async function closeAudit() {
  closeFd();
}
