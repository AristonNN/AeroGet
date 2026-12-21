const DEFAULTS = { port: null, token: "", pairingVerifiedPort: null };
const $state = document.getElementById("state");
const NO_PAIRING = "未配对桌面端：仍可嗅探视频。要用普通下载联动，请在「设置」中填写 AeroGet「浏览器扩展」显示的实际端口和 Token，再验证并保存。";

async function getConfig() {
  const stored = await chrome.storage.local.get(DEFAULTS);
  return { port: Number(stored.port), token: String(stored.token || ""), verified: stored.pairingVerifiedPort === Number(stored.port) };
}

async function refresh() {
  const cfg = await getConfig();
  const {autoEnabled,autoAll,autoWake} = await chrome.storage.local.get({autoEnabled:false,autoAll:false,autoWake:true});
  if (!cfg.port || !cfg.token) { $state.textContent = NO_PAIRING; return; }
  $state.textContent = "端口 " + cfg.port + " · " + (cfg.verified ? "已配对" : "请到设置验证配对") + "\n" +
    (autoEnabled && cfg.verified ? (autoAll?"全类型接管":"按扩展名接管") : "自动接管关闭") +
    " · 自动唤醒" + (autoWake?"开启":"关闭");
  document.getElementById("full").hidden=!cfg.verified || (autoEnabled && autoAll && autoWake);
  const {lastHandoff}=await chrome.storage.session.get("lastHandoff");
  showHandoff(lastHandoff);
}

function showHandoff(text) {
  document.getElementById("handoffStatus").textContent=text?"最近交接 · "+text:"";
}
chrome.storage.onChanged.addListener((changes,area)=>{
  if (area==="session" && changes.lastHandoff) showHandoff(changes.lastHandoff.newValue);
});

document.getElementById("full").onclick=async ()=>{
  await chrome.storage.local.set({autoEnabled:true,autoAll:true,autoWake:true});
  await refresh();
};

async function test() {
  const cfg = await getConfig();
  if (!cfg.port || !cfg.token) { $state.textContent = NO_PAIRING; return; }
  $state.textContent = "连接中…";
  const reply=await probeAeroConnection(cfg.port,cfg.token);
  $state.textContent=reply.text;
}

document.getElementById("test").addEventListener("click", test);
document.getElementById("options").addEventListener("click", () => chrome.runtime.openOptionsPage());
refresh();

// Runs only on an explicit toolbar click, in the active tab's main frame.
function pageLinks() {
  const urls = new Set();
  for (const element of document.querySelectorAll("a[href],area[href],img[src],audio[src],video[src]")) {
    const value = element.getAttribute("href") ?? element.getAttribute("src");
    if (!value || !value.trim() || value.trim().startsWith("#")) continue;
    try {
      const url = new URL(value, document.baseURI);
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) continue;
      if (/\.(m4s|cmfv|cmfa|ts|key)$/i.test(url.pathname)) continue;
      if (url.hostname==="fd.aigei.com" && url.searchParams.has("token")) continue;
      url.hash = "";
      urls.add(url.href);
      if (urls.size > 1000) break;
    } catch { /* ignore malformed hyperlinks */ }
  }
  return Array.from(urls);
}

async function extractPage() {
  const button = document.getElementById("extract");
  button.disabled = true;
  try {
    const cfg = await getConfig();
    if (!cfg.verified || !cfg.port || !cfg.token) throw new Error("请先在扩展设置验证并保存桌面配对");
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab || !/^https?:\/\//i.test(tab.url || "")) throw new Error("请在普通网页中打开扩展");
    const [{result: urls}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: pageLinks});
    if (!urls.length) throw new Error("本页没有可用的下载链接");
    if (urls.length > 1000) throw new Error("本页超过 1000 个链接，请分批复制");
    const ready=await chrome.runtime.sendMessage({type:"aeroget-wake"});
    if(!ready?.ok) throw new Error(ready?.text || "无法启动 AeroGet");
    const response = await fetch("http://127.0.0.1:" + cfg.port + "/batch", {
      method: "POST", redirect: "error", credentials: "omit", signal: AbortSignal.timeout(8000),
      headers: {"Content-Type": "application/json", "X-AeroGet-Token": cfg.token},
      body: JSON.stringify({urls})
    });
    const data = await response.json();
    if (!response.ok || !data.ok || data.status !== "review") throw new Error(data.error || "桌面端未确认");
    $state.textContent = "已提取 " + data.count + " 个链接，请在 AeroGet 中筛选并勾选。";
  } catch (err) {
    $state.textContent = "未能提取链接 · " + err.message;
  } finally {
    button.disabled = false;
  }
}
document.getElementById("extract").addEventListener("click", extractPage);
