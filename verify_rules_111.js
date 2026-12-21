"use strict";
const vm=require("node:vm"), fs=require("node:fs"), path=require("node:path"), assert=require("node:assert/strict");
const expected="3GP 7Z AAC ACE AI AIF ALZ APK APP ARC ARJ ASF AVI BH BIN BR BUNDLE BZ BZ2 CDA CSV DIF DLL DMG DOC DOCX EGG EPS EXE FLV GZ GZIP IMG IPA ISO ISZ JAR KEXT LHA LZ LZH LZMA M4A M4V MDB MID MKV MOV MP3 MP4 MPA MPE MPEG MPG MSI MSU MUI OGG OGV PDF PKG PPT PPTX PSD PST PUB QT R0* R1* RA RAR RM RMVB RTF SEA SIT SITX SLDM SLDX TAR TBZ TBZ2 TGZ TIF TIFF TLZ TXZ UDF VOB VSD VSDM VSDX VSS VSSM VST VSTM VSTX WAR WAV WBK WIM WKS WMA WMD WMS WMV WMZ WP5 WPD WPS XLS XLSX XPS XZ Z ZIP ZIPX ZPAQ ZSTD".split(" ");
const ctx=vm.createContext({URL});
const read=file=>fs.readFileSync(path.join(__dirname,"myidm","extension",file),"utf8");
vm.runInContext(read("rules.js")+"\nglobalThis.defaults=AUTO_DEFAULTS;",ctx);
vm.runInContext(read("public-source.js"),ctx);
const rules=ctx.compileRules(ctx.defaults);
assert.equal(ctx.defaults.autoEnabled,false);
assert.equal(rules.min,0);
assert.deepEqual(Array.from(rules.types),expected.map(s=>s.toLowerCase()));
function matches(ext,additional={},rule=rules){
  return ctx.matchDownload({url:"https://example.test/file."+ext,filename:"file."+ext,
    state:"in_progress",danger:"safe",bytesReceived:0,totalBytes:12,...additional},rule);
}
const expanded=expected.filter(s=>!s.includes("*")).concat(Array.from({length:20},(_,i)=>"R"+String(i).padStart(2,"0")));
for(const ext of expanded){
  assert.ok(matches(ext),ext); assert.ok(matches(ext.toLowerCase()),ext);
}
for(const ext of ["R20","R0etc","txt","m3u8","mpd","tmp","r1.zipx.exe.tmp","EXE.html"])assert.ok(!matches(ext),ext);
for (const danger of ["uncommon","dangerous","file","unwanted"])assert.ok(!matches("EXE",{danger}));
assert.ok(!matches("PDF",{incognito:true}));
assert.ok(!matches("ZIP",{totalBytes:-1}));
assert.throws(()=>ctx.compileRules({...ctx.defaults,autoTypes:"*"}));
assert.ok(!matches("R01",{},ctx.compileRules({...ctx.defaults,autoTypes:"R1*"})));
assert.ok(!matches("PDF",{},ctx.compileRules({...ctx.defaults,autoMin:10})));
assert.ok(!matches("ZIP",{},ctx.compileRules({...ctx.defaults,autoExclude:"example.test"})));
const all=ctx.compileRules({...ctx.defaults,autoTypes:"",autoAll:true});
assert.ok(matches("xyz",{},all));
assert.ok(matches("txt",{filename:"README",url:"https://example.test/get"},all));
for (const item of [{incognito:true},{danger:"uncommon"},{totalBytes:-1},{byExtensionId:"other"},
    {state:"complete"},{paused:true},{filename:"playlist.m3u8"},{url:"blob:https://example.test/blob"},
    {url:"https://example.test/x?access_token=private"},{url:"https://user:pwd@example.test/"}])
  assert.ok(!matches("xyz",item,all));
assert.ok(!matches("xyz",{finalUrl:"https://cdn.test/get"},ctx.compileRules({...ctx.defaults,autoAll:true,autoExclude:"cdn.test"})));
assert.ok(!matches("xyz",{},ctx.compileRules({...ctx.defaults,autoAll:true,autoMin:1})));
assert.equal(ctx.publicSource("https://example.test/abc?design=1&signature=fixture",undefined,"mp4"),"https://example.test/abc?design=1&signature=fixture");
assert.equal(ctx.publicSource("https://example.test/a.mp4?auth=test"),null);
assert.equal(ctx.publicSource("https://example.test/a.m4s",undefined,"mp4"),null);
console.log("PASS",expected.length,"rules /",expanded.length,"extension samples x 2 letter cases, danger/privacy/size/site guards, URL and segment filters");
