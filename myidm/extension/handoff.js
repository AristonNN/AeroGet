"use strict";

// Phase 1 is durable, inert storage. Only a successful Edge cancellation unlocks phase 2.
const running = new Set();
const PREFIX = "aeroget.pending.";
const RETRY = "aeroget.retry";

async function postHandoff(cfg, action, ticket, url) {
  if (!cfg.token) throw new Error("未连接桌面端");
  const response = await fetch("http://127.0.0.1:" + cfg.port + "/handoff/" + action, {
    method: "POST", credentials: "omit", redirect: "error", signal: AbortSignal.timeout(3500),
    headers: {"Content-Type": "application/json", "X-AeroGet-Token": cfg.token},
    body: JSON.stringify({ticket, url})
  });
  const data = await response.json();
  const expected = {prepare:"accepted", discard:"discarded", start:"started"}[action];
  if (!response.ok || data.ok !== true || data.ticket !== ticket || data.status !== expected) {
    throw new Error("桌面端未确认交接");
  }
}

async function current(id) {
  return (await chrome.downloads.search({id}))[0];
}

function record(entry) {
  return chrome.storage.local.set({[PREFIX + entry.ticket]: entry});
}

async function retryLater() {
  if (!await chrome.alarms.get(RETRY)) await chrome.alarms.create(RETRY, {delayInMinutes: 0.5});
}

async function finishHandoff(entry, cfg) {
  const key = PREFIX + entry.ticket;
  if (entry.phase !== "start") {
    const item = await current(entry.id);
    const same = item && item.startTime === entry.startTime;
    if (same && entry.phase === "cancel" && item.state === "interrupted" && item.error === "USER_CANCELED") {
      entry.phase = "start";
      await record(entry);
    } else {
      if (same && item.state === "in_progress" && item.paused) await chrome.downloads.resume(entry.id);
      await chrome.storage.local.remove(key);
      await postHandoff(cfg,"discard",entry.ticket).catch(() => {});
      return;
    }
  }
  await postHandoff(cfg, "start", entry.ticket);
  await chrome.storage.local.remove(key);
  showBadge("✓", "#16a34a", 2200);
}

async function retryHandoffs() {
  const store = await chrome.storage.local.get(null);
  for (const [key, entry] of Object.entries(store)) {
    if (!key.startsWith(PREFIX) || running.has(entry.id)) continue;
    running.add(entry.id);
    try {
      await finishHandoff(entry, await getConfig());
    } catch {
      await retryLater();
    } finally {
      running.delete(entry.id);
    }
  }
}

async function takeOver(created) {
  if (created.paused || created.incognito || created.byExtensionId || running.has(created.id)) return;
  running.add(created.id);
  let entry, cfg;
  try {
    const settings = await chrome.storage.local.get({...AUTO_DEFAULTS,...DEFAULTS});
    if (settings.autoEnabled !== true || !settings.token) return;
    cfg = {port: Number(settings.port), token: settings.token};
    const rules = compileRules(settings);
    let item;
    for (let i=0; i<8; i++) {
      item = await current(created.id);
      if (!item || item.state !== "in_progress" || item.paused) return;
      if (item.filename && item.totalBytes > 0 && item.danger === "safe") break;
      await new Promise(resolve => setTimeout(resolve, 75));
    }
    if (!matchDownload(item, rules)) return;
    const url = item.finalUrl || item.url;
    const ticket = crypto.randomUUID().replaceAll("-", "");
    // No native download changes before the desktop acknowledges a saved copy.
    try {
      await postHandoff(cfg, "prepare", ticket, url);
    } catch {
      await postHandoff(cfg,"discard",ticket).catch(() => {});
      return;
    }
    const fresh = await current(created.id);
    const latest = await chrome.storage.local.get({...AUTO_DEFAULTS,...DEFAULTS});
    if (!matchDownload(fresh, rules) || (fresh.finalUrl || fresh.url) !== url ||
        !latest.autoEnabled || Number(latest.port) !== cfg.port || latest.token !== cfg.token ||
        !matchDownload(fresh, compileRules(latest))) {
      await postHandoff(cfg,"discard",ticket).catch(() => {});
      return;
    }
    entry = {id: item.id, startTime: item.startTime, ticket, phase:"pause"};
    await record(entry);
    await retryLater();
    await chrome.downloads.pause(item.id);
    const held = await current(item.id);
    if (!held || !held.paused || held.state !== "in_progress" || held.startTime !== item.startTime) {
      throw new Error("Edge 未暂停");
    }
    entry.phase = "cancel";
    await record(entry);
    try {
      await chrome.downloads.cancel(item.id);
    } catch (err) {
      // An independent cancellation by the user does not grant ownership.
      entry.phase = "pause";
      await record(entry);
      throw err;
    }
    const stopped = await current(item.id);
    if (!stopped || stopped.state !== "interrupted" || stopped.error !== "USER_CANCELED") {
      throw new Error("Edge 未确认取消");
    }
    entry.phase = "start";
    await record(entry);
    await finishHandoff(entry, cfg);
  } catch {
    if (entry) {
      try { await finishHandoff(entry, cfg); }
      catch {
        showBadge("…", "#d97706", 5500);
        await retryLater();
      }
    }
  } finally {
    running.delete(created.id);
  }
}

chrome.downloads.onCreated.addListener(item => { void takeOver(item); });
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === RETRY) void retryHandoffs(); });
chrome.runtime.onStartup.addListener(() => { void retryHandoffs(); });
chrome.runtime.onInstalled.addListener(() => { void retryHandoffs(); });
