# AeroGet 1.0.1 验收记录

测试使用隔离的应用目录、临时 Edge 配置和本机生成的文件。保持原版、历史队列、浏览器配置和系统代理不变。本包供本地使用，未发布。

| 项目 | 实际结果 |
| --- | --- |
| 源码回归 | 115 项全部通过，包括 100 链接排队与下载、断点恢复、代理重连、换端口、禁止自动直连、重复交接、重启及同名保护。 |
| Windows x64 | 从无 Python 的子进程 PATH 启动，包内自检、原生窗口、1.0.1 标题、本地 API、ZIP 字节与 CRC、正常退出均通过。 |
| 打包版双开 | 连续两次重复启动，后启动的进程均退出，首进程端口不变、队列保留。强制结束首进程后重新启动成功。 |
| 错误响应 | 直接添加的 report.zip 收到 HTTP 200 JSON 后标为「链接失效」，没有错误成品。合法 JSON、损坏 ZIP 和强 ETag 变化另有回归覆盖。 |
| Edge 159.0.4402.55 与打包扩展 | 正常 ZIP 只交付桌面端一份，1,840,120 字节与样本完全一致。预检 403、第二次请求 403、JSON 错误、二次请求伪装成等长 ZIP 四种失败均由 Edge 保留正确文件，桌面端无成品、无重复队列。中性路径 PDF 样本也成功接管。 |
| FlClash | 本机 Windows 静态代理指向 127.0.0.1:7890。通过真实本地监听端口分别以手动 HTTP、SOCKS5 预检并下载，确认连接目标和文件字节。打包版通过该 HTTP 端口复跑上述五种 ZIP 场景，全部通过。 |
| 系统代理 | 本机代理例外包含回环地址，应用拒绝为其自动直连。以受控 Windows 设置和本地代理验证系统代理模式、切换端口、代理短暂中断、恢复和禁止直连。真实 FlClash 未切换节点、未更改端口或重启。 |
| 额外对照 | 本机以 .zip 或 .pdf 结尾的静态网址测试未通过。无扩展的 Edge 下载被取消，安装扩展后无论开关自动接管均出现 SERVER_BAD_CONTENT，打包版在这些样例中没有发起桌面预检。右键处理函数可保存相同样本并通过字节比对，未实点系统菜单。未确定浏览器取消的具体原因。 |

成功的浏览器对照使用 .agt7 路径，页面 download 属性指定 .zip 和 .pdf 文件名。未验证公网真实站点。不能由这些结果推断所有一次性链接都可恢复，也不能保证两个同长度的合法文件内容等同。

## 复测方法

在本目录使用 Python 3.14、PySide6 Essentials 6.12.1、Playwright 和本机 Edge。构建另需 PyInstaller 6.22.3 和 shiboken6 6.12.1。源码包不含运行环境。构建命令为 `python -B -m PyInstaller --distpath release AeroGet.spec`，仅在空白构建目录执行。

- `python -B -X utf8 verify_dev.py` 执行完整回归。
- `python -B -X utf8 verify_windows_exe.py --exe release/AeroGet/AeroGet.exe` 验证原生窗口和运行时。
- `python -B -X utf8 probe.py release/AeroGet/AeroGet.exe` 检查错误响应、双开和重启。
- `python -B -X utf8 edge_zip.py release/AeroGet/AeroGet.exe` 验证五个浏览器场景。参数 `--pdf` 切换 PDF，`--standard` 改为通常的文件网址。
- `python -B -X utf8 verify_edge_preflight.py --control-suffix` 验证预检超时和固定代理。
- `python -B -X utf8 verify_flclash.py` 用本机已启动的混合代理测试 HTTP 和 SOCKS5。浏览器脚本加 `--flclash` 使用相同端口作为手动 HTTP 代理。
- `python -B -X utf8 verify_edge_static_v10.py` 单独运行原版静态网址对照，含不加载扩展的 Edge 基线。

