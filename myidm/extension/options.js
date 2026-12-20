const DEFAULTS = { port: 8998, token: "" };
const $port = document.getElementById("port");
const $token = document.getElementById("token");
const $status = document.getElementById("status");

async function load() {
  const stored = await chrome.storage.local.get({...DEFAULTS,...AUTO_DEFAULTS});
  document.getElementById("autoEnabled").checked = stored.autoEnabled === true;
  for (const key of ["autoTypes","autoMin","autoSites","autoExclude"]) {
    document.getElementById(key).value = stored[key];
  }
  $port.value = stored.port || 8998;
  $token.value = String(stored.token || "");
}

function readForm() {
  const port = Number($port.value);
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error("端口必须是 1–65535 的整数");
  }
  const token = $token.value.trim();
  if (!token) throw new Error("Token 不能为空");
  return { port, token };
}

async function save() {
  try {
    const cfg = readForm();
    cfg.autoEnabled = document.getElementById("autoEnabled").checked;
    for (const key of ["autoTypes","autoSites","autoExclude"]) {
      cfg[key] = document.getElementById(key).value.trim();
    }
    cfg.autoMin = document.getElementById("autoMin").valueAsNumber;
    if (cfg.autoEnabled) compileRules(cfg);
    if (!Number.isFinite(cfg.autoMin)) cfg.autoMin = AUTO_DEFAULTS.autoMin;
    await chrome.storage.local.set(cfg);
    $status.textContent = "已保存。";
    $status.style.color = "#22c55e";
  } catch (err) {
    $status.textContent = String(err.message || err);
    $status.style.color = "#ff8a8a";
  }
}

async function test() {
  let cfg;
  try {
    cfg = readForm();
  } catch (err) {
    $status.textContent = String(err.message || err);
    $status.style.color = "#ff8a8a";
    return;
  }
  $status.textContent = "连接中…";
  $status.style.color = "#9aa3b2";
  try {
    const resp = await fetch(`http://127.0.0.1:${cfg.port}/ping`, {
      redirect: "error", credentials: "omit", signal: AbortSignal.timeout(5000),
      headers: { "X-AeroGet-Token": cfg.token }
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error === "invalid token"
        ? "Token 错误"
        : (data.error || `HTTP ${resp.status}`));
    }
    if (data.handoff_protocol !== 2) {
      $status.textContent = "已连接旧版桌面端。自动接管需要 AeroGet 1.0.1，下载将保留在 Edge。";
      $status.style.color = "#d97706";
      return;
    }
    $status.textContent = `连接成功：${data.name} ${data.version}（端口 ${data.port}）`;
    $status.style.color = "#22c55e";
  } catch (err) {
    $status.textContent = `连接失败：${err.message || err}（请确认 AeroGet 正在运行，端口和 Token 正确）`;
    $status.style.color = "#ff8a8a";
  }
}

document.getElementById("save").addEventListener("click", save);
document.getElementById("test").addEventListener("click", test);
load();
