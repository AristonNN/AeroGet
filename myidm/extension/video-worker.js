(() => {
"use strict";
const CAP = "media-response-v2";
async function connection(){
  const cfg = await getConfig();
  if (!cfg.verified || !Number.isInteger(cfg.port) || cfg.port < 1 || cfg.port > 65535 || !cfg.token)
    return {text:"请先使用1.2.0 桌面端的端口与 Token 配对；没有提交下载。"};
  try {
    const endpoint = "http://127.0.0.1:" + cfg.port;
    const hdr = {"X-AeroGet-Token":cfg.token};
    const ping = await fetch(endpoint+"/ping",{headers:hdr,redirect:"error",credentials:"omit",cache:"no-store",signal:AbortSignal.timeout(2500)});
    const data = await ping.json().catch(()=>null);
    if (ping.status === 401 || ping.status === 403) return {text:"配对凭据不匹配。请核对当前桌面端；没有提交下载。"};
    if (!ping.ok || data?.ok !== true || data.name !== "AeroGet" || Number(data.port) !== cfg.port)
      return {text:"该端口没有返回有效的 AeroGet 服务；没有提交下载。"};
    if (data.version!=="1.2.0" || !Array.isArray(data.capabilities) || !data.capabilities.includes(CAP))
      return {text:"请配对 AeroGet 1.2.0 视频版。"};
    return {ready:true,endpoint,hdr,qualityMenu:data.capabilities.includes("quality-menu-v1"),
      biliSelection:data.capabilities.includes("bili-selection-v1")};
  } catch { return {text:"未连接到 AeroGet；没有提交下载。"}; }
}
function validSource(value,kind) {
  return typeof value==="string" && (["mp4","m3u8","mpd","bili"].includes(kind) || (ordinaryMedia(kind) && mediaKind(value)===kind)) && publicSource(value,undefined,kind)===value;
}
async function handle(message){
  const probe=message.type==="aeroget-qualities";
  const adaptive=["bili","m3u8","mpd"].includes(message.kind);
  if(probe && (!adaptive || !validSource(message.url,message.kind))) return {text:"无法读取这个来源的画质。"};
  if(message.quality!==undefined && (!adaptive || typeof message.quality!=="string" ||
     !/^(?:[0-9]{1,6}p|视频)(?: · [0-9]{1,16} kbps)?$/.test(message.quality))) return {text:"画质无效。"};
  if (message.type === "aeroget-hls-submit" &&
      (!/^[a-f0-9]{32}$/.test(message.request_id) || !validSource(message.url,message.kind)))
    return {text:"未识别出完整的 MP4、HLS 或 DASH 地址。"};
  const conn = await connection();
  if (!conn.ready || message.type === "aeroget-hls-capability")
    return {ready:conn.ready===true,text:conn.text};
  if((probe || message.quality) && !conn.qualityMenu) return {text:"请重启更新后的 AeroGet 桌面端。"};
  if(message.selection && !conn.biliSelection) return {text:"请重启 AeroGet，再选择登录画质。"};
  try {
    const original=ordinaryMedia(message.kind);
    const resp = await fetch(conn.endpoint+(probe?"/video/qualities":original?"/add":"/video/add"),{
      method:"POST",redirect:"error",credentials:"omit",cache:"no-store",referrerPolicy:"no-referrer",
      headers:{...conn.hdr,"Content-Type":"application/json"},
      body:JSON.stringify(original?{url:message.url}:probe?{url:message.url,kind:message.kind}:
        {url:message.url,kind:message.kind,request_id:message.request_id,quality:message.quality,selection:message.selection}),
      signal:AbortSignal.timeout(probe?14000:4200)
    });
    const data = await resp.json().catch(()=>null);
    if(probe) {
      if(resp.ok && Array.isArray(data?.qualities)) return {qualities:data.qualities};
      const error = {"quality-proxy":"桌面端代理不可用，请检查代理设置。","quality-timeout":"读取画质超时，请重试。",
        "video-busy":"正在解析其他视频，请稍后重试。","bili-no-tracks":"B 站未返回可用的公开音视频轨道。"};
      if(data?.error==="quality-http") return {text:"视频服务返回 HTTP "+data.status+"。"};
      return {text:error[data?.error] || "暂时无法读取画质，请稍后重试。"};
    }
    if(data?.error==="invalid-selection") return {text:"当前线路不可用，请刷新画质后重试。"};
    if(original && resp.ok && data?.ok===true) return {accepted:true,original:true};
    if(resp.status===202 && data?.accepted === true && data?.request_id===message.request_id)
      return {accepted:true};
    if(data?.error==="unsupported-media-url") return {text:"地址含受限参数或不支持的类型。"};
    if(resp.status===401 || resp.status===403) return {text:"桌面端拒绝了视频任务，请检查桌面端配对。"};
    if(data?.error==="video-busy") return {text:"队列正在更新，请稍后重试。"};
    return {text:"桌面端未确认接单。请核对桌面窗口，不会退到普通下载。"};
  } catch {
    if(probe) return {text:"读取画质超时，请重试。"};
    return {text:"未收到回执；可点同一个按钮重试，不会重新排入同一请求。"};
  }
}
chrome.runtime.onMessage.addListener((msg,sender,sendResponse)=>{
  const allowed = sender.id===chrome.runtime.id &&
    ((sender.url||"").startsWith(chrome.runtime.getURL("")) ||
     (Number.isInteger(sender.frameId) && /^https?:\/\//i.test(sender.url||"")));
  if(!allowed || !["aeroget-hls-submit","aeroget-hls-capability","aeroget-qualities"].includes(msg?.type)) return;
  if(msg.selection && (msg.type!=="aeroget-hls-submit" || msg.kind!=="bili" || !msg.quality ||
      sender.frameId!==0 || biliPage(sender.url)!==msg.url)) return;
  handle(msg).then(sendResponse,()=>sendResponse({text:"未确认接单，请检查桌面端。"}));
  return true;
});
})();
