(() => {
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

const key = "__AeroGetWatchTabV1";
if (globalThis[key]) return;
const host = document.createElement("aside");
host.setAttribute("aria-label","AeroGet 网页下载候选");
Object.assign(host.style,{position:"fixed",right:"12px",bottom:"12px",maxWidth:"min(360px, 90vw)",zIndex:"2147483647"});
const shadow = host.attachShadow({mode:"open"});
const css=document.createElement("style");
css.textContent="section{background:#172033;color:#fff;border:1px solid #66758d;border-radius:12px;padding:12px;font:14px system-ui;box-shadow:0 5px 25px #0006} button{font:inherit;margin:5px;padding:6px 10px;color:#111;cursor:pointer} ul{max-height:45vh;overflow:auto;overflow-wrap:anywhere;padding-left:20px} input{width:90%;margin-top:10px}";
const card=document.createElement("section"); const status=document.createElement("div");status.setAttribute("role","status");
const toggle=document.createElement("button");toggle.textContent="查看候选";toggle.setAttribute("aria-expanded","false");
const stop=document.createElement("button");stop.textContent="停止嗅探";
const items=document.createElement("ul");items.hidden=true;
card.append(status,toggle,stop,items);shadow.append(css,card);
let signature=null, address=location.href, job=0, stopped=false;
function refresh(){
  job=0;if(stopped)return;
  if(location.href!==address){finish();return;}
  const found=scanAeroPage();
  const next=JSON.stringify(found.map(x=>x.url));
  if(next===signature)return;
  signature=next;
  if(!found.length){host.remove();items.replaceChildren();return;}
  const hlsCount = found.filter(item => item.kind === "playlist").length;
  status.textContent = "AeroGet 找到 " + found.length + " 个候选" + (hlsCount ? "，其中 " + hlsCount + " 个是 HLS 视频流（已识别，未检查是否可下载）" : "") + "。";
  items.replaceChildren();
  const hlsRows = [];
  for(const entry of found){
    const li=document.createElement("li");
    const u=new URL(entry.url);
    li.textContent=({video:"视频直链候选",playlist:"已发现 HLS 串流入口",file:"普通文件"})[entry.kind]+" · "+u.hostname+u.pathname;
    const copy=document.createElement("button");copy.textContent=entry.kind==="playlist" ? "复制视频入口" : "复制链接";
    copy.addEventListener("click",async e=>{
      if(!e.isTrusted)return;
      try{await navigator.clipboard.writeText(entry.url);status.textContent=entry.kind==="playlist" ? "已复制视频入口。有权下载时请粘贴到 Maker 1.0.1 的「手动视频」，不要用普通下载。" : "已复制链接，确认有权下载后可粘贴到 AeroGet";}
      catch{const field=document.createElement("input");field.readOnly=true;field.value=entry.url;field.setAttribute("aria-label","下载链接");li.append(field);field.select();}
    });
    li.append(copy);
    if (entry.kind==="playlist" || entry.kind==="video") {
      const tip=document.createElement("small");
      tip.style.display="block";
      tip.textContent=entry.kind==="playlist" ? "此 .m3u8 是视频入口，不是完整文件。有权下载时请复制入口到 Maker 1.0.1 的「手动视频」，不要用普通下载。" : "有权下载时，请复制链接到 Maker 1.0.1 的「手动视频」。";
      li.append(tip);
    }
    items.append(li);
    if(entry.kind==="playlist") hlsRows.push([entry,li]);
  }
  if(!host.isConnected)document.documentElement.append(host);
  if(hlsRows.length)globalThis.AeroGetHlsBridge.available().then(ready=>{
    for(const [entry,li] of hlsRows)
      if(li.isConnected)globalThis.AeroGetHlsBridge.add(entry,li,status,ready);
  });
}
function schedule(){if(!job&&!stopped)job=setTimeout(refresh,180);}
const dom=new MutationObserver(schedule);dom.observe(document.documentElement,{subtree:true,childList:true,attributes:true,attributeFilter:["href","src","download"]});
let resource;try{resource=new PerformanceObserver(schedule);resource.observe({type:"resource",buffered:true});}catch{}
const interval=setInterval(schedule,2000);
function finish(){stopped=true;clearTimeout(job);clearInterval(interval);dom.disconnect();resource?.disconnect();document.removeEventListener("play",schedule,true);document.removeEventListener("loadedmetadata",schedule,true);host.remove();delete globalThis[key];}
toggle.onclick=()=>{items.hidden=!items.hidden;toggle.setAttribute("aria-expanded",String(!items.hidden));};
stop.onclick=finish;
document.addEventListener("play",schedule,true);document.addEventListener("loadedmetadata",schedule,true);
globalThis[key]=finish;
schedule();
})();