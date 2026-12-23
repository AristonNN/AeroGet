# AeroGet 1.0.0 · Windows x64 便携版构建与第三方清单

仅构建私有便携校验副本。此清单记录依赖和授权线索，不代表已完成公开再分发审查。

## 可复现构建

- 已核对的 Python 环境：CPython 3.14.2 AMD64。
- 固定入口：`launch_aeroget.py` 绝对导入 `myidm.ui.main`。固定构建方案：`AeroGet.spec`，输出目录 `dist\AeroGet`。
- 在独立 Windows x64 临时虚拟环境安装 `PyInstaller==6.22.3`、`PySide6-Essentials==6.12.1`、`shiboken6==6.12.1`；不要使用全局 pip。六号构建者可随验收记录实际 `pip freeze` 和 wheel 哈希，保留完整 `AeroGet.exe` 与 `_internal` 目录，不要单发 EXE。
- 用虚拟环境的解释器执行 `python -m PyInstaller --noconfirm --clean AeroGet.spec`。Spec 输出 GUI 子系统程序，带多尺寸 ICO；未启用 UPX、未并入 FFmpeg，也不依赖 Qt Multimedia 或 Qt WebEngine。
- Qt 平台插件保留 qwindows 与 qoffscreen；图像插件保留 qico、qjpeg、qsvg。Qt Network/TLS 的正常依赖另外保留。PDF 仍是原来的字节下载，不需 Qt PDF 预览插件。Edge 扩展原文件位于 `_internal\myidm\extension`，接管模式和协议没有由此构建脚本改变。
- 自检：`AeroGet.exe --self-test --self-test-report "C:\path\new-report.json"`。报告必须放到已有目录的新绝对路径，不覆盖文件。退出 0 = 探针通过，1 = 依赖/资源失败，2 = 参数或报告路径错误。自检不初始化真实窗口、队列或端口，不能替代实际包验收。

## 第三方运行组件

|组件|用途 / 范围|许可、来源与随包资料|
|---|---|---|
|CPython 3.14.x（基准 3.14.2）|Python 运行时、标准库、其安装器随带的第三方运行代码|[PSF 与第三方条款汇总](https://docs.python.org/3/license.html)；构建从实际解释器复制 LICENSE.txt 到 `_internal\THIRD-PARTY-LICENSES\CPython`。|
|PySide6 Essentials 6.12.1 / shiboken6 6.12.1|Qt 绑定、运行桥接；绑定实际导入 QtCore、QtGui、QtWidgets、QtNetwork、QtSvg|[Qt for Python 许可说明](https://doc.qt.io/qtforpython-6/licenses.html)；[PySide 对应版本源码](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.1)。Wheel 元数据标记 LGPL/GPL 选项；随原 wheel 的原始声明另附，未声称持有商业授权。|
|Qt 6.12.1 共享库与相应插件|Qt Core/Gui/Widgets/Network/Svg 及其进程运行依赖|[Qt 开源许可义务](https://www.qt.io/licensing/open-source-lgpl-obligations)、[QtBase 对应版本源码](https://code.qt.io/cgit/qt/qtbase.git/tag/?h=v6.12.1)、[QtSvg 对应版本源码](https://code.qt.io/cgit/qt/qtsvg.git/tag/?h=v6.12.1)；Qt 保持动态文件，未链接到单一 EXE，收到包后可查共享库。|
|OpenSSL / Windows VC 运行库（如果由分析带入）|Python HTTPS 或本机平台依赖|[OpenSSL 许可](https://openssl-library.org/source/license/)；核对最终目录实际文件和版本，再按对应官方条文附通知。CPython 的实际 LICENSE.txt 同样需要保留。|
|PyInstaller 6.22.3 启动器|EXE 引导与 Python 归档运行|[PyInstaller GPL 和启动器分发例外](https://pyinstaller.org/en/stable/license.html)、[6.22.3 固定版本](https://pypi.org/project/pyinstaller/6.22.3/)；保留发行包带的许可文档。其构建时 Python 依赖不必然是运行时依赖。|

如要把包发送给私人校验范围以外的人：核对收集到的 Qt 模块及每个原始通知、附适用的 LGPL/GPL 完整文本、确保相应版本的源码供应与允许更换 Qt 共享库，复核其余 DLL 的许可和署名。现场 Qt wheel 的原始许可证文件不一定含 LGPL/GPL 全文，不要用商业许可文件或本清单冒充全文。若已有审核过的对应许可原文，可放到源码根 `license_texts`，Spec 会按原件收集其 .txt 文件。

## Plus Jakarta Sans

界面使用 [Plus Jakarta Sans](https://github.com/google/fonts/tree/main/ofl/plusjakartasans) 的直立可变字体。原字体随桌面端分发，仅在应用进程中加载。

Copyright 2020 The Plus Jakarta Sans Project Authors (https://github.com/tokotype/PlusJakartaSans)

[SIL Open Font License 1.1](license_texts/PlusJakartaSans-OFL.txt)
