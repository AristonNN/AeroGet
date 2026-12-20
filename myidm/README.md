# AeroGet v1.0.1

## Windows x64 免安装版

把 ZIP 解压到一个独立文件夹，双击 AeroGet.exe。请保留同级的 _internal 文件夹；不要只复制 EXE。免安装版不需要另装 Python 或 PySide6，不修改已有 AeroGet 安装、快捷方式或浏览器扩展登记。

如从源码运行，应在包含 myidm 的根目录，用有 PySide6 的 Python 执行 python -B -m myidm。源代码命令行帮助为 python -B -m myidm.cli --help；此免安装 ZIP 以 GUI 为入口，不含单独 CLI 可执行文件。

## 下载范围

- 普通直接文件链接及批量列表；分段和续传取决于服务器是否支持 Range。
- 在你有权下载的前提下，支持无需登录的 MP4/WebM 直链；原格式保存，不转码。
- HLS 仅支持普通、未加密的 MPEG-TS 点播（.m3u8），按顺序保存为 .ts；不支持 DRM/加密 HLS、登录或会员鉴权、直播、DASH、fMP4 HLS、从受保护网页提取媒体。不要输入账号、Cookie 或解密材料。
- 本 ZIP 不包含 FFmpeg，也不是转码工具。

## 独立配置与旧版

队列、API 配置、外观 INI、待交接及防重记录保存在 %APPDATA%\myidm-v101-independent。APPDATA 未设置时，使用用户主目录下的同名文件夹。首次启动创建新配置，不导入 1.0 或其他已安装版的队列。默认下载输出仍是用户的 Downloads；如需完全分开下载文件，请在「下载设置」中选择另一个输出目录。不要分享配置目录、API token 或真实队列。

## Edge 与 FlClash

1. 先启动本目录的 AeroGet.exe，打开「浏览器扩展」。在 Edge 扩展页中停用旧版 AeroGet 扩展，开启开发人员模式，选择「加载已解压的扩展」，指向本目录下的 _internal/myidm/extension。
2. 在扩展选项中填入新版桌面端显示的端口和 Token，保存后测试连接，应显示 1.0.1。原有右键和批量入口保留。自动接管默认关闭，需按需勾选并设置类型、大小和网站。
3. 新配置初始为直连。要使用 FlClash，请先在 FlClash 开启系统代理，然后在 AeroGet 选择「跟随系统代理」。也可选择手动 HTTP 或 SOCKS5，填写 FlClash 实际监听的地址和端口。不要把 AeroGet 扩展连接端口当作代理端口。
4. 自动接管只支持无认证的手动代理和 Windows 静态系统代理，不执行 PAC。失败时浏览器可能继续下载。若 Edge 自身报错，请使用右键或桌面端直链入口。

[版本变化和实测限制](CHANGELOG-v1.0.1.md) · [第三方许可](THIRD-PARTY-NOTICES.md)
