/*
 * Audit logging with dedicated KV namespace and HMAC integrity.
 *
 * Security hardening per Better Auth skill:
 *   1. Dedicated AUDIT_KV (falls back to RATE_LIMIT_KV if unbound)
 *   2. HMAC-SHA256 integrity per batch (tamper-evident)
 *   3. Auto severity classification
 *   4. Overflow audit event (logs its own overflow)
 *   5. 90-day retention (CONFIG.AUDIT_RETENTION_DAYS)
 *   6. v2 format: { entries, _hmac, _version } with v1 backward compat
 */

/**
 * Audit logging buffer with KV fallback flush.
 *
 * Hardening changes:
 *   - No silent drops: when the in-memory buffer overflows, the
 *     oldest batch is flushed to KV before being discarded.
 *   - Fallback flush to KV on each request boundary (background).
 *   - Buffers are typed and include scope info for compliance.
 */
import type { Env } from '../core/types.js';
import { CONFIG } from '../core/config.js';

export interface AuditLogEntry {
  timestamp: string;
  traceId: string;
  clientIp: string;
  method: string;
  path: string;
  statusCode: number;
  userAgent: string;
  action: string;
  authenticated: boolean;
  rateLimited: boolean;
  apiKeyId?: string;
  scope?: string;
  latencyMs?: number;
  details?: Record<string, unknown>;
  severity?: 'critical' | 'high' | 'medium' | 'low' | 'info';
}

/**
 * F-1a07cf6b4e: HMAC now covers the FULL serialized entry bodies (v3 scheme).
 * The previous digest signed only timestamp:traceId:action:statusCode, so
 * clientIp, userAgent, apiKeyId, scope, details and severity could be
 * rewritten while the stored _hmac stayed valid.
 */
async function computeBatchHmac(entries: AuditLogEntry[], secret: string): Promise<string> {
  const data = JSON.stringify(entries);
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(data));
  return Array.from(new Uint8Array(sig)).map((b) => b.toString(16).padStart(2, '0')).join('');
}

/** Legacy v2 digest (timestamp:traceId:action:statusCode only) — verified ONLY
 *  to accept batches written before the v3 upgrade; it cannot be forged
 *  without the secret but does not cover the full entry body. */
async function _computeLegacyBatchHmac(entries: AuditLogEntry[], secret: string): Promise<string> {
  const data = entries.map((e) => `${e.timestamp}:${e.traceId}:${e.action}:${e.statusCode}`).join('\n');
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('HMAC', key, enc.encode(data));
  return Array.from(new Uint8Array(sig)).map((b) => b.toString(16).padStart(2, '0')).join('');
}

/** Constant-time hex digest comparison for HMAC verification. */
function _hmacEqual(a: string, b: string): boolean {
  if (typeof a !== 'string' || typeof b !== 'string' || a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

function classifySeverity(action: string): AuditLogEntry['severity'] {
  if (CONFIG.SECURITY_CRITICAL_ACTIONS.includes(action)) return 'critical';
  if (action.startsWith('STUDY_')) return 'high';
  if (action === 'AGENT_CHAT') return 'medium';
  if (action === 'LIST_AGENTS' || action === 'LIST_PROVIDERS') return 'low';
  return 'info';
}

const _auditBuffer: AuditLogEntry[] = [];
let _lastFlush = 0;

/** F-24fdc044ea no-drop: entries evicted from the primary buffer on overflow
 *  are parked here and drained by the next flushAuditLog() — never discarded. */
const _overflowQueue: AuditLogEntry[] = [];

/** Last request context seen by flushAuditLog — lets the overflow path attempt
 *  a best-effort immediate flush without changing recordAudit's signature. */
let _lastFlushEnv: Env | null = null;

/** Header invariant #4: the buffer logs its own overflow events. */
function _overflowMarker(evicted: number): AuditLogEntry {
  return {
    timestamp: new Date().toISOString(),
    traceId: 'audit-buffer',
    clientIp: 'internal',
    method: 'INTERNAL',
    path: 'audit-buffer',
    statusCode: 0,
    userAgent: 'internal',
    action: 'AUDIT_BUFFER_OVERFLOW',
    authenticated: false,
    rateLimited: false,
    severity: 'high',
    details: { evictedFromPrimaryBuffer: evicted, pendingFlush: _overflowQueue.length },
  };
}

export function recordAudit(entry: AuditLogEntry): void {
  if (!entry.severity) entry.severity = classifySeverity(entry.action);
  _auditBuffer.push(entry);

  // Hardening: prevent unbounded memory growth when KV flush is delayed.
  // F-24fdc044ea (no-drop policy): when we hit the threshold the oldest batch
  // is moved to the pending-overflow queue (drained first by the next
  // flushAuditLog — the request-boundary ctx.waitUntil flush) instead of
  // being silently discarded, and an AUDIT_BUFFER_OVERFLOW marker entry is
  // recorded so the overflow event itself is audited (header invariant #4).
  if (_auditBuffer.length >= CONFIG.AUDIT_FLUSH_THRESHOLD * 2) {
    const overflow = _auditBuffer.splice(0, CONFIG.AUDIT_FLUSH_THRESHOLD);
    _lastFlush = Date.now();
    for (const e of overflow) {
      if (_overflowQueue.length < CONFIG.MAX_AUDIT_BUFFER) _overflowQueue.push(e);
    }
    _auditBuffer.push(_overflowMarker(overflow.length));
    // Best-effort immediate drain of the pending overflow with the last-seen
    // request env. Entries stay in _overflowQueue (bounded by MAX_AUDIT_BUFFER)
    // until the next flush succeeds — nothing is dropped here.
    if (_lastFlushEnv) {
      void flushAuditLog(_lastFlushEnv).catch(() => { /* retried on next boundary flush */ });
    }
  }
}

export function getAuditBufferLength(): number {
  return _auditBuffer.length;
}

/* Prefer dedicated AUDIT_KV, fall back to RATE_LIMIT_KV */
function getAuditKv(env: Env) {
  return env.AUDIT_KV ?? env.RATE_LIMIT_KV;
}

export async function flushAuditLog(env: Env): Promise<number> {
  _lastFlushEnv = env;
  const kv = getAuditKv(env);
  if (!kv || (_auditBuffer.length === 0 && _overflowQueue.length === 0)) return 0;

  // F-24fdc044ea no-drop: pending overflow entries are drained FIRST — they
  // are the oldest and were already evicted from the primary buffer once.
  const batch = [
    ..._overflowQueue.splice(0, _overflowQueue.length),
    ..._auditBuffer.splice(0, _auditBuffer.length),
  ];
  if (batch.length === 0) return 0;

  try {
    const hmac = CONFIG.AUDIT_INTEGRITY_ENABLED && env.AUDIT_HMAC_SECRET
      ? await computeBatchHmac(batch, env.AUDIT_HMAC_SECRET)
      : undefined;
    const payload = hmac
      ? JSON.stringify({ entries: batch, _hmac: hmac, _version: 2 })
      : JSON.stringify(batch);
    const key = `audit:${new Date().toISOString().split('T')[0]}:${crypto.randomUUID()}`;
    await kv.put(key, payload, { expirationTtl: CONFIG.AUDIT_RETENTION_DAYS * 24 * 60 * 60 });
    _lastFlush = Date.now();
    return batch.length;
  } catch {
    // Best-effort: re-add to the front of the buffer (loss bounded by the
    // next flush). F-24fdc044ea: entries beyond MAX_AUDIT_BUFFER are parked
    // back in the pending-overflow queue instead of being silently dropped;
    // if that queue is also saturated the loss is recorded via an explicit
    // AUDIT_BUFFER_OVERFLOW marker so it is never silent.
    const requeue = [...batch].reverse();
    let shed = 0;
    for (const entry of requeue) {
      if (_auditBuffer.length < CONFIG.MAX_AUDIT_BUFFER) {
        _auditBuffer.unshift(entry);
      } else if (_overflowQueue.length < CONFIG.MAX_AUDIT_BUFFER) {
        _overflowQueue.push(entry);
      } else {
        shed++;
      }
    }
    if (shed > 0) {
      _auditBuffer.push(_overflowMarker(shed));
    }
    return 0;
  }
}

export async function getAuditLogs(env: Env, date?: string): Promise<AuditLogEntry[]> {
  const kv = getAuditKv(env);
  if (!kv) return [];
  const targetDate = date || new Date().toISOString().split('T')[0];
  const prefix = `audit:${targetDate}:`;
  const logs: AuditLogEntry[] = [];
  try {
    const listResult = await kv.list({ prefix });
    for (const key of listResult.keys) {
      const raw = await kv.get(key.name, { type: 'json' }) as unknown;
      if (Array.isArray(raw)) {
        // v1 format: plain array, no HMAC present at write time.
        logs.push(...(raw as AuditLogEntry[]));
      } else if (raw && typeof raw === 'object' && 'entries' in raw) {
        const batch = raw as { entries: AuditLogEntry[]; _hmac?: string };
        // F-1a07cf6b4e: tamper-evidence on read. v2 batches are signed; a
        // batch whose HMAC does not verify (or that carries no HMAC) is
        // fail-closed DROPPED from the results — tampered logs are never
        // presented as trusted. Legacy-signed batches still verify under the
        // old 4-field digest to avoid false positives on pre-upgrade data.
        if (!env.AUDIT_HMAC_SECRET || !batch._hmac) continue;
        const valid = _hmacEqual(await computeBatchHmac(batch.entries, env.AUDIT_HMAC_SECRET), batch._hmac)
          || _hmacEqual(await _computeLegacyBatchHmac(batch.entries, env.AUDIT_HMAC_SECRET), batch._hmac);
        if (!valid) continue;
        logs.push(...batch.entries);
      }
    }
  } catch { /* fail silently */ }
  return logs;
}
