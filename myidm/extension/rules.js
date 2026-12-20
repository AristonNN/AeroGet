"use strict";

const AUTO_DEFAULTS = {
  autoEnabled: false,
  autoTypes: "zip, 7z, rar, iso, pdf",
  autoMin: 10,
  autoSites: "",
  autoExclude: ""
};

function words(value) {
  return String(value || "").toLowerCase().split(/[,，\s]+/).filter(Boolean);
}

function compileRules(cfg) {
  const types = words(cfg.autoTypes).map(v => v.replace(/^\./, ""));
  if (!types.length || types.some(v => !/^[a-z0-9][a-z0-9._+-]*$/.test(v))) {
    throw new Error("请填写至少一种文件扩展名，用逗号分隔");
  }
  const min = Number(cfg.autoMin);
  if (!Number.isFinite(min) || min < 0) throw new Error("最小文件大小必须为非负数");
  function hosts(value) {
    return words(value).map(v => {
      if (/[:/?#@*\\]/.test(v)) throw new Error("网站请填写域名，不带协议或路径");
      const host = new URL("https://" + v).hostname.replace(/\.$/, "");
      if (!host || host.startsWith(".") || host.includes("..")) throw new Error("域名无效");
      return host;
    });
  }
  return {types, min: min * 1048576, allow: hosts(cfg.autoSites), deny: hosts(cfg.autoExclude)};
}

function matchDownload(item, rules) {
  if (!item || item.state !== "in_progress" || item.paused || item.incognito || item.byExtensionId ||
      item.danger !== "safe" || !item.filename || item.bytesReceived >= item.totalBytes ||
      !Number.isFinite(item.totalBytes) || item.totalBytes <= 0 || item.totalBytes < rules.min) return false;
  const name = item.filename.split(/[\\/]/).pop().toLowerCase();
  if (/\.(m3u8|mpd)$/.test(name) || !rules.types.some(ext => name.endsWith("." + ext))) return false;
  try {
    for (const value of [item.url, item.finalUrl || item.url]) {
      const parsed = new URL(value);
      if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password ||
          /\.(m3u8|mpd)$/i.test(parsed.pathname)) return false;
      const host = parsed.hostname.replace(/\.$/, "");
      const matches = rule => host === rule || host.endsWith("." + rule);
      if (rules.deny.some(matches) || (rules.allow.length && !rules.allow.some(matches))) return false;
    }
    return true;
  } catch {
    return false;
  }
}
