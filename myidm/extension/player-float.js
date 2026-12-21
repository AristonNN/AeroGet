// One overlay per visible player. Unattributed network sources always require a choice.
(() => {
"use strict";
const players=new Map();
let enabled=false, tick=0, revision=0;
const track=new ResizeObserver(schedule);
const labels={bili:"B 站画质",mp4:"MP4",m3u8:"HLS",mpd:"DASH"};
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
  if (exact) {
    // Only group sources declared on this player. Unrelated requests from
    // another video on the page must never appear as alternative resolutions.
    const entries=new Map([[exact.url,{...exact,height:v.videoHeight}]]);
    for (const src of v.querySelectorAll("source[src]")) {
      const alt=aeroMedia.candidate(src.src);
      if (!alt || entries.size>=32) continue;
      const height=entries.get(alt.url)?.height || aeroMedia.sourceHeight(src);
      entries.set(alt.url,{...alt,height});
    }
    return [...entries.values()].sort((a,b)=>b.height-a.height);
  }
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
  style.textContent+=`
    :host{pointer-events:none;width:max-content}
    section>*{pointer-events:auto}
    section>button{flex:none;position:relative}
    section>button[aria-expanded=true]::after{content:"";position:absolute;inset:100% -1px auto;height:7px}
    section.across>button[aria-expanded=true]::after{inset:-1px auto -1px 100%;width:7px;height:auto}
    section.side{align-items:flex-start}
    section.across{align-items:flex-start;flex-direction:row}
    section.across small{max-width:244px}
    div{padding:7px;width:244px;scrollbar-width:thin;color:#afc6d5}
    div button{display:flex;justify-content:space-between;align-items:center;min-height:32px;gap:10px;margin:3px 0 0;color:#fff;font-size:13px}
    div button:hover,div button:focus-visible{background:#17605f;color:#afffec}
    div span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
    div em{font-style:normal;color:#a2d9d5;font-size:11px;flex:none}
    div strong{display:block;padding:2px 6px 4px;font-weight:500;color:#bfdbeb}
  `;
  const box=document.createElement("section"), action=document.createElement("button");
  const menu=document.createElement("div"), status=document.createElement("small");
  status.setAttribute("role","status"); menu.hidden=true;
  box.append(action,menu,status);root.append(style,box);
  const state={mount,box,action,status,menu,signature:"",entries:[],busy:false,ids:new Map(),hide};
  let hoverTimer,closeTimer,generation=0,cache=null,pinned=false;
  const adaptive=item=>["m3u8","mpd","bili"].includes(item.kind);
  function pin() {
    // Replacing a menu with a shorter loading row can itself fire pointerleave.
    pinned=true;
    clearTimeout(hoverTimer);clearTimeout(closeTimer);
  }
  function hide() {
    pinned=false;
    clearTimeout(hoverTimer);clearTimeout(closeTimer);
    generation++;menu.hidden=true;action.setAttribute("aria-expanded","false");
  }
  state.reset=()=>{hide();cache=null;};
  function heading(text) {
    status.textContent="";
    const title=document.createElement("strong");title.textContent=text;
    menu.replaceChildren(title);menu.hidden=false;action.setAttribute("aria-expanded","true");
  }
  function option(label,detail,callback) {
    const button=document.createElement("button");
    const name=document.createElement("span"),hint=document.createElement("em");
    name.textContent=label;hint.textContent=detail;
    button.append(name,hint);button.title=[label,detail].filter(Boolean).join(" · ");
    button.onclick=e=>{
      if (!e.isTrusted) return;
      pin();
      callback(e);
    };
    menu.append(button);
  }
  function sources() {
    generation++;
    const byHeight=state.entries.every(x=>x.height && !adaptive(x));
    heading(byHeight?"选择下载画质":"选择视频来源");
    for (const item of state.entries) {
      const link=new URL(item.url);
      const kind=labels[item.kind] || item.kind.toUpperCase();
      const name=item.height && !adaptive(item)?item.height+"p":link.hostname+" / "+link.pathname.split("/").pop().slice(-46);
      option(name,kind+(adaptive(item)?" ›":""),e=>{
        if (!e.isTrusted) return;
        if(adaptive(item)) showQualities(item,e);
        else send(e,item);
      });
    }
  }
  async function edgeQualities(e,item) {
    if(!e.isTrusted || !enabled || !v.isConnected || state.busy || mount.hidden ||
        aeroMedia.protected(v) || !match(v,false).some(x=>x.url===item.url && x.kind==="bili")) return;
    const id=++generation;
    heading("正在读取当前账号可用画质…");
    let tracks;
    try { tracks=await globalThis.aeroBiliChoices(item.url); } catch { tracks=[]; }
    if(id!==generation || state.busy || !mount.isConnected || mount.hidden || !enabled || aeroMedia.protected(v)) return;
    const high=tracks.some(([,s])=>s.height>=720);
    heading(!tracks.length?"未取得完整轨道，请检查 B 站登录状态。":
      high?"当前账号可用画质":"仅返回标清，请确认已登录 B 站。");
    for(const [label,selection] of tracks) {
      const [height,rate]=label.split(" · ");
      option(height,rate || "B 站",event=>send(event,item,label,selection));
    }
    option("返回公开画质","‹",event=>{if(event.isTrusted) showQualities(item);});
  }
  async function showQualities(item,click,wake=!!click) {
    const id=++generation;
    if(!cache || cache.url!==item.url || cache.expires<Date.now() || (wake && !cache.wake)) {
      cache={url:item.url,wake,expires:Date.now()+30000,promise:chrome.runtime.sendMessage({
        type:"aeroget-qualities",url:item.url,kind:item.kind,wake
      }).catch(()=>({text:"请检查桌面端连接。"}))};
    }
    heading("正在读取画质…");
    const result=await cache.promise;
    if(id!==generation || state.busy || !mount.isConnected || mount.hidden || !enabled || aeroMedia.protected(v)) return;
    const choices=result?.qualities;
    const account=item.kind==="bili" && typeof globalThis.aeroBiliChoices==="function";
    if(!Array.isArray(choices)) {
      cache=null;
      heading(result?.text || "无法读取画质");
      option(result?.offline?"启动并读取画质":"重新读取","↻",e=>{if(e.isTrusted) showQualities(item,null,true);});
      option("在桌面端解析","›",e=>send(e,item));
    } else if(choices.length<2) {
      if(click && !account) return send(click,item,choices[0]);
      heading("下载视频");
      option(choices[0] || "当前画质",labels[item.kind],e=>send(e,item,choices[0]));
    } else {
      heading("选择下载画质");
      for (const label of choices) {
        const [height,rate]=label.split(" · ");
        option(height,rate || labels[item.kind],e=>send(e,item,label));
      }
    }
    if(account) option("查看登录画质","Edge ›",e=>edgeQualities(e,item));
    if(state.entries.length>1) option("返回来源","‹",e=>{if(e.isTrusted) sources();});
  }
  function open(e,click=false) {
    clearTimeout(hoverTimer);
    if (!e.isTrusted || !enabled || state.busy || mount.hidden || !state.entries.length || aeroMedia.protected(v)) return;
    const item=state.entries[0];
    if(state.entries.length>1 || item.uncertain) return sources();
    if(adaptive(item)) return showQualities(item,click?e:null);
    if(click) send(e,item);
  }
  async function send(e,item,quality,selection) {
    if (!e.isTrusted || !enabled || state.busy || mount.hidden || !v.isConnected || aeroMedia.protected(v)) return;
    const signature=state.signature;
    const sources=match(v,canUseNearby(v));
    if (!sources.some(x=>x.url===item.url && x.kind===item.kind)) {schedule();return;}
    hide();
    const key=JSON.stringify([item.url,quality,!!selection]);
    if (!state.ids.has(key)) state.ids.set(key,uid());
    const request_id=state.ids.get(key);
    state.busy=action.disabled=true;menu.hidden=true;status.textContent="正在提交…";
    let result;
    try {
      result=await chrome.runtime.sendMessage(item.kind==="preview" ?
        {type:"aeroget-edge-preview",url:item.url} :
        {type:"aeroget-hls-submit",url:item.url,kind:item.kind,quality,selection,request_id});
    } catch {result={text:"请检查桌面端连接。"};}
    if (signature!==state.signature || !mount.isConnected) return;
    state.busy=action.disabled=false;
    status.textContent=result?.accepted?(quality?quality.split(" · ")[0]+" · ":"")+"已加入下载队列":result?.text || "提交未确认，请重试。";
    if (result?.accepted || result?.native) {
      action.disabled=state.busy=true;
      setTimeout(()=>{
        if (signature!==state.signature || !mount.isConnected) return;
        status.textContent="";state.ids.delete(key);state.busy=action.disabled=false;
      },5000);
    }
  }
  action.setAttribute("aria-expanded","false");
  action.onclick=e=>{
    if(!e.isTrusted || state.busy) return;
    if(pinned) return hide();
    open(e,true);
    if(!menu.hidden) pin();
  };
  box.addEventListener("pointerenter",e=>{
    clearTimeout(closeTimer);
    if(e.isTrusted && e.pointerType!=="touch" && menu.hidden && !pinned) hoverTimer=setTimeout(()=>open(e),220);
  });
  box.addEventListener("pointerleave",()=>{
    clearTimeout(hoverTimer);
    if(!pinned) closeTimer=setTimeout(hide,240);
  });
  box.addEventListener("click",e=>e.stopPropagation());
  players.set(v,state);track.observe(v);
  return state;
}
function canUseNearby(v) {
  const videos=[...document.querySelectorAll("video")];
  return !videos.some(aeroMedia.protected) && videos.filter(el=>el.isConnected && !el.paused && !el.ended).length===1 && !v.paused;
}
function detach(v,state) {
  state.reset();state.mount.remove();players.delete(v);track.unobserve(v);
}
document.addEventListener("pointerdown",e=>{
  if (!e.isTrusted) return;
  for (const s of players.values()) {
    if (!s.menu.hidden && !e.composedPath().includes(s.mount)) s.hide();
  }
},true);
document.addEventListener("keydown",e=>{
  if (!e.isTrusted || e.key!=="Escape") return;
  for (const s of players.values()) {
    if (s.menu.hidden) continue;
    s.hide();
    if (e.composedPath().includes(s.mount)) s.action.focus({preventScroll:true});
  }
},true);

function position(s,r,bounds,inCard) {
  // Measure only the trigger. Changing the number of rows must never move it.
  const button=s.action.getBoundingClientRect();
  const gap=5, margin=6, panel=244;
  const room=bounds.right-r.right-gap-margin;
  const above=!inCard && r.top-bounds.top>=button.height+gap+margin;
  const beside=!inCard && !above && room>=button.width;
  const across=above && room>=panel;
  const top=above?r.top-button.height-gap:Math.max(bounds.top+margin,r.top+(beside?0:8));
  const left=beside?r.right+gap:r.right-button.width;
  s.box.className=across?"across":beside?"side":"";
  s.mount.style.top=(top-bounds.top)+"px";
  s.mount.style.left=across || beside?(left-bounds.left)+"px":"auto";
  s.mount.style.right=across || beside?"auto":Math.max(margin,bounds.right-r.right+(above?0:8))+"px";
  const width=across?button.width+gap+panel:beside?room:Math.max(button.width,r.width-16);
  s.mount.style.maxWidth=Math.min(width,bounds.right-bounds.left-2*margin)+"px";
  s.menu.style.maxHeight=Math.max(52,Math.min(272,bounds.bottom-top-(across?0:button.height+gap)-margin))+"px";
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
      s.reset();s.mount.hidden=true;continue;
    }
    const entries=match(v,canUseNearby(v));
    const signature=JSON.stringify(entries.map(x=>[x.url,x.kind,!!x.uncertain,x.height]));
    if (s.signature!==signature) {
      s.reset();s.signature=signature;s.entries=entries;s.menu.hidden=true;s.status.textContent="";
      s.busy=s.action.disabled=false;s.ids.clear();
      const direct=entries.length===1 && !entries[0].uncertain;
      const arrow=document.createElement("b");arrow.textContent="↓";
      s.action.replaceChildren(arrow,direct?(["mpd","m3u8"].includes(entries[0].kind)?"下载视频 ▾":"下载视频"):
        (entries.every(x=>x.height)?"选择画质 ":"选择来源 ")+entries.length+" ▾");
      s.action.title=direct?(ordinaryMedia(entries[0].kind)?"原格式下载 · "+entries[0].kind.toUpperCase():labels[entries[0].kind]+" · 保存为 MP4"):"查看本页近期媒体";
      if (entries[0]?.kind==="bili") s.action.replaceChildren(arrow,"下载 B 站视频 ▾");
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
    const bounds=parent===document.documentElement?{top:0,left:0,right:vw,bottom:vh}:parent.getBoundingClientRect();
    position(s,r,bounds,inCard);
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
