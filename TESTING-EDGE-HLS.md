# AeroGet HLS 一键联调候选
本目录是独立源码预览，不覆盖 AeroGet Maker 1.01，不能当成打包发行版。
源启动（Windows 本机 Python 3.14.2、PySide6 6.12.1 已用于测试）：在本目录执行 python -B -X utf8 launch_aeroget.py。
候选固定使用独立 APPDATA 配置目录 myidm-v101-hls-compat-preview。若须完全隔离下载位置，请在候选窗口选一个新的本机输出目录。
扩展在 edge-hls-oneclick-preview，版本 1.1.7。仅用独立 Edge 测试配置侧载。用候选桌面展示的本机端口及 Token 配对，不要粘贴到聊天。
看到「用 AeroGet 下载」意味着已认证的本机程序声明了 HLS 能力；单击意味着有权下载的确认。扩展回执只表明桌面接单，实际成功或失败在桌面视频窗口显示。
没有网页凭证转发、普通下载回退、加密与 DRM 支持。多时间段的 HLS 重封装默认关闭；只有显式指定受信的本机 FFmpeg 与对应 SHA-256 才可使用，启动环境中不自动安装、更新或打包 FFmpeg。
源验收：python -B -X utf8 verify_video_api_bridge.py；python -B -X utf8 verify_edge_hls_oneclick.py plain；python -B -X utf8 verify_edge_hls_oneclick.py aac。
浏览器验收脚本通过现有 Playwright 调真实 Edge，打开临时桌面和浏览器配置；独立测试内从已安装的 imageio-ffmpeg 提取临时本地副本，不接触外站或日常资料。

`Run-HLS-Preview.ps1` 清除本次进程可能继承的 FFmpeg 设置，默认不启用重封装。若已从可信、独立的来源核验本机 `ffmpeg.exe` 和预期 SHA-256，可显式运行 `.\Run-HLS-Preview.ps1 -VerifiedFfmpeg 'C:\你的路径\ffmpeg.exe' -TrustedSha256 '预先核验的64位十六进制值'`。不要把未知文件自身计算出来的哈希当成可信来源。脚本不安装、不自动搜索、不修改系统设置。
