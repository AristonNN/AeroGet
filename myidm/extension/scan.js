// A frame-local, bounded history. No network hooks, cookies or persistent history.
(() => {
  const resources=new Map(), locked=new WeakSet();
  let epoch=location.href, since=0, enabled=false, observer=null;
  function reset() {
    if (location.href!==epoch) {
      resources.clear(); epoch=location.href; since=performance.now();
    }
  }
  function observe(entries) {
    reset();
    for (const item of entries) {
      if (item.startTime<since || !["video","fetch","xmlhttprequest","other","link"].includes(item.initiatorType)) continue;
      const url=publicSource(item.name);
      if (!url) continue;
      resources.delete(url);
      resources.set(url,item.startTime);
      if (resources.size>48) resources.delete(resources.keys().next().value);
    }
  }
  function toggle(on) {
    enabled=on;
    observer?.disconnect();
    resources.clear();
    if (!on) return;
    observer=new PerformanceObserver(list=>observe(list.getEntries()));
    observer.observe({type:"resource",buffered:true});
  }
  document.addEventListener("encrypted",e=>{if(e.isTrusted && e.target instanceof HTMLVideoElement)locked.add(e.target);},true);
  function scan() {
    const videos=[...document.querySelectorAll("video")];
    if (videos.some(v=>v.mediaKeys || locked.has(v)))
      return {items:[],reason:"播放器报告内容保护，已跳过此框架。"};
    reset();
    const recent=performance.getEntriesByType("resource").slice(-240).filter(r=>r.startTime>=since);
    observe(recent);
    const fragments=recent.some(r=>/\.(?:m4s|ts|cmfv|cmfa)(?:[?#]|$)/i.test(r.name));
    const found=new Map();
    let restricted=false, blob=false;
    function add(raw,source,height=0) {
      if (!raw || found.size>=32) return;
      const url=publicSource(raw,document.baseURI);
      if (!url) {
        if (/\.(?:mp4|m3u8|mpd)\?/i.test(raw)) restricted=true;
        if (raw.startsWith("blob:")) blob=true;
        return;
      }
      if (!found.has(url)) found.set(url,{url,source,height});
    }
    for (const v of videos) {
      add(v.currentSrc,v.paused?"播放器":"正在播放",v.videoHeight);
      add(v.getAttribute("src"),"播放器");
      add(v.getAttribute("data-hls-src"),"HLS");
      add(v.getAttribute("data-dash-src"),"DASH");
      for (const s of v.querySelectorAll("source[src]")) add(s.src,"备用源");
    }
    for (const [url,start] of [...resources].reverse()) {
      if (performance.now()-start<300000) add(url,"本页请求 · 请核对");
    }
    for (const a of document.querySelectorAll("a[download][href]")) add(a.href,"下载链接");
    const reason=fragments?"只发现媒体分片，尚未找到可用的 HLS 或 DASH 清单。":restricted?"地址带有授权或不支持的参数。":blob?"播放器使用 Blob，未发现可确认的明文清单。":
      videos.length?"未发现支持的 MP4、HLS 或 DASH。":"请先播放视频，再刷新列表。";
    return {items:[...found.values()],reason};
  }
  globalThis.aeroMedia={toggle,scan,protected:v=>!!v.mediaKeys || locked.has(v)};
  chrome.runtime.onMessage.addListener((msg,sender)=>{
    if (sender.id!==chrome.runtime.id || !sender.url?.startsWith(chrome.runtime.getURL("")) ||
        msg.type!=="aeroget-scan" || !/^[\da-f-]{36}$/.test(msg.nonce)) return;
    const result=scan();
    chrome.runtime.sendMessage({type:"aeroget-results",nonce:msg.nonce,...result}).catch(()=>{});
    if (!enabled) resources.clear();
  });
})();
