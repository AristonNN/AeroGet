# AeroGet

IDM 风格分段下载器（Python + PySide6）。当前版本 v0.5.0。
产品名：**AeroGet · Fast Multi-Thread Downloader**；Python 包名和配置目录仍保留 `myidm`，不影响已有 Token 和队列。

详见 [v0.5.0 恢复操作与测试说明](CHANGELOG-v0.5.0.md)。左下角进入「稳定性与恢复」，选中已停止任务可使用「恢复操作」。新版桌面应用兼容原 Edge 扩展。

## 启动

```powershell
cd %USERPROFILE%\Documents\AeroGet
python -m myidm
```

也可以双击桌面 `AeroGet.lnk`（内部运行 `pythonw -m myidm`）；备用批处理在 `default-workspace\AeroGet.bat`。

## 浏览器扩展（Edge）

AeroGet v0.5.0 启动时会在进程内启动一个只监听 `127.0.0.1` 的本地接收服务，供 Edge 扩展提交下载链接。**它不是独立的后台服务**，关闭 AeroGet 后扩展就无法连接。

1. 启动 AeroGet，点窗口左下角 **浏览器扩展**，复制 Token（默认端口 8998）。
2. 在 Edge 打开 `edge://extensions`，开启“开发人员模式”。
3. 点“加载已解压的扩展”，选择 `myidm/extension` 文件夹（内部包名仍为 `myidm`）。
4. 打开扩展的“设置”，填入端口和 Token，点“测试连接”。
5. 网页上右键链接、图片、视频或音频，选择 **用 AeroGet 下载**。

第一期不读取 Cookie、不抓整页、不嗅探视频流；需要登录的站点可能返回 403，Cookie 导入放到后续版本。

扩展的详细说明见 `extension/README.md`。

## 配置

- 队列：`%APPDATA%\myidm\queue.json`
- 本地 API Token/端口：`%APPDATA%\myidm\api.json`
- 左下角「下载设置」管理下载目录、并发上限、代理、分类、请求头及限速。主题单独保存到 `appearance.ini`。
- 保存的队列可能包含手动输入的请求头，分享软件时请勿附上 `%APPDATA%\myidm`。

## 既有功能

- 粘贴链接 / 从剪贴板添加
- 每个任务的连接上限可选 1–32。起始最多 8 路，根据文件大小、吞吐量和错误情况调整。分段下载和断点续传要求服务端支持 Range。
- 多任务队列（默认同时 5 个）
- SOCKS5 代理
- Cookie / Referer / User-Agent / 自定义 Header
- 全局与单任务限速
- SHA256 / MD5 校验
- 按类型分类
- 下载完成后打开选中文件所在文件夹
- 产品图标：`assets/aeroget.ico` / `assets/aeroget-*.png`（窗口、任务栏、扩展和桌面快捷方式共用）

桌面快捷方式：`%USERPROFILE%\Desktop\AeroGet.lnk`（目标为 `pythonw -m myidm`，图标指向 `C:\Users\Public\Documents\AeroGet\aeroget.ico`）。
快捷方式图标必须使用绝对路径；如果使用 `%USERPROFILE%` 环境变量路径，部分 Windows 桌面图标缓存不会解析，会显示默认白页图标。

## 测试

```powershell
python -m unittest myidm.test_download myidm.test_local_api myidm.test_recovery
```

