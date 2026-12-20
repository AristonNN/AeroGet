(() => {
"use strict";
const CAP = "clear-dash-v1";
async function connection(){
  const cfg = await getConfig();
  if (!cfg.verified || !Number.isInteger(cfg.port) || cfg.port < 1 || cfg.port > 65535 || !cfg.token)
    return {text:"请先使用1.1.0 桌面端的端口与 Token 配对；没有提交下载。"};
  try {
    const endpoint = "http://127.0.0.1:" + cfg.port;
    const hdr = {"X-AeroGet-Token":cfg.token};
    const ping = await fetch(endpoint+"/ping",{headers:hdr,redirect:"error",credentials:"omit",cache:"no-store",signal:AbortSignal.timeout(2500)});
    const data = await ping.json().catch(()=>null);
    if (ping.status === 401 || ping.status === 403) return {text:"配对凭据不匹配。请核对当前桌面端；没有提交下载。"};
    if (!ping.ok || data?.ok !== true || data.name !== "AeroGet" || Number(data.port) !== cfg.port)
      return {text:"该端口没有返回有效的 AeroGet 服务；没有提交下载。"};
    if (!Array.isArray(data.capabilities) || !data.capabilities.includes(CAP))
      return {text:"请配对 AeroGet 1.1.0 视频版。"};
    return {ready:true,endpoint,hdr};
  } catch { return {text:"未连接到 AeroGet；没有提交下载。"}; }
}
function validSource(value) {
  return typeof value==="string" && publicSource(value)===value;
}
async function handle(message){
  if (message.type === "aeroget-hls-submit" &&
      (message.authorized !== true || !/^[a-f0-9]{32}$/.test(message.request_id) || !validSource(message.url)))
    return {text:"仅提交明确授权的 MP4、HLS 或 DASH 视频；没有提交下载。"};
  const conn = await connection();
  if (!conn.ready || message.type === "aeroget-hls-capability")
    return {ready:conn.ready===true,text:conn.text};
  try {
    const resp = await fetch(conn.endpoint+"/video/add",{
      method:"POST",redirect:"error",credentials:"omit",cache:"no-store",referrerPolicy:"no-referrer",
      headers:{...conn.hdr,"Content-Type":"application/json"},
      body:JSON.stringify({url:message.url,authorized:true,request_id:message.request_id}),
      signal:AbortSignal.timeout(4200)
    });
    const data = await resp.json().catch(()=>null);
    if(resp.status===202 && data?.accepted === true && data?.request_id===message.request_id)
      return {accepted:true};
    if(data?.error==="unsupported-media-url") return {text:"地址含受限参数或不支持的类型。"};
    if(resp.status===401 || resp.status===403) return {text:"桌面端拒绝了视频任务，请检查配对和授权。"};
    if(data?.error==="video-busy") return {text:"桌面端已有一个视频任务，请等它结束后重试。"};
    return {text:"桌面端未确认接单。请核对桌面窗口，不会退到普通下载。"};
  } catch {
    return {text:"未收到回执；可点同一个按钮重试，不会重新排入同一请求。"};
  }
}
chrome.runtime.onMessage.addListener((msg,sender,sendResponse)=>{
  const allowed = sender.id===chrome.runtime.id &&
    ((sender.url||"").startsWith(chrome.runtime.getURL("")) ||
     (Number.isInteger(sender.frameId) && /^https?:\/\//i.test(sender.url||"")));
  if(!allowed || !["aeroget-hls-submit","aeroget-hls-capability"].includes(msg?.type)) return;
  handle(msg).then(sendResponse,()=>sendResponse({text:"未确认接单，请检查桌面端。"}));
  return true;
});
})();
