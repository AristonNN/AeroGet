# AeroGet 1.1.2 · Windows 视频与文件下载预览版

## 在这台电脑上启动

1. 双击 Start-AeroGet-1.1.2.cmd。启动器使用已安装的 Python、PySide6 和经过哈希校验的本机 FFmpeg，请保留命令行窗口。
2. 在桌面端打开「浏览器扩展」查看端口，复制 Token。新版默认直连。要用 FlClash 时，先在 FlClash 开启系统代理，再在 AeroGet 中选择「跟随系统代理」。这里的代理端口与扩展配对端口用途不同。
3. 在 Edge 的 edge://extensions 停用旧版 AeroGet。打开开发人员模式，选择「加载已解压的扩展」，指向这个包的 myidm\extension 目录。也可以使用一个独立的 Edge 配置。
4. 打开扩展设置，填写新版桌面端显示的端口和 Token，点「验证并保存配对」。刷新原有网页，开始播放。
5. 文件默认保存在 %LOCALAPPDATA%\AeroGet-1.1.2-Independent\Home\Downloads。新版队列和配对信息独立保存。请勿对外分享 Token、队列、日志和临时媒体地址。

## 播放器右上角

- 在爱给网列表页把鼠标移到卡片上，等预览播放后选择「Edge 保存预览」。此入口只针对网页已经加载的指定域名临时 MP4 预览，使用 Edge 的网络、下载记录和另存为对话框。不会把该地址提交到 AeroGet，也不会用它获取原素材。若视频明确禁用下载、报告保护或临时地址失效，请使用网站提供的下载入口。
- HLS 现在能识别开头、结尾、连续和位于分片时长与地址之间的时间线标记。合并最多 512 个非空时间线组，不跳过片段。上限为 12,000 个分片、8 GiB，重封装最长 3 小时。各组须满足音视频同步、编码和时间戳校验。拒绝访问时，提示会标明入口清单、所选画质的子清单或具体分片。
- 播放后，来源明确时出现「下载视频」。点击才提交，无需手动勾选声明。普通文件自动接管的开关不影响视频按钮。
- 播放器使用 Blob 且当前框架有近期媒体响应时，可能出现「选择来源」。请核对要保存的来源，预览、广告与正片可能同时出现。来源不足、播放器过小、浏览器原生视频全屏或内容保护等情况可能不显示按钮，可用工具栏的扩展图标查看提示。
- 可识别无后缀但响应类型明确的 MP4、HLS 和静态 DASH。可从多档清单中选择画质，选择窗口在桌面端。视频窗口一次接受一个任务，分段媒体暂不支持断点续传。明文 HLS 通过扩展输出 MP4，手动 HLS 入口保留 .ts 输出。
- 不解密或规避内容保护，不代替网站授权。保留原始地址中的普通参数和网站下发的有效期信息，不伪造签名。含账号凭据、会话令牌、异常参数或指向不支持媒体的地址可能被过滤。网站拒绝时显示 HTTP 状态。发现媒体类型不保证桌面请求或合并一定成功。
- HLS 支持部分明文 MPEG-TS 点播。DASH 支持部分单时段静态 H.264 与 AAC 流，合并后核对时长和画面分辨率。受保护内容、直播、缺少清单的分片或不支持的封装不在本版范围。

## 浏览器权限与隐私

为按媒体响应类型发现地址，扩展申请 webRequest 及 HTTP、HTTPS 网站访问权限。它根据媒体和网页异步请求等响应的 URL、状态码和 Content-Type 识别来源，不拦截或改写流量，不复制网页 Cookie、请求认证头或媒体正文。候选按页面框架短时保存在内存中。点击提交后，地址传给本机桌面端。普通下载队列会保存其原始链接。在扩展设置关闭播放器浮窗，可停止新的自动响应识别并保留手动扫描。

## 普通文件下载

- 普通链接支持粘贴、右键和批量下载。下载时保留原始格式，不会自动打开或执行下载文件。文件类型规则不代表能播放、解压或安装这些格式。
- 自动接管默认关闭。要使用时在扩展设置勾选「自动接管符合规则的下载」，确认类型、网站、大小并点「保存普通下载规则」。默认预设 119 条规则，最小值为 0 MiB。曾自定义时可点「填入全部 119 条规则」后保存。R0*、R1* 代表数字分卷，包含 .r00 至 .r19。不会自动合卷。
- 浏览器已完成、未知长度、无痕、被浏览器判定有风险或无法验证的任务仍由 Edge 处理。右键和手动添加不依赖自动接管规则。

## 验证记录

- 120 项隔离回归全部通过。批量入口对 117 个明确后缀和 20 个数字分卷共 137 个本地无害样本逐一核对文件名与下载字节。覆盖文件传输，不代表实际运行每种格式。
- Edge 159 临时配置验证嵌入播放器、同页双播放器、右上角位置、Blob 候选选择、无后缀 MP4 和 HLS、DASH 选择画质、M4V 原格式保存以及浮窗开关。
- 系统代理、代理异常不直连、拒绝错误响应与未完整下载均有隔离测试。未操作实际 FlClash 节点。实测海岛页面清单解析及爱给网悬停按钮。使用本地合成片段验证分组转 MP4 和 Edge 另存为调用，未在这两个网站保存完整视频。
- 复测命令为 python -B -X utf8 verify_dev.py、python -B -X utf8 verify_media_111.py、python -B -X utf8 verify_media_111.py --edge、node verify_rules_111.js。浏览器测试另需 Playwright 和已安装的 Edge。启动入口依赖本机 Python、PySide6、shiboken6 和 imageio-ffmpeg 0.8.1 指定的 Windows x64 构建，本包未附带这些依赖。

## 默认普通下载规则

3GP 7Z AAC ACE AI AIF ALZ APK APP ARC ARJ ASF AVI BH BIN BR BUNDLE BZ BZ2 CDA CSV DIF DLL DMG DOC DOCX EGG EPS EXE FLV GZ GZIP IMG IPA ISO ISZ JAR KEXT LHA LZ LZH LZMA M4A M4V MDB MID MKV MOV MP3 MP4 MPA MPE MPEG MPG MSI MSU MUI OGG OGV PDF PKG PPT PPTX PSD PST PUB QT R0* R1* RA RAR RM RMVB RTF SEA SIT SITX SLDM SLDX TAR TBZ TBZ2 TGZ TIF TIFF TLZ TXZ UDF VOB VSD VSDM VSDX VSS VSSM VST VSTM VSTX WAR WAV WBK WIM WKS WMA WMD WMS WMV WMZ WP5 WPD WPS XLS XLSX XPS XZ Z ZIP ZIPX ZPAQ ZSTD
