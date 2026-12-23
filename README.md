<p align="center"><img src="myidm/assets/aeroget-128.png" width="76" alt="AeroGet"></p>

<h1 align="center">AeroGet</h1>

<p align="center"><strong>Windows 文件与视频下载管理器</strong> · 桌面端 v1.4.0 · 可选 Edge 扩展 v1.3.0</p>

<p align="center">
  <a href="https://github.com/AristonNN/AeroGet/archive/refs/tags/v1.4.0.zip"><strong>下载 v1.4.0 源码 ZIP（含 Edge 扩展）</strong></a> ·
  <a href="#quickstart">安装与启动</a> ·
  <a href="#edge">连接 Edge</a> ·
  <a href="CHANGELOG.md">更新说明</a>
</p>

AeroGet 把文件和视频放在同一个下载列表里。粘贴一个链接就能开始下载，也可以一次导入整页链接，只勾选需要的文件。下载大文件时，你可以查看实时速度、暂停任务，在网络恢复后从已保存的位置继续。

**只想粘贴链接下载？** 装好桌面端就可以。想在网页上右键下载、自动接管 Edge 下载，或在播放器旁选择画质，再安装配套扩展。

![AeroGet 主窗口，顶部显示实时速度和添加下载入口，左侧可筛选任务，列表中显示进度、剩余时间和状态](docs/aeroget-queue.png)

*图中为 v1.4.0 桌面端，使用演示任务。解压后，配套的 Edge 扩展位于 <code>myidm/extension</code>。*

<details>
<summary>查看更多截图 · 任务操作、速度读数、下载设置与浅色主题</summary>

选中任务，操作栏会显示可用的命令。将鼠标移到速度曲线上，可查看对应时刻的下载速度。

![选中任务与历史速度读数](docs/aeroget-selection.png)

![下载设置中的主题、保存位置和网络选项](docs/aeroget-settings.png)

![浅色主题下的下载列表](docs/aeroget-light.png)

</details>

## v1.4.0 下载列表

- 点列表上方的文件类型即可筛选。窗口较窄时，用左上角的下拉框切换类型。
- 选中任务后，筛选栏会显示当前可用的操作。用 Ctrl 或 Shift 多选，按 Esc 返回筛选和排序。取消下载会清除临时文件，移除任务前请留意确认提示。
- 在速度图上移动鼠标查看过去 60 秒的采样值。空心圆标记峰值，缺少采样的时间段留空。
- 在「下载设置」中搜索目录、代理、限速或校验。可切换深色、浅色和跟随系统三种外观。

## 可以用它做什么？

| 我想…… | 怎么做 |
| --- | --- |
| 下载压缩包、安装程序、文档或图片 | 把 HTTP 或 HTTPS 文件直链粘贴到顶部输入框，按 **Enter**。也可以把链接拖进窗口。 |
| 一次下载多个文件 | 点 **批量下载**，每行粘贴一个链接。AeroGet 会去重，按类型筛选并勾选后点 **加入队列**。每批最多 1,000 个不同链接。 |
| 下载网页上的一组资源 | 在 Edge 点击 AeroGet 图标，选 **提取当前页链接**。例如只勾选 PDF，跳过网页和图片。 |
| 下载大文件时给其他应用留带宽 | 在 **下载设置** 调整同时任务数、全局限速或单任务限速。支持分段的服务器可使用多连接下载。 |
| 继续中断的下载 | 从 **等待恢复** 或 **已暂停** 找到任务。普通文件续传需要服务器支持分段，且远端文件没有变化。 |
| 选择视频画质 | 播放视频，悬停在播放器右上角的下载按钮上，点击来源实际提供的画质。 |

<a id="quickstart"></a>
## 安装与启动

> 当前提供 **Windows x64 源码包**，需要 Python 和运行依赖。ZIP 内没有独立安装程序。

1. 安装 64 位 [Python](https://www.python.org/downloads/windows/)，确保终端能执行 `python --version`。本版在 Python 3.14.2 上测试。
2. 将 [v1.4.0 源码包](https://github.com/AristonNN/AeroGet/archive/refs/tags/v1.4.0.zip)完整解压到准备长期使用的文件夹。打开包含 `Start-AeroGet-1.4.0.cmd` 的目录，在地址栏输入 `powershell` 并按 Enter。
3. 首次使用时在该窗口安装测试过的依赖，然后启动桌面端。

```powershell
python -m pip install "PySide6==6.12.1" "imageio-ffmpeg==0.8.1"
.\Start-AeroGet-1.4.0.cmd
```

以后双击 `Start-AeroGet-1.4.0.cmd` 即可。启动器会校验 FFmpeg，即使只下载普通文件，也需要先安装上面的依赖。

**试一次下载**　复制[这份更新说明的原始文件链接](https://raw.githubusercontent.com/AristonNN/AeroGet/v1.4.0/CHANGELOG.md)，粘贴到 AeroGet 顶部输入框并按 Enter。完成后选中任务，点 **定位文件**（窄窗口显示为文件夹图标），就能找到 `CHANGELOG.md`。

默认保存目录为 `%LOCALAPPDATA%\AeroGet-1.2.0-Independent\Home\Downloads`。1.4.0 沿用旧目录以保留队列和配对信息，可在 **下载设置** 中更改保存位置。

<a id="edge"></a>
## 连接 Edge（可选）

桌面端 v1.4.0 沿用 v1.3.0 的配对接口。已在原目录配对的 v1.3.0 扩展可以继续使用。

1. 在 AeroGet 左侧点 **浏览器扩展**，记下「状态：运行中」旁的端口，点 **复制 Token**。
2. 在 Edge 地址栏输入 `edge://extensions/`，打开 **开发人员模式**，点 **加载已解压的扩展**，选择解压目录下的 `myidm\extension` 文件夹。
3. 点 Edge 工具栏上的 AeroGet 图标，打开 **设置**。填入上一步的端口和 Token，点 **验证并保存配对**。刷新已打开的网页。
4. 右键点击一个文件链接，选择 **用 AeroGet 下载**。在桌面列表看到任务，就说明配对成功。

### 让 Edge 自动交给 AeroGet 下载

自动接管默认关闭。只想接管某些文件时，在扩展设置勾选 **自动接管符合规则的下载**，设置文件类型、最小大小和网站范围，再点 **保存普通下载规则**。例如，只接管大于等于 10 MiB 的 ZIP 文件，可把扩展名设为 `zip`，最小值设为 `10`。

如果还希望桌面端关闭时能自动启动，请在解压目录的 PowerShell 中运行以下命令，注册当前用户的唤醒组件。

```powershell
python -B edge_wake.py install
```

在 `edge://extensions/` 重新加载扩展，再点工具栏里的 **开启全类型接管和自动唤醒**。全类型模式会跳过扩展名筛选，仍检查网站、大小和浏览器安全状态。想保留自定义类型时，只在设置里开启 **下载时自动唤醒 AeroGet**。

<details>
<summary>升级、移动目录或移除唤醒组件</summary>

- **原目录升级**　从 v1.3.0 升级时，退出桌面端，在原目录更新文件后重新启动。已配对的 v1.3.0 扩展可继续使用。
- **移动目录**　从新位置加载扩展、重新配对，并在新目录重新执行安装命令。唤醒组件依赖本机的 64 位 .NET Framework 编译器和 Python。
- **移除组件**　在项目目录运行 `python -B edge_wake.py remove`，然后在扩展设置里关闭自动唤醒。

</details>

## 视频下载

- **已有地址**　把 MP4 直链、明文 HLS（`.m3u8`）或静态 DASH（`.mpd`）清单粘贴到桌面端。识别到多档画质时，选择一档即可加入队列。
- **正在看网页视频**　开始播放后，把鼠标移到播放器右上角的下载按钮。若页面有多个来源，先选对应视频，再选画质。
- **B 站公开投稿**　可以直接粘贴 BV 号、av 号或标准投稿页链接。多分 P 视频可用 `?p=2` 选择第二 P。在 Edge 登录后，点 **查看登录画质** 可查询当前账号能用的选项。扩展不会把浏览器 Cookie 传给桌面端。

请只下载你有权保存的内容。支持的画质和格式取决于来源。AeroGet 无法解析所有网页，不支持受保护或加密的视频、付费内容和直播。分片或分轨视频退出应用后可能需要重新下载。

## 常见问题

**为什么 Edge 显示「已取消」？**

接管时扩展先暂停浏览器任务，AeroGet 下载并校验通过后才取消原任务。先看 AeroGet 的 **已完成**，避免重复下载。交接失败时，扩展会尝试恢复 Edge 原任务。

**为什么有些文件仍由 Edge 下载？**

已完成、大小未知、无痕窗口、浏览器标记有风险或无法校验的任务会留在 Edge。点击扩展图标查看最近一次交接结果，也可以点 **测试连接** 检查配对。

**怎样配合 FlClash 使用？**

在 FlClash 开启系统代理，在 AeroGet 的 **下载设置** 选择 **跟随系统代理**。也可以手动填写 HTTP 或 SOCKS5 代理。指定代理失效时任务会保留进度，不会自动切换到直连。扩展配对端口和代理端口用途不同。

**为什么启动时提示 FFmpeg 校验失败？**

先确认正在使用 Windows x64 和上面列出的依赖版本。在项目目录执行 `python -B -X utf8 Start-Integrated-Preview.py --check` 可用临时配置检查启动环境。

**扩展需要哪些权限？**

扩展通过网页和网络请求权限识别媒体来源，通过下载权限处理交接。桌面接收服务只监听本机。请勿在截图、日志或公开反馈中贴出配对 Token、Cookie 或带临时凭据的下载链接。

[详细使用说明与文件类型列表](USER-GUIDE.md) · [更新说明](CHANGELOG.md) · [全部版本](https://github.com/AristonNN/AeroGet/tags) · [第三方软件说明](THIRD-PARTY-NOTICES.md)

<details>
<summary>历史版本索引</summary>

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
| [v1.4.0](https://github.com/AristonNN/AeroGet/tree/v1.4.0) | 文件类型筛选、按任务状态显示操作、速度图读数和分组设置 |

v0.8.0-dev、v0.9.0-dev 的变更记录保存在 v1.0.0 标签下的 myidm 目录，未找到对应的独立源码包。早期版本中的个人路径已替换。仓库排除了下载数据、日志、测试现场、个人设置和已打包的 Windows 二进制程序。

使用 `git tag --list` 查看版本，使用 `git switch --detach v1.1.2` 查看指定快照，使用 `git switch main` 返回当前版本。

</details>
