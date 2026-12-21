// Each HTTP(S) frame has its own short-lived candidate map. Nothing is written to disk.
(() => {
  const resources=new Map(), locked=new WeakSet();
  let epoch=location.href, since=0, enabled=true, observer=null;
  const notify=()=>document.dispatchEvent(new Event("aeroget:media-change"));
  const protectedPlayer=v=>!!v.mediaKeys || locked.has(v);
  function reset() {
    if (location.href!==epoch) {resources.clear();epoch=location.href;since=performance.now();}
    for (const [url,r] of resources) if (performance.now()-r.at>300000) resources.delete(url);
  }
  function store(url, kind, status, at) {
    const prior=resources.get(url);
    if (prior && prior.at>=at) return false;
    if (prior?.status && !status) return false;
    resources.delete(url);
    resources.set(url,{url,kind,status,at});
    if (resources.size>48) resources.delete(resources.keys().next().value);
    return !prior || prior.kind!==kind || prior.status!==status;
  }
  function observe(entries) {
    reset();
    let changed=false;
    for (const item of entries) {
      if (item.startTime<since || performance.now()-item.startTime>300000 ||
          !["audio","video","fetch","xmlhttprequest","other","link"].includes(item.initiatorType)) continue;
      const url=publicSource(item.name);
      if (url) changed=store(url,mediaKind(url),item.responseStatus || 0,item.startTime)||changed;
    }
    return changed;
  }
  function toggle(on) {
    enabled=on;observer?.disconnect();
    if (!enabled) {resources.clear();return;}
    observer=new PerformanceObserver(list=>{if (enabled && observe(list.getEntries())) notify();});
    observer.observe({type:"resource",buffered:true});
  }
  document.addEventListener("encrypted",e=>{
    if(e.isTrusted && e.target instanceof HTMLVideoElement){locked.add(e.target);notify();}
  },true);
  function candidate(raw) {
    if (!raw) return null;
    try {
      const u=new URL(raw,document.baseURI);u.hash="";
      const r=resources.get(u.href);
      if (r?.status>=400) return null;
      const url=publicSource(u.href,undefined,r?.kind);
      return url?{url,kind:r?.kind || mediaKind(url)}:null;
    } catch {return null;}
  }
  function nearby() {
    reset();
    return [...resources.values()].reverse().filter(r=>r.status<400 && performance.now()-r.at<90000);
  }
  function sourceHeight(s) {
    for (const key of ["size","data-height","height","res","label","data-quality","data-res"]) {
      const value=s.getAttribute(key)?.trim().match(/^(?:\d{2,5}x)?([1-9]\d{1,4})p?$/i);
      if (value) return Number(value[1]);
    }
    return 0;
  }
  function scan() {
    const videos=[...document.querySelectorAll("video")];
    reset();
    const recent=performance.getEntriesByType("resource").slice(-240).filter(r=>r.startTime>=since);
    observe(recent);
    const hasProtected=videos.some(protectedPlayer);
    const found=new Map();
    const page=window===top && biliPage(location.href);
    if (page && !hasProtected && !videos.some(v=>v.controlsList?.contains("nodownload")))
      found.set(page,{url:page,kind:"bili",source:"当前分 P · 可选公开画质",height:0});
    let restricted=false, blob=false;
    function add(raw,source,height=0) {
      if (!raw || found.size>=32) return;
      const entry=candidate(raw);
      if (!entry) {
        restricted ||= /\.(?:mp4|m3u8|mpd)\?/i.test(raw);
        blob ||= raw.startsWith("blob:");
        return;
      }
      if (!found.has(entry.url)) found.set(entry.url,{...entry,source,height});
    }
    for (const v of videos) {
      if (protectedPlayer(v)) continue;
      add(v.currentSrc,v.paused?"播放器":"正在播放",v.videoHeight);
      add(v.getAttribute("src"),"播放器");
      add(v.getAttribute("data-hls-src"),"HLS");
      add(v.getAttribute("data-dash-src"),"DASH");
      for (const s of v.querySelectorAll("source[src]")) add(s.src,"备用源",sourceHeight(s));
    }
    if (!hasProtected) {
      for (const r of [...resources.values()].reverse()) {
        if (r.status<400) add(r.url,r.status?"媒体响应 · 请核对":"本页请求 · 请核对");
      }
      for (const a of document.querySelectorAll("a[download][href]")) add(a.href,"下载链接");
    }
    const failed=[...resources.values()].find(r=>r.status>=400);
    const fragments=recent.some(r=>/\.(?:m4s|ts|cmfv|cmfa)(?:[?#]|$)/i.test(r.name));
    const reason=hasProtected?"播放器报告内容保护，已跳过受保护的视频。":
      failed?"网站返回 HTTP "+failed.status+"，未获得可用媒体。":
      fragments?"只看到分片，尚未找到公开播放清单。":
      restricted?"地址带有凭据或不支持的参数。":
      blob?"播放器使用 Blob，尚未发现完整的媒体地址。":
      videos.length?"暂未发现支持的 MP4、HLS 或 DASH。":"请先播放视频，再刷新列表。";
    return {items:[...found.values()],reason};
  }
  globalThis.aeroMedia={toggle,scan,candidate,nearby,sourceHeight,protected:protectedPlayer};
  chrome.runtime.onMessage.addListener((msg,sender)=>{
    if (sender.id!==chrome.runtime.id) return;
    if (msg.type==="aeroget-response" && enabled && !sender.tab) {
      reset();
      const url=publicSource(msg.url,undefined,msg.kind);
      if (url && store(url,msg.kind,msg.status,performance.now())) notify();
    }
    if (!sender.url?.startsWith(chrome.runtime.getURL("")) ||
        msg.type!=="aeroget-scan" || !/^[\da-f-]{36}$/.test(msg.nonce)) return;
    const result=scan();
    chrome.runtime.sendMessage({type:"aeroget-results",nonce:msg.nonce,...result}).catch(()=>{});
    if (!enabled) resources.clear();
  });
})();
