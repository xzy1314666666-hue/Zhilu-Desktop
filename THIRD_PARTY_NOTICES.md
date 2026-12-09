# 第三方软件声明

指路项目采用 [GPL-3.0-only](LICENSE)。Windows ZIP 随附的第三方软件继续适用各自的许可证。随包的 `THIRDPARTY-LICENSES/` 提供实际构建中所用软件的许可证和版权声明。

指路罗盘图标由项目的 [图标生成脚本](tools/generate_release_icon.py) 绘制。连接测试的「Hello world」语音由 [eSpeak NG 1.52.0](https://github.com/espeak-ng/espeak-ng/releases/tag/1.52.0) 使用其自带英文合成声音生成，见 [语音生成脚本](tools/generate_release_voice.py)。发行包内置合成结果。

## 主要组件

| 组件 | 许可与来源 |
| --- | --- |
| CPython | [PSF 许可证与随附组件声明](https://docs.python.org/3.14/license.html) |
| PyQt6 6.11.0 | GPL-3.0-only。 [PyQt6 6.11.0 发行文件](https://pypi.org/project/PyQt6/6.11.0/#files) |
| PyQt6-sip 13.12.0 | BSD-2-Clause。 [PyQt6-sip 13.12.0 发行文件](https://pypi.org/project/PyQt6-sip/13.12.0/#files) |
| PyOpenGL 3.1.10 | [许可证原文](licenses/PyOpenGL-3.1.10.txt)取自[同版本的源码包](https://pypi.org/project/PyOpenGL/3.1.10/#files)。 |
| PyQt6-Qt6 6.11.2 | Riverbank 的 Qt 运行库 wheel 采用 LGPL v3。Qt PDF 包含 PDFium 及其第三方组件。 [运行库 wheel](https://pypi.org/project/PyQt6-Qt6/6.11.2/#files)，[Qt 许可](https://doc.qt.io/qt-6/licensing.html)，[Qt PDF 许可](https://doc.qt.io/qt-6.11/qtpdf-licensing.html) |
| OpenCV-Python 5.1.0.95 | 打包脚本采用 MIT，OpenCV 5.1.0 采用 Apache-2.0。 [发行文件](https://pypi.org/project/opencv-python/5.1.0.95/#files)，[第三方许可](https://raw.githubusercontent.com/opencv/opencv-python/95/LICENSE-3RD-PARTY.txt) |
| FFmpeg | Qt Multimedia 和 OpenCV 使用各自的 Windows 构建。已核对的 DLL 使用 LGPL-2.1-or-later，另包含各自依赖的第三方组件。 [FFmpeg 再分发说明](https://ffmpeg.org/legal.html) |
| PyInstaller 6.22.3 x64 引导程序 | GPL-2.0-or-later，附引导程序分发例外。 [v6.22.3 许可原文](https://raw.githubusercontent.com/pyinstaller/pyinstaller/v6.22.3/COPYING.txt) |

## 获取对应源码

公开预编译 Windows 包时，在同一仓库的对应 Release 中免费提供适用的对应源码。当前源码预览附带指路项目源码及本地构建脚本。适用 [GPL 第 6(d) 条](https://www.gnu.org/licenses/gpl-3.0.html#section6)。

### 逐版本上游源码与构建资料

- **PyQt6 6.11.0** 的源码发行包和 Windows x64 wheel 都列在同一版本的 PyPI 页面。源码可通过 SIP 和 Qt `qmake` 构建。仍待核实 Riverbank 对该 x64 wheel 使用的 SIP 配置、构建参数及额外补丁（如有）。 [PyQt6 6.11.0 源码发行包](https://files.pythonhosted.org/packages/8b/47/b25c13eca5bebc6505394d0223e46d7ebf0c57dcac2ed908d7d19b18ab6b/pyqt6-6.11.0.tar.gz)
- **Qt 6.11.2 和 Qt PDF**。Qt 提供逐模块和全量源码。Qt PDF 在 `qtwebengine` 源码包中，其 PDFium 来自 Qt 所固定的 Chromium 源码快照。仍待核实 Riverbank x64 wheel 的 Qt `configure`/CMake 参数、Qt PDF 的 GN 参数、实际第三方清单及额外补丁（如有）。 [Qt 6.11.2 各模块源码](https://download.qt.io/archive/qt/6.11/6.11.2/submodules/)，[Qt 6.11.2 全量源码](https://download.qt.io/archive/qt/6.11/6.11.2/single/qt-everywhere-src-6.11.2.tar.xz)，[Qt PDF 源码包](https://download.qt.io/archive/qt/6.11/6.11.2/submodules/qtwebengine-everywhere-src-6.11.2.tar.xz)，[Qt PDF 构建定义](https://raw.githubusercontent.com/qt/qtwebengine/v6.11.2/src/pdf/CMakeLists.txt)
- **Qt Multimedia 的 FFmpeg 7.1.5**。锁定 wheel 安装出的 `avcodec-61.dll`、`avformat-61.dll`、`avutil-59.dll`、`swresample-5.dll` 和 `swscale-8.dll` 的内嵌配置均指向 `n7.1.5`，并显示使用 MSVC、动态链接和 zlib 1.3.1。Qt `v6.11.2` 的 Windows 构建脚本及公共参数和这些记录一致。发布时仍需比对最终 ZIP 的五个 DLL。 [FFmpeg 7.1.5 源码](https://ffmpeg.org/releases/ffmpeg-7.1.5.tar.xz)，[Qt Windows 构建脚本](https://raw.githubusercontent.com/qt/qt5/v6.11.2/coin/provisioning/common/windows/install-ffmpeg.ps1)，[Qt FFmpeg 公共参数](https://raw.githubusercontent.com/qt/qt5/v6.11.2/coin/provisioning/common/shared/ffmpeg_config_options.txt)，[zlib 1.3.1 源码](https://zlib.net/fossils/zlib-1.3.1.tar.gz)
- **OpenCV-Python 5.1.0.95 和 FFmpeg 9.0.2**。锁定 wheel 中 `opencv_videoio_ffmpeg510_64.dll` 的 MD5 `0b9cf6e88c8b554cccbf03653c0cccc2` 与 OpenCV 5.1.0 CMake 固定的 x64 DLL 一致，对应 `opencv_3rdparty` 提交 `11bef4e1575a7f3c1577e726c1d7845ea02bce45`。该提交公开了 MinGW 编译脚本及所需源码版本。脚本使用 FFmpeg n9.0.2、libvpx v1.17.0、AOM v3.15.0 和 OpenH264 v2.7.0 的 API 头文件。预编译 DLL 内含静态链接的 FFmpeg，OpenCV 在运行时加载该 DLL。仍待核实最终 ZIP 的 DLL 哈希及上游构建实际采用的完整环境、生成配置和任何额外补丁。 [OpenCV-Python 源码发行包](https://files.pythonhosted.org/packages/24/a2/97d6867da049747d3cd39ddddbe31d421eec42a2f4edadd2e20d5a84b1da/opencv_python-5.1.0.95.tar.gz)，[OpenCV 5.1.0 源码](https://github.com/opencv/opencv/releases/tag/5.1.0)，[上游 DLL 校验值](https://raw.githubusercontent.com/opencv/opencv/5.1.0/3rdparty/ffmpeg/ffmpeg.cmake)，[MinGW 编译脚本](https://raw.githubusercontent.com/opencv/opencv_3rdparty/11bef4e1575a7f3c1577e726c1d7845ea02bce45/ffmpeg/make_mingw.sh)，[源码版本与下载脚本](https://raw.githubusercontent.com/opencv/opencv_3rdparty/11bef4e1575a7f3c1577e726c1d7845ea02bce45/ffmpeg/download_src.sh)
- OpenCV FFmpeg 编译所需的固定版本在各项目提供免费下载。 [FFmpeg 9.0.2](https://ffmpeg.org/releases/ffmpeg-9.0.2.tar.xz)，[libvpx v1.17.0](https://chromium.googlesource.com/webm/libvpx/+/refs/tags/v1.17.0)，[AOM v3.15.0](https://aomedia.googlesource.com/aom/+/refs/tags/v3.15.0)，[OpenH264 v2.7.0](https://github.com/cisco/openh264/releases/tag/v2.7.0)
- **PyInstaller 6.22.3 Windows x64 引导程序**。本项目的窗口版由锁定的 x64 wheel 提供 `Windows-64bit-intel/runw.exe`。上游提供同版本源码和 Waf 构建脚本。仍待核实 wheel 使用的编译器版本及完整 Waf 参数（包括可选压缩设置）。 [PyInstaller 6.22.3 源码发行包](https://files.pythonhosted.org/packages/63/41/f90302845945abd4ed647933ff5ee7c6ac93983187be67f897b6cb613331/pyinstaller-6.22.3.tar.gz)，[v6.22.3 Waf 构建脚本](https://raw.githubusercontent.com/pyinstaller/pyinstaller/v6.22.3/bootloader/wscript)

发行前须以最终 ZIP 为准，补齐对应源码获取位置、适用的构建资料以及 Python 扩展、运行库与附带组件的版权和许可证声明。随包 Qt、FFmpeg 和 OpenCV 的 FFmpeg 插件为独立 DLL，可替换为接口兼容的修改版本。
