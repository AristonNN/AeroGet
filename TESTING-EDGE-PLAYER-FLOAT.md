# AeroGet 播放器旁下载 1.1.10（独立源码候选）
 
- 本目录、桌面配置与原 1.1.8 预览和 Maker 1.01 分开。只在测试 Edge 加载里面的 edge-hls-oneclick-preview，并用本候选桌面显示的端口和 Token 配对。运行 Run-HLS-Preview.ps1 时沿用可信本机 FFmpeg 及可信 SHA-256 的配置，不安装、不改日常配置。
- 打开网页，实际播放视频。识别到支持的来源时，当前播放器边缘会自动显示「下载 MP4」。点一下是同意保存有权下载的内容，桌面收单和写出成品是两个不同状态。扩展高级设置可关掉播放器浮窗，不影响普通下载。
- 直链只选当前播放器实际使用的来源；不拿网页上的其他播放列表凑配。HLS 需要播放器实际暴露明确的 .m3u8 来源，或由播放器通过自身 data-hls-src 绑定到该元素；也可读取网站公开的标准 Hls.js 实例（仅当其实例明确绑定正在播放的同一个元素）。这是显式适配约定，不代表任意使用 blob/MSE 的网站都自动识别。未知/无绑定、受保护、带登录/签名的来源不尝试绕过。现阶段仅顶层文档；跨域嵌入、直播、DASH、无明确 URL、独立音轨和其他格式未承诺支持。
- Edge 验收：python -B -X utf8 verify_edge_player_float.py plain 和 aac。使用同一自制 HLS 分片制作播放器内的浏览器兼容 blob 与待下载清单，另用两套明显不同的 MP4 验证当前播放器选择。真实网页、正式 EXE 和 Maker 1.01 兼容不是本次证据。


## Windows 有沙箱复验

从本目录运行，无需管理员、禁用浏览器沙箱或操作日常 Edge：

1. `python -B -u -X utf8 verify_edge_sandboxed.py`：启动有独立临时配置的 Edge，只监听回环上的随机调试端口；核对扩展名称和版本。启动 15 秒、连接 5 秒、扩展就绪 9 秒分别设限。临时隔离实例会关闭。
2. `python -B -u -X utf8 verify_edge_player_float.py aac`：用自制素材验两名播放器、正确直链、点击前不提交、清晰 HLS 绑定与可播放 MP4（30 帧及三段原音调）、诱饵/无绑定、保护标记拒绝和开关。加 `plain` 替换末尾 `aac` 可复验无声流。
3. `python -B -u -X utf8 verify_edge_player_public.py --mp4-only`：仅在已有正常公开网络可用时复验 Samplelib 实际网页。官方 Hls.js 已选低清完整复跑：`python -B -u -X utf8 verify_edge_player_public.py --only-hls --lowest-hls --hls-wait 150`。不改网络来获得成功；公开网页网络失败不能计为下载通过。
4. 默认最高画质是独立的较大量测试：去掉 `--lowest-hls`，按需求用 `--hls-wait 540`。此前公开环境做到 40/64 段并在时限终止，后续默认隔离环境浏览器公开访问报 `ERR_PROXY_CONNECTION_FAILED`。未得到默认最高画质的可播放成品，不应记为通过。低清完整公开样例与默认最高画质是不同证据。

若旧的 Playwright 启动卡在调试管道，不重试 180 秒，也不要传 `--no-sandbox`。验证脚本用本机独立浏览器的有沙箱启动方式。Windows 临时目录可能含 `#`；验收 FFmpeg 的拼接文件与分片均以暂存目录相对路径读取，避免误解为 URL 片段。
