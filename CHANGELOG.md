# AeroGet 迭代说明

## v1.2.0 之后的更新

以下改动已合入 `main`，桌面端与扩展的版本号仍为 1.2.0。[原始 v1.2.0 标签](https://github.com/AristonNN/AeroGet/tree/v1.2.0)保留首次导入的源码。要使用以下功能，请从同一份最新源码更新桌面端和 Edge 扩展。

### Edge 后台接管和慢速站点

- 已经在运行或最小化的 AeroGet 直接接单。全类型模式下，桌面端开始核对下载地址时就会显示任务，自动唤醒只用于桌面端未运行的情况。
- 将桌面端预检期限从 2.2 秒延长至 15 秒，扩展等候预检回执的期限从 3.5 秒延长至 18 秒。下载名额用完时，后续接管任务显示为「排队」，名额释放后按顺序启动。
- 扩展监听新下载的文件信息变化，在弹窗显示最近交接结果，区分预检超时、文件服务器返回错误、代理不可用和文件已在 Edge 完成等情况。

### Edge 下载进度进入主列表

- 接管下载开始后可在「全部任务」和「下载队列」中查看文件名、大小、进度、速度、剩余时间和状态。每个任务单独显示，支持筛选、排序和查看详情，移除原先的底部进度提示。
- 校验和交接成功后保留一条完成记录。交接未完成时，临时行不写入普通队列，退回 Edge 后撤下，避免重启时重复下载。

### Edge 全类型接管和自动唤醒

- 在扩展弹窗一键开启全类型接管，保留已有网站、大小规则和自定义扩展名列表。延长等待下载信息的时间，支持无后缀文件。
- 已配对的扩展可按需唤醒桌面端，多个同时到达的请求共用一次启动。支持普通接管、右键下载、批量提取和主动点击视频下载。悬停不会启动应用。
- 全类型模式在启动期间暂时暂停 Edge 原任务，只有文件通过校验后才取消原任务。交接失败时尝试恢复 Edge，弹窗显示最近一次交接结果。未知大小、无痕、风险文件和无法独立校验的下载仍由浏览器处理。
- 新增当前用户的本机唤醒组件，安装与移除方法见[普通文件下载](README-1.2.0.md#普通文件下载)。

### 下载时选择画质

- 在主窗口粘贴 HLS、静态 DASH 或 B 站投稿链接时，有多个可用档位就会弹出画质选择框。单档直接进入下载。
- 在 Edge 悬停下载按钮可查看可用画质和码率。多源 MP4 也可选择网页明确列出的版本。点击一档后进入桌面队列。
- 队列会区分同一地址的不同画质。等待选择的任务显示「待选画质」。

### B 站登录画质

- 默认查询公开画质。登录 B 站后，点击「查看登录画质」可查看当前账号在该分 P 能取得的完整音视频轨道。1080p 等选项取决于网站实际返回的内容。
- 改进备用线路识别。桌面端核对分 P、时长和所选轨道，合并 H.264 画面与 AAC 音频并验证分辨率。
- Cookie 留在 Edge。临时轨道地址不会写入队列，地址过期或重启后需在网页重新选择登录画质。

### 播放器按钮与菜单修复

- 修复加载提示替换菜单时误触发自动关闭的问题。点击「查看登录画质」后即使移开鼠标也能继续选择，点外部、再次点击按钮或按 Esc 可收起。
- 按钮优先放在播放器上边框外侧，右边对齐。右侧够宽时菜单也在框外展开。顶部空间不足时按钮移至右侧，两边都放不下时回到画面内。悬停预览卡片的按钮保留在卡片内。

[桌面端改动](https://github.com/AristonNN/AeroGet/commit/515b853e5e969dcfd95f587ee3d012a3196c1933) · [Edge 改动与交互测试](https://github.com/AristonNN/AeroGet/commit/f9e3b5923623216cd57c7ca9b30a9f1cb7962eee) · [使用说明与限制](README-1.2.0.md)

## 各版主要变化

点击版本号可查看当时的说明。v0.8 和 v0.9 只留存了随 v1.0.0 归档的变更记录。其余候选快照见[版本索引](README.md#版本索引)。

| 版本 | 主要变化 |
| --- | --- |
| [v1.2.0](https://github.com/AristonNN/AeroGet/blob/v1.2.0/README-1.2.0.md) | 视频和普通文件共用输入框与下载队列。支持 B 站公开投稿、BV 号和分 P。 |
| [v1.1.2](https://github.com/AristonNN/AeroGet/blob/v1.1.2/README-1.1.2.md) | 兼容更多 HLS 时间线断点，细分请求失败提示。增加爱给网 MP4 预览另存入口。 |
| [v1.1.1](https://github.com/AristonNN/AeroGet/blob/v1.1.1/README-1.1.1.md) | 扩展提供 119 条普通文件接管规则，按响应类型识别无后缀媒体。 |
| [v1.1.0](https://github.com/AristonNN/AeroGet/blob/v1.1.0/README-1.1.0.md) | 加入视频下载预览，支持静态 DASH、明文 HLS 和本机音视频合并。 |
| [v1.0.1](https://github.com/AristonNN/AeroGet/blob/v1.0.1/myidm/CHANGELOG-v1.0.1.md) | 改进 Edge 接管失败后的恢复、下载内容校验和 Windows 系统代理兼容性。 |
| [v1.0.0](https://github.com/AristonNN/AeroGet/blob/v1.0.0/myidm/CHANGELOG-v1.0.0.md) | 整理 Windows x64 免安装版，独立保存设置，保留文件、批量和视频入口。 |
| [v0.9.0-dev](https://github.com/AristonNN/AeroGet/blob/v1.0.0/myidm/CHANGELOG-v0.9.0-dev.md) | 支持 MP4、WebM 直链和明文 MPEG-TS HLS 点播。 |
| [v0.8.0-dev](https://github.com/AristonNN/AeroGet/blob/v1.0.0/myidm/CHANGELOG-v0.8.0-dev.md) | 调整主界面、主题和速度显示。 |
| [v0.7.0-dev](https://github.com/AristonNN/AeroGet/blob/v0.7.0-dev/myidm/CHANGELOG-v0.7.0-dev.md) | 批量粘贴与页面链接提取支持筛选、去重和排队。保留 Edge 右键入口，增加可选自动接管。 |
| [v0.6.0-dev](https://github.com/AristonNN/AeroGet/blob/v0.6.0-dev/myidm/CHANGELOG-v0.6.0-dev.md) | 支持直连、Windows 系统代理和手动代理。指定代理不可用时保留进度，等待恢复。 |
| [v0.5.0](https://github.com/AristonNN/AeroGet/blob/v0.5.0/myidm/CHANGELOG-v0.5.0.md) | 完善断点续传、异常重试、文件校验和恢复操作。 |
| [v0.4.0](https://github.com/AristonNN/AeroGet/blob/v0.4.0/myidm/CHANGELOG-2026-12-18.md) | 按传输情况调整并发连接，优化分段下载与界面。 |
| [v0.3.0](https://github.com/AristonNN/AeroGet/blob/v0.3.0/myidm/README.md) | 现存最早的源码快照，提供 Windows 桌面分段下载。 |
