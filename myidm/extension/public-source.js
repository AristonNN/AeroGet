// A playing preview may be saved in Edge only. Never send it to local API,
// the generic candidate list or the queue, and never alter the signed URL.
function edgePreview(raw, page) {
  try {
    const p=new URL(page), u=new URL(raw);
    if (p.origin!=="https://www.aigei.com" || u.origin!=="https://fd.aigei.com" ||
        u.username || u.password || u.hash || raw.length>4096 || !/\.mp4$/i.test(u.pathname) ||
        u.searchParams.size!==2 || !u.searchParams.get("token") ||
        !/^\d{10}$/.test(u.searchParams.get("e")||"")) return false;
    return true;
  } catch {return false;}
}
// Only pass the site's original resource address, never cookies or custom headers.
function biliPage(raw) {
  try {
    const u=new URL(raw);
    if (u.origin!=="https://www.bilibili.com" || u.username || u.password ||
        !/^\/video\/(BV[a-z0-9]{10}|av[1-9]\d{0,17})\/?$/i.test(u.pathname)) return null;
    const p=u.searchParams.get("p") || "1";
    if (!/^[1-9]\d{0,4}$/.test(p) || u.searchParams.getAll("p").length>1) return null;
    return u.origin+u.pathname.replace(/\/?$/,"/")+(p==="1"?"":"?p="+p);
  } catch {return null;}
}
function ordinaryMedia(kind) {
  return /^(?:3gp|asf|avi|flv|m4v|mkv|mov|mpe|mpeg|mpg|ogv|qt|rm|rmvb|vob|wmv|webm|mp3|aac|aif|m4a|mpa|ogg|ra|wav|wma)$/i.test(kind || "");
}
function mediaKind(value) {
  try {const ext=new URL(value).pathname.match(/\.([a-z0-9]+)$/i)?.[1].toLowerCase();
    return ordinaryMedia(ext) || ["mp4","mpd","m3u8"].includes(ext) ? ext : null;}
  catch {return null;}
}
function publicSource(raw, base, kind) {
  if (kind==="bili") return biliPage(raw);
  if (typeof raw !== "string" || !raw || /[\s\\]/.test(raw) || raw.length>4096) return null;
  try {
    const u=new URL(raw,base);
    u.hash="";
    const named=mediaKind(u.href);
    if (!/^https?:$/.test(u.protocol) || u.username || u.password || u.href.length>4096 ||
        (!["mp4","m3u8","mpd"].includes(kind || named) && !ordinaryMedia(named)) || (kind && named && named!==kind) ||
        /\.(?:m4s|cmfa|cmfv|ts|key)$/i.test(u.pathname) ||
        u.search.length>2049 || u.searchParams.size>32 || /%(?![0-9a-f]{2})/i.test(u.search)) return null;
    for (const [k,v] of u.searchParams) {
      if (!/^[a-z0-9_.-]{1,48}$/i.test(k) || v.length>1536 || /[\x00-\x1f\x7f\\;]/.test(v) ||
          /^(?:.*[._-])?(?:auth(?:orization)?|(?:access|refresh|id)?token|cookie|password|passwd|pass|session(?:id)?|credential|secret|jwt|ticket|sid|key|api_?key|private_?key|bearer)$/i.test(k)) return null;
    }
    return u.href;
  } catch {return null;}
}
