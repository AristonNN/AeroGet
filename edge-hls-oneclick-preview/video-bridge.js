(() => {
"use strict";
const supported = entry => entry.kind === "playlist" || (entry.kind === "video" && /\.mp4$/i.test(new URL(entry.url).pathname));
const available = async () => {
  try { const r = await chrome.runtime.sendMessage({type:"aeroget-hls-capability"}); return r?.ready === true; }
  catch { return false; }
};
function add(entry, row, status, ready) {
  if (!ready || !supported(entry)) return;
  const button = document.createElement("button");
  button.textContent = "用 AeroGet 下载";
  button.className = entry.kind === "playlist" ? "aeroget-oneclick-hls" : "aeroget-oneclick-mp4";
  button.title = "点击即确认你有权下载此未加密视频";
  button.setAttribute("aria-description",button.title);
  const requestId = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,"0")).join("");
  button.addEventListener("click", async (event) => {
    if (!event.isTrusted || button.disabled) return;
    button.disabled = true;
    status.textContent = "正在提交视频任务…";
    try {
      const reply = await chrome.runtime.sendMessage({type:"aeroget-hls-submit",url:entry.url,authorized:true,request_id:requestId});
      if (reply?.accepted) {
        status.textContent = "桌面端已接单；请在 AeroGet 的视频窗口看进度和最终结果。";
        return;
      }
      status.textContent = reply?.text || "未确认接单；请检查桌面端后，用本按钮重试。";
    } catch {
      status.textContent = "未确认接单；请检查桌面端后，用本按钮重试。";
    }
    button.disabled = false;
  });
  row.append(button);
}
globalThis.AeroGetHlsBridge = Object.freeze({available,add,supported});
})();
