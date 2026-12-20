"use strict";
// Serialized into the active page after a toolbar click; no persistent site access.
function scanAeroPage() {
  const hits = new Map();
  const types = {mp4:"video",webm:"video",m3u8:"playlist",zip:"file",rar:"file","7z":"file",pdf:"file",docx:"file",xlsx:"file",pptx:"file",epub:"file",csv:"file",txt:"file"};
  function add(raw, hint) {
    if (!raw || hits.size >= 150) return;
    try {
      const url = new URL(raw, document.baseURI);
      // Do not surface signed, login-dependent or custom protocol URLs.
      if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search) return;
      url.hash = "";
      const suffix = url.pathname.toLowerCase().split(".").at(-1);
      const kind = types[suffix] || (hint === "download" ? "file" : null);
      if (kind && !hits.has(url.href)) hits.set(url.href, {url:url.href, kind});
    } catch { /* malformed URL */ }
  }
  const media = Array.from(document.querySelectorAll("video"));
  const protectedMedia = media.some(video => Boolean(video.mediaKeys));
  for (const video of media) {
    if (video.mediaKeys) continue;
    add(video.currentSrc); add(video.getAttribute("src"));
    for (const item of video.querySelectorAll("source[src]")) add(item.getAttribute("src"));
  }
  for (const anchor of document.querySelectorAll("a[href],area[href]")) {
    const raw = anchor.getAttribute("href");
    if (!raw || raw.trim().startsWith("#")) continue;
    if (protectedMedia && /\.(mp4|webm|m3u8)(?:[?#]|$)/i.test(raw)) continue;
    add(raw, anchor.hasAttribute("download") ? "download" : null);
  }
  if (media.length && !protectedMedia) {
    for (const entry of performance.getEntriesByType("resource")) {
      try {
        const ext = new URL(entry.name).pathname;
        if (/\.(mp4|webm|m3u8)$/i.test(ext)) add(entry.name);
      } catch { /* malformed URL */ }
    }
  }
  return Array.from(hits.values());
}
async function scanAeroActiveTab() {
  const button = document.getElementById("scan");
  const list = document.getElementById("candidates");
  const state = document.getElementById("scan-state");
  button.disabled = true; list.replaceChildren();
  state.textContent = "扫描当前页…";
  try {
    const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
    if (!tab || !/^https?:\/\//i.test(tab.url || "")) throw new Error("请先打开普通网页");
    const [{result}] = await chrome.scripting.executeScript({target:{tabId:tab.id},func:scanAeroPage});
    const hlsCount = result.filter(item => item.kind === "playlist").length;
    state.textContent = result.length ? "找到 " + result.length + " 个候选" + (hlsCount ? "，其中 " + hlsCount + " 个是 HLS 视频流（已识别，未检查是否可下载）" : "") + "。仅下载你有权保存的内容。" : "当前页没有识别到候选。";
    const hlsRows = [];
    for (const item of result) {
      const row = document.createElement("li");
      const label = document.createElement("span");
      const url = new URL(item.url);
      label.textContent = ({video:"视频直链候选",playlist:"已发现 HLS 串流入口",file:"普通文件"})[item.kind] + " · " + url.hostname + url.pathname;
      const copy = document.createElement("button"); copy.textContent = item.kind === "playlist" ? "复制视频入口" : "复制链接";
      copy.onclick = async e => {
        if (!e.isTrusted) return;
        try { await navigator.clipboard.writeText(item.url); state.textContent = (item.kind === "playlist" ? "已复制视频入口。有权下载时请粘贴到 Maker 1.0.1 的「手动视频」，不要用普通下载。" : "已复制。仅下载你有权保存的内容。"); }
        catch { state.textContent = "无法复制链接。"; }
      };
      row.append(label,copy);
      if (item.kind === "playlist" || item.kind === "video") {
        const tip = document.createElement("small");
        tip.textContent = item.kind === "playlist" ? "此 .m3u8 是视频入口，不是完整文件。有权下载时请复制入口到 Maker 1.0.1 的「手动视频」，不要用普通下载。" : "有权下载时，请复制链接到 Maker 1.0.1 的「手动视频」。";
        row.append(tip);
      }
      list.append(row);
      if (item.kind === "playlist") hlsRows.push([item,row]);
    }
    if (hlsRows.length) {
      const ready = await globalThis.AeroGetHlsBridge.available();
      for (const [item,row] of hlsRows)
        if (row.isConnected) globalThis.AeroGetHlsBridge.add(item,row,state,ready);
    }
  } catch (err) { state.textContent = "扫描失败：" + (err.message || err); }
  finally { button.disabled = false; }
}
if (typeof module === "object") module.exports = {scanAeroPage};
else document.getElementById("scan").addEventListener("click", scanAeroActiveTab);

document.getElementById("watch").addEventListener("click", async () => {
 const text = document.getElementById("scan-state");
 try {
  const [tab] = await chrome.tabs.query({active:true,currentWindow:true});
  if (!tab?.id || !/^https?:\/\//i.test(tab.url || "")) throw new Error("请打开普通网页");
  await chrome.scripting.executeScript({target:{tabId:tab.id},files:["video-bridge.js","watch.js"]});
  text.textContent="本页嗅探已开启；发现候选后会浮出提示。换页后需要重新开启。";
 } catch(e) {text.textContent="未能开启："+(e.message||e);}
});