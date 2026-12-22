# AeroGet

Windows 下载管理器，含 PySide6 桌面端和 Edge 扩展。当前源码版本为 **v1.3.0**。

查看[迭代说明](CHANGELOG.md)，了解各版主要变化。最新的画质选择、B 站登录画质和播放器按钮修复已在 `main` 分支提供，原始 `v1.2.0` 标签保持不变。

## 开始使用

1. 在 Windows 上准备 Python、PySide6 和配套的 imageio-ffmpeg。启动器会检查本机 FFmpeg 文件和版本，详见 [运行说明](README-1.3.0.md)。
2. 双击 `Start-AeroGet-1.3.0.cmd`，将文件、视频链接或 BV 号粘贴到顶部输入框，按 Enter 加入队列。
3. 如需浏览器联动，在 Edge 扩展管理页加载 `myidm/extension` 并使用桌面端的端口和 Token 配对。不要将个人 Token 提交到 Git。

## 版本索引

以下历史从本机留存的源码包和工作副本导入。提交时间记录导入操作，排序按版本和功能演进整理，无法还原原始逐次提交的日期和作者。每个标签对应一个可独立检出的源码快照。候选标签中的两个 Edge 版本用 v1.0.1 桌面源码搭配各自的扩展。

| Git 标签 | 内容 |
| --- | --- |
| `v0.3.0` | 最早找到的备份 |
| `v0.4.0` | 下载引擎与界面 |
| `v0.5.0` | 断点续传与恢复 |
| `v0.6.0-dev` | 代理与网络设置 |
| `v0.7.0-dev` | 批量下载与浏览器接管 |
| `v1.0.0` | 从评审工作副本恢复的源码 |
| `v1.0.1` | 浏览器联动与代理兼容修复 |
| `candidate/edge-v1.1.5` | v1.0.1 配套扩展 1.1.5 |
| `candidate/edge-v1.1.6` | v1.0.1 配对扩展 1.1.6 |
| `candidate/hls-compat` | HLS 兼容验证 |
| `candidate/video-mp4` | MP4 支持 |
| `candidate/video-player-float` | 播放器浮窗 |
| `candidate/video-direct-mp4-tracks` | 多音轨 MP4 |
| `candidate/oneclick-integrated` | 一键整合预览 |
| `candidate/v1.1.0-worktree` | 1.1.0 开发工作副本 |
| `v1.1.0` | 视频下载预览 |
| `v1.1.1` | 下载类型与响应识别 |
| `v1.1.2` | HLS 时间线与预览兼容 |
| `v1.2.0` | 统一下载队列与 B 站公开投稿 |
| `v1.3.0` | 慢连接分流、小文件首段复用、Edge 自适应交接和任务调度 |

v0.8.0-dev、v0.9.0-dev 的变更记录保存在 v1.0.0 标签下的 myidm 目录，未找到对应的独立源码包。早期版本中的个人路径已替换。仓库排除了下载数据、日志、测试现场、个人设置和已打包的 Windows 二进制程序。

使用 `git tag --list` 查看版本，使用 `git switch --detach v1.1.2` 查看指定快照，使用 `git switch main` 返回当前版本。

第三方软件说明见 [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md)。
