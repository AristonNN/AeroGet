# 第三方组件与许可说明

- **CPython 3.14.2**：运行时按 [Python Software Foundation 及随附许可](https://docs.python.org/3.14/license.html) 分发。提供构建环境中的 CPython 许可原件。
- **Qt 6 / PySide6 / Shiboken6 6.12.1**：来自 [PyPI 正式发行](https://pypi.org/project/PySide6/6.12.1/)。项目提供 LGPLv3、GPL 或商业条款下的发行，具体二进制和第三方声明以 [Qt for Python 许可](https://doc.qt.io/qtforpython-6/licenses.html)、[Qt 第三方组件](https://doc.qt.io/qt-6/licenses-used-in-qt.html) 和随包通知为准。Qt DLL 与程序分开，保留组件原许可。对应的上游源码入口：[Qt 源码](https://code.qt.io/qt/) 与 [PySide / Shiboken 源码](https://code.qt.io/pyside/pyside-setup.git)。
- **PyInstaller 6.22.3**：Windows 冻结工具及启动器；工具链未随包交付，仅含运行需要的启动器部分。许可证是 [GPLv2 附例外及部分 Apache-2.0](https://pyinstaller.org/en/v6.22.3/license.html)，以随付许可原件为准。
- **其他随 CPython / Qt 运行库交付的组件**依其原条款，随附通知及相应上游文档适用。本声明不授予这些组件任何不同的再分发权利。

本 ZIP 未包含 FFmpeg、构建环境或开发测试依赖。许可证与出处资料对该私用副本有效；如另行对外发布，请按实际组件/运行库清单复核再分发义务。
