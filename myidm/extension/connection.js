"use strict";
// Loopback only. Keep the token out of status text and distinguish reachability from auth.
async function probeAeroConnection(port, token) {
  if (!token) return {ok:false,text:"未配对桌面端：仍可嗅探视频。请从 AeroGet 的「浏览器扩展」复制端口和 Token，再测试连接。"};
  if (!Number.isInteger(port) || port < 1 || port > 65535) {
    return {ok:false,text:"端口不正确。请与 AeroGet 桌面端的「浏览器扩展」设置核对。"};
  }
  let response;
  try {
    response = await fetch("http://127.0.0.1:" + port + "/ping", {
      redirect:"error", credentials:"omit", cache:"no-store", signal:AbortSignal.timeout(5000),
      headers:{"X-AeroGet-Token":token}
    });
  } catch {
    return {ok:false,text:"连不上 AeroGet（端口 " + port + "）。请打开 AeroGet 1.1.2 的「浏览器扩展」，把「状态：运行中」显示的实际端口填到上方，再测试。此时还无法判断 Token 是否正确。"};
  }
  if (response.status === 401 || response.status === 403) {
    return {ok:false,text:"端口有响应，但桌面端拒绝认证。请从正在运行的 AeroGet 重新复制 Token。"};
  }
  const data = await response.json().catch(()=>null);
  if (!response.ok || data?.ok !== true || data.name !== "AeroGet" || data.version !== "1.1.2" || Number(data.port) !== port) {
    return {ok:false,text:"端口有响应，但没有收到匹配的 AeroGet 1.1.2 回执（HTTP " + response.status + "）。请核对端口是否属于 AeroGet。"};
  }
  if (Array.isArray(data.capabilities) && data.capabilities.includes("media-response-v2")) {
    return {ok:true,text:"连接成功（端口 " + port + "）。支持 MP4、HLS 和静态 DASH；输出 MP4 需已配置可信本机 FFmpeg，结果在视频窗口查看。"};
  }
  return {ok:true,text:"连接成功（端口 " + port + "）。" + "普通下载可联动。此桌面端未开启新版视频接口；视频入口请复制到桌面端的「手动视频」。"};
}
