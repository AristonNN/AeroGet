# v0.3.0（2026-12-15）：Edge 扩展 + 本地接收服务

## 新增

- `core/local_api.py`：仅在 myidm 进程内运行的本机 HTTP API，监听 `127.0.0.1`。
  - `GET /ping`：测试扩展连接和 Token。
  - `POST /add`：接收扩展提交的下载链接。
  - 默认端口 8998，被占用时自动尝试 8999–9008。
  - 首次启动自动生成 Token，保存到 `%APPDATA%\myidm\api.json`。
- `extension/`：Edge Manifest V3 扩展。
  - 右键链接、图片、视频、音频 → **用 myidm 下载**。
  - 设置页：端口、Token、测试连接。
  - 扩展图标用 `✓` / `=` / `!` 表示成功、重复、失败。
- `ui.py`：新增 **浏览器扩展** 按钮和配置对话框；新增 `external_added` 信号。
  - 扩展任务使用当前连接数、代理、保存目录、分类、限速设置。
  - 传入的 `page_url` 作为 Referer，`user_agent` 作为 User-Agent。
  - 同一 URL 已在排队/准备/下载中/已暂停时返回 `duplicate`，不重复建任务。

## 安全

- 只绑定 `127.0.0.1`，仅接受 Token 正确的请求。
- 只接受 `http://` / `https://`，请求体上限 16KB。
- 拒绝普通 `http(s)://` 网页 Origin；只允许扩展 Origin 或无 Origin 的本机请求。
- 不接收扩展传来的 Cookie 或任意 Header。
- 日志不打印 Token。

## 测试

- 本地 API：Token 401、网页 Origin 403、扩展 Origin 200、非法协议 400、超大请求 413。
- 界面：扩展提交 → Qt 主线程 → 队列新 Item → Referer/UA 正确 → 重复任务返回 duplicate。
- 全套端到端：后台 HTTP 请求 → `external_added` 信号 → 队列创建成功。
- `node --check` 校验扩展 JS，`py_compile` 校验 Python。

## 品牌更名

- 产品名统一为 **AeroGet · Fast Multi-Thread Downloader**。
- 窗口标题、界面标题、日志、Edge 扩展名称/菜单/提示、README 改为 AeroGet。
- 桌面启动器改名为 `AeroGet.bat`。
- Python 包名、`%APPDATA%\myidm` 配置目录和队列路径保持不变，已有 Token 和下载队列无需重新配置。
- 新扩展使用 `X-AeroGet-Token` 请求头；本地 API 同时兼容旧的 `X-MyIDM-Token`，旧扩展不会立即失效。

## 图标

- 新增 `assets/make_icon.ps1`：用 System.Drawing 生成 1024 主图及 16/24/32/48/64/128/256 PNG。
- 新增 `assets/make_ico.py`：将多尺寸 PNG 打包为 `assets/aeroget.ico`。
- 图标设计：蓝色渐变圆角底、白色字母 A、中间向下下载箭头，体现 AeroGet 的轻盈速度感。
- `ui.py` 设置窗口图标及 Windows AppUserModelID；扩展 `manifest.json` 配置 16/32/48/128 图标。
- 新增桌面快捷方式 `%USERPROFILE%\Desktop\AeroGet.lnk`，带 AeroGet 图标。
- 修复桌面快捷方式白色默认图标：WScript.Shell 会把用户目录下的图标路径存成 `%USERPROFILE%`，桌面图标提取无法解析；改为把图标复制到 `C:\Users\Public\Documents\AeroGet\aeroget.ico` 并在 `.lnk` 中使用绝对路径，同时重启 Explorer 刷新图标缓存。
