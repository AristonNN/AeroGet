"use strict";

// Keep Edge paused until a complete verified file exists. Publish only after cancellation.
const running = new Set();
const PREFIX = "aeroget.pending.";
const RETRY = "aeroget.retry";

// Only a short outcome is kept in this browser session, never a file name or URL.
function outcome(text) {
  chrome.storage.session.set({lastHandoff:text}).catch(()=>{});
}

async function postHandoff(cfg, action, ticket, url, metadata) {
  if (!cfg.token || !Number.isInteger(cfg.port) || cfg.port < 1 || cfg.port > 65535) throw new Error("未连接桌面端");
  const response = await fetch("http://127.0.0.1:" + cfg.port + "/handoff/" + action, {
    method: "POST", credentials: "omit", redirect: "error",
    signal: AbortSignal.timeout(action==="prepare"?18000:3500),
    headers: {"Content-Type": "application/json", "X-AeroGet-Token": cfg.token},
    body: JSON.stringify({ticket, url, expected: metadata})
  });
  const data = await response.json();
  const expected = {prepare:"accepted", discard:"discarded", start:"started"}[action];
  if (!response.ok || data.ok !== true || data.ticket !== ticket || data.protocol !== 2 ||
      (expected ? data.status !== expected : !["staging", "ready"].includes(data.status))) {
    // Only show known error classes. A response may contain a URL or credentials.
    const http=/^desktop cannot download source \(HTTP (\d{3})\)$/.exec(data?.error);
    const reason = http?"文件服务器返回 HTTP "+http[1]:
      response.status===408?"桌面端等待文件服务器超时":
      response.status===503?"桌面接管繁忙":
      response.status===401?"桌面配对失效":
      data?.error==="desktop proxy could not reach the source"?"桌面代理无法连接文件服务器":
      data?.error==="desktop could not resolve the download host"?"桌面端无法解析文件服务器域名":
      data?.error==="desktop TLS verification or connection failed"?"桌面端安全连接失败":
      response.status===409?"文件校验未通过或任务重复":"桌面端未确认交接";
    throw Object.assign(new Error(reason),{reason,busy:response.status===503});
  }
  return data;
}

async function current(id) {
  return (await chrome.downloads.search({id}))[0];
}

// Recheck as soon as Edge supplies the filename or size, even on a warm worker.
// Only follow new downloads, never take over old entries from download history.
const pendingInfo=new Map();
chrome.downloads.onChanged.addListener(change=>{
  if (change.filename || change.totalBytes || change.danger || change.state || change.paused)
    pendingInfo.get(change.id)?.();
});
function waitInfo(id,ms) {
  return new Promise(resolve=>{
    const finish=()=>{clearTimeout(timer);pendingInfo.delete(id);resolve();};
    const timer=setTimeout(finish,ms);
    pendingInfo.set(id,finish);
  });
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
      if (entry.phase!=="wake") await postHandoff(cfg,"discard",entry.ticket).catch(() => {});
      return;
    }
  }
  await postHandoff(cfg, "start", entry.ticket);
  await chrome.storage.local.remove(key);
  outcome("已交给 AeroGet");
  showBadge("✓", "#16a34a", 2200);
}

async function retryHandoffs() {
  const store = await chrome.storage.local.get(null);
  for (const [key, entry] of Object.entries(store)) {
    if (!key.startsWith(PREFIX)) continue;
    if (running.has(entry.id)) {
      await retryLater();
      continue;
    }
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
    if (settings.autoEnabled !== true || !settings.token || settings.pairingVerifiedPort !== Number(settings.port)) return;
    cfg = {port: Number(settings.port), token: settings.token, verified:true};
    const rules = compileRules(settings);
    let item;
    const until=Date.now()+10000;
    for (let i=0; ; i++) {
      item = await current(created.id);
      if (!item || item.state !== "in_progress" || item.paused || item.startTime!==created.startTime) {
        if (item?.state==="complete") outcome("文件已在 Edge 完成，未重复下载");
        return;
      }
      if ((item.filename && item.totalBytes > 0 && item.danger === "safe") || Date.now()>=until) break;
      await waitInfo(created.id,Math.min(400,40*(i+1)));
    }
    if (!matchDownload(item, rules)) {
      const reason=item.totalBytes<=0?"大小未知":item.bytesReceived>=item.totalBytes?"Edge 已接收完毕":
        item.danger!=="safe"?"浏览器安全检查未通过":item.totalBytes<rules.min?"低于最小文件大小":
        !item.filename?"文件名未知":"类型、网站或地址不符合规则";
      outcome(reason+"，保留在 Edge");
      return;
    }
    const url = item.finalUrl || item.url;
    const ticket = crypto.randomUUID().replaceAll("-", "");
    // Full mode reserves the download during cold start. Journal before pausing
    // so a worker restart can resume Edge even if the desktop never starts.
    async function hold(phase) {
      entry={id:item.id,startTime:item.startTime,ticket,phase};
      await record(entry);
      await retryLater();
      await chrome.downloads.pause(item.id);
      const held=await current(item.id);
      if (!held || !held.paused || held.state!=="in_progress" || held.startTime!==item.startTime)
        throw new Error("Edge 未暂停");
    }
    async function eligible() {
      const fresh=await current(item.id);
      const latest=await chrome.storage.local.get({...AUTO_DEFAULTS,...DEFAULTS});
      if (!fresh || !!fresh.paused!==!!entry || fresh.startTime!==item.startTime ||
          fresh.filename!==item.filename || fresh.totalBytes!==item.totalBytes ||
          (fresh.finalUrl || fresh.url)!==url || latest.autoEnabled!==true || latest.autoAll!==settings.autoAll ||
          latest.pairingVerifiedPort!==cfg.port || Number(latest.port)!==cfg.port || latest.token!==cfg.token) return false;
      return matchDownload({...fresh,paused:false},compileRules(latest));
    }
    if(!await eligible()) return;
    if (rules.all) await hold("wake");
    let ready;
    try { ready=await ensureDesktop(cfg); }
    catch (err) { outcome(err.message+" 原任务由 Edge 处理。"); return; }
    if (ready.handoff_protocol!==2) {outcome("桌面端未支持交接，保留在 Edge");return;}
    if(!await eligible()) return;
    if(entry) {entry.phase="pause";await record(entry);}
    try {
      const deadline=Date.now()+30000;
      outcome("正在核对文件信息");
      for (;;) {
        try {
          await postHandoff(cfg, "prepare", ticket, url, {
            protocol: 2, size: item.totalBytes, mime: item.mime || "", paused:!!entry,
            name: item.filename.split(/[\\/]/).pop()
          });
          break;
        } catch (err) {
          if (!entry || !err.busy || Date.now()>=deadline) throw err;
          await new Promise(resolve=>setTimeout(resolve,650));
          if(!await eligible()) return;
        }
      }
    } catch (err) {
      outcome((err.reason || (err.name==="TimeoutError"?"等待桌面预检超时":"桌面预检中断"))+"，保留在 Edge");
      if (!entry) await postHandoff(cfg,"discard",ticket).catch(() => {});
      return;
    }
    if (!await eligible()) {
      if (!entry) await postHandoff(cfg,"discard",ticket).catch(()=>{});
      return;
    }
    if (!entry) await hold("pause");
    entry.phase = "staging";
    await record(entry);
    let result = await postHandoff(cfg, "stage", ticket);
    let waiting=null;
    const stageAt = Date.now();
    let progressAt = Date.now(), bytes = 0;
    for (;;) {
      if (!await eligible()) {
        throw new Error("下载或接管设置已变化");
      }
      if (result.status === "ready") break;
      if (!!result.waiting!==waiting) {
        waiting=!!result.waiting;
        outcome(waiting?"已进入 AeroGet 队列，等待下载名额":"AeroGet 正在下载并校验");
      }
      if (waiting) progressAt=Date.now();
      if (result.done > bytes) {
        progressAt = Date.now();
        bytes = result.done;
      }
      if (Date.now() - progressAt > 90000) throw new Error("等待桌面下载超时");
      // Poll rapidly only during the short handoff window.
      const age = Date.now() - stageAt;
      const remaining = item.totalBytes - bytes;
      const interval = result.waiting ? 500 :
        age < 400 ? 50 : age < 1200 ? 100 : remaining <= 524288 && result.done > 0 ? 150 : 500;
      await new Promise(resolve => setTimeout(resolve, interval));
      result = await postHandoff(cfg, "status", ticket);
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
  } catch (err) {
    if (entry?.phase==="staging") outcome((err.reason || "暂存或校验未完成")+"，交还 Edge");
    else if (entry?.phase==="wake") outcome("Edge 已完成或无法暂停，保留在浏览器");
  } finally {
    if (entry) {
      try { await finishHandoff(entry,cfg); }
      catch {showBadge("…","#d97706",5500);await retryLater().catch(()=>{});}
    }
    running.delete(created.id);
  }
}

chrome.downloads.onCreated.addListener(item => { void takeOver(item); });
chrome.alarms.onAlarm.addListener(alarm => { if (alarm.name === RETRY) void retryHandoffs(); });
chrome.runtime.onStartup.addListener(() => { void retryHandoffs(); });
chrome.runtime.onInstalled.addListener(() => { void retryHandoffs(); });
