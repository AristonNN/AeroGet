// Same public-address policy in the isolated player script and the service worker.
function publicSource(raw, base) {
  if (typeof raw !== "string" || !raw || /[\s\\]/.test(raw) || raw.length>4096) return null;
  try {
    const u = new URL(raw, base);
    u.hash = "";
    if (!/^https?:$/.test(u.protocol) || u.username || u.password || u.href.length>4096 ||
        !/\.(mp4|mpd|m3u8)$/i.test(u.pathname) || u.search.length>2049 ||
        u.searchParams.size>32 || /%(?![0-9a-f]{2})/i.test(u.search)) return null;
    for (const [k,v] of u.searchParams) {
      if (!/^[a-z0-9_.-]{1,48}$/i.test(k) || v.length>256 || /[\x00-\x1f\x7f\\;]/.test(v) ||
          /auth|sig|token|key|cookie|pass|session|credential|secret|expires?|policy|jwt|ticket|^sid$|^hdn|^wstime$|^deadline$/i.test(k)) return null;
    }
    return u.href;
  } catch { return null; }
}

