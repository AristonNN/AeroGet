# AeroGet Maker 1.01 HLS 联调预览 / opt-in local remux

这是独立源码候选。原 Maker 1.01、用户配置、已有 Edge 扩展及下载历史未被替换。没有安装或随包分发 FFmpeg。不要把源码目录当成已验收的新版 EXE。

## 默认行为与可选配置

- 未配置以下两项时，普通明文 MPEG-TS HLS 按原逻辑；遇时间线断点依然安全拒绝。
- 只在你已经有可信的本机 FFmpeg 时，在**启动这个候选的 PowerShell** 中设置进程级环境变量。不要用 `setx`，不要动系统 PATH：
  - `AEROGET_HLS_LOCAL_FFMPEG`：可信现有 `ffmpeg.exe` 的本机绝对路径。
  - `AEROGET_HLS_LOCAL_FFMPEG_SHA256`：从可信发布者或事先受信任的基线核验的 64 位 SHA-256。不要靠计算来历不明的 EXE 的哈希把它当成可信。
  启动本候选后，在“手动视频下载”勾选你确有下载授权，再用明确支持的 M3U8。只配置一个变量或哈希不符，不会运行 FFmpeg 或生成成品。
- Windows 预览只支持其标明的子集：普通 VOD、明文 MPEG-TS、H.264 固定帧率、与全程一致的可选 AAC（44.1/48 kHz，单/双声道）。格式变化、音视频超出同步容差、AES/DRM、本来被拒的需鉴权、直播、外轨、缺片或非正常 PTS 仍拒绝。没有抓真实网站正片，不能据此宣称该站可通过。
- FFmpeg 只接收本程序自己产生的本地编号文件，不接收任何站点 URL、Cookie、播放列表原文或凭证。原有 HTTP/代理/大小/TS framing 校验不变；所有已验证的输入段按列表顺序保留。输出此前逐帧核对视频和 AAC 样本、时间线与时长，然后才原子发布；失败或取消不留成品。

## 重现

- `python -B -X utf8 -m unittest myidm.test_hls_manifest myidm.test_hls_download myidm.test_media_ui_v09`
- `python -B -X utf8 verify_hls_media.py`
- `python -B -X utf8 verify_hls_remux_optin.py`（自制无声和 AAC 视频，各完整 30 帧；有声片完整保留 147,456 样本并检测到三种预期音调）
- `python -B -X utf8 verify_hls_remux_ui.py`（实际 Qt 手动视频入口使用临时离屏配置和回环夹具）
- 测试脚本复用已安装的 imageio_ffmpeg 生成测试素材；它不是候选软件的运行依赖。

只读诊断：用户所示公开主播放列表带 `PROGRAM-ID=1`，其媒体清单 3,839 个 TS 与 474 个时间线断点，未见 EXT-X-KEY。主清单兼容现已单测通过；未尝试下载该站完整影片。
