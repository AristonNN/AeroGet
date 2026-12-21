const MENU_ID = "aeroget-download";
const DEFAULTS = { port: null, token: "", pairingVerifiedPort: null };

function createMenu() {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: "用 AeroGet 下载",
      contexts: ["link", "image", "video", "audio"]
    });
  });
}

async function getConfig() {
  const stored = await chrome.storage.local.get(DEFAULTS);
  return {
    port: Number(stored.port),
    token: String(stored.token || ""),
    verified: stored.pairingVerifiedPort === Number(stored.port)
  };
}

function showBadge(text, color, clearAfter) {
  chrome.action.setBadgeText({ text });
  chrome.action.setBadgeBackgroundColor({ color });
  if (clearAfter) {
    setTimeout(() => chrome.action.setBadgeText({ text: "" }), clearAfter);
  }
}

chrome.runtime.onInstalled.addListener(createMenu);
chrome.runtime.onStartup.addListener(createMenu);

async function handleContextDownload(info) {
  if (info.menuItemId !== MENU_ID) return;
  const url = info.linkUrl || info.srcUrl || "";
  if (edgePreview(url,info.pageUrl)) {
    showBadge("!", "#dc2626", 3500);
    chrome.action.setTitle({title:"AeroGet：请用播放器右上角的「Edge 保存预览」，临时地址不加入桌面队列。"});
    return;
  }
  if (!/^https?:\/\//i.test(url)) {
    showBadge("!", "#dc2626", 5000);
    return;
  }
  let pathname = "";
  try { pathname = new URL(url).pathname; } catch { return; }
  if (/\.(m4s|ts)$/i.test(pathname)) {
    showBadge("!", "#dc2626", 5000);
    chrome.action.setTitle({title:"AeroGet：请添加完整的 HLS 或 DASH 清单地址。"});
    return;
  }
  const { port, token, verified } = await getConfig();
  if (!Number.isInteger(port) || port < 1 || port > 65535 || !token || !verified) {
    showBadge("!", "#dc2626", 5000);
    chrome.action.setTitle({ title: "AeroGet：请在扩展设置填实际端口和 Token，再验证并保存配对" });
    return;
  }
  const source = info.linkUrl ? "link" : (info.mediaType || "media");
  try { await ensureDesktop({port,token,verified}); }
  catch(err) {
    showBadge("!", "#dc2626", 5000);
    chrome.action.setTitle({title:"AeroGet："+err.message});
    return;
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15000);
  try {
    const resp = await fetch(`http://127.0.0.1:${port}/add`, {
      method: "POST", redirect: "error", credentials: "omit",
      headers: {
        "Content-Type": "application/json",
        "X-AeroGet-Token": token
      },
      body: JSON.stringify({
        url,
        page_url: info.pageUrl || "",
        user_agent: navigator.userAgent,
        source
      }),
      signal: controller.signal
    });
    clearTimeout(timer);
    let data = {};
    try {
      data = await resp.json();
    } catch (_) {
      data = {};
    }
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    showBadge(data.duplicate ? "=" : "✓", "#16a34a", 2500);
    chrome.action.setTitle({ title: data.duplicate ? "AeroGet：任务已存在" : "AeroGet：已加入下载队列" });
  } catch (err) {
    clearTimeout(timer);
    showBadge("!", "#dc2626", 5000);
    chrome.action.setTitle({
      title: `AeroGet：发送失败（${err && err.message ? err.message : "未连接"}）`
    });
  }
}
chrome.contextMenus.onClicked.addListener(handleContextDownload);

// Contents do not need access to pairing credentials or ordinary-download rules.
chrome.storage.local.setAccessLevel({accessLevel:"TRUSTED_CONTEXTS"}).catch(()=>{});
chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
  if (msg?.type!=="aeroget-player-setting" || sender.id!==chrome.runtime.id ||
      !Number.isInteger(sender.frameId) || !/^https?:\/\//i.test(sender.url||"")) return;
  chrome.storage.local.get({playerFloatEnabled:true}).then(
    cfg=>reply({enabled:cfg.playerFloatEnabled!==false}),()=>reply({enabled:false}));
  return true;
});
importScripts("public-source.js","media-responses.js","wake.js","rules.js","handoff.js","video-worker.js");

chrome.runtime.onMessage.addListener((msg,sender,reply)=>{
  if (msg?.type!=="aeroget-edge-preview" || sender.id!==chrome.runtime.id ||
      !sender.tab?.active || sender.tab.incognito || sender.frameId!==0 ||
      !edgePreview(msg.url,sender.url)) return;
  chrome.storage.local.get({playerFloatEnabled:true}).then(async cfg=>{
    if (!cfg.playerFloatEnabled) return reply({text:"已关闭视频按钮。"});
    const id=await chrome.downloads.download({url:msg.url,saveAs:true,filename:"Aigei-preview.mp4",
                                              conflictAction:"uniquify"});
    reply({native:Number.isInteger(id),text:"请在 Edge 下载列表查看结果。"});
  }).catch(()=>reply({text:"Edge 未开始保存，可能已取消或链接已过期。"}));
  return true;
});
