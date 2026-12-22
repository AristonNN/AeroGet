const PAIR_DEFAULTS={port:null,token:"",pairingVerifiedPort:null};
const byId=id=>document.getElementById(id);
const $port=byId("port"),$token=byId("token"),$status=byId("status"),$save=byId("save"),$test=byId("test"),$rules=byId("ruleStatus");
function status(text,color="#9aa3b2"){$status.textContent=text;$status.style.color=color;}
function formEdited(){status("输入已变化，尚未验证。点「验证并保存配对」应用新配对。");}
async function load(){
  const stored=await chrome.storage.local.get({...PAIR_DEFAULTS,...AUTO_DEFAULTS,playerFloatEnabled:true});
  byId("autoEnabled").checked=stored.autoEnabled===true;
  byId("autoAll").checked=stored.autoAll===true;
  byId("autoWake").checked=stored.autoWake!==false;
  syncMode();
  byId("playerFloatEnabled").checked=stored.playerFloatEnabled!==false;
  for(const key of ["autoTypes","autoMin","autoSites","autoExclude"])byId(key).value=stored[key];
  countTypes();
  const port=Number(stored.port);
  $port.value=Number.isInteger(port)&&port>=1&&port<=65535?String(port):"";
  $token.value=String(stored.token||"");
  if(!$port.value)status("未填端口。请照抄桌面「浏览器扩展」显示的实际端口。此处不使用默认端口。");
  else if($token.value&&stored.pairingVerifiedPort===port)status("上次保存的端口已通过验证。桌面重启或换端口后，请重新测试。");
  else status("已填的端口和 Token 尚未验证；请与桌面端核对后，点「验证并保存配对」。");
}
function readForm(){
  if(!$port.value.trim())throw new Error("请填写AeroGet 1.3.0 桌面端「浏览器扩展」状态行的实际端口。只粘贴 Token 还不能配对。");
  const port=Number($port.value);
  if(!Number.isInteger(port)||port<1||port>65535)throw new Error("端口必须是 1–65535 的整数。");
  const token=$token.value.trim();
  if(!token)throw new Error("请从正在运行的桌面端「浏览器扩展」复制 Token，并粘贴这里。");
  return {port,token};
}
async function verify(save){
  let cfg;
  try{cfg=readForm();}catch(err){status(err.message,"#ff8a8a");return;}
  $save.disabled=$test.disabled=true;
  status("正在验证端口 "+cfg.port+"…");
  try{
    const reply=await probeAeroConnection(cfg.port,cfg.token);
    if(Number($port.value)!==cfg.port||$token.value.trim()!==cfg.token){formEdited();return;}
    if(!reply.ok){status(reply.text+(save?" 未保存这次输入。":""),"#ff8a8a");return;}
    if(save){
      await chrome.storage.local.set({...cfg,pairingVerifiedPort:cfg.port});
      status(reply.text+" 配对已保存。","#22c55e");
    }else status(reply.text+" 仅测试，未保存更改。","#22c55e");
  }catch{status("没能完成验证或保存。请重试。","#ff8a8a");}
  finally{$save.disabled=$test.disabled=false;}
}
async function saveRules(){
  try{
    const cfg={autoEnabled:byId("autoEnabled").checked,autoAll:byId("autoAll").checked};
    for(const key of ["autoTypes","autoSites","autoExclude"])cfg[key]=byId(key).value.trim();
    cfg.autoMin=byId("autoMin").valueAsNumber;
    if(cfg.autoEnabled || cfg.autoTypes)compileRules(cfg);
    if(!Number.isFinite(cfg.autoMin))cfg.autoMin=AUTO_DEFAULTS.autoMin;
    await chrome.storage.local.set(cfg);
    $rules.textContent="已保存普通下载规则。自动接管仍需要先验证并保存配对。";
  }catch(err){$rules.textContent=String(err.message||err);}
}
$save.addEventListener("click",()=>verify(true));
$test.addEventListener("click",()=>verify(false));
$port.addEventListener("input",formEdited);
$token.addEventListener("input",formEdited);
byId("saveRules").addEventListener("click",saveRules);
function syncMode(){
  const all=byId("autoAll").checked;
  byId("autoTypes").disabled=byId("restoreTypes").disabled=all;
}
byId("autoAll").onchange=syncMode;
byId("autoWake").onchange=async event=>{
  const autoWake=event.target.checked;
  await chrome.storage.local.set({autoWake});
  status(autoWake?"已开启下载时自动唤醒。":"已关闭自动唤醒。");
};
byId("playerFloatEnabled").addEventListener("change",async event=>{
  const enabled=event.target.checked;
  await chrome.storage.local.set({playerFloatEnabled:enabled});
  const tabs=await chrome.tabs.query({});
  await Promise.allSettled(tabs.map(tab=> Number.isInteger(tab.id)
    ? chrome.tabs.sendMessage(tab.id,{type:"aeroget-player-setting-update",enabled}) : null));
});
function countTypes() {
  byId("typeCount").textContent="当前 "+new Set(words(byId("autoTypes").value)).size+" 条";
}
byId("autoTypes").oninput=countTypes;
byId("restoreTypes").onclick=()=>{
  byId("autoTypes").value=AUTO_DEFAULTS.autoTypes;
  countTypes();
  $rules.textContent="已填入全部类型，点击保存普通下载规则后生效。";
};
load();
