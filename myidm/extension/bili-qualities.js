// Runs only in the isolated content-script world of the Bilibili top frame.
// The browser handles the site's session. No cookie or account data leaves Edge.
(() => {
  "use strict";
  if (window !== top || location.origin !== "https://www.bilibili.com") return;
  const api = "https://api.bilibili.com";
  const denied = t => t.is_preview || t.is_drm || t.drm_tech_type || t.has_paid === false ||
    t.drm || t.drm_key || t.contentProtection || t.widevine || t.pssh || t.license_url;

  function servers(track) {
    const urls = [track.baseUrl, track.base_url, track.backupUrl, track.backup_url].flat();
    return [...new Set(urls.filter(raw => {
      if (typeof raw !== "string" || raw.length > 4096 || /[\s\\#]/.test(raw)) return false;
      try {
        const u = new URL(raw);
        return u.protocol === "https:" && !u.port && !u.username && !u.password &&
          /\.bilivideo\.(com|cn)$/.test(u.hostname);
      } catch { return false; }
    }))].slice(0, 3);
  }

  async function get(path, signal) {
    const response = await fetch(api + path, {
      credentials:"include", mode:"cors", redirect:"error", cache:"no-store", signal
    });
    if (!response.ok) throw new Error("metadata unavailable");
    const result = await response.json();
    if (result.code !== 0 || !result.data || denied(result.data)) throw new Error("unavailable");
    return result.data;
  }

  globalThis.aeroBiliChoices = async page => {
    if (biliPage(location.href) !== page) throw new Error("page changed");
    const u = new URL(page), id = u.pathname.split("/")[2], part = Number(u.searchParams.get("p") || 1);
    const signal = AbortSignal.timeout(10000);
    const query = id.startsWith("BV") ? "bvid=" + id : "aid=" + id.slice(2);
    const video = await get("/x/web-interface/view?" + query, signal);
    const p = video.pages?.[part-1];
    if (![video.bvid, "av"+video.aid].includes(id) || !/^BV[a-zA-Z0-9]{10}$/.test(video.bvid) ||
        p?.page !== part || !Number.isSafeInteger(p.cid) || p.cid<=0 || !(p.duration>0)) throw new Error("part mismatch");
    const info = await get("/x/player/playurl?bvid="+video.bvid+"&cid="+p.cid+"&qn=80&fnval=16",signal);
    const duration = info.timelength / 1000 || info.dash?.duration;
    if (!(duration > 0) || Math.abs(duration-p.duration)>2 || !info.dash || biliPage(location.href)!==page)
      throw new Error("not a complete video");
    const tracks = (role, codec) => (info.dash[role] || [])
      .filter(t=>t && !denied(t) && t.codecs?.startsWith(codec))
      .map(t=>({height:t.height,rate:Number(t.bandwidth)||0,urls:servers(t)}))
      .filter(t=>t.urls.length).sort((a,b)=>b.height-a.height || b.rate-a.rate);
    const audio = tracks("audio","mp4a")[0]?.urls;
    if (!audio) return [];
    const choices = new Map();
    for (const t of tracks("video","avc1")) {
      if (!Number.isInteger(t.height) || t.height<1 || t.height>2160) continue;
      const label=t.height+"p"+(t.rate>0?" · "+Math.round(t.rate/1000)+" kbps":"");
      if (!choices.has(label)) choices.set(label,{cid:p.cid,duration,height:t.height,video:t.urls,audio});
    }
    return [...choices.entries()];
  };
})();
