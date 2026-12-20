// Passive metadata only. Send to the initiating document, never to another page or tab.
(() => {
  const formats=new Map([
    ["video/mp4","mp4"],["application/dash+xml","mpd"],
    ["application/vnd.apple.mpegurl","m3u8"],["application/x-mpegurl","m3u8"],
    ["audio/mpegurl","m3u8"],["audio/x-mpegurl","m3u8"]
  ]);
  let enabled=true;
  chrome.storage.local.get({playerFloatEnabled:true}).then(settings=>{enabled=settings.playerFloatEnabled!==false;});
  chrome.storage.onChanged.addListener((changes,area)=>{
    if (area==="local" && changes.playerFloatEnabled) enabled=changes.playerFloatEnabled.newValue!==false;
  });
  function onMedia(d) {
    if (!enabled) return;
    if (d.tabId<0 || d.frameId<0 || !d.documentId || !/^https?:/i.test(d.initiator || "")) return;
    const mime=(d.responseHeaders?.find(h=>h.name.toLowerCase()==="content-type")?.value || "")
      .split(";")[0].trim().toLowerCase();
    const named=mediaKind(d.url);
    const failed=[401,403,404,410,429].includes(d.statusCode);
    const kind=formats.get(mime) || (failed || !mime || mime==="application/octet-stream" || (ordinaryMedia(named) && /^(?:video|audio)\//.test(mime)) ? named : null);
    const url=kind && publicSource(d.url,undefined,kind);
    if (!url || (!failed && d.statusCode!==200 && d.statusCode!==206)) return;
    chrome.tabs.sendMessage(d.tabId,{type:"aeroget-response",url,kind,status:d.statusCode},
        {documentId:d.documentId}).catch(()=>{});
  }
  chrome.webRequest.onHeadersReceived.addListener(onMedia,{
    urls:["http://*/*","https://*/*"],types:["media","xmlhttprequest","other"]
  },["responseHeaders"]);
})();
