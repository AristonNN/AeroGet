(() => {
  const list=document.getElementById("sources"), hint=document.getElementById("media-state");
  let tabId, nonce;
  const seen=new Set(), reasons=new Set();
  function row(item,frame) {
    const url=publicSource(item.url,undefined,item.kind);
    if (!url || seen.has(url) || seen.size>=48) return;
    seen.add(url);
    const u=new URL(url);
    const li=document.createElement("li"), info=document.createElement("div"), meta=document.createElement("small");
    const action=document.createElement("button"), result=document.createElement("span");
    const type={bili:"哔哩哔哩",mp4:"MP4",m3u8:"HLS",mpd:"DASH"}[item.kind] || item.kind.toUpperCase();
    const height=item.height? " · "+item.height+"p":"";
    info.textContent=type+height+" · "+item.source+(frame?" · 嵌入页":"");
    meta.textContent=u.hostname+" / "+u.pathname.split("/").pop().slice(-52);
    action.textContent=ordinaryMedia(item.kind)?"下载原文件":"下载 MP4";
    const request_id=crypto.randomUUID().replaceAll("-","");
    action.addEventListener("click",async e=>{
      if (!e.isTrusted || action.disabled) return;
      action.disabled=true; result.textContent="正在提交…";
      try {
        const data=await chrome.runtime.sendMessage({type:"aeroget-hls-submit",kind:item.kind,url,request_id});
        result.textContent=data?.original?"已提交到下载队列。":data?.accepted?"已接单，请在下载列表查看进度。":data?.text||"未接单";
        action.disabled=!!data?.accepted;
      } catch {result.textContent="请检查配对后重试。";action.disabled=false;}
    });
    li.append(info,meta,action,result);list.append(li);
  }
  chrome.runtime.onMessage.addListener((msg,sender)=>{
    if (sender.id!==chrome.runtime.id || sender.tab?.id!==tabId || msg.type!=="aeroget-results" ||
        msg.nonce!==nonce) return;
    for (const item of msg.items) row(item,sender.frameId);
    if (msg.reason) reasons.add(msg.reason);
    const priority=t=>t.includes("保护")?4:t.includes("参数")?3:t.includes("分片")?2:t.includes("Blob")?1:0;
    hint.textContent=seen.size?"发现 "+seen.size+" 个来源 · 请选择要保存的视频":
      [...reasons].sort((a,b)=>priority(b)-priority(a))[0];
  });
  async function scan() {
    const [tab]=await chrome.tabs.query({active:true,currentWindow:true});
    tabId=tab?.id; nonce=crypto.randomUUID();seen.clear();reasons.clear();list.replaceChildren();
    hint.textContent="正在检查当前页和嵌入播放器…";
    try {await chrome.tabs.sendMessage(tabId,{type:"aeroget-scan",nonce});} catch {}
    setTimeout(()=>{if(!seen.size && !reasons.size)hint.textContent="请刷新视频网页并播放，再点重新识别。";},700);
  }
  document.getElementById("rescan").onclick=scan;
  scan();
})();
