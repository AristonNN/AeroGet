// Frame-local content script; no requests to media servers. No page/network-wide guess.
(() => {
"use strict";
let enabled=false, current=null, activeSource=null, requestId=null, pending=false, submitted=false, settingGeneration=0;
let frame=0;
const protectedVideo=new WeakSet();
const mount=document.createElement("aside");
mount.setAttribute("aria-label","AeroGet 播放器下载");
mount.hidden=true;
const root=mount.attachShadow({mode:"closed"});
const style=document.createElement("style");
style.textContent=":host{all:initial;position:fixed;z-index:2147483647;display:block;max-width:min(280px,85vw)} :host([hidden]){display:none!important} div{background:#14394c;color:#fff;border:1px solid #67a6c0;border-radius:8px;padding:3px 7px;font:13px/1.4 system-ui;box-shadow:0 2px 8px #0007} button{font:inherit;font-weight:650;background:#1d6182;color:#fff;border:1px solid #85c3dc;border-radius:5px;cursor:pointer;padding:4px 8px;margin:2px} button:disabled{cursor:default;opacity:.75} small{display:block;max-width:26ch} small:empty{display:none}";
const box=document.createElement("div");
const button=document.createElement("button");
button.type="button"; button.textContent="下载 MP4";
button.title="只下载你有权保存的未加密视频";
const status=document.createElement("small"); status.setAttribute("role","status");
box.append(button,status);root.append(style,box);
const trackGeometry=new ResizeObserver(()=>placeSoon());

const mediaURL=(raw,suffix)=>{
  const value=publicSource(raw,document.baseURI);
  return value && suffix.test(new URL(value).pathname) ? value : null;
};
function bridgeHls(v) {
  const ticket=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
  let found=null;
  const read=(event)=>{
    const value=event.detail;
    if (event.target===v && typeof value==="string" && value.startsWith(ticket+" "))
      found=mediaURL(value.slice(ticket.length+1),/\.m3u8$/i);
  };
  v.addEventListener("aeroget:player-hls-answer",read);
  try {v.dispatchEvent(new CustomEvent("aeroget:player-hls-query",{bubbles:true,detail:ticket}));}
  finally {v.removeEventListener("aeroget:player-hls-answer",read);}
  return found;
}
function mediaFor(v) {
  if (!v || !v.isConnected || aeroMedia.protected(v) || protectedVideo.has(v)) return null;
  // currentSrc belongs to this exact element and reflects the chosen source,
  // not a <source> that failed or a link found elsewhere on the page.
  const chosen=v.currentSrc;
  const concrete=mediaURL(chosen,/\.(?:mp4|m3u8|mpd)$/i);
  if (concrete) return concrete;
  if (!(chosen.startsWith("blob:") || v.srcObject)) return null;
  // Hls.js can explicitly identify the exact media element it controls.
  // An unrelated global player or unattributed blob never matches.
  const explicit=mediaURL(v.getAttribute("data-hls-src"),/\.m3u8$/i);
  const dash=mediaURL(v.getAttribute("data-dash-src"),/\.mpd$/i);
  const exposed=bridgeHls(v);
  if (dash) return explicit || exposed ? null : dash;
  return explicit && exposed && explicit!==exposed ? null : explicit || exposed;
}
function setTarget(v){
  const url=mediaFor(v);
  if (v===current && url===activeSource) return;
  if(current!==v){
    if(current) trackGeometry.unobserve(current);
    if(v) trackGeometry.observe(v);
  }
  current=v;
  activeSource=url;
  requestId=url?Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join(""):null;
  pending=false;
  submitted=false;
  const report=v&&!url?aeroMedia.scan():null;
  status.textContent=url||!v?"":aeroMedia.protected(v)?"播放器报告内容保护，已跳过。":
    report.items.length?"发现候选来源，请点扩展图标核对视频。":report.reason;
  button.hidden=!url;
  button.disabled=false;
}
function place(){
  frame=0;
  if (!enabled || !current || !current.isConnected || current.ended) {
    mount.hidden=true;
    if (current && (!current.isConnected || current.ended)) setTarget(null);
    return;
  }
  if (mediaFor(current)!==activeSource) setTarget(current);
  const r=current.getBoundingClientRect();
  if (!activeSource && (r.width<360 || r.height<190)) { mount.hidden=true;return; }
  const vw=document.documentElement.clientWidth, vh=document.documentElement.clientHeight;
  // Do not display a floating control detached from an offscreen/hidden player.
  if (r.width<24 || r.height<24 || r.bottom<1 || r.right<1 || r.left>vw-1 || r.top>vh-1 ||
      current.checkVisibility?.({visibilityProperty:true,opacityProperty:true})===false) {mount.hidden=true;return;}
  let parent=document.documentElement;
  if (document.fullscreenElement) {
    if (document.fullscreenElement===current || !document.fullscreenElement.contains(current)) { mount.hidden=true;return; }
    parent=document.fullscreenElement;
  }
  if(mount.parentNode!==parent) parent.append(mount);
  mount.hidden=false;
  const bounds=mount.getBoundingClientRect();
  const x=Math.max(4,Math.min(vw-bounds.width-4,r.right-bounds.width-6));
  const outside=r.top-bounds.height-4;
  const y=Math.max(4,Math.min(vh-bounds.height-4,outside>=0?outside:r.top+6));
  mount.style.left=x+"px";mount.style.top=y+"px";
}
function placeSoon(){ if (!frame) frame=requestAnimationFrame(place); }
function isVideo(v){ return v instanceof HTMLVideoElement; }
function playback(event){
  const v=event.target;
  if (!enabled || !isVideo(v) || !event.isTrusted || v.paused || v.ended) return;
  setTarget(v);placeSoon();
}
function sourceChanged(event){
  if (!event.isTrusted || !isVideo(event.target) || event.target!==current) return;
  if(event.type==="encrypted") protectedVideo.add(current);
  if(event.type==="emptied" || event.type==="ended"){setTarget(null);placeSoon();return;}
  setTarget(current);placeSoon();
}
function update(setting){
  enabled=setting;
  aeroMedia.toggle(setting);
  if(!enabled){setTarget(null);mount.remove();return;}
  const playing=Array.from(document.querySelectorAll("video")).filter(v=>!v.paused&&!v.ended);
  if(playing.length===1) setTarget(playing[0]);
  placeSoon();
}
button.addEventListener("click", async event=>{
  if (!event.isTrusted || !enabled || !current || pending || submitted || mount.hidden) return;
  const own=current, url=mediaFor(own), id=requestId;
  if (!url || url!==activeSource || !id) {setTarget(own);placeSoon();return;}
  pending=true;button.disabled=true;status.textContent="正在提交…";
  let result;
  try {
    result=await chrome.runtime.sendMessage({type:"aeroget-hls-submit",url,authorized:true,request_id:id});
  } catch { result={text:"未收到桌面端回执，请检查配对后重试。"}; }
  if (current!==own || activeSource!==url || requestId!==id) return;
  pending=false; submitted=result?.accepted===true;
  button.disabled=submitted;
  status.textContent=submitted?"已接单，请在桌面端查看画质和结果。":(result?.text||"桌面端未确认接单。");
  placeSoon();
});
for(const name of ["play","playing"]) document.addEventListener(name,playback,true);
for(const name of ["encrypted","loadedmetadata","emptied","ended"]) document.addEventListener(name,sourceChanged,true);
for(const name of ["scroll","resize","fullscreenchange"]) window.addEventListener(name,placeSoon,true);
new MutationObserver(records=>{
  if (current && (!current.isConnected || records.some(m=>m.type==="attributes" && m.target===current))) placeSoon();
}).observe(document,{childList:true,subtree:true,attributes:true,attributeFilter:["src","data-hls-src","data-dash-src","hidden","class"]});
chrome.runtime.onMessage.addListener((message,sender)=>{
  if(sender.id===chrome.runtime.id && message?.type==="aeroget-player-setting-update") {
    ++settingGeneration;update(message.enabled===true);
  }
});
chrome.runtime.sendMessage({type:"aeroget-player-setting"}).then(
  msg=>{if(!settingGeneration)update(msg?.enabled===true);},()=>{});
})();
