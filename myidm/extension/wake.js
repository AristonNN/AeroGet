"use strict";

// Only the service worker may launch the registered desktop. No URL or token goes to the host.
const WAKE_HOST="com.aeroget.wake";
let waking;
async function desktopPing(cfg) {
  let response;
  try {
    response=await fetch("http://127.0.0.1:"+cfg.port+"/ping",{
      headers:{"X-AeroGet-Token":cfg.token},redirect:"error",credentials:"omit",
      cache:"no-store",signal:AbortSignal.timeout(900)
    });
  } catch {return null;}
  const data=await response.json().catch(()=>null);
  if (!response.ok || data?.ok!==true || data.name!=="AeroGet" || Number(data.port)!==cfg.port)
    throw new Error("端口或配对信息不匹配，请重新验证。");
  return data;
}
async function launchDesktop(cfg) {
  let timer;
  try {
    const result=await Promise.race([
      chrome.runtime.sendNativeMessage(WAKE_HOST,{action:"wake"}),
      new Promise(resolve=>{timer=setTimeout(()=>resolve(null),4000);})
    ]);
    if (!result?.started) throw new Error();
  } catch {
    throw new Error("未能唤醒 AeroGet，请检查本机唤醒组件和扩展权限。");
  } finally {clearTimeout(timer);}
  const deadline=Date.now()+12000;
  do {
    await new Promise(resolve=>setTimeout(resolve,200));
    const data=await desktopPing(cfg);
    if(data) return data;
  } while(Date.now()<deadline);
  throw new Error("AeroGet 启动超时，请核对桌面端口。");
}
async function ensureDesktop(cfg, allowWake=true) {
  if (!cfg.verified || !cfg.token || !Number.isInteger(cfg.port) || cfg.port<1 || cfg.port>65535)
    throw new Error("请先验证并保存配对。");
  const active=await desktopPing(cfg);
  if(active) return active;
  if(!allowWake) throw new Error("桌面端未运行，点击「启动并读取画质」。");
  const settings=await chrome.storage.local.get({...DEFAULTS,autoWake:true});
  if(!settings.autoWake) throw new Error("自动唤醒已关闭，请先启动 AeroGet。");
  if(settings.pairingVerifiedPort!==cfg.port || Number(settings.port)!==cfg.port || settings.token!==cfg.token)
    throw new Error("配对已变化，请重新验证。");
  if(!waking) {
    const promise=launchDesktop(cfg).finally(()=>{waking=null;});
    waking={promise,port:cfg.port,token:cfg.token};
  }
  if(waking.port!==cfg.port || waking.token!==cfg.token) throw new Error("配对已变化。");
  return waking.promise;
}
chrome.runtime.onMessage.addListener((message,sender,reply)=>{
  if(sender.id!==chrome.runtime.id || sender.url!==chrome.runtime.getURL("popup.html") ||
      message?.type!=="aeroget-wake") return;
  getConfig().then(cfg=>ensureDesktop(cfg)).then(()=>reply({ok:true}),err=>reply({text:err.message}));
  return true;
});
