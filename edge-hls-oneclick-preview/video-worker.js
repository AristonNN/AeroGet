(() => {
"use strict";
const CAP = "hls-download-v1";
async function connection(){
  const cfg = await getConfig();
  if (!cfg.verified || !Number.isInteger(cfg.port) || cfg.port < 1 || cfg.port > 65535 || !cfg.token)
    return {text:"请先使用独立桌面预览的端口与 Token 配对；没有提交下载。"};
  try {
    const endpoint = "http://127.0.0.1:" + cfg.port;
    const hdr = {"X-AeroGet-Token":cfg.token};
    const ping = await fetch(endpoint+"/ping",{headers:hdr,redirect:"error",credentials:"omit",cache:"no-store",signal:AbortSignal.timeout(2500)});
    const data = await ping.json().catch(()=>null);
    if (ping.status === 401 || ping.status === 403) return {text:"配对凭据不匹配。请核对当前桌面端；没有提交下载。"};
    if (!ping.ok || data?.ok !== true || data.name !== "AeroGet" || Number(data.port) !== cfg.port)
      return {text:"该端口没有返回有效的 AeroGet 服务；没有提交下载。"};
    if (!Array.isArray(data.capabilities) || !data.capabilities.includes(CAP))
      return {text:"当前桌面端不支持一键 HLS。可复制视频入口，不会退到普通下载。"};
    return {ready:true,endpoint,hdr};
  } catch { return {text:"未连接到 AeroGet；没有提交下载。"}; }
}
function validSource(value) {
  if(typeof value !== "string" || !value || value.length>4096 || /[?#\\\s]/.test(value)) return false;
  try {
    const url = new URL(value);
    return /^(http|https):$/.test(url.protocol) && !url.username && !url.password &&
      /\.m3u8$/i.test(url.pathname);
  } catch { return false; }
}
async function handle(message){
  if (message.type === "aeroget-hls-submit" &&
      (message.authorized !== true || !/^[a-f0-9]{32}$/.test(message.request_id) || !validSource(message.url)))
    return {text:"仅提交明确授权的 HLS 播放列表；没有提交下载。"};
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
     (sender.frameId===0 && /^https?:\/\//i.test(sender.url||"")));
  if(!allowed || !["aeroget-hls-submit","aeroget-hls-capability"].includes(msg?.type)) return;
  handle(msg).then(sendResponse,()=>sendResponse({text:"未确认接单，请检查桌面端。"}));
  return true;
});
})();
