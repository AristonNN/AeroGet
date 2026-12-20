# AeroGet 一键下载 · Windows 独立源码预览
这是修改后的独立桌面预览与 Edge 扩展 1.1.10 的配套包，不是安装器，也不承诺能配未修改的 Maker 1.01。包内无 Python/Qt、FFmpeg 二进制或第三方媒体。仅支持有权下载的明文 MP4 和部分 HLS；不处理受保护内容、登录限制或来源不明的播放器。

1. 在已验证具备依赖的本机，解压后双击 Start-AeroGet-Preview.cmd，无需输入 FFmpeg 或 SHA。启动器只复用已安装的 imageio-ffmpeg 0.8.1 固定哈希版本，以及已安装的 Python、PySide6 Essentials、shiboken6。不下载、不安装依赖；校验失败会明确提示并停止。
2. 如需显式指定另一个可信的本机 FFmpeg，在解压目录 PowerShell 执行：

       python -B -X utf8 .\Start-Integrated-Preview.py --ffmpeg 'C:\path\ffmpeg.exe' --sha256 '64位SHA256'

   此启动器只用 %LOCALAPPDATA%\AeroGet-OneClick-Integrated-Preview 私有运行目录，不改原 Maker 数据或全局环境。
3. 扩展请另开专用的 Edge 配置，不打开日常 Edge 或登录同步。示例（若 Edge 装在其它位置，将 $edge 替换成实际路径）：

       $edge = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
       & $edge ('--user-data-dir=' + (Join-Path $env:LOCALAPPDATA 'AeroGet-OneClick-Integrated-Preview\EdgeProfile')) --disable-sync edge://extensions

   在这个专用窗口打开开发人员模式，加载解压目录下 edge-hls-oneclick-preview。
4. 在隔离桌面的「浏览器扩展」里获取本机端口和 Token，再用专用 Edge 的 1.1.10 扩展选项配对。桌面说明中的旧 myidm\extension 不是本次播放器悬浮候选，不要载入。Token 不可对外共享。播放有权下载的受支持视频，点播放器旁的「下载 MP4」。浮窗「已接单」不等于已保存；以桌面「已保存」和文件可播放为准。
5. 停用：关闭隔离桌面和专用 Edge。备份预览 Home\Downloads 中你希望保留的文件，再手动移除专用扩展或删除解压目录与上面指明的私有运行目录。请勿删除日常浏览器数据或原 Maker 的目录。

测试代码仅保留在整合工作目录，不放入分发 ZIP。可在整合工作目录运行 python -B -X utf8 verify_edge_direct_mp4_multitrack.py，以及 python -B -X utf8 -m unittest -v verify_hls_remux_ui。它们是隔离本地验证，不代表所有公开网站或最高画质通过。
