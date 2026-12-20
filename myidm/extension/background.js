const MENU_ID = "aeroget-download";
const DEFAULTS = { port: 8998, token: "" };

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
    port: Number(stored.port) || 8998,
    token: String(stored.token || "")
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
  if (!/^https?:\/\//i.test(url)) {
    showBadge("!", "#dc2626", 5000);
    return;
  }
  let pathname = "";
  try { pathname = new URL(url).pathname; } catch { return; }
  if (/\.(m3u8|mpd|m4s|ts)$/i.test(pathname)) {
    showBadge("!", "#dc2626", 5000);
    chrome.action.setTitle({title:"AeroGet：串流入口或片段不是完整文件。HLS 请复制入口到桌面端的「手动视频」；不会加入普通下载。"});
    return;
  }
  const { port, token } = await getConfig();
  if (!token) {
    showBadge("!", "#dc2626", 5000);
    chrome.action.setTitle({ title: "AeroGet：请先打开扩展选项填写 Token" });
    return;
  }
  const source = info.linkUrl ? "link" : (info.mediaType || "media");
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

importScripts("rules.js","handoff.js");
