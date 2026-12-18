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
  closeSync, existsSync, fsyncSync, mkdirSync, openSync, readSync, renameSync, statSync, writeSync,
} from 'node:fs';
import { StringDecoder } from 'node:string_decoder';
import path from 'node:path';
import { config } from './config.mjs';
import { canonicalHash } from '../core/validate.mjs';

let fd = null;
let writtenBytes = 0;
let writeErrors = 0;
const ring = [];
let ringPos = 0;
/**
 * R-08: хвост хэш-цепочки. Каждая запись содержит prev_hash и hash =
 * SHA-256 канонического JSON записи без поля hash. Цепочка переживает
 * ротацию (новый файл продолжает хвост архива) и проверяется
 * GET /api/v1/audit/verify. Старые записи без hash считаются legacy.
 */
let chainPrev = null;
let activePath = null;

/**
 * Построчное чтение без загрузки всего журнала в память: при лимите
 * 100 МБ × 6 файлов readFileSync на /audit/verify мог съесть ~600 МБ.
 */
function* linesOf(file) {
  const fd = openSync(file, 'r');
  const decoder = new StringDecoder('utf8');
  const buf = Buffer.alloc(64 * 1024);
  let carry = '';
  try {
    for (;;) {
      const n = readSync(fd, buf, 0, buf.length, null);
      if (n <= 0) break;
      carry += decoder.write(buf.subarray(0, n));
      let idx;
      while ((idx = carry.indexOf('\n')) !== -1) {
        yield carry.slice(0, idx);
        carry = carry.slice(idx + 1);
      }
    }
    carry += decoder.end();
    if (carry) yield carry;
  } finally {
    closeSync(fd);
  }
}

function lastHashIn(file) {
  try {
    let last = null;
    for (const line of linesOf(file)) if (line.trim()) last = line.trim();
    if (!last) return null;
    const rec = JSON.parse(last);
    return typeof rec.hash === 'string' ? rec.hash : null;
  } catch { /* файла нет или он повреждён — цепочка начнётся заново */ }
  return null;
}

function seedChain(file, size) {
  if (activePath === file && size > 0) return;
  activePath = file;
  let seed = null;
  if (size > 0) seed = lastHashIn(file);
  else {
    // После ротации current пуст: продолжаем хвост самого свежего архива.
    for (let i = 1; i <= config.audit.maxFiles; i++) {
      const f = `${file}.${i}`;
      if (existsSync(f)) {
        seed = lastHashIn(f);
        if (seed) break;
      }
    }
  }
  chainPrev = seed;
}

function ensureDir() {
  mkdirSync(path.dirname(config.audit.file), { recursive: true });
}

function ensureFd() {
  if (fd !== null) return fd;
  ensureDir();
  fd = openSync(config.audit.file, 'a');
  writtenBytes = existsSync(config.audit.file) ? statSync(config.audit.file).size : 0;
  seedChain(config.audit.file, writtenBytes);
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
  let ready = true;
  if (config.audit.enabled) {
    try { ensureFd(); } catch (err) {
      ready = false;
      writeErrors++;
      closeFd();
      process.emitWarning?.(`audit: ошибка открытия журнала: ${err.message}`);
    }
  }
  entry.prev_hash = chainPrev;
  entry.hash = canonicalHash(entry);
  ring.push(entry);
  if (ring.length > config.audit.ringSize) ring.shift();
  // При выключенном аудите хвост не двигаем: после повторного включения
  // новая запись должна ссылаться на последнюю реально записанную.
  if (!config.audit.enabled) return entry;
  if (!ready) return entry;
  let line = JSON.stringify(entry) + '\n';
  let bytes = Buffer.byteLength(line);
  try {
    if (writtenBytes + bytes > config.audit.maxBytes) rotate();
    ensureFd();
    // После ротации хвост мог быть подхвачен из архива — пересчитываем
    // ссылку и hash, чтобы цепочка осталась непрерывной.
    if (entry.prev_hash !== chainPrev) {
      entry.prev_hash = chainPrev;
      entry.hash = canonicalHash(entry);
      line = JSON.stringify(entry) + '\n';
      bytes = Buffer.byteLength(line);
    }
    writeSync(fd, line);
    // fsync: событие аудита не должно исчезнуть при внезапном падении.
    fsyncSync(fd);
    writtenBytes += bytes;
    chainPrev = entry.hash;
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

/**
 * R-08: проверка хэш-цепочки по всем сохранившимся файлам (архивы + current).
 *
 * Проверяются: hash = SHA-256(канонический JSON без hash) и prev_hash =
 * hash предыдущей записи. Первая цепочечная запись самого старого файла
 * задаёт baseline (он мог быть обрезан ротацией). Записи без hash/prev_hash —
 * legacy: они не участвуют в цепочке, но перечисляются в счётчике.
 *
 * @returns {{ok:boolean, checked:number, legacy:number, files:number,
 *   baseline_hash:string|null, last_hash:string|null, broken_at:object|null}}
 */
export function verifyAudit() {
  const files = [];
  for (let i = config.audit.maxFiles; i >= 1; i--) {
    const f = `${config.audit.file}.${i}`;
    if (existsSync(f)) files.push(f);
  }
  if (existsSync(config.audit.file)) files.push(config.audit.file);

  let prev = null;
  let baseline = null;
  let checked = 0;
  let legacy = 0;
  let firstChain = true;
  let broken = null;

  outer:
  for (const file of files) {
    let lineNo = 0;
    try {
      for (const rawLine of linesOf(file)) {
        lineNo++;
        const raw = rawLine.trim();
        if (!raw) continue;
        let rec;
        try { rec = JSON.parse(raw); } catch {
          broken = { file: path.basename(file), line: lineNo, reason: 'invalid_json' };
          break outer;
        }
        const hasHash = typeof rec?.hash === 'string';
        const hasPrevField = Object.prototype.hasOwnProperty.call(rec ?? {}, 'prev_hash');
        const prevOk = rec?.prev_hash === null || typeof rec?.prev_hash === 'string';
        if (!hasHash && !hasPrevField) { legacy++; prev = null; continue; }
        if (!hasHash || !hasPrevField || !prevOk) {
          broken = { file: path.basename(file), line: lineNo, reason: 'incomplete_chain_fields' };
          break outer;
        }
        const { hash, ...body } = rec;
        const actual = canonicalHash(body);
        if (actual !== hash) {
          broken = {
            file: path.basename(file), line: lineNo, reason: 'hash_mismatch',
            expected: hash, actual,
          };
          break outer;
        }
        if (firstChain) {
          baseline = rec.prev_hash;
          firstChain = false;
        } else if (rec.prev_hash !== prev) {
          broken = {
            file: path.basename(file), line: lineNo, reason: 'prev_hash_mismatch',
            expected: prev, actual: rec.prev_hash,
          };
          break outer;
        }
        prev = hash;
        checked++;
      }
    } catch (err) {
      broken = { file: path.basename(file), line: lineNo, reason: 'read_error', detail: String(err.message || err) };
      break;
    }
  }
  return {
    ok: !broken, checked, legacy, files: files.length,
    baseline_hash: baseline, last_hash: prev, broken_at: broken,
  };
}

export function auditStats() {
  return {
    ringSize: ring.length, ringCapacity: config.audit.ringSize, file: config.audit.file,
    writeErrors, enabled: config.audit.enabled, writtenBytes, maxBytes: config.audit.maxBytes,
    maxFiles: config.audit.maxFiles, chainTail: chainPrev,
  };
}

void ringPos;

/** Закрыть журнал (graceful shutdown). */
export async function closeAudit() {
  closeFd();
}
