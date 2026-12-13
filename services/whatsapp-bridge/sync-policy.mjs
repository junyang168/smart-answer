const NON_RECONNECTABLE_REASONS = new Set([
  "LOGOUT",
  "UNPAIRED",
  "UNPAIRED_IDLE",
  "TOS_BLOCK",
  "SMB_TOS_BLOCK",
  "AUTH_FAILURE",
]);

function positiveNumber(raw, fallback, minimum) {
  const parsed = Number(raw);
  if (!Number.isFinite(parsed) || parsed <= 0) return fallback;
  return Math.max(minimum, parsed);
}

export function shouldRunHistorySync({ lastHistorySync, nowMs, env = process.env }) {
  if (!lastHistorySync) return true;
  const intervalMs = positiveNumber(env.SUNDAY_WHATSAPP_ROUTINE_SYNC_MS, 10 * 60 * 1000, 60 * 1000);
  return nowMs - lastHistorySync >= intervalMs;
}

export function historySyncPlan({ initialSync, fullSync, cursor, nowSec, env = process.env }) {
  const historyLimit = positiveNumber(env.SUNDAY_WHATSAPP_HISTORY_LIMIT, 1000, 10);
  const routineLimit = Math.min(historyLimit, positiveNumber(env.SUNDAY_WHATSAPP_ROUTINE_LIMIT, 50, 10));
  const routineWindowSec = positiveNumber(env.SUNDAY_WHATSAPP_ROUTINE_WINDOW_SEC, 86400, 300);
  const thirtyDaysAgo = nowSec - 30 * 86400;

  if (initialSync) {
    const cutoff = thirtyDaysAgo;
    return {
      mode: "initial",
      limit: historyLimit,
      fallbackLimit: historyLimit,
      cutoff,
      windowStart: cutoff - 120,
    };
  }

  const effectiveCursor = cursor || thirtyDaysAgo;
  if (fullSync) {
    return {
      mode: "full",
      limit: historyLimit,
      fallbackLimit: historyLimit,
      cutoff: effectiveCursor,
      windowStart: thirtyDaysAgo,
    };
  }

  return {
    mode: "routine",
    limit: routineLimit,
    fallbackLimit: historyLimit,
    cutoff: effectiveCursor,
    windowStart: Math.max(thirtyDaysAgo, Math.min(effectiveCursor - 300, nowSec - routineWindowSec)),
  };
}

export function shouldAutoReconnect(reason) {
  const normalized = String(reason || "").trim().toUpperCase();
  if (!normalized) return true;
  return !NON_RECONNECTABLE_REASONS.has(normalized);
}

export function reconnectDelayMs(attempt, env = process.env) {
  const baseMs = positiveNumber(env.SUNDAY_WHATSAPP_RECONNECT_BASE_MS, 15000, 1000);
  const maxMs = Math.max(baseMs, positiveNumber(env.SUNDAY_WHATSAPP_RECONNECT_MAX_MS, 300000, 1000));
  const exponent = Math.max(0, Math.min(10, Number(attempt) || 0));
  return Math.min(maxMs, baseMs * (2 ** exponent));
}
