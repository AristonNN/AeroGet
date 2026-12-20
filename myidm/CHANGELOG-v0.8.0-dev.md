# AeroGet v0.8.0-dev

这是独立 Windows 开发副本，基于 v0.7.0-dev 源码。它不覆盖已安装版，不迁移旧队列，也不改快捷方式或浏览器扩展登记。

## 相对 v0.7 的变化

- 主界面与外观体验更新，包含主题、速度显示及相关可用性细节。
- 窗口任务标识为 AeroGet.Independent.V08。
- 版本配置根改为 %APPDATA%/myidm-v08-dev；API 设置、队列和恢复文件、外观 INI、Edge 待交接和防重记录都从这一根派生。
- Python GUI 入口仍为 python -B -m myidm；CLI 入口仍为 python -B -m myidm.cli --help。命令须在这一版本含 myidm 的根目录执行。
- 保持 v0.7 本地 API 的浏览器协议标记，不自动切换已登记扩展。默认下载目录仍是用户 Downloads；隔离演练请显式另设下载输出目录。

## 隔离验收

可从版本根目录运行 python -B -X utf8 verify_dev.py。脚本自行使用临时 APPDATA 与 Qt 离屏窗口。不要把真实用户配置目录或下载队列塞入发布包。
