# AeroGet v1.0.0

## Windows x64 免安装版

把 ZIP 解压到一个独立文件夹，双击 AeroGet.exe。请保留同级的 _internal 文件夹；不要只复制 EXE。免安装版不需要另装 Python 或 PySide6，不修改已有 AeroGet 安装、快捷方式或浏览器扩展登记。

如从源码运行，应在包含 myidm 的根目录，用有 PySide6 的 Python 执行 python -B -m myidm。源代码命令行帮助为 python -B -m myidm.cli --help；此免安装 ZIP 以 GUI 为入口，不含单独 CLI 可执行文件。

## 下载范围

- 普通直接文件链接及批量列表；分段和续传取决于服务器是否支持 Range。
- 在你有权下载的前提下，支持无需登录的 MP4/WebM 直链；原格式保存，不转码。
- HLS 仅支持普通、未加密的 MPEG-TS 点播（.m3u8），按顺序保存为 .ts；不支持 DRM/加密 HLS、登录或会员鉴权、直播、DASH、fMP4 HLS、从受保护网页提取媒体。不要输入账号、Cookie 或解密材料。
- 本 ZIP 不包含 FFmpeg，也不是转码工具。

## 独立配置与旧版

队列、API 配置、外观 INI、待交接及防重记录保存在 %APPDATA%\myidm-v10-independent。APPDATA 未设置时，使用用户主目录下的同名文件夹。首次启动创建新配置，不导入 v0.9 或其他已安装版的队列。默认下载输出仍是用户的 Downloads；如需完全分开下载文件，请在「下载设置」中选择另一个输出目录。不要分享配置目录、API token 或真实队列。

## 验收边界

这是 Windows 桌面范围的候选包（RC），应用内部版本仍为 v1.0.0。真实站点 ZIP/PDF 经 Edge 自动接管未通过本次验收：同一环境下，无扩展的 Edge 基线下载也未成功，不能据此定位到扩展。自动接管继续默认关闭；离线与回环测试不替代实站验收。本次不安装、不重新登记旧扩展，也不改变代理设置。

[版本变化](CHANGELOG-v1.0.0.md) · [第三方许可](THIRD-PARTY-NOTICES.md)
