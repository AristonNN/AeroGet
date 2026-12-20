// One overlay per visible player. Unattributed network sources always require a choice.
(() => {
"use strict";
const players=new Map();
let enabled=false, tick=0, revision=0;
const track=new ResizeObserver(schedule);
const labels={bili:"B 站公开画质",mp4:"MP4",m3u8:"HLS",mpd:"DASH"};
function preview(v) {
  return window===top && v.readyState>=2 && v.videoWidth>0 && !v.error &&
    !aeroMedia.protected(v) && !v.controlsList?.contains("nodownload") &&
    edgePreview(v.currentSrc,location.href);
}
const uid=()=>Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,"0")).join("");
function bridge(video) {
  const ticket=uid();
  let found=null;
  function receive(e) {
    if (e.target!==video || typeof e.detail!=="string" || !e.detail.startsWith(ticket+" ")) return;
    const source=aeroMedia.candidate(e.detail.slice(ticket.length+1));
    if (source?.kind==="m3u8") found=source;
  }
  video.addEventListener("aeroget:player-hls-answer",receive);
  try {video.dispatchEvent(new CustomEvent("aeroget:player-hls-query",{bubbles:true,detail:ticket}));}
  finally {video.removeEventListener("aeroget:player-hls-answer",receive);}
  return found;
}
function match(v, allowNearby) {
  if (aeroMedia.protected(v) || v.error) return [];
  const page=window===top && biliPage(location.href);
  if (page && !v.controlsList?.contains("nodownload") &&
      (v.closest("#bilibili-player, .bpx-player-container, #playerWrap") || document.querySelectorAll("video").length===1))
    return [{kind:"bili",url:page}];
  const chosen=v.currentSrc || v.getAttribute("src");
  if (preview(v)) return [{kind:"preview",url:v.currentSrc}];
  const exact=aeroMedia.candidate(chosen);
  if (exact) return [exact];
  if (!chosen?.startsWith("blob:") && !v.srcObject) return [];
  const linked=[v.getAttribute("data-hls-src"),v.getAttribute("data-dash-src")].map(aeroMedia.candidate).filter(Boolean);
  const exposed=bridge(v);
  if (exposed && !linked.some(r=>r.url===exposed.url)) linked.push(exposed);
  if (linked.length) return linked;
  if (!allowNearby) return [];
  return aeroMedia.nearby().filter(r=>r.status===200 || r.status===206)
    .slice(0,8).map(r=>({...r,uncertain:true}));
}
const css=':host{all:initial;position:fixed!important;z-index:2147483647!important;max-width:calc(100vw - 12px);font:13px/1.45 "Microsoft YaHei UI",system-ui,sans-serif;color:#effdff;pointer-events:auto}:host([hidden]),[hidden]{display:none!important}section{display:flex;flex-direction:column;align-items:flex-end;gap:5px}button,small,div{box-sizing:border-box;border-radius:8px;font:inherit;color:inherit;background:#102637f5;border:1px solid #5a8298;box-shadow:0 3px 14px #0004}button{display:flex;align-items:center;gap:6px;cursor:pointer;padding:6px 10px;font-weight:600;white-space:nowrap}button:hover{background:#15586b}button:focus-visible{outline:2px solid #51ecd1}button:disabled{opacity:.82;cursor:default}b{color:#60ebc4;font-size:16px;line-height:1}small,div{max-width:100%;padding:8px;font-size:12px;overflow-wrap:anywhere}small:empty{display:none}div{width:266px;overflow:auto;max-height:180px}div button{display:block;border:none;box-shadow:none;width:100%;overflow:hidden;text-overflow:ellipsis;text-align:left;margin-top:4px;color:#aff6e5;background:#1d3a4f}';
function create(v) {
  const mount=document.createElement("aside");
  mount.setAttribute("aria-label","AeroGet 播放器下载");
  const root=mount.attachShadow({mode:"closed"});
  const style=document.createElement("style"); style.textContent=css;
  const box=document.createElement("section"), action=document.createElement("button");
  const menu=document.createElement("div"), status=document.createElement("small");
  status.setAttribute("role","status"); menu.hidden=true;
  box.append(action,menu,status);root.append(style,box);
  const state={mount,action,status,menu,signature:"",entries:[],busy:false,ids:new Map()};
  async function send(e,item) {
    if (!e.isTrusted || !enabled || state.busy || mount.hidden || !v.isConnected || aeroMedia.protected(v)) return;
    const signature=state.signature;
    const sources=match(v,canUseNearby(v));
    if (!sources.some(x=>x.url===item.url && x.kind===item.kind)) {schedule();return;}
    if (!state.ids.has(item.url)) state.ids.set(item.url,uid());
    const request_id=state.ids.get(item.url);
    state.busy=action.disabled=true;menu.hidden=true;status.textContent="正在提交…";
    let result;
    try {
      result=await chrome.runtime.sendMessage(item.kind==="preview" ?
        {type:"aeroget-edge-preview",url:item.url} :
        {type:"aeroget-hls-submit",url:item.url,kind:item.kind,request_id});
    } catch {result={text:"请检查桌面端连接。"};}
    if (signature!==state.signature || !mount.isConnected) return;
    state.busy=action.disabled=false;
    status.textContent=result?.accepted?"已加入下载队列":result?.text || "提交未确认，请重试。";
    if (result?.accepted || result?.native) {
      action.disabled=state.busy=true;
      setTimeout(()=>{
        if (signature!==state.signature || !mount.isConnected) return;
        status.textContent="";state.ids.delete(item.url);state.busy=action.disabled=false;
      },5000);
    }
  }
  action.onclick=e=>{
    if(!e.isTrusted || !enabled || state.busy || !state.entries.length) return;
    if (state.entries.length===1 && !state.entries[0].uncertain) return send(e,state.entries[0]);
    menu.hidden=!menu.hidden;
    if (menu.hidden) return;
    menu.textContent="本页媒体，请核对来源";
    for (const item of state.entries) {
      const link=new URL(item.url);
      const opt=document.createElement("button");
      opt.textContent=(labels[item.kind] || item.kind.toUpperCase())+" · "+link.hostname+" / "+link.pathname.split("/").pop().slice(-46);
      opt.title=opt.textContent;
      opt.onclick=event=>send(event,item);
      menu.append(opt);
    }
  };
  box.addEventListener("click",e=>e.stopPropagation());
  players.set(v,state);track.observe(v);
  return state;
}
function canUseNearby(v) {
  const videos=[...document.querySelectorAll("video")];
  return !videos.some(aeroMedia.protected) && videos.filter(el=>el.isConnected && !el.paused && !el.ended).length===1 && !v.paused;
}
function detach(v,state) {
  state.mount.remove();players.delete(v);track.unobserve(v);
}
function render() {
  tick=0;
  const vw=document.documentElement.clientWidth,vh=document.documentElement.clientHeight;
  const parent=document.fullscreenElement || document.documentElement;
  for (const [v,s] of players) {
    if(!enabled || !v.isConnected || (v.ended && !preview(v))) {detach(v,s);continue;}
    const r=v.getBoundingClientRect();
    if (r.width<128 || r.height<72 || r.bottom<38 || r.right<120 || r.left>vw-120 || r.top>vh-38 ||
        parent===v || !parent.contains(v) || v.checkVisibility?.({visibilityProperty:true,opacityProperty:true})===false) {
      s.mount.hidden=true;continue;
    }
    const entries=match(v,canUseNearby(v));
    const signature=JSON.stringify(entries.map(x=>[x.url,x.kind,!!x.uncertain]));
    if (s.signature!==signature) {
      s.signature=signature;s.entries=entries;s.menu.hidden=true;s.status.textContent="";
      s.busy=s.action.disabled=false;s.ids.clear();
      const direct=entries.length===1 && !entries[0].uncertain;
      const arrow=document.createElement("b");arrow.textContent="↓";
      s.action.replaceChildren(arrow,direct?"下载视频":"选择来源 "+entries.length+" ▾");
      s.action.title=direct?(ordinaryMedia(entries[0].kind)?"原格式下载 · "+entries[0].kind.toUpperCase():labels[entries[0].kind]+" · 保存为 MP4"):"查看本页近期媒体";
      if (entries[0]?.kind==="bili") s.action.replaceChildren(arrow,"下载 B 站视频");
      if (entries[0]?.kind==="preview") {
        s.action.replaceChildren(arrow,"Edge 保存预览");
        s.action.title="使用 Edge 的网络设置另存当前 MP4 预览。原素材请从网站下载。";
      }
    }
    if (!entries.length) {s.mount.hidden=true;continue;}
    // Hover previews stop and remove their video on mouseleave. Keep the
    // button inside that card so moving to it cannot end playback.
    const inCard=entries[0]?.kind==="preview" && v.parentElement && !document.fullscreenElement;
    const container=inCard?v.parentElement:parent;
    if (s.mount.parentNode!==container) container.append(s.mount);
    s.mount.hidden=false;
    const bounds=parent===document.documentElement?{top:0,right:vw}:parent.getBoundingClientRect();
    s.mount.style.right=Math.max(6,bounds.right-r.right+8)+"px";
    s.mount.style.top=Math.max(6,r.top-bounds.top+8)+"px";
    s.mount.style.maxWidth=Math.min(r.width-16,vw-12)+"px";
    s.menu.style.maxHeight=Math.max(52,Math.min(180,r.height-58))+"px";
  }
}
function schedule(){ if(enabled && !tick) tick=requestAnimationFrame(render); }
function activate(v) {
  if (!enabled || !(v instanceof HTMLVideoElement) || ((v.ended || v.paused) && !preview(v))) return;
  if (!players.has(v)) create(v);
  schedule();
}
function update(on) {
  enabled=on;aeroMedia.toggle(on);
  if (!enabled) {for(const [v,s] of players)detach(v,s);return;}
  document.querySelectorAll("video").forEach(activate);
}
for(const name of ["play","playing","loadedmetadata","loadeddata","ended","pause","emptied","encrypted","error"]) {
  document.addEventListener(name,e=>{
    const v=e.target;
    if (!e.isTrusted || !(v instanceof HTMLVideoElement)) return;
    if (["emptied","error"].includes(name) || (name==="ended" && !preview(v))) {
      if (players.has(v)) detach(v,players.get(v));
    } else activate(v);
    schedule();
  },true);
}
document.addEventListener("aeroget:media-change",schedule);
for (const name of ["resize","scroll","fullscreenchange","pageshow"]) window.addEventListener(name,schedule,true);
new MutationObserver(records=>{
  if (enabled && players.size && records.some(r=>r.type==="childList" || players.has(r.target))) schedule();
}).observe(document,{childList:true,subtree:true,attributes:true,attributeFilter:["src","data-hls-src","data-dash-src","hidden","class","controlslist"]});
chrome.runtime.onMessage.addListener((msg,sender)=>{
  if(sender.id===chrome.runtime.id && msg.type==="aeroget-player-setting-update") {revision++;update(msg.enabled===true);}
});
chrome.runtime.sendMessage({type:"aeroget-player-setting"}).then(
  msg=>{if(!revision)update(msg?.enabled===true);},()=>{});
})();
