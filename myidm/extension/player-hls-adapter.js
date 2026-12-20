// Read only a site-exposed Hls.js instance and only for its own media element.
// No interception/hooks, source enumeration, cookies, headers, or network calls.
(() => {
"use strict";
document.addEventListener("aeroget:player-hls-query",event=>{
  const video=event.target, ticket=event.detail;
  if (!(video instanceof HTMLVideoElement) || video.mediaKeys ||
      typeof ticket!=="string" || !/^[a-f0-9]{32}$/.test(ticket)) return;
  try {
    const instance=globalThis.hls, ctor=globalThis.Hls;
    if (typeof ctor!=="function" || !(instance instanceof ctor) || instance.media!==video ||
        typeof instance.url!=="string" || instance.url.length>4096) return;
    video.dispatchEvent(new CustomEvent("aeroget:player-hls-answer",{detail:ticket+" "+instance.url}));
  } catch { /* unavailable or not the site's exposed standard Hls.js API */ }
},true);
})();
