const DEFAULTS = { port: 8998, token: "" };
const $state = document.getElementById("state");

async function getConfig() {
  const stored = await chrome.storage.local.get(DEFAULTS);
  return { port: Number(stored.port) || 8998, token: String(stored.token || "") };
}

async function refresh() {
  const cfg = await getConfig();
  $state.textContent = `端口 ${cfg.port} · Token ${cfg.token ? "已设置" : "未设置"}\n在网页上右键链接/图片/视频 → 用 AeroGet 下载`;
}

async function test() {
  const cfg = await getConfig();
  $state.textContent = "连接中…";
  try {
    const resp = await fetch(`http://127.0.0.1:${cfg.port}/ping`, {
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
