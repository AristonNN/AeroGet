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
    return {ok:false,text:"连不上 AeroGet（端口 " + port + "）。请先打开Maker 1.0.1 桌面端，确认「浏览器扩展」监听的是这个端口，再测试连接。此时还无法判断 Token 是否正确。"};
  }
  if (response.status === 401 || response.status === 403) {
    return {ok:false,text:"端口有响应，但桌面端拒绝认证。请从正在运行的 AeroGet 重新复制 Token。"};
  }
  const data = await response.json().catch(()=>null);
  if (!response.ok || data?.ok !== true) {
    return {ok:false,text:"端口有响应，但没有收到有效的 AeroGet 回执（HTTP " + response.status + "）。请核对端口是否属于 AeroGet。"};
  }
  return {ok:true,text:"连接成功（端口 " + port + "）。" + "普通下载可联动。Maker 1.0.1 不提供一键视频接口；视频入口请复制到桌面端的「手动视频」。"};
}
