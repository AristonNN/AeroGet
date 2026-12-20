# AeroGet 一键 MP4 独立候选（源码预览）

- 桌面和扩展必须成对：使用本目录的桌面源码候选与 `edge-hls-oneclick-preview`（1.1.8），不要替换 Maker 1.01 或日常 Edge。桌面用独立 `myidm-v101-edge-mp4-preview` 配置。
- 启动时运行 `Run-HLS-Preview.ps1`，同时传入 `-VerifiedFfmpeg`（本机可信的 ffmpeg.exe）和 `-TrustedSha256`（独立来源核实的预期 SHA-256）。脚本不下载或安装程序。未配置可信 FFmpeg 时，不会提交成功或把列表冒充成视频。
- 在隔离 Edge 加载该扩展，用候选桌面「浏览器扩展」显示的实际端口和 Token 验证并保存。扫描本页，或在当前页开启嗅探；在对应视频行点「用 AeroGet 下载」。网页提示接单并不等于完成，以桌面视频窗口和可播放的最终文件为准。
- 范围：公开明确 MP4 直链（单路 H.264、可选 AAC）以及支持的未加密 MPEG-TS HLS 点播。不是所有网站都能用；不使用网页会话、Cookie、Referer 或登录/DRM 绕过，不支持签名/鉴权 URL、DASH、直播或独立音轨。视频任务不支持续传。手动视频原路径和普通文件队列保留。
- 测试命令：`python -B -X utf8 verify_video_api_bridge.py`；`python -B -X utf8 verify_edge_mp4_oneclick.py plain`；`python -B -X utf8 verify_edge_mp4_oneclick.py aac`。两组均使用自制、回环素材和 Edge/桌面临时配置，并非远程网页或正式 EXE 验收。
