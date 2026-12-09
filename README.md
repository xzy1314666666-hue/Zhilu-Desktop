# 指路 · Zhilu

**找不到软件里的按钮？知道想做什么，却不知道下一步？**

指路是 Windows 桌面上的软件操作助手。你可以直接问「我想做到这件事，该怎么操作？」指路会结合当前画面解释下一步，找到控件时就在画面上指出位置。

**[了解功能 ↓](#了解功能)** · [查看发布版本](https://github.com/xzy1314666666-hue/Zhilu-Desktop/releases) · [反馈问题](https://github.com/xzy1314666666-hue/Zhilu-Desktop/issues)

## 了解功能

![演示：用户问怎样把图片缩小，指路框出工具栏的「调整大小」，用户点开后看到宽度和高度设置。](https://raw.githubusercontent.com/xzy1314666666-hue/Zhilu-Desktop/main/docs/media/quick-demo.gif)

*上图用示例界面演示完整流程。*

「我想把这张图缩小，要点哪里？」→ 指路指出工具栏上的「调整大小」→ 你点开它，找到宽度和高度设置。

- **找一个按钮。** 比如「导出按钮在哪？」识别到目标后，指路会把它标在当前画面上。
- **从目标开始。** 比如「我想把图片宽度改成 800 像素」。指路会给出操作步骤，你可以边做边点「下一步」，需要时再让它核对进度。
- **选要看的范围。** 可以让指路看当前窗口、主屏，或只看你框出的区域。无需看画面的问题可以用「只问文字」。

指路目前处于预览阶段，定位效果随软件界面、缩放和所选模型而变化。

## 试用与反馈

**当前公开版本是 Windows 11 x64 源码预览，需要先从源码构建。** [查看 v0.1.0 发布说明](https://github.com/xzy1314666666-hue/Zhilu-Desktop/releases/tag/v0.1.0-source) · [下载源码 ZIP](https://github.com/xzy1314666666-hue/Zhilu-Desktop/releases/download/v0.1.0-source/Zhilu-v0.1.0-source.zip)

试用时如果指路指错了位置，欢迎告诉我们你用的软件、问了什么、实际指到了哪里，以及正确入口在哪。带上软件版本和脱敏截图会更容易复现。 [提交试用反馈](https://github.com/xzy1314666666-hue/Zhilu-Desktop/issues/new)

<details>
<summary>从源码构建并运行</summary>

在 Windows x64 上安装常规版 Python 3.14。在源码根目录运行：

```powershell
py -3.14 tools/build_windows.py
```

候选 ZIP 位于 `apps/sample/out/releases/v0.1.0-candidate/`。完整解压后双击 `指路.exe`。

首次打开指路，点浮球面板的齿轮，进入「模型服务…」。选择方舟（豆包）、OpenAI 或阿里云百炼（北京地域），填自己的 API Key，再点「测试并启用」。图像定位和语音输入分别以对应的测试结果为准。测试与使用费用由所选平台按你的账号用量计费。

发行构建固定使用 Python 3.14.11，需要干净工作区和对应的 Git 版本标签，再运行 `py -3.14 tools/build_windows.py --release`。GitHub Actions 按依赖锁构建发行产物。

</details>

<details>
<summary>指路会发送和保存哪些数据？</summary>

- 待机时不截图、不录音、不调用模型。主动提交问题时，所选范围的画面、问题及相关近期对话会发给你配置的模型服务。开启任务跟进后，指路按需查看任务窗口，暂停或结束会停止后续采集。截图默认只在内存中处理。
- 「只问文字」发送问题和近期文字对话。主动选择的资料按类型提取文字或转换为图片，再随问题发给模型。
- 点击麦克风后才采集音频。录音默认只在内存中处理，转写结果先进入输入框供你检查。取消会丢弃结果，已发出的请求无法撤回。
- API Key 保存在当前用户的 Windows 凭据管理器，可在「模型服务…」选择「移除本机密钥」。连接测试会向所选服务发送测试文字、合成图片和合成语音。
- 提问和回答等文字记录保存在 `%LOCALAPPDATA%\Zhilu\records`。可以在齿轮菜单选择「清除本机对话记录…」。主动导出的学习笔记写入你选定的 Obsidian 库。模型服务对已收到的数据按其平台和账号条款处理。

</details>

[GPL-3.0-only 许可证](LICENSE) · [第三方软件声明](THIRD_PARTY_NOTICES.md) · [安全问题报告](SECURITY.md)
