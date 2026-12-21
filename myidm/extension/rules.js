"use strict";

const AUTO_DEFAULTS = {
  autoEnabled: false,
  autoAll: false,
  autoWake: true,
  autoTypes: "3gp, 7z, aac, ace, ai, aif, alz, apk, app, arc, arj, asf, avi, bh, bin, br, bundle, bz, bz2, cda, csv, dif, dll, dmg, doc, docx, egg, eps, exe, flv, gz, gzip, img, ipa, iso, isz, jar, kext, lha, lz, lzh, lzma, m4a, m4v, mdb, mid, mkv, mov, mp3, mp4, mpa, mpe, mpeg, mpg, msi, msu, mui, ogg, ogv, pdf, pkg, ppt, pptx, psd, pst, pub, qt, r0*, r1*, ra, rar, rm, rmvb, rtf, sea, sit, sitx, sldm, sldx, tar, tbz, tbz2, tgz, tif, tiff, tlz, txz, udf, vob, vsd, vsdm, vsdx, vss, vssm, vst, vstm, vstx, war, wav, wbk, wim, wks, wma, wmd, wms, wmv, wmz, wp5, wpd, wps, xls, xlsx, xps, xz, z, zip, zipx, zpaq, zstd",
  autoMin: 0,
  autoSites: "",
  autoExclude: ""
};

function words(value) {
  return String(value || "").toLowerCase().split(/[,，\s]+/).filter(Boolean);
}

function compileRules(cfg) {
  const types = words(cfg.autoTypes).map(v => v.replace(/^\./, ""));
  const all=cfg.autoAll===true;
  if (!all && (!types.length || types.some(v => !/^r[01]\*$/.test(v) && !/^[a-z0-9][a-z0-9._+-]*$/.test(v)))) {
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
  return {all, types, min: min * 1048576, allow: hosts(cfg.autoSites), deny: hosts(cfg.autoExclude)};
}

function matchDownload(item, rules) {
  if (!item || item.state !== "in_progress" || item.paused || item.incognito || item.byExtensionId ||
      item.danger !== "safe" || !item.filename || item.bytesReceived >= item.totalBytes ||
      !Number.isFinite(item.totalBytes) || item.totalBytes <= 0 || item.totalBytes < rules.min) return false;
  const name = item.filename.split(/[\\/]/).pop().toLowerCase();
  if (!name || /\.(m3u8|mpd|m4s|cmfa|cmfv|key)$/.test(name)) return false;
  if (!rules.all && !rules.types.some(ext => ext.endsWith("*") ? /^r[01][0-9]+$/.test(name.split(".").pop()) && name.split(".").pop().startsWith(ext.slice(0,-1)) : name.endsWith("." + ext))) return false;
  try {
    for (const value of [item.url, item.finalUrl || item.url]) {
      const parsed = new URL(value);
      if (!/^https?:$/.test(parsed.protocol) || parsed.username || parsed.password ||
          /\.(m3u8|mpd|m4s|cmfa|cmfv|key)$/i.test(parsed.pathname)) return false;
      if (Array.from(parsed.searchParams.keys()).some(k=>/^(?:.*[._-])?(?:auth(?:orization)?|(?:access|refresh|id)?token|cookie|password|passwd|session(?:id)?|credential|secret|jwt|api_?key|bearer)$/i.test(k))) return false;
      const host = parsed.hostname.replace(/\.$/, "");
      const matches = rule => host === rule || host.endsWith("." + rule);
      if (rules.deny.some(matches) || (rules.allow.length && !rules.allow.some(matches))) return false;
    }
    return true;
  } catch {
    return false;
  }
}
