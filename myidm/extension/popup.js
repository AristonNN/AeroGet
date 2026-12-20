const DEFAULTS = { port: 8998, token: "" };
const $state = document.getElementById("state");

async function getConfig() {
  const stored = await chrome.storage.local.get(DEFAULTS);
  return { port: Number(stored.port) || 8998, token: String(stored.token || "") };
}

async function refresh() {
  const cfg = await getConfig();
  const {autoEnabled} = await chrome.storage.local.get({autoEnabled:false});
  $state.textContent = `端口 ${cfg.port} · Token ${cfg.token ? "已设置" : "未设置"}\n自动接管${autoEnabled ? "开启" : "关闭"} · 右键可单独下载。提取后到桌面端勾选文件。`;
}

async function test() {
  const cfg = await getConfig();
  $state.textContent = "连接中…";
  try {
    const resp = await fetch(`http://127.0.0.1:${cfg.port}/ping`, {
      redirect: "error", credentials: "omit", signal: AbortSignal.timeout(5000),
      headers: { "X-AeroGet-Token": cfg.token }
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    $state.textContent = `连接成功：${data.name} ${data.version}，端口 ${data.port}`;
  } catch (err) {
    $state.textContent = `连接失败：${err.message || err}\n请确认 AeroGet 正在运行，且设置里的端口/Token 正确。`;
  }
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
      if (/\.(m3u8|mpd)$/i.test(url.pathname)) continue;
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
    if (!cfg.token) throw new Error("请先连接桌面端");
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    if (!tab || !/^https?:\/\//i.test(tab.url || "")) throw new Error("请在普通网页中打开扩展");
    const [{result: urls}] = await chrome.scripting.executeScript({target: {tabId: tab.id}, func: pageLinks});
    if (!urls.length) throw new Error("本页没有可用的下载链接");
    if (urls.length > 1000) throw new Error("本页超过 1000 个链接，请分批复制");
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
