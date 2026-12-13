import { test } from "node:test";
import assert from "node:assert/strict";
import {
  shouldRunHistorySync,
  historySyncPlan,
  shouldAutoReconnect,
  reconnectDelayMs,
} from "../sync-policy.mjs";

test("shouldRunHistorySync runs immediately when never synced and respects routine interval", () => {
  assert.equal(shouldRunHistorySync({ lastHistorySync: 0, nowMs: 1000, env: {} }), true);
  assert.equal(shouldRunHistorySync({ lastHistorySync: 1000, nowMs: 60000, env: {} }), false);
  assert.equal(shouldRunHistorySync({ lastHistorySync: 1000, nowMs: 1000 + 10 * 60 * 1000, env: {} }), true);
  assert.equal(
    shouldRunHistorySync({ lastHistorySync: 1000, nowMs: 1000 + 120000, env: { SUNDAY_WHATSAPP_ROUTINE_SYNC_MS: "120000" } }),
    true,
  );
  // Clamps sub-minute intervals to 60s minimum to avoid polling storms.
  assert.equal(
    shouldRunHistorySync({ lastHistorySync: 1000, nowMs: 1000 + 30000, env: { SUNDAY_WHATSAPP_ROUTINE_SYNC_MS: "5000" } }),
    false,
  );
});

test("historySyncPlan uses full history limit on initial/full sync and lightweight limit on routine sync", () => {
  const nowSec = 1_800_000_000;
  const thirtyDaysAgo = nowSec - 30 * 86400;

  const initial = historySyncPlan({ initialSync: true, fullSync: true, cursor: undefined, nowSec, env: {} });
  assert.equal(initial.mode, "initial");
  assert.equal(initial.limit, 1000);
  assert.equal(initial.fallbackLimit, 1000);
  assert.equal(initial.windowStart, thirtyDaysAgo - 120);

  const full = historySyncPlan({ initialSync: false, fullSync: true, cursor: nowSec - 600, nowSec, env: {} });
  assert.equal(full.mode, "full");
  assert.equal(full.limit, 1000);
  assert.equal(full.cutoff, nowSec - 600);
  assert.equal(full.windowStart, thirtyDaysAgo);

  const routine = historySyncPlan({ initialSync: false, fullSync: false, cursor: nowSec - 600, nowSec, env: {} });
  assert.equal(routine.mode, "routine");
  assert.equal(routine.limit, 50);
  assert.equal(routine.fallbackLimit, 1000);
  assert.equal(routine.cutoff, nowSec - 600);
  assert.equal(routine.windowStart, nowSec - 86400);

  // If cursor is older than routine window (e.g., 2 days), routine window reaches back to cursor - 5m.
  const olderCursor = nowSec - 2 * 86400;
  const catchupRoutine = historySyncPlan({ initialSync: false, fullSync: false, cursor: olderCursor, nowSec, env: {} });
  assert.equal(catchupRoutine.windowStart, olderCursor - 300);
});

test("shouldAutoReconnect skips explicit logout/unpaired/auth failures and retries transient disconnects", () => {
  for (const reason of ["LOGOUT", "logout", "UNPAIRED", "UNPAIRED_IDLE", "TOS_BLOCK", "SMB_TOS_BLOCK", "AUTH_FAILURE"]) {
    assert.equal(shouldAutoReconnect(reason), false, `expected no auto-reconnect for ${reason}`);
  }
  for (const reason of ["NAVIGATION", "CONFLICT", "TIMEOUT", "INIT_ERROR", "UNKNOWN", "", undefined]) {
    assert.equal(shouldAutoReconnect(reason), true, `expected auto-reconnect for ${reason}`);
  }
});

test("reconnectDelayMs grows exponentially and caps at max delay", () => {
  assert.equal(reconnectDelayMs(0, {}), 15000);
  assert.equal(reconnectDelayMs(1, {}), 30000);
  assert.equal(reconnectDelayMs(2, {}), 60000);
  assert.equal(reconnectDelayMs(3, {}), 120000);
  assert.equal(reconnectDelayMs(4, {}), 240000);
  assert.equal(reconnectDelayMs(5, {}), 300000);
  assert.equal(reconnectDelayMs(9, {}), 300000);
});
