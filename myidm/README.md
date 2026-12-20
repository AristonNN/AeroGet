# AeroGet v0.7.0-dev

Windows 本地开发副本。在解压后的根目录运行，桌面快捷方式仍指向已安装版本。开发版使用独立配置和本机端口，不导入已安装版的队列。

## 启动与测试

使用已安装 PySide6 的 Python 3.11 或更新版本。验证环境是 Windows、Python 3.14 和 PySide6 6.12。先在解压根目录运行离线测试，再按需启动开发界面。

```powershell
python -B -X utf8 verify_dev.py
python -B -m myidm
```

## 批量下载与 Edge

「批量下载」支持按行或空格粘贴多个地址。也可使用主界面输入框、剪贴板按钮或拖入多行文本。点击扩展的「提取当前页链接」可把候选项发送到桌面端。筛选后仅加入当前可见并已勾选的任务。批量任务不套用单个文件的校验值、Cookie 或其他自定义请求头。

[本版操作与验收](CHANGELOG-v0.7.0-dev.md) · [Edge 设置和权限](extension/README.md)

使用独立测试配置复现浏览器联测时需要本机安装 Microsoft Edge 和 Python Playwright。可在解压根目录执行 `python -B -X utf8 verify_edge.py`。测试脚本创建临时配置、测试队列和仅限回环地址的文件服务，结束后清理。

## 既有网络与恢复机制

[代理模式、恢复行为和已知限制](CHANGELOG-v0.6.0-dev.md) · [v0.5 恢复机制](CHANGELOG-v0.5.0.md)

下载设置中的「新任务网络」可以选择直连、跟随系统代理、手动 HTTP 或手动 SOCKS5。命令行使用 `python -m myidm.cli --help` 查看参数。默认直连，`--proxy system` 使用 Windows 静态代理。命令行中断后以原参数重新执行可核实断点，自动等待和调度由桌面队列提供。

## 配置

- 队列：`%APPDATA%\myidm-v07-dev\queue.json`
- 本地 API Token/端口：`%APPDATA%\myidm-v07-dev\api.json`
- 左下角「下载设置」管理下载目录、并发上限、代理、分类、请求头及限速。主题单独保存到 `appearance.ini`。
- 保存的队列可能包含明文代理凭据和手动输入的请求头，分享软件时请勿附上 `%APPDATA%\myidm-v07-dev`。

## 既有功能

- 粘贴链接 / 从剪贴板添加
- 每个任务的连接上限可选 1–32。起始最多 8 路，根据文件大小、吞吐量和错误情况调整。分段下载和断点续传要求服务端支持 Range。
- 多任务队列（默认同时 5 个）
- Windows 系统代理、HTTP 和 SOCKS5 代理
- Cookie / Referer / User-Agent / 自定义 Header
- 全局与单任务限速
- SHA256 / MD5 校验
- 按类型分类
- 下载完成后打开选中文件所在文件夹
- 产品图标：`assets/aeroget.ico` / `assets/aeroget-*.png`（窗口、任务栏、扩展和桌面快捷方式共用）
