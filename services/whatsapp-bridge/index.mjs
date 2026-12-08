import http from "node:http";
import { browserOptions } from "./browser-options.mjs";
import { timingSafeEqual } from "node:crypto";
import { mkdirSync, existsSync } from "node:fs";
import { resolve, join } from "node:path";
import { Durable } from "./durable.mjs";
import { senderId } from "./sender.mjs";
import { readMembers } from "./members.mjs";
import { registeredMessage, allowedBySettings, allowedDestination } from "./outgoing.mjs";
import { saveAdminConfig, loadAdminConfig } from "./admin-config.mjs";
import { messageVersion } from "./message-version.mjs";
import { shouldRunHistorySync, historySyncPlan, shouldAutoReconnect, reconnectDelayMs } from "./sync-policy.mjs";

const secret = process.env.SUNDAY_ASSISTANT_SECRET;
const stateDir = resolve(process.env.SUNDAY_WHATSAPP_STATE_DIR || "./.state");
const backend = (process.env.FULL_ARTICLE_SERVICE_URL || "http://127.0.0.1:8555").replace(/\/$/, "");
const port = Number(process.env.SUNDAY_WHATSAPP_PORT || 8766);
if (!secret || secret.length < 24) throw new Error("Set SUNDAY_ASSISTANT_SECRET (at least 24 characters)");
const apiBase = new URL(backend);
if (!["127.0.0.1", "localhost", "[::1]"].includes(apiBase.hostname)) throw new Error("Backend must be local");
mkdirSync(stateDir, { recursive: true, mode: 0o700 });
// Run through scripts/run-sunday-assistant.py: its OS lock prevents a second
// supported supervisor from owning this session and independently sending.
const journal = new Durable(join(stateDir, "journal.json"));
let client, connecting = false, qr = null, state = "disconnected", lastError = null;
let groups = [], config = { enabled: false, groups: [] }, synced = false, lastSyncAt = null;
let lastHistorySync = 0, fullHistorySyncNeeded = true;
let roster = null, rosterAt = 0;
let disconnectReason = null, lastDisconnectedAt = null;
let lastStateChange = null, lastStateChangeAt = null;
let reconnectAttempts = 0, reconnectTimer = null, stopping = false;

function logEvent(event, fields = {}) {
  process.stdout.write(JSON.stringify({ ts: new Date().toISOString(), event, ...fields }) + "\n");
}

function clearReconnectTimer() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
}

function scheduleReconnect(reason) {
  if (stopping || process.env.SUNDAY_WHATSAPP_AUTOCONNECT === "0") return;
  if (!shouldAutoReconnect(reason)) {
    clearReconnectTimer();
    logEvent("reconnect_skipped", { reason: String(reason || "UNKNOWN") });
    return;
  }
  clearReconnectTimer();
  const delayMs = reconnectDelayMs(reconnectAttempts);
  reconnectAttempts += 1;
  logEvent("reconnect_scheduled", { reason: String(reason || "UNKNOWN"), attempt: reconnectAttempts, delayMs });
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!stopping) void connect();
  }, delayMs);
}
async function refreshRoster() {
  roster = await readMembers(client, config.groups);
  await backendCall("identity-roster", roster);
  rosterAt = Date.now();
  return roster;
}

async function backendCall(path, data) {
  const response = await fetch(backend + "/admin/sunday-assistant/" + path, {
    method: data ? "POST" : "GET", headers: { Authorization: `Bearer ${secret}`, "Content-Type": "application/json" },
    body: data ? JSON.stringify(data) : undefined, signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new Error(`Backend ${path}: HTTP ${response.status}`);
  return response.json();
}

function isOwnReply(message) {
  return message.fromMe && Object.values(journal.data.sent).some(x => x.group_id === (message.to || message.from) && x.text === message.body);
}

async function capture(message, edited = false, initialSync = false) {
  const group = message.fromMe ? message.to : message.from;
  if (!config.enabled || !(config.ingest_groups || config.groups).includes(group) || isOwnReply(message)) return;
  if (group === config.admin_group) {
    const starts = [config.allow_fellowship && config.fellowship_since, config.allow_admin_clarifications && config.admin_clarifications_since].filter(x => typeof x === "number" && x > 0);
    if (!starts.length || message.timestamp < Math.min(...starts)) return;
  }
  if (message.type === "revoked") {
    lastError = "群消息已撤回，請在後台核對可能已套用的資料";
    return;
  }
  if (!["chat", "image", "video", "audio", "ptt", "document"].includes(message.type)) return;
  const version = messageVersion(message, edited);
  if (journal.has(version.id)) return;
  let quoted = null;
  if (message.hasQuotedMsg) {
    try { quoted = (await message.getQuotedMessage()).id._serialized; } catch { /* context remains optional */ }
  }
  journal.enqueue({ message_id: version.id, group_id: group,
    sender_id: senderId(message, client.info.wid._serialized),
    sent_at: version.sent_at, source_sent_at: version.source_sent_at, unverified_edit: version.unverified_edit, text: message.body || "",
    source_id: message.id._serialized, quoted_message_id: quoted, unsupported_media: message.type !== "chat", initial_sync: group === config.admin_group ? false : initialSync });
}

async function connect() {
  if (connecting || state === "ready" || state === "qr") return;
  clearReconnectTimer();
  connecting = true; state = "connecting"; lastError = null; synced = false;
  try {
    const [{ default: wweb }, { default: qrcode }] = await Promise.all([import("whatsapp-web.js"), import("qrcode")]);
    const { Client, LocalAuth } = wweb;
    if (client) await client.destroy().catch(() => {});
    const puppeteer = browserOptions();
    const pinnedWebVersion = process.env.SUNDAY_WHATSAPP_WEB_VERSION;
    if (pinnedWebVersion && !/^\d+(?:\.\d+)+$/.test(pinnedWebVersion)) {
      throw new Error("Invalid SUNDAY_WHATSAPP_WEB_VERSION");
    }
    const webVersionOptions = pinnedWebVersion ? {
      webVersion: pinnedWebVersion,
      webVersionCache: { type: "local", path: join(stateDir, "web-versions"), strict: true },
    } : {};
    // A previously registered service worker can serve a different build
    // before Puppeteer can intercept the navigation to the pinned HTML.
    const BridgeClient = pinnedWebVersion ? class extends Client {
      async initWebVersionCache() {
        await this.pupPage.setBypassServiceWorker(true);
        await super.initWebVersionCache();
      }
    } : Client;
    const current = new BridgeClient({
      authStrategy: new LocalAuth({ dataPath: join(stateDir, "auth") }),
      puppeteer, ...webVersionOptions,
    });
    client = current;
    let qrRevision = 0;
    const clearQr = () => { qrRevision += 1; qr = null; };
    client.on("qr", async code => {
      if (client !== current) return;
      clearQr();
      connecting = true;
      const revision = qrRevision;
      try {
        let pairingCode = code;
        if (pinnedWebVersion) {
          // WhatsApp Web adds a prefix to the pairing reference rendered by its UI.
          // Wait for the same reference so an older code cannot replace a refreshed one.
          const handle = await current.pupPage.waitForFunction(raw => {
            const rendered = document.querySelector("[data-ref] canvas")?.closest("[data-ref]")?.getAttribute("data-ref");
            return rendered?.endsWith(raw) ? rendered : false;
          }, { polling: 200, timeout: 8000 }, code);
          try {
            pairingCode = await handle.jsonValue();
          } finally {
            await handle.dispose();
          }
        }
        const image = await qrcode.toDataURL(pairingCode);
        if (client !== current || revision !== qrRevision) return;
        qr = image; state = "qr"; lastError = null;
      } catch {
        if (client !== current || revision !== qrRevision) return;
        state = "error"; connecting = false; lastError = "無法讀取 WhatsApp 配對碼，請重新連接";
      }
    });
    client.on("authenticated", () => {
      if (client !== current || state === "ready") return;
      clearQr(); state = "connecting"; connecting = true;
    });
    client.on("ready", () => {
      if (client !== current) return;
      clearQr(); clearReconnectTimer();
      state = "ready"; connecting = false; lastError = null;
      disconnectReason = null; reconnectAttempts = 0;
      lastHistorySync = 0; fullHistorySyncNeeded = true;
      logEvent("ready", { account: client.info?.wid?._serialized || null });
    });
    client.on("change_state", nextState => {
      if (client !== current) return;
      lastStateChange = String(nextState || "");
      lastStateChangeAt = new Date().toISOString();
      logEvent("change_state", { whatsappState: lastStateChange });
    });
    client.on("auth_failure", message => {
      if (client !== current) return;
      clearQr(); clearReconnectTimer();
      state = "auth_failure"; connecting = false;
      disconnectReason = "AUTH_FAILURE";
      lastDisconnectedAt = new Date().toISOString();
      lastError = "WhatsApp 登入失敗，請重新連接";
      logEvent("auth_failure", { detail: String(message || "").slice(0, 200) });
    });
    client.on("disconnected", reason => {
      if (client !== current) return;
      clearQr();
      state = "disconnected"; synced = false; connecting = false;
      disconnectReason = String(reason || "UNKNOWN");
      lastDisconnectedAt = new Date().toISOString();
      lastError = `WhatsApp 已斷線（${disconnectReason}），請檢查或重新連接`;
      logEvent("disconnected", { reason: disconnectReason });
      scheduleReconnect(disconnectReason);
    });
    client.on("message_create", message => { capture(message).catch(error => { lastError = error.message; synced = false; }); });
    client.on("message_edit", message => { capture(message, true).catch(error => { lastError = error.message; synced = false; }); });
    client.on("message_revoke_everyone", (message, before) => {
      const group = message.fromMe ? message.to : message.from;
      if (!config.enabled || !(config.ingest_groups || config.groups).includes(group)) return;
      synced = false;
      journal.enqueue({ message_id: message.id._serialized + ":revoked", group_id: group,
        sender_id: senderId(message, client.info.wid._serialized),
        sent_at: new Date().toISOString(), text: "已撤回的消息：" + (before?.body || "（原文無法取得）"), revoked: true });
    });
    await client.initialize();
  } catch (error) {
    qr = null; state = "error"; lastError = error.message; connecting = false;
    logEvent("connect_error", { error: error.message });
    scheduleReconnect("INIT_ERROR");
  }
}

async function poll() {
  try {
    const nextConfig = await backendCall("bridge-config");
    saveAdminConfig(join(stateDir, "admin-config.json"), nextConfig);
    if (lastError === "fetch failed" || lastError?.startsWith("Backend bridge-config:")) lastError = null;
    if (JSON.stringify(nextConfig) !== JSON.stringify(config)) { synced = false; lastHistorySync = 0; fullHistorySyncNeeded = true; rosterAt = 0; }
    config = nextConfig;
    if (state === "ready" && config.enabled) {
      if (Date.now() - rosterAt > 600000) await refreshRoster();
      if (shouldRunHistorySync({ lastHistorySync, nowMs: Date.now() })) {
        synced = false;
        const chats = await client.getChats();
        groups = chats.filter(c => c.isGroup).map(c => ({ id: c.id._serialized, name: c.name }));
        for (const group of (config.ingest_groups || config.groups)) {
          const chat = chats.find(c => c.id._serialized === group);
          if (!chat) throw new Error(`無法讀取指定群 ${group}`);
          const initialSync = !journal.data.cursors[group];
          const plan = historySyncPlan({
            initialSync,
            fullSync: fullHistorySyncNeeded,
            cursor: journal.data.cursors[group],
            nowSec: Date.now() / 1000,
          });
          let messages = await chat.fetchMessages({ limit: plan.limit });
          if (plan.mode === "routine" && messages.length >= plan.limit && messages[0].timestamp > plan.cutoff - 120 && plan.fallbackLimit > plan.limit) {
            messages = await chat.fetchMessages({ limit: plan.fallbackLimit });
          }
          if (messages.length >= plan.fallbackLimit && messages[0].timestamp > plan.cutoff - 120) {
            throw new Error("歷史消息超過讀取上限，請提高 HISTORY_LIMIT 後重新同步");
          }
          for (const message of messages) if (message.timestamp >= plan.windowStart) await capture(message, false, initialSync);
          journal.data.cursors[group] = Date.now() / 1000;
        }
        journal.save();
        fullHistorySyncNeeded = false;
        lastHistorySync = Date.now();
      }
    }
    for (const message of Object.values(journal.data.pending).sort((a, b) => a.sent_at.localeCompare(b.sent_at))) {
      if (message.group_id === config.admin_group && !config.allow_fellowship && !config.allow_admin_clarifications) { journal.delivered(message.message_id); continue; }
      if (!(config.ingest_groups || config.groups).includes(message.group_id)) throw new Error("有待送消息所屬群已改變，請核對橋接記錄");
      await backendCall("ingest", message);
      journal.delivered(message.message_id);
    }
    if (state === "ready" && config.enabled && !Object.keys(journal.data.pending).length && lastHistorySync) {
      synced = true; lastSyncAt = new Date().toISOString(); lastError = null;
    }
  } catch (error) { lastError = error.message; synced = false; }
  setTimeout(poll, 10000);
}

function authorized(req) {
  const supplied = Buffer.from(req.headers.authorization || "");
  const expected = Buffer.from(`Bearer ${secret}`);
  return supplied.length === expected.length && timingSafeEqual(supplied, expected);
}

async function bodyOf(req) {
  let body = "";
  for await (const chunk of req) {
    body += chunk;
    if (Buffer.byteLength(body) > 64000) throw new Error("Request too large");
  }
  return JSON.parse(body || "{}");
}

const server = http.createServer(async (req, res) => {
  const reply = (code, data) => { res.writeHead(code, { "Content-Type": "application/json", "Cache-Control": "no-store" }); res.end(JSON.stringify(data)); };
  if (!authorized(req)) return reply(401, { error: "Unauthorized" });
  try {
    if (req.method === "GET" && req.url === "/status") return reply(200, {
      state, qr, error: lastError, synced, lastSyncAt, pending: Object.keys(journal.data.pending).length,
      account: state === "ready" ? client.info.wid._serialized : null,
      disconnectReason, lastDisconnectedAt, lastStateChange, lastStateChangeAt, reconnectAttempts,
    });
    if (req.method === "GET" && req.url === "/groups") {
      if (state !== "ready") return reply(409, { error: "WhatsApp not ready" });
      groups = (await client.getChats()).filter(c => c.isGroup).map(c => ({ id: c.id._serialized, name: c.name }));
      return reply(200, { groups });
    }
    if (req.method === "GET" && req.url === "/members") {
      if (state !== "ready") return reply(409, { error: "WhatsApp not ready" });
      config = await backendCall("bridge-config");
      return reply(200, await refreshRoster());
    }
    if (req.method === "POST" && req.url === "/connect") {
      clearReconnectTimer();
      reconnectAttempts = 0;
      void connect();
      return reply(202, { state: "connecting" });
    }
    if (req.method === "GET" && req.url.startsWith("/outbox/")) {
      const key = decodeURIComponent(req.url.slice(8));
      const result = journal.data.sent[key];
      return reply(200, result ? { status: result.status, message_id: result.message_id } : { status: "unknown" });
    }
    if (req.method === "POST" && req.url === "/send") {
      const { key, group_id, text } = await bodyOf(req);
      // Refresh authorization immediately before an external action.
      let sendConfig;
      try {
        sendConfig = await backendCall("bridge-config");
        saveAdminConfig(join(stateDir, "admin-config.json"), sendConfig);
      } catch (error) {
        if (typeof key !== "string" || !key.startsWith("admin-help:")) throw error;
        sendConfig = loadAdminConfig(join(stateDir, "admin-config.json"));
        if (!sendConfig) return reply(503, { error: "Administrator destination cannot be verified" });
      }
      if (state !== "ready") return reply(409, { error: "WhatsApp not ready" });
      if (typeof key !== "string" || !allowedDestination(sendConfig, key, group_id)) return reply(403, { error: "Destination is not authorized for this message type" });
      if (!registeredMessage(key, text)) {
        return reply(422, { error: "Only registered assistant messages may be sent" });
      }
      if (!allowedBySettings(sendConfig, key)) return reply(200, { status: "held", reason: "disabled_by_settings" });
      if ((key.startsWith("friday:") || key.startsWith("ppt-ready:") || key.startsWith("absence-query:")) && (!synced || Object.keys(journal.data.pending).length || !lastSyncAt || Date.now() - Date.parse(lastSyncAt) > 60000)) {
        return reply(200, { status: "deferred" });
      }
      const result = await journal.send(key, group_id, text, async () => {
        const sent = await client.sendMessage(group_id, text);
        return sent.id._serialized;
      });
      return reply(200, { status: result.status, message_id: result.message_id });
    }
    return reply(404, { error: "Not found" });
  } catch (error) { return reply(500, { error: error.message }); }
});

server.listen(port, "127.0.0.1", () => process.stdout.write(`WhatsApp bridge listening on 127.0.0.1:${port}; connect from the admin page\n`));
void poll();
if (process.env.SUNDAY_WHATSAPP_AUTOCONNECT === "1") void connect();
async function stop() { stopping = true; clearReconnectTimer(); server.close(); if (client) await client.destroy().catch(() => {}); process.exit(0); }
process.on("SIGTERM", stop); process.on("SIGINT", stop);
