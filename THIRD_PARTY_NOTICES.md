# Third-party software

Windows x64 发行包携带以下第三方程序：

- [Python 3.12.10 Embedded Distribution](https://www.python.org/downloads/release/python-31210/)，
  Python Software Foundation License；许可证随运行时保存为 `LICENSE.txt`。
- 桌面界面使用 [Qt for Python（PySide6 和 Shiboken6）](https://qt.io/qt-for-python)。
  组件及版本见 `requirements-runtime.txt`，随包提供的许可文件可在
  `Lib/site-packages/` 下对应的包目录和 `*.dist-info/` 目录中查阅。
- 桌面端 `glass.frag` 的折射和高光计算改编自 [liquidglass 的 Qt Quick 着色器](https://github.com/shayann07/liquidglass/blob/9effb52bcb9d36e8048666b935f9d4ac46b99b47/ports/qt/LiquidGlass/shaders/liquidglass.frag)，
  Copyright 2026 Shayan，Apache License 2.0。随包提供[许可证](mra/desktop/qml/shaders/liquidglass/LICENSE)和[原始声明](mra/desktop/qml/shaders/liquidglass/NOTICE)。
- [MajdataViewX v6.0.0](https://github.com/re-poem/MajdataViewX/releases/tag/v6.0.0)，GNU GPL v3.0。

发行包还携带 `requirements-runtime.txt` 中列出的 Python 包。各包的许可证和
元数据保存在运行时的 `Lib/site-packages/*.dist-info/` 目录。

这些组件的著作权和商标归各自作者所有。对应源代码、许可证及构建信息请查看上面的项目链接。
